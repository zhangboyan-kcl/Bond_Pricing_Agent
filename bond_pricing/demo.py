"""Build an offline V2 research scenario from the seven recovered attachments."""
from csv import DictReader
from copy import deepcopy
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]


def source(name, published_on, position, period_end=None):
    return {
        "source": name, "published_on": published_on, "position": position,
        "data_type": "simulated", "period_end": period_end,
    }


def original_case():
    original = json.loads((ROOT / "target.json").read_text(encoding="utf-8"))
    with (ROOT / "comparables.csv").open(encoding="utf-8", newline="") as handle:
        comparables = list(DictReader(handle))
    date = original["as_of"]
    terms = {
        "market": "interbank", "bond_type": "MTN", "coupon_type": "fixed",
        "options": [], "enhancements": [], "bond_rating": None,
    }
    case = {
        "as_of": date, "data_type": "simulated", "yield_unit": "pct", "spread_unit": "bp", "benchmark_series": "CGB",
        "target": {
            **terms, "bond_id": "DEMO-TARGET", "issuer": original["issuer"], "issue_date": date,
            "industry": original["industry"], "subject_rating": original["rating"], "term_years": original["term_years"],
            "is_innovation": True, "evidence": source("target.json · AGENTS.md", date, "目标券与原型适用范围"),
        },
        "benchmarks": [{
            "date": date, "market": "interbank", "series": "CGB", "term_years": original["term_years"],
            "yield_pct": original["benchmark_pct"], "evidence": source("target.json", date, "benchmark_pct"),
        }],
        "comparables": [],
        "financials": [{
            "issuer": original["issuer"], "industry": original["industry"], "unit": "原附件未注明的模拟金额单位",
            "evidence": source("target.json", date, "模拟偿债字段（原附件无财报期间）"),
            "figures": {field: original[old] for field, old in (
                ("unrestricted_cash", "cash"), ("operating_cash_before_interest", "operating_cash_before_interest"),
                ("capex", "capex"), ("confirmed_available_credit", "available_credit"),
                ("principal_due", "principal_due"), ("interest_due", "interest_due"),
            )},
        }],
        "book": {
            "low_pct": original["book_low_pct"], "high_pct": original["book_high_pct"], "quote_pct": original["quote_pct"],
            "evidence": source("target.json", date, "模拟簿记区间和询价"),
        },
    }
    for index, row in enumerate(comparables, start=2):
        issued, term, bond_id = row["issue_date"], float(row["term_years"]), row["bond"]
        evidence = source("comparables.csv · AGENTS.md", issued, f"第 {index} 行，模拟发行、利率与基准")
        case["comparables"].append({
            **deepcopy(terms), "bond_id": bond_id, "issuer": None, "industry": row["industry"], "issue_date": issued,
            "term_years": term, "subject_rating": row["rating"], "is_innovation": None, "evidence": evidence,
            "issue_yield_pct": float(row["issue_yield_pct"]),
        })
        case["benchmarks"].append({
            "date": issued, "market": "interbank", "series": "CGB", "term_years": term,
            "yield_pct": float(row["benchmark_pct"]), "evidence": deepcopy(evidence),
        })
    for field, original_key in (
        ("credit_adjustment", "credit_adjustment_bp"), ("market_fallback", "market_adjustment_bp"),
        ("terms_adjustment", "terms_adjustment_bp"),
    ):
        case[field] = {
            "bp": original[original_key], "basis_type": "manual_assumption",
            "reason": "沿用原始附件中的模拟人工假设", "evidence": source("target.json", date, original_key),
        }
    return case
