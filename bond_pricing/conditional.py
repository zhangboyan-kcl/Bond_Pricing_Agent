"""Evidence-bound primary-market sensitivity for the frozen CATL research case."""

from math import fsum, isclose, sqrt

from .engine import FORMULA
from .schema import InputError, bp_to_pct, number, yield_difference_bp

PROXY_NAME = "中债中短期票据收益率曲线（隐含 AAA，到期）"
ASSUMPTIONS = (
    "只用同日同期限的中债隐含 AAA 中短票对国债利差的时间变化，历史一级发行利差保留水平。",
    "同主体信用差异取 0 BP 的未审批假设。历史利差已含发行人当时的信用风险。",
    "固定票息、无含权、无增信结构一致，条款差异取 0 BP。",
)
LIMITATIONS = (
    "隐含 AAA 与外部主体 AAA 的评级分类不同。广泛的中短票二级样本与普通 MTN 一级发行存在口径和流动性差异。",
    "所有可比券均为同主体发行。参考区间只度量样本利差离散，不含代理模型、信用调整或一级供需误差。",
    "须复核外部主体 AAA 市场利差、信用差异及审批。条件估值不可用于申购阈值。",
)


def conditional_price(engine, observations):
    """Use the original selection and weights with explicit, unapproved assumptions."""
    target = engine.target
    selection = engine.selection
    if (
        not selection["eligible"] or engine.data_type != "real" or not target.is_innovation
        or (target.market, target.bond_type, target.coupon_type) != ("interbank", "MTN", "fixed")
        or target.options or target.enhancements or target.subject_rating != "AAA" or target.term_years != 5
    ):
        raise InputError("条件测算须有至少三只合格可比及已核实的普通五年期目标结构")

    def proxy_spread(quote):
        date = quote["date"]
        pair = observations.get((date, quote["term_years"]))
        if pair is None or quote["method"] != "exact" or not isclose(
            quote["yield_pct"], pair["cgb_yield_pct"], rel_tol=0, abs_tol=1e-10,
        ):
            raise InputError(f"{date} 缺少与正式国债口径一致的同日代理节点")
        return yield_difference_bp(pair["proxy_yield_pct"], pair["cgb_yield_pct"]), pair["evidence"]

    baseline = engine.benchmark()
    current, current_evidence = proxy_spread(baseline)
    selected = []
    for entry in selection["entries"]:
        if not entry["selected"]:
            continue
        bond = entry["bond"]
        if not entry["same_issuer"] or bond["term_years"] != target.term_years or bond["enhancements"]:
            raise InputError("条件测算只覆盖期限及结构一致的宁德时代历史券")
        historical, source = proxy_spread(entry["benchmark"])
        delta = current - historical
        selected.append({
            "bond_id": entry["bond_id"], "issue_date": bond["issue_date"], "weight": entry["weight"],
            "issue_spread_bp": entry["issue_spread_bp"], "historical_proxy_bp": historical,
            "market_proxy_change_bp": delta, "aligned_spread_bp": entry["issue_spread_bp"] + delta,
            "evidence": source,
        })
    weighted_issue = selection["weighted_spread_bp"]
    market_delta = fsum(row["weight"] * row["market_proxy_change_bp"] for row in selected)
    aligned_spread = fsum((weighted_issue, market_delta))
    deviation = sqrt(fsum(row["weight"] * (row["aligned_spread_bp"] - aligned_spread) ** 2 for row in selected))
    center = baseline["yield_pct"] + bp_to_pct(aligned_spread)
    half_width = bp_to_pct(engine.config.range_multiplier * deviation)
    return {
        "status": "conditional", "as_of": engine.as_of.isoformat(), "formula": FORMULA,
        "proxy_series": PROXY_NAME, "proxy_rating_basis": "implied", "proxy_benchmark_series": engine.benchmark_series,
        "proxy_evidence": current_evidence, "approval": None,
        "selected": sorted(selected, key=lambda row: row["issue_date"]),
        "issuer_count": 1, "baseline": baseline, "benchmark_pct": baseline["yield_pct"],
        "target_proxy_spread_bp": current, "weighted_issue_spread_bp": weighted_issue,
        "weighted_proxy_market_adjustment_bp": market_delta, "assumed_credit_adjustment_bp": 0,
        "matching_structure_adjustment_bp": 0, "aligned_stddev_bp": deviation,
        "fair_yield_pct": center, "range_pct": [center - half_width, center + half_width],
        "flat_market_sensitivity_pct": baseline["yield_pct"] + bp_to_pct(weighted_issue),
        "credit_sensitivity_pct": {str(bp): center + bp_to_pct(bp) for bp in (-10, -5, 0, 5, 10)},
        "assumptions": list(ASSUMPTIONS), "limitations": list(LIMITATIONS),
    }


def conditional_sensitivity(price, delta_bp):
    delta = number(delta_bp, "delta_bp", -1000, 1000)
    shift = bp_to_pct(delta)
    return {
        "status": "conditional", "delta_bp": delta, "scenario": "条件估值下其他成分持平的额外信用利差变化",
        "base_yield_pct": price["fair_yield_pct"], "scenario_yield_pct": price["fair_yield_pct"] + shift,
        "scenario_range_pct": [value + shift for value in price["range_pct"]],
    }
