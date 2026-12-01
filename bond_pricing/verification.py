"""Independent, explicit access to the built-in studies' post-issue outcomes."""

import argparse
from decimal import Decimal
from hashlib import sha256
import json

from .research import BUILTIN_LABELS, ResearchCase
from .schema import Evidence, InputError, beijing_today, day, load_json, number


def post_issue_verification(research):
    """Reproduce the frozen estimate before reading the outcome."""
    frozen = None
    if research.key == "catl":
        estimate = research.conditional()
        frozen_blob = (research.folder / "conditional_pricing_frozen.json").read_bytes()
        frozen = load_json(frozen_blob.decode("utf-8"))
        fields = ("fair_yield_pct", "flat_market_sensitivity_pct")
        if (
            frozen["as_of"] != estimate["as_of"]
            or any(f'{estimate[key]:.8f}' != frozen[key] for key in fields)
            or [f"{value:.8f}" for value in estimate["range_pct"]] != frozen["range_pct"]
        ):
            raise InputError("事前复算与冻结记录不一致，暂停误差验证")

    actual = load_json((research.folder / "outcome.json").read_text(encoding="utf-8"))
    if frozen is not None:
        if sha256(frozen_blob).hexdigest() != actual["frozen_estimate_sha256"]:
            raise InputError("事后结果所引用的冻结记录摘要不一致")
        issued = day(actual["issue_date"], "outcome.issue_date")
        evidence = {
            "source": actual["source"], "published_on": actual["published_on"],
            "position": "发行完成公告第2页·品种二", "data_type": "real",
        }
        code = actual["bond_code"]
    else:
        issued = day(actual["issued_on"], "outcome.issued_on")
        evidence = actual["actual_evidence"]
        code = actual["security_code"]
    cutoff = beijing_today()
    citation = Evidence.parse(evidence, cutoff, "real", "outcome.evidence")
    if not research.as_of < issued <= citation.published_on:
        raise InputError("事后发行日或披露日与估值时点不一致")
    actual_yield = Decimal(str(actual["actual_yield_pct"]))
    number(float(actual_yield), "实际发行收益率", -5, 50)
    result = {
        "case": research.label, "bond_code": code, "phase": "post_issue", "issued_on": issued.isoformat(),
        "evidence": citation.view(), "actual_yield_pct": float(actual_yield), "comparison": None,
    }
    if frozen is None:
        return result

    center = Decimal(frozen["fair_yield_pct"])
    zero_market = Decimal(frozen["flat_market_sensitivity_pct"])
    error = (actual_yield - center) * 100
    zero_market_error = (actual_yield - zero_market) * 100
    issue_curve = day(actual["issue_date"], "发行日国债曲线日期")
    result["comparison"] = {
        "valuation_state": "conditional", "frozen_commit": actual["frozen_input_commit"],
        "conditional_yield_pct": float(center), "range_pct": [float(value) for value in frozen["range_pct"]],
        "zero_market_adjustment_yield_pct": float(zero_market),
        "actual_minus_estimate_bp": float(error), "absolute_error_bp": float(abs(error)),
        "actual_minus_zero_market_bp": float(zero_market_error),
        "error_increase_bp": float(abs(error) - abs(zero_market_error)),
        "issue_date_cgb_5y_pct": float(actual["issue_date_cgb_5y_pct"]),
        "issue_date_cgb_change_bp": float(actual["issue_date_cgb_change_bp"]),
        "benchmark_aligned_error_bp": float(error - Decimal(actual["issue_date_cgb_change_bp"])),
        "issue_date_curve_evidence": Evidence.parse({
            "source": actual["issue_date_curve_source"], "published_on": issue_curve.isoformat(),
            "position": "发行日日终中债国债到期曲线·5年", "data_type": "real",
        }, cutoff, "real").view(),
        "annual_coupon_difference_cny": round(float(Decimal(actual["issue_size_cny"]) * error / 10000), 2),
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--builtin", required=True, choices=tuple(BUILTIN_LABELS))
    args = parser.parse_args()
    try:
        print(json.dumps(post_issue_verification(ResearchCase(args.builtin)), ensure_ascii=False, indent=2))
    except InputError as error:
        parser.exit(2, str(error) + "\n")


if __name__ == "__main__":
    main()
