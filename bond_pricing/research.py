"""Point-in-time evidence from the two curated public studies."""

from collections import Counter
from csv import DictReader
from functools import cached_property
from math import fsum
from types import SimpleNamespace

from .conditional import conditional_price, conditional_sensitivity
from .credit import credit_profile, financial_records
from .demo import ROOT
from .engine import FORMULA, RANGE_KIND, PricingEngine
from .schema import Evidence, InputError, day, load_json, number

CASE_ROOT = ROOT / "docs" / "real_cases"
BUILTIN_LABELS = {"catl": "26宁德时代MTN007B", "calb": "26中创新航MTN001"}
CASE_FILES = {
    "catl": ("catl-2026-mtn007b", "case_snapshot_verified.json", "industry_issuance.csv"),
    "calb": ("calb-2026-mtn001", "case_snapshot.json", "issuance.csv"),
}
VALUATION_LABELS = {"formal": "正式估值", "conditional": "条件性估值", "paused": "暂停定价"}
SAMPLE_SCOPE = "公开研究台账，包含窗口外历史及已披露线索。行业观察用于研究，规模和分布仅代表本台账。"
CASE_FIELDS = ("data_type", "as_of", "yield_unit", "spread_unit", "benchmark_series",
               "credit_spread_series", "target", "book", "comparables", "benchmarks", "credit_spreads",
               "financials", "research")
PEER_FIELDS = {"revenue", "net_income_attributable_to_owners"}


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(DictReader(stream))


def amount(value):
    return float(value) if value else None


def valuation_status(pricing, *, conditional=False):
    if pricing["fair_yield_pct"] is not None:
        state = "formal"
    else:
        state = "conditional" if conditional else "paused"
    return {"state": state, "label": VALUATION_LABELS[state], "formal_gate": pricing["status"],
            "review_items": list(pricing["review"])}


