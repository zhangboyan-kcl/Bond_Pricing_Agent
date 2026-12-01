"""Primary issuance valuation and review controls."""
from copy import deepcopy
from functools import cached_property
from math import fsum, isclose

from .comparables import industry_summary, load_comparables, market_aligned_deviation, select
from .credit import credit_profile, financial_records
from .curves import CurveBook
from .schema import (
    Bond, Config, DATA_TYPES, Evidence, InputError, beijing_today, bp_to_pct, day, flag, mapping, number, optional, string,
    yield_difference_bp,
)

FORMULA = "目标基准收益率(%) + (可比加权发行利差 + 市场信用利差变动 + 信用调整 + 条款调整)(BP) / 100"
RANGE_KIND = "参考估值区间"


def approval(raw, as_of, data_type, field):
    if raw is None:
        return None
    item = mapping(raw, field)
    state = string(item.get("status", "approved"), f"{field}.status", ("approved", "pending", "rejected", "revoked"))
    confirmed = flag(item.get("approved", True), f"{field}.approved")
    if state != "approved" or not confirmed:
        return None
    approved_on = day(item.get("approved_on"), f"{field}.approved_on")
    if approved_on > as_of:
        raise InputError(f"{field} 审批日期晚于估值日")
    evidence = Evidence.parse(item.get("evidence"), as_of, data_type, f"{field}.evidence")
    if evidence.published_on < approved_on:
        raise InputError(f"{field} 审批记录发布时间早于实际审批日")
    return {
        "record_id": string(item.get("record_id"), f"{field}.record_id"),
        "reviewer": string(item.get("reviewer"), f"{field}.reviewer"),
        "status": state, "approved_on": approved_on.isoformat(), "evidence": evidence.view(),
    }


def adjustment(raw, as_of, data_type, field, *, require_approval=False):
    if raw is None:
        return {"bp": None, "status": "missing", "reason": f"缺少 {field} 的可追溯调整依据"}
    obj = mapping(raw, field)
    bp = number(obj.get("bp"), f"{field}.bp", -1000, 1000)
    method = string(obj.get("basis_type"), f"{field}.basis_type", ("market_evidence", "manual_assumption"))
    source = Evidence.parse(obj.get("evidence"), as_of, data_type, f"{field}.evidence")
    record = approval(obj.get("approval"), as_of, data_type, f"{field}.approval")
    if record is not None and day(record["approved_on"], f"{field}.approval.approved_on") < source.published_on:
        raise InputError(f"{field} 审批早于调整依据的发布日期")
    requires = require_approval or bp != 0
    available = not requires or record is not None or data_type == "simulated"
    status = "approved" if record else "scenario" if requires and available else "unapproved" if requires else "documented"
    return {
        "bp": bp if available else None, "proposed_bp": bp, "status": status, "basis_type": method,
        "reason": string(obj.get("reason"), f"{field}.reason"), "evidence": source.view(), "approval": record,
    }


