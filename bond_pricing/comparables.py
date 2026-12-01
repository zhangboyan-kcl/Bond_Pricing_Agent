"""Hard filters, observable similarity components and normalized weights."""
from collections import Counter, defaultdict
from math import fsum, sqrt

from .schema import Bond, InputError, array, yield_difference_bp


def _weighted_spread_stats(weighted_spreads):
    mean = fsum(weight * spread for weight, spread in weighted_spreads)
    deviation = sqrt(fsum(weight * (spread - mean) ** 2 for weight, spread in weighted_spreads))
    return mean, deviation


def market_aligned_deviation(selection, market):
    if market["status"] != "observed":
        return selection["weighted_stddev_bp"]
    change = {row["bond_id"]: row["change_bp"] for row in market["rows"]}
    _, deviation = _weighted_spread_stats([
        (row["weight"], row["issue_spread_bp"] + change[row["bond_id"]])
        for row in selection["entries"] if row["selected"]
    ])
    return deviation


def load_comparables(raw_rows, as_of, data_type, target_id):
    rows = array(raw_rows, "comparables")
    ids = [
        row.get("bond_id", "").strip() if isinstance(row, dict) and isinstance(row.get("bond_id"), str) else ""
        for row in rows
    ]
    counts = Counter(ids)
    for i, (raw, bond_id) in enumerate(zip(rows, ids), 1):
        if bond_id and (counts[bond_id] > 1 or bond_id == target_id):
            yield bond_id, None, ["债券编号重复或与目标券相同"]
            continue
        try:
            yield bond_id, Bond.parse(raw, as_of, data_type, historical=True), []
        except InputError as error:
            yield bond_id or f"第 {i} 行", None, [str(error)]


def filter_reasons(target, bond, as_of, config):
    age = (as_of - bond.issue_date).days
    reasons = []
    if age > config.lookback_days:
        reasons.append("超出历史发行窗口")
    for field, explanation in (
        ("market", "发行市场不同"), ("bond_type", "债券类型不同"),
        ("industry", "行业不同"), ("subject_rating", "主体评级不同"),
        ("coupon_type", "票息类型不同"), ("options", "含权条款不一致"),
    ):
        if getattr(target, field) != getattr(bond, field):
            reasons.append(explanation)
    if abs(target.term_years - bond.term_years) > config.term_tolerance_years:
        reasons.append("期限超出允许偏差")
    return reasons


def select(target, records, as_of, benchmarks, series, config):
    entries, chosen = [], []
    for bond_id, bond, errors in records:
        entry = {
            "bond_id": bond_id, "bond": bond.view() if bond else None, "selected": False,
            "reasons": list(errors), "similarity": None, "components": None, "same_issuer": None,
            "raw_weight": 0.0, "weight": 0.0, "benchmark": None, "issue_spread_bp": None,
        }
        entries.append(entry)
        if bond is None:
            continue
        reasons = filter_reasons(target, bond, as_of, config)
        entry["reasons"].extend(reasons)
        try:
            quote = benchmarks.interpolate(bond.market, bond.issue_date, series, bond.term_years)
            spread = yield_difference_bp(bond.issue_yield_pct, quote["yield_pct"])
        except InputError as error:
            entry["reasons"].append(str(error))
            continue
        entry.update(benchmark=quote, issue_spread_bp=spread)
        if not config.min_spread_bp <= spread <= config.max_spread_bp:
            entry["reasons"].append("发行利差超出异常值阈值")
        if entry["reasons"]:
            continue
        delta_term = abs(target.term_years - bond.term_years)
        age = (as_of - bond.issue_date).days
        same_issuer = bond.issuer is not None and bond.issuer == target.issuer
        same_enhancement = target.enhancement_key == bond.enhancement_key
        rating_match = 1.0 if bond.bond_rating == target.bond_rating and bond.bond_rating else 0.8
        components = {
            "industry": 1.0, "rating": rating_match,
            "tenor": 1 - delta_term / (config.term_tolerance_years + 1),
            "recency": 1 - age / (config.lookback_days + 1),
            "enhancement": 1.0 if same_enhancement else 0.0,
        }
        similarity = fsum(components[k] * w for k, w in (
            ("industry", .30), ("rating", .20), ("tenor", .20), ("recency", .20), ("enhancement", .10),
        ))
        entry.update(
            selected=True, same_issuer=same_issuer, similarity=similarity, components=components,
            reasons=[
                "同一发行主体历史债" if same_issuer else "同行业、同主体评级及相近期限",
                "增信一致" if same_enhancement else "增信有差异，需核对条款调整",
            ],
            raw_weight=similarity * (config.same_issuer_boost if same_issuer else 1.0),
        )
        chosen.append(entry)
    total = fsum(entry["raw_weight"] for entry in chosen)
    for entry in chosen:
        entry["weight"] = entry["raw_weight"] / total
    eligible = len(chosen) >= config.min_comparables
    mean, deviation = _weighted_spread_stats([
        (entry["weight"], entry["issue_spread_bp"]) for entry in chosen
    ]) if eligible else (None, None)
    return {
        "entries": sorted(entries, key=lambda entry: (not entry["selected"], not entry["same_issuer"], -entry["weight"])),
        "selected_count": len(chosen), "required_count": config.min_comparables, "eligible": eligible,
        "weighted_spread_bp": mean, "weighted_stddev_bp": deviation,
    }


def industry_summary(industry, records, benchmarks, benchmark_series):
    rows, exclusions, totals = [], [], defaultdict(float)
    for bond_id, bond, errors in records:
        if bond is None:
            exclusions.append({"bond_id": bond_id, "reasons": errors})
            continue
        if bond.industry != industry:
            continue
        quote = None
        benchmark_note = None
        try:
            quote = benchmarks.interpolate(bond.market, bond.issue_date, benchmark_series, bond.term_years)
        except InputError as error:
            benchmark_note = str(error)
        row = bond.view()
        row["spread_bp"] = yield_difference_bp(bond.issue_yield_pct, quote["yield_pct"]) if quote else None
        row["benchmark"] = quote
        row["benchmark_note"] = benchmark_note
        rows.append(row)
        if bond.amount_unit is not None:
            totals[bond.amount_unit] += bond.issue_amount
    return {
        "industry": industry, "rows": rows, "excluded_input_rows": exclusions, "count": len(rows),
        "issue_amount_totals_by_unit": dict(totals),
        "issue_amount_missing_count": sum(row["issue_amount"] is None for row in rows),
        "rating_distribution": dict(Counter(row["subject_rating"] for row in rows)),
        "tenor_distribution": dict(Counter(f'{row["term_years"]:g}' for row in rows)),
        "sample_scope": "仅统计加载的历史发行记录",
    }