class ResearchCase:
    """Read-only case interface for the shared research tools and Streamlit pages."""

    data_type = "real"

    def __init__(self, key):
        if key not in CASE_FILES:
            raise InputError("未注册的内置研究案例")
        self.key = key
        self.label = BUILTIN_LABELS[key]
        folder, snapshot, self.issuance_file = CASE_FILES[key]
        self.folder = CASE_ROOT / folder
        source = load_json((self.folder / snapshot).read_text(encoding="utf-8"))
        self.case = {name: source[name] for name in CASE_FIELDS if name in source}
        self.as_of = day(self.case["as_of"], "as_of")
        self.target = SimpleNamespace(**self.case["target"])
        self.research = self.case["research"]
        self.engine = None
        if key == "catl":
            book = self.research["neutral_target_metadata"]
            low, high = book["initial_book_range_pct"]
            self.case["book"] = {
                "low_pct": low, "high_pct": high,
                "evidence": self._evidence(book["book_source"], self.case["as_of"], "七期原始申购说明第三至第四节"),
            }
            self.engine = PricingEngine(self.case)
            self.target = self.engine.target

    def _evidence(self, source, published, position, period_end=None):
        return Evidence.parse({
            "source": source, "published_on": published, "position": position, "period_end": period_end or None,
            "data_type": self.data_type,
        }, self.as_of, self.data_type).view()

    def bond_info(self):
        if self.engine is not None:
            return self.engine.bond_info()
        return {"as_of": self.case["as_of"], "data_type": self.data_type, **self.case["target"],
                "evidence": Evidence.parse(self.target.evidence, self.as_of, self.data_type).view()}

    @cached_property
    def sources(self):
        result = {}
        for row in read_csv(self.folder / "sources.csv"):
            published = row["published_on"]
            if ((self.key == "calb" and row["availability"] != "pre_cutoff") or not published
                or day(published, "source.published_on") > self.as_of):
                continue
            result[row["source_id"]] = {
                "title": row["title"],
                **self._evidence(row["url"], published, row.get("position") or row["location"]),
            }
        return result

    def _citations(self, source_ids, position=None):
        return [
            {**self.sources[key], **({"position": position} if position else {})}
            for key in source_ids.split("|") if key in self.sources
        ]

    @cached_property
    def _issuance(self):
        rows = []
        for row in read_csv(self.folder / self.issuance_file):
            issued = row["issue_date"]
            if issued and day(issued, "issuance.issue_date") >= self.as_of:
                continue
            refs = self._citations(row.get("source_ids") or row["source_id"], row.get("source_position"))
            if refs:
                rows.append({
                    "bond_id": row["bond_id"], "display_name": row["short_name"], "issuer": row["issuer"],
                    "relationship": row["industry_relationship"], "issue_date": issued or None,
                    "product": row.get("product_label") or row["bond_type_as_disclosed"],
                    "term_label": row["term_as_disclosed"] or None, "subject_rating": row["subject_rating"] or None,
                    "issue_amount": amount(row["issue_amount_cny_100m"]), "amount_unit": "人民币亿元",
                    "issue_yield_pct": amount(row.get("issue_yield_pct_at_par", row.get("issue_yield_pct"))),
                    "in_window": row.get("within_90_days") or row["within_90_day_window"],
                    "reason": row.get("reason") or row["exclusion_reason"], "evidence": refs,
                })
        return rows

    @cached_property
    def selection(self):
        eligible = self.engine.selection if self.engine is not None else {
            "entries": [], "selected_count": 0, "required_count": self.research["comparable_window"]["minimum_count"],
            "eligible": False, "weighted_spread_bp": None, "weighted_stddev_bp": None,
        }
        entries = {row["bond_id"]: row for row in eligible["entries"]}
        # The table includes known exclusions outside the model inputs.
        if entries.keys() - {row["bond_id"] for row in self._issuance}:
            raise InputError("定价样本缺少对应的事前发行台账与来源")
        merged = []
        for row in self._issuance:
            bond_id = row["bond_id"]
            metrics = entries.get(bond_id, {
                "bond_id": bond_id, "selected": False, "reasons": [row["reason"]],
                "weight": 0, "similarity": None, "issue_spread_bp": None,
            })
            merged.append({**metrics, "display_name": row["display_name"], "evidence": row["evidence"]})
        return {**eligible, "entries": sorted(merged, key=lambda row: (not row["selected"], -row["weight"])),
                "issuer_count": len({row["bond"]["issuer"] for row in eligible["entries"] if row["selected"]})}

    def industry(self, industry=None):
        if industry is not None and industry != self.target.industry:
            raise InputError("案例只覆盖所选行业与已标注的相邻产业线索")
        spreads = {row["bond_id"]: row["issue_spread_bp"] for row in self.selection["entries"]}
        rows = [{**r, "spread_bp": spreads.get(r["bond_id"])} for r in self._issuance]
        window = [row for row in rows if row["in_window"] == "是"]
        same = [row for row in window if row["issuer"] == self.target.issuer]
        return {
            "industry": self.target.industry, "sample_scope": SAMPLE_SCOPE,
            "count": len(rows), "window_count": len(window),
            "issue_amount_missing_count": sum(row["issue_amount"] is None for row in rows),
            "issue_amount_totals_by_unit": {"人民币亿元": fsum(row["issue_amount"] for row in rows if row["issue_amount"] is not None)},
            "same_issuer_window_count": len(same),
            "same_issuer_window_size": fsum(row["issue_amount"] for row in same if row["issue_amount"] is not None),
            "rating_distribution": dict(Counter(row["subject_rating"] or "待核实" for row in rows)),
            "tenor_distribution": dict(Counter(row["term_label"] or "待核实" for row in rows)),
            "rows": rows,
        }

    @cached_property
    def financials(self):
        return financial_records(self.case["financials"], self.as_of, self.data_type)

    @cached_property
    def _peer_figures(self):
        values = {}
        for row in read_csv(self.folder / "financials.csv"):
            if row["field"] not in PEER_FIELDS:
                continue
            published = row.get("available_on") or row["published_on"]
            period = row["period_end"]
            if day(published, "financials.published_on") > self.as_of:
                continue
            source = self._citations(row["source_id"], row.get("position") or row["source_position"])
            if source:
                key = (row["issuer"], period, published)
                values.setdefault(key, {})[row["field"]] = {"value": amount(row["value_cny_mn"]), "evidence": source[0]}
        return values

    def profile(self, issuer=None):
        issuer = issuer or self.target.issuer
        if issuer not in {row.issuer for row in self.financials}:
            raise InputError("所选案例的本地财务快照未覆盖该发行人")
        profile = credit_profile(issuer, self.target.industry, self.financials)
        compare = []
        for row in [profile, *profile["peers"]]:
            financial = row["financials"]
            issuer_name, ev = financial["issuer"], financial["evidence"]
            figures = self._peer_figures.get((issuer_name, ev["period_end"], ev["published_on"]), {})
            compare.append({
                "issuer": issuer_name, "period_end": ev["period_end"], "unit": financial["unit"],
                "debt_to_assets_pct": row["metrics"]["debt_to_assets_pct"],
                "operating_cash_flow": financial["figures"]["operating_cash_flow"],
                "revenue": figures.get("revenue"), "net_income": figures.get("net_income_attributable_to_owners"),
                "evidence": ev,
            })
        by_leverage = sorted(
            (row for row in compare if row["debt_to_assets_pct"] is not None),
            key=lambda row: row["debt_to_assets_pct"],
        )
        comparison_order = {
            "debt_ratio_low_to_high": [row["issuer"] for row in by_leverage],
            "negative_operating_cash_flow": [row["issuer"] for row in compare
                                            if row["operating_cash_flow"] is not None and row["operating_cash_flow"] < 0],
        }
        return {**profile, "financial_comparison": compare, "comparison_order": comparison_order}

    @cached_property
    def curve_observations(self):
        if self.key != "catl":
            return {}
        observations = {}
        for row in read_csv(self.folder / "verified_curves.csv"):
            date = row["observation_date"]
            term = number(int(row["term_years"]), "曲线期限", 1, 50)
            key = (date, term)
            if key in observations:
                raise InputError("条件测算曲线日期和期限节点重复")
            observations[key] = {
                "cgb_yield_pct": number(amount(row["cgb_yield_pct"]), "国债到期收益率", -5, 30),
                "proxy_yield_pct": number(amount(row["chinabond_cp_mtn_implied_aaa_yield_pct"]), "代理到期收益率", -5, 30),
                "evidence": self._evidence(row["source_url"], date, f"当日中债国债及隐含 AAA 中短票到期曲线，{term:g}年节点"),
            }
        return observations

    def conditional(self):
        if self.key != "catl":
            raise InputError("所选案例的基准或可比不足，暂停条件性估值")
        return conditional_price(self.engine, self.curve_observations)

    def sensitivity(self, delta_bp):
        return conditional_sensitivity(self.conditional(), delta_bp)

    @cached_property
    def pricing(self):
        if self.engine is not None:
            return self.engine.pricing
        return {
            "status": "blocked", "fair_yield_pct": None, "range_pct": None,
            "range_kind": RANGE_KIND, "formula": FORMULA, "review": list(self.research["status_reasons"]),
        }

    def valuation(self):
        conditional = False
        notes = []
        if self.key == "catl":
            try:
                self.conditional()
            except InputError as error:
                notes = [str(error)]
            else:
                conditional = True
        state = valuation_status(self.pricing, conditional=conditional)
        return {**state, "status": "blocked" if state["state"] == "paused" else "ok",
                "review_items": [*state["review_items"], *notes]}

    @cached_property
    def subscription(self):
        if self.engine is not None:
            return self.engine.subscription
        book = self.case["book"]
        return {
            "status": "pending_review", "model_yield_pct": None, "reference_min_yield_pct": None,
            "quote_pct": None, "quote_evidence": None, "quote_gap_bp": None,
            "book_range_pct": [book["low_pct"], book["high_pct"]],
            "book_evidence": Evidence.parse(book["evidence"], self.as_of, self.data_type).view(),
            "within_book": None, "meets_reference_yield": None, "reviews": {"credit": None, "eligibility": None},
            "review_items": self.pricing["review"],
        }

    @cached_property
    def research_evidence(self):
        if self.key == "calb":
            return {
                "credit_context": [
                    {"finding": "主体 AA+、展望稳定。历史滚动现金流、资本支出和受限资金需按偿债窗口重新核查。",
                     "evidence": self._citations("S04|S05")},
                ],
                "review_items": self.pricing["review"],
                "evidence": self._citations("S01|S02|S04|S05"),
            }
        credit_context = [
            {"topic": row["dimension"], "finding": row["evidence"], "review": row["required_review"],
             "evidence": self._citations(row["source_ids"])}
            for row in read_csv(self.folder / "credit_evidence.csv") if row["dimension"] != "发行用途与条款"
        ]
        prospectus = self.bond_info()["evidence"]
        supplemented = [
            {"item": row["item"], "value_cny_mn": amount(row["value_cny_mn"]), "scope": row["scope"],
             "review": row["diligence"],
             "evidence": self._evidence(prospectus["source"], prospectus["published_on"], row["position"], row["period_end"])}
            for row in read_csv(self.folder / "credit_supplement.csv")
        ]
        historical = self._citations("F01", "第八节合并现金流量表，历史上半年经营现金与资本支出")[0]
        return {
            "credit_context": credit_context, "supplemental_credit": supplemented,
            "historical_stress": {
                "scope": "上半年历史经营净现金流折减，历史资本开支持平。仅为历史余额情景。",
                "rows": [
                    {"scenario": row["scenario"], "ocf_drop_pct": amount(row["historical_ocf_haircut_pct"]),
                     "cash_after_capex_cny_mn": amount(row["cash_after_capex_cny_mn"])}
                    for row in read_csv(self.folder / "historical_cashflow_stress.csv")
                ],
                "evidence": historical,
            },
            "review_items": list(self.research["blockers"]),
            "evidence": [prospectus, self.case["book"]["evidence"]],
        }