class PricingEngine:
    def __init__(self, raw, config=None):
        self.case = deepcopy(mapping(raw, "case"))
        if self.case.get("yield_unit") != "pct" or self.case.get("spread_unit") != "bp":
            raise InputError("案例须显式声明 yield_unit=pct、spread_unit=bp")
        self.as_of = day(self.case.get("as_of"), "as_of")
        self.data_type = string(self.case.get("data_type"), "data_type", DATA_TYPES)
        self._today = beijing_today()
        if self.data_type == "real" and self.as_of > self._today:
            raise InputError("真实估值日晚于当前北京时间日期")
        self.target = Bond.parse(self.case.get("target"), self.as_of, self.data_type)
        if any(key in self.case["target"] for key in ("issue_yield_pct", "actual_yield_pct", "actual_issue_result")):
            raise InputError("目标券实际发行结果必须与定价输入分开")
        if config is None:
            try:
                config = Config(**mapping(self.case.get("config", {}), "config"))
            except TypeError:
                raise InputError("config 含不支持的参数") from None
        if not isinstance(config, Config):
            raise InputError("config 必须为 Config")
        self.config = config
        self.benchmark_series = string(self.case.get("benchmark_series"), "benchmark_series")
        self.market_series = optional(self.case.get("credit_spread_series"), "credit_spread_series")

    @cached_property
    def benchmarks(self):
        return CurveBook(self.case.get("benchmarks", []), self.as_of, self.data_type)

    @cached_property
    def credit_curves(self):
        return CurveBook(self.case.get("credit_spreads", []), self.as_of, self.data_type, credit=True)

    @cached_property
    def records(self):
        return list(load_comparables(self.case.get("comparables", []), self.as_of, self.data_type, self.target.bond_id))

    @cached_property
    def financials(self):
        return financial_records(self.case.get("financials", []), self.as_of, self.data_type)

    def bond_info(self):
        return {"as_of": self.as_of.isoformat(), "data_type": self.data_type, **self.target.view()}

    def industry(self, industry=None):
        industry = self.target.industry if industry is None else string(industry, "industry")
        return industry_summary(industry, self.records, self.benchmarks, self.benchmark_series)

    @cached_property
    def selection(self):
        return select(self.target, self.records, self.as_of, self.benchmarks, self.benchmark_series, self.config)

    def benchmark(self, term_years=None):
        term = self.target.term_years if term_years is None else term_years
        return {
            **self.benchmarks.interpolate(self.target.market, self.as_of, self.benchmark_series, term),
            "curve": self.benchmarks.points(self.target.market, self.as_of, self.benchmark_series),
        }

    def profile(self, issuer=None):
        issuer = self.target.issuer if issuer is None else string(issuer, "issuer")
        if issuer == self.target.issuer:
            industry = self.target.industry
        else:
            industries = {r.industry for r in self.financials if r.issuer == issuer}
            industries.update(b.industry for _, b, _ in self.records if b is not None and b.issuer == issuer)
            if len(industries) != 1:
                raise InputError("本地数据缺少该主体，或行业分类不一致")
            industry = next(iter(industries))
        return credit_profile(issuer, industry, self.financials)

    @cached_property
    def terms(self):
        differences = []
        selected = [r for r in self.selection["entries"] if r["selected"]]
        target = self.target.view()
        for row in selected:
            for field in ("coupon_type", "options", "enhancements"):
                left, right = target[field], row["bond"][field]
                if field == "enhancements":
                    identities = lambda items: [(e["kind"], e["provider"], e["details"]) for e in items]
                    equal = identities(left) == identities(right)
                else:
                    equal = left == right
                if not equal:
                    differences.append({"bond_id": row["bond_id"], "field": field, "target": left, "comparable": right})
        proposed = self.case.get("terms_adjustment")
        if proposed is None and not differences:
            value = {"bp": 0.0, "status": "matched", "reason": "入选可比与目标票息、含权和增信条款一致"}
        else:
            value = adjustment(proposed, self.as_of, self.data_type, "terms_adjustment", require_approval=bool(differences))
        return {"target_enhancements": self.target.view()["enhancements"], "differences": differences, "adjustment": value}

    @cached_property
    def market(self):
        if not self.selection["eligible"]:
            return {"bp": None, "status": "blocked", "reason": "有效可比不足", "rows": []}
        rows, missing = [], []
        credit_curves = self.credit_curves
        for row in self.selection["entries"]:
            if not row["selected"]:
                continue
            bond = row["bond"]
            try:
                if self.market_series is None:
                    raise InputError("缺少一致口径的市场利差系列")
                args = (self.market_series, bond["term_years"], bond["subject_rating"])
                current = credit_curves.interpolate(bond["market"], self.as_of, *args, benchmark_series=self.benchmark_series)
                historical = credit_curves.interpolate(
                    bond["market"], day(bond["issue_date"], "issue_date"), *args, benchmark_series=self.benchmark_series,
                )
                change = current["spread_bp"] - historical["spread_bp"]
                rows.append({
                    "bond_id": row["bond_id"], "weight": row["weight"], "change_bp": change,
                    "weighted_change_bp": row["weight"] * change, "current": current, "historical": historical,
                })
            except InputError as error:
                missing.append({"bond_id": row["bond_id"], "reason": str(error)})
        if missing:
            fallback = adjustment(
                self.case.get("market_fallback"), self.as_of, self.data_type, "market_fallback", require_approval=True
            )
            return {**fallback, "rows": rows, "missing": missing, "complete_observations": False}
        return {
            "bp": fsum(row["weighted_change_bp"] for row in rows), "status": "observed", "rows": rows,
            "missing": [], "complete_observations": True,
            "reason": "同市场、主体评级、期限及基准的信用利差变化，按可比权重汇总",
        }

    @cached_property
    def pricing(self):
        review = []
        baseline = None
        supported = (
            self.target.is_innovation and self.target.market == "interbank" and self.target.bond_type == "MTN"
            and self.target.coupon_type == "fixed" and not self.target.options
        )
        if not supported:
            review.append("估值范围限银行间固定票息无含权科创 MTN")
        elif self.target.subject_rating == "NR" or (self.data_type == "real" and self.target.bond_rating is None):
            review.append("真实目标券需核实主体及债项评级或明确未评级状态")
        try:
            baseline = self.benchmark()
        except InputError as error:
            review.append(str(error))
        selection = self.selection
        if not selection["eligible"]:
            review.append(f'有效可比不足 {selection["required_count"]} 只')
        credit = adjustment(self.case.get("credit_adjustment"), self.as_of, self.data_type, "credit_adjustment")
        market, terms = self.market, self.terms["adjustment"]
        for name, item in (("信用资质", credit), ("市场环境", market), ("条款", terms)):
            if item["bp"] is None:
                review.append(f"{name}缺少数据或所需审批")
        components = {
            "benchmark_pct": baseline["yield_pct"] if baseline else None,
            "comparable_spread_bp": selection["weighted_spread_bp"],
            "market_adjustment_bp": market["bp"], "credit_adjustment_bp": credit["bp"], "terms_adjustment_bp": terms["bp"],
        }
        deviation = market_aligned_deviation(selection, market)
        result = {
            "status": "blocked" if review else "reference", "formula": FORMULA, "components": components,
            "fair_yield_pct": None, "range_pct": None, "range_kind": RANGE_KIND,
            "weighted_stddev_bp": deviation, "range_multiplier": self.config.range_multiplier,
            "raw_weighted_stddev_bp": selection["weighted_stddev_bp"],
            "benchmark": baseline, "market": market, "credit_adjustment": credit, "terms_adjustment": terms, "review": review,
        }
        if review:
            return result
        spread = fsum(components[key] for key in components if key != "benchmark_pct")
        fair = components["benchmark_pct"] + bp_to_pct(spread)
        half = bp_to_pct(self.config.range_multiplier * deviation)
        result.update(fair_yield_pct=fair, range_pct=[fair - half, fair + half])
        if self.data_type == "simulated":
            review.append("模拟估值仅供情景演示")
        if any(item["status"] == "scenario" for item in (credit, market, terms)):
            review.append("估值含模拟人工假设，缺少正式审批")
        return result

    def sensitivity(self, delta_bp):
        delta = number(delta_bp, "delta_bp", -1000, 1000)
        priced = self.pricing
        if priced["fair_yield_pct"] is None:
            raise InputError("基础估值被拦截，无法计算利差敏感性")
        change_pct = bp_to_pct(delta)
        return {
            "delta_bp": delta, "scenario": "基准和其他定价成分不变的信用利差变化",
            "base_yield_pct": priced["fair_yield_pct"], "scenario_yield_pct": priced["fair_yield_pct"] + change_pct,
            "scenario_range_pct": [value + change_pct for value in priced["range_pct"]],
        }

    @cached_property
    def subscription(self):
        priced = self.pricing
        notes = list(priced["review"])
        if self.data_type == "real" and self.as_of < self._today:
            notes.append("估值日早于当前北京时间日期，需重新核对当前簿记及审批")
        quote = low = high = floor = None
        quote_source = None
        book = self.case.get("book")
        if book is None:
            notes.append("缺少簿记区间及当前询价")
            source = None
        else:
            book = mapping(book, "book")
            low = number(book.get("low_pct"), "book.low_pct", -5, 50)
            high = number(book.get("high_pct"), "book.high_pct", -5, 50)
            if high < low:
                raise InputError("簿记下限大于上限")
            source = Evidence.parse(book.get("evidence"), self.as_of, self.data_type, "book.evidence").view()
            quote = optional(book.get("quote_pct"), "book.quote_pct", lambda v, k: number(v, k, -5, 50))
            floor = optional(book.get("internal_floor_pct"), "book.internal_floor_pct", lambda v, k: number(v, k, -5, 50))
            if quote is not None:
                quote_record = Evidence.parse(book.get("quote_evidence", book["evidence"]), self.as_of, self.data_type, "book.quote_evidence")
                quote_source = quote_record.view()
                if self.data_type == "real" and quote_record.published_on < self.as_of:
                    notes.append("询价早于估值日，需核实当日询价")
        model = priced["fair_yield_pct"]
        minimum = max(model, floor) if model is not None and floor is not None else model
        within = low <= quote <= high if low is not None and quote is not None else None
        enough = None
        if quote is not None and minimum is not None:
            enough = quote >= minimum or isclose(quote, minimum, rel_tol=0, abs_tol=1e-10)
        if within is None or enough is None:
            notes.append("缺少可比较的询价或估值")
        elif not within or not enough:
            notes.append("询价不满足簿记区间或收益率下限")
        credit = self.profile()
        if credit["missing_metrics"]:
            notes.append("关键财务指标待核实")
        scenarios = credit["stress_test"]["scenarios"]
        if not scenarios or any(row["coverage"] < 1 for row in scenarios if row["name"] in {"base", "moderate"}):
            notes.append("基准或中度压力情景偿债覆盖不足或缺数据")
        review_obj = mapping(self.case.get("investment_review", {}), "investment_review")
        reviews = {
            name: approval(review_obj.get(name), self.as_of, self.data_type, f"investment_review.{name}")
            for name in ("credit", "eligibility")
        }
        if not all(reviews.values()):
            notes.append("待完成主体信用及内部准入审批")
        return {
            "status": "pending_review" if notes else "eligible_for_human_review",
            "model_yield_pct": model, "reference_min_yield_pct": minimum, "internal_floor_pct": floor,
            "book_range_pct": [low, high] if low is not None else None, "book_evidence": source,
            "quote_pct": quote, "quote_evidence": quote_source,
            "quote_gap_bp": yield_difference_bp(quote, model) if quote is not None and model is not None else None,
            "within_book": within, "meets_reference_yield": enough, "reviews": reviews,
            "review_items": list(dict.fromkeys(notes)),
        }

    def run(self):
        return {
            "bond": self.bond_info(), "industry": self.industry(), "comparables": self.selection,
            "credit": self.profile(), "terms": self.terms, "pricing": self.pricing, "subscription": self.subscription,
        }
