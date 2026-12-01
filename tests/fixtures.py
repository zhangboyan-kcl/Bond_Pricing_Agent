"""Constructed values for testing only. No genuine market observations."""
from copy import deepcopy

from bond_pricing.demo import original_case, source


def approval_record(case):
    return {
        "record_id": "UNIT-TEST-REVIEW", "reviewer": "Test reviewer", "approved_on": case["as_of"],
        "evidence": {
            **source("TEST ONLY", case["as_of"], "fixture review"),
            "data_type": case["data_type"],
        },
    }


def case_with_spreads(change=8):
    case = original_case()
    case["credit_spread_series"] = "TEST-SEGMENT"
    case["credit_spreads"] = []
    dates = [row["issue_date"] for row in case["comparables"][:3]]
    for date in dates + [case["as_of"]]:
        case["credit_spreads"].append({
            "date": date, "market": "interbank", "subject_rating": "AA+", "rating_basis": "subject",
            "benchmark_series": case["benchmark_series"],
            "series": "TEST-SEGMENT", "term_years": 3, "spread_bp": 40 + (change if date == case["as_of"] else 0),
            "evidence": source("TEST ONLY", date, "constructed curve point"),
        })
    return case


def mark_real_for_validation(case):
    """Exercise real-data guards with test-only values."""
    case = deepcopy(case)
    case["data_type"] = "real"

    def visit(value):
        if isinstance(value, dict):
            if "data_type" in value:
                value["data_type"] = "real"
            if {"source", "position", "published_on"} <= value.keys():
                value["source"] = "TEST ONLY"
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(case)
    case["target"]["bond_rating"] = "AA+"
    case["financials"][0]["evidence"]["period_end"] = "2026-09-30"
    return case
