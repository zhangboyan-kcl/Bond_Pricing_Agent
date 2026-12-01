"""Evaluate previously generated estimates with explicitly supplied issuance outcomes."""
from math import fsum, sqrt

from .schema import DATA_TYPES, Evidence, InputError, array, beijing_today, day, mapping, number, string, yield_difference_bp


def validate_outcomes(rows, evaluation_date, data_type):
    data_type = string(data_type, "data_type", DATA_TYPES)
    cutoff = day(evaluation_date, "evaluation_date")
    if data_type == "real" and cutoff > beijing_today():
        raise InputError("真实验证日期晚于当前北京时间日期")
    results = []
    ids = set()
    for raw in array(rows, "outcomes"):
        row = mapping(raw, "outcome")
        bond_id = string(row.get("bond_id"), "outcome.bond_id")
        estimated_on = day(row.get("estimated_on"), "outcome.estimated_on")
        issued_on = day(row.get("issued_on"), "outcome.issued_on")
        if bond_id in ids or not estimated_on < issued_on <= cutoff:
            raise InputError("每只债仅可验证一次，定价必须先于实际发行且发生在评价日前")
        ids.add(bond_id)
        actual = number(row.get("actual_yield_pct"), "outcome.actual_yield_pct", -5, 50)
        estimate = number(row.get("estimated_yield_pct"), "outcome.estimated_yield_pct", -5, 50)
        actual_source = Evidence.parse(row.get("actual_evidence"), cutoff, data_type, "outcome.actual_evidence")
        if actual_source.published_on < issued_on:
            raise InputError("实际发行结果来源的发布日期早于发行日")
        estimate_source = Evidence.parse(row.get("estimate_evidence"), estimated_on, data_type, "outcome.estimate_evidence")
        results.append({
            "bond_id": bond_id, "estimated_on": estimated_on.isoformat(), "issued_on": issued_on.isoformat(),
            "estimated_yield_pct": estimate, "actual_yield_pct": actual,
            "error_bp": yield_difference_bp(estimate, actual),
            "actual_evidence": actual_source.view(), "estimate_evidence": estimate_source.view(),
        })
    count = len(results)
    return {
        "data_type": data_type, "evaluation_date": cutoff.isoformat(), "sample_size": count, "rows": results,
        "mae_bp": fsum(abs(row["error_bp"]) for row in results) / count if count else None,
        "rmse_bp": sqrt(fsum(row["error_bp"] ** 2 for row in results) / count) if count else None,
    }
