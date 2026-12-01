"""Reproduce the frozen conditional estimate with Python's decimal arithmetic."""
import csv
import json
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

HERE = Path(__file__).resolve().parent
D = Decimal


def calculate(case, curves):
    cutoff = date.fromisoformat(case["as_of"])
    target = case["target"]
    observations = []
    for bond in case["comparables"]:
        assert bond["issuer"] == target["issuer"]
        for field in ("industry", "market", "bond_type", "term_years", "subject_rating", "coupon_type", "options", "enhancements"):
            assert bond[field] == target[field]
        age = (cutoff - date.fromisoformat(bond["issue_date"])).days
        assert 0 < age <= 90
        govt, proxy = curves[bond["issue_date"]]
        # Existing model gives 0.8 rating similarity when the target rating is null
        # or different from the historical bond rating.
        rating = D("1") if bond["bond_rating"] == target["bond_rating"] else D("0.8")
        similarity = D("0.30") + D("0.20") * rating + D("0.20") + D("0.10")
        similarity += D("0.20") * (1 - D(age) / 91)
        issue_spread = (bond["issue_yield_pct"] - govt) * 100
        observations.append((bond["bond_id"], age, similarity * 2, issue_spread, (proxy - govt) * 100))

    assert len(observations) >= 3
    target_govt, target_proxy = curves[case["as_of"]]
    target_proxy_spread = (target_proxy - target_govt) * 100
    total_raw_weight = sum(item[2] for item in observations)
    selected = []
    for bond_id, age, raw_weight, issue_spread, historical_proxy in observations:
        adjustment = target_proxy_spread - historical_proxy
        selected.append(dict(
            bond_id=bond_id, age_days=age, weight=raw_weight / total_raw_weight,
            issue_spread_bp=issue_spread, historical_proxy_bp=historical_proxy,
            market_proxy_change_bp=adjustment, aligned_spread_bp=issue_spread + adjustment,
        ))
    weighted_issue = sum(row["weight"] * row["issue_spread_bp"] for row in selected)
    weighted_market = sum(row["weight"] * row["market_proxy_change_bp"] for row in selected)
    mean = weighted_issue + weighted_market
    deviation = sum(row["weight"] * (row["aligned_spread_bp"] - mean) ** 2 for row in selected).sqrt()
    # Zero incremental issuer adjustment is a scenario assumption with no approval.
    # The structures match. No option or enhancement adjustment is needed.
    center = target_govt + mean / 100
    return dict(
        status="conditional_unapproved_historical_reconstruction", as_of=case["as_of"],
        selected=selected, benchmark_pct=target_govt,
        target_proxy_spread_bp=target_proxy_spread, weighted_issue_spread_bp=weighted_issue,
        weighted_proxy_market_adjustment_bp=weighted_market, assumed_credit_adjustment_bp=0,
        matching_structure_adjustment_bp=0, aligned_stddev_bp=deviation,
        fair_yield_pct=center, range_pct=[center - deviation / 100, center + deviation / 100],
        flat_market_sensitivity_pct=target_govt + weighted_issue / 100,
        credit_sensitivity_pct={str(bp):center + D(bp) / 100 for bp in (-10, -5, 0, 5, 10)},
    )


def main():
    case = json.loads((HERE / "case_snapshot_verified.json").read_text(), parse_float=D)
    with (HERE / "verified_curves.csv").open() as stream:
        curves = {
            row["observation_date"]: (
                D(row["cgb_yield_pct"]), D(row["chinabond_cp_mtn_implied_aaa_yield_pct"])
            )
            for row in csv.DictReader(stream) if row["term_years"] == "5"
        }
    with localcontext() as context:
        context.prec = 42
        result = calculate(case, curves)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=lambda x: str(x.quantize(D("0.00000001")))))


if __name__ == "__main__":
    main()
