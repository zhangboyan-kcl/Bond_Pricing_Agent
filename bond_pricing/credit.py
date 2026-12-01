"""Point-in-time issuer metrics, peer comparison and transparent cash stress."""
from dataclasses import dataclass

from .schema import Evidence, InputError, array, mapping, number, optional, string

FIELDS = (
    "total_assets", "total_liabilities", "interest_bearing_debt", "unrestricted_cash",
    "ebitda", "ebit", "interest_expense", "short_term_debt", "operating_cash_flow",
    "operating_cash_before_interest", "capex", "confirmed_available_credit", "principal_due", "interest_due",
)
CAN_BE_NEGATIVE = {"ebitda", "ebit", "operating_cash_flow", "operating_cash_before_interest"}


@dataclass(frozen=True)
class Financials:
    issuer: str
    industry: str
    unit: str
    values: dict
    evidence: Evidence

    @classmethod
    def parse(cls, raw, as_of, data_type):
        obj = mapping(raw, "financials")
        data = mapping(obj.get("figures"), "financials.figures")
        evidence = Evidence.parse(obj.get("evidence"), as_of, data_type, "financials.evidence")
        if data_type == "real" and evidence.period_end is None:
            raise InputError("真实财务记录缺少报告期间")
        values = {
            key: optional(data.get(key), key, lambda v, k: number(v, k, -1e15 if k in CAN_BE_NEGATIVE else 0, 1e15))
            for key in FIELDS
        }
        return cls(
            string(obj.get("issuer"), "financials.issuer"), string(obj.get("industry"), "financials.industry"),
            string(obj.get("unit"), "financials.unit"), values, evidence
        )

    def view(self):
        return {
            "issuer": self.issuer, "industry": self.industry, "unit": self.unit,
            "figures": self.values, "evidence": self.evidence.view(),
        }


def financial_records(raw, as_of, data_type):
    records = [Financials.parse(row, as_of, data_type) for row in array(raw, "financials")]
    keys = {(r.issuer, r.evidence.period_end, r.evidence.published_on) for r in records}
    if len(records) != len(keys):
        raise InputError("发行主体的同报告期、同发布日期财务记录重复")
    return records


def issuer_metrics(values):
    notes = {}

    def ratio(name, inputs, numerator, denominator):
        missing = [field for field in inputs if values.get(field) is None]
        if missing:
            notes[name] = "缺少 " + "、".join(missing)
            return None
        divisor = denominator(values)
        if divisor <= 0:
            notes[name] = "指标分母为零或负数"
            return None
        return numerator(values) / divisor

    metrics = {
        "debt_to_assets_pct": ratio("debt_to_assets_pct", ("total_liabilities", "total_assets"),
                                    lambda v: 100 * v["total_liabilities"], lambda v: v["total_assets"]),
        "net_debt_to_ebitda": ratio("net_debt_to_ebitda", ("interest_bearing_debt", "unrestricted_cash", "ebitda"),
                                   lambda v: v["interest_bearing_debt"] - v["unrestricted_cash"], lambda v: v["ebitda"]),
        "interest_coverage": ratio("interest_coverage", ("ebit", "interest_expense"),
                                   lambda v: v["ebit"], lambda v: v["interest_expense"]),
        "short_debt_cash_coverage": ratio("short_debt_cash_coverage", ("unrestricted_cash", "short_term_debt"),
                                         lambda v: v["unrestricted_cash"], lambda v: v["short_term_debt"]),
        "operating_cf_debt_coverage": ratio("operating_cf_debt_coverage", ("operating_cash_flow", "short_term_debt"),
                                            lambda v: v["operating_cash_flow"], lambda v: v["short_term_debt"]),
    }
    return metrics, notes


def stress_test(record):
    keys = (
        "unrestricted_cash", "operating_cash_before_interest", "capex", "confirmed_available_credit",
        "principal_due", "interest_due",
    )
    if record is None:
        return {"unit": None, "scenarios": [], "missing": list(keys), "evidence": None}
    values = record.values
    missing = [key for key in keys if values.get(key) is None]
    result = {"unit": record.unit, "scenarios": [], "missing": missing, "evidence": record.evidence.view()}
    if missing:
        return result
    due = values["principal_due"] + values["interest_due"]
    if due <= 0:
        result["missing"] = ["一年内到期本息必须大于零"]
        return result
    operating = values["operating_cash_before_interest"]
    for name, cash_drop, credit_drop in (("base", 0.0, 0.0), ("moderate", 0.20, 0.25), ("severe", 0.40, 0.50)):
        scenario_cash = operating - abs(operating) * cash_drop
        available_credit = values["confirmed_available_credit"] * (1 - credit_drop)
        available = values["unrestricted_cash"] + scenario_cash - values["capex"] + available_credit
        result["scenarios"].append({
            "name": name, "operating_cash_drop_fraction": cash_drop, "available_credit_drop_fraction": credit_drop,
            "operating_cash_before_interest": scenario_cash, "confirmed_available_credit": available_credit,
            "available": available, "due": due, "coverage": available / due, "surplus": available - due,
        })
    return result


def credit_profile(issuer, industry, records):
    latest = {}
    for record in records:
        if record.industry != industry:
            continue
        rank = (record.evidence.period_end or record.evidence.published_on, record.evidence.published_on)
        if record.issuer not in latest or rank > latest[record.issuer][0]:
            latest[record.issuer] = (rank, record)
    target = latest.get(issuer, (None, None))[1]
    peers = []
    for peer, (_, record) in sorted(latest.items()):
        if peer != issuer:
            metrics, missing = issuer_metrics(record.values)
            peers.append({"financials": record.view(), "metrics": metrics, "missing_metrics": missing})
    metrics, missing = issuer_metrics(target.values if target else {})
    return {
        "issuer": issuer, "industry": industry, "financials": target.view() if target else None,
        "metrics": metrics, "missing_metrics": missing, "peers": peers, "stress_test": stress_test(target),
        "comparison_note": "按各主体估值日前最新可得报告比较，核对期间与计量口径",
    }
