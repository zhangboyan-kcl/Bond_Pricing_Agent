import json
from datetime import date
import math
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from unittest.mock import patch

from bond_pricing import Config, InputError, PricingEngine
from bond_pricing.backtest import validate_outcomes
from bond_pricing.credit import Financials, issuer_metrics, stress_test
from bond_pricing.curves import CurveBook
from bond_pricing.demo import ROOT, original_case, source
from bond_pricing.schema import day
from tests.fixtures import approval_record, case_with_spreads, mark_real_for_validation


class OriginalPricingTests(unittest.TestCase):
    def test_original_cli_exact_output(self):
        output = subprocess.check_output([sys.executable, "-I", "-B", str(ROOT / "pricing.py")], env={"PATH": os.defpath})
        result = json.loads(output)
        self.assertEqual(result, json.loads((ROOT / "demo_result.json").read_text()))
        self.assertEqual(result["fair_yield_pct"], 2.28)

    def test_rebuilt_demo_uses_recovered_inputs(self):
        engine = PricingEngine(original_case())
        pricing = engine.pricing
        components = pricing["components"]
        self.assertEqual(components["benchmark_pct"], 1.70)
        self.assertEqual(components["credit_adjustment_bp"], 5)
        self.assertEqual(components["market_adjustment_bp"], 3)
        self.assertAlmostEqual(
            pricing["fair_yield_pct"], 1.70 + (components["comparable_spread_bp"] + 5 + 3) / 100
        )
        self.assertEqual(pricing["market"]["status"], "scenario")
        self.assertEqual(engine.subscription["status"], "pending_review")

    def test_case_is_json_serializable(self):
        self.assertIn("pricing", json.loads(json.dumps(PricingEngine(original_case()).run(), allow_nan=False)))


class CurveTests(unittest.TestCase):
    def setUp(self):
        self.d = day("2026-11-30", "as_of")
        self.points = [{
            "date": self.d.isoformat(), "market": "interbank", "series": "CGB", "term_years": term,
            "yield_pct": value, "evidence": source("TEST ONLY", self.d.isoformat(), "curve"),
        } for term, value in [(1, 1.1), (5, 1.9)]]

    def test_exact_rate_has_one_source(self):
        q = CurveBook(self.points, self.d, "simulated").interpolate("interbank", self.d, "CGB", 5)
        self.assertEqual(q["method"], "exact")
        self.assertEqual(q["yield_pct"], 1.9)
        self.assertEqual(q["nodes"][0]["evidence"]["source"], "TEST ONLY")

    def test_interpolation_with_unsorted_points(self):
        q = CurveBook(list(reversed(self.points)), self.d, "simulated").interpolate("interbank", self.d, "CGB", 3)
        self.assertEqual(q["method"], "linear")
        self.assertEqual(q["fraction"], 0.5)
        self.assertAlmostEqual(q["yield_pct"], 1.5)
        self.assertEqual([row["term_years"] for row in q["nodes"]], [1, 5])

    def test_curve_does_not_extrapolate_or_mix_markets(self):
        curves = CurveBook(self.points, self.d, "simulated")
        for market, term in (("interbank", 6), ("exchange", 3)):
            with self.subTest(market=market, term=term), self.assertRaises(InputError):
                curves.interpolate(market, self.d, "CGB", term)

    def test_duplicate_points_are_rejected(self):
        with self.assertRaisesRegex(InputError, "重复"):
            CurveBook(self.points + self.points, self.d, "simulated")

    def test_future_curve_is_rejected(self):
        self.points[0]["date"] = "2026-12-01"
        with self.assertRaisesRegex(InputError, "未来"):
            CurveBook(self.points, self.d, "simulated")

    def test_late_curve_evidence_rejected(self):
        self.points[0]["evidence"]["published_on"] = "2026-12-01"
        with self.assertRaisesRegex(InputError, "截止日"):
            CurveBook(self.points, self.d, "simulated")


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.case = original_case()

    def entries(self):
        return {row["bond_id"]: row for row in PricingEngine(self.case).selection["entries"]}

    def test_sop_filters_and_summary_is_broader(self):
        engine = PricingEngine(self.case)
        by_id = self.entries()
        self.assertEqual(engine.industry()["count"], 5)
        self.assertEqual(sorted(key for key, row in by_id.items() if row["selected"]), ["A", "B", "C"])
        self.assertIn("主体评级不同", by_id["D"]["reasons"])
        self.assertIn("期限超出允许偏差", by_id["E"]["reasons"])
        self.assertAlmostEqual(by_id["E"]["issue_spread_bp"], 60)

    def test_normalized_weights_and_age(self):
        table = self.entries()
        self.assertAlmostEqual(sum(row["weight"] for row in table.values()), 1.0)
        self.assertGreater(table["C"]["weight"], table["A"]["weight"])
        self.assertIsNone(table["D"]["similarity"])
        self.assertEqual(table["D"]["weight"], 0)

    def test_same_issuer_gets_higher_weight(self):
        self.case["comparables"][0]["issuer"] = self.case["target"]["issuer"]
        table = self.entries()
        self.assertTrue(table["A"]["same_issuer"])
        self.assertGreater(table["A"]["weight"], table["C"]["weight"])

    def test_duplicate_records_exclude_both(self):
        self.case["comparables"].append(deepcopy(self.case["comparables"][0]))
        engine = PricingEngine(self.case)
        records = [r for r in engine.selection["entries"] if r["bond_id"] == "A"]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(not r["selected"] and "重复" in r["reasons"][0] for r in records))
        self.assertIsNone(engine.pricing["fair_yield_pct"])

    def test_future_record_and_late_evidence_are_excluded(self):
        self.case["comparables"][0]["issue_date"] = self.case["as_of"]
        self.case["comparables"][1]["evidence"]["published_on"] = "2026-12-01"
        table = self.entries()
        self.assertIn("未来", table["A"]["reasons"][0])
        self.assertIn("截止日", table["B"]["reasons"][0])

    def test_missing_benchmark_excludes_comparable(self):
        del self.case["benchmarks"][1]
        self.assertFalse(self.entries()["A"]["selected"])

    def test_spread_outlier_is_excluded(self):
        self.case["comparables"][0]["issue_yield_pct"] = 25
        self.assertIn("发行利差超出异常值阈值", self.entries()["A"]["reasons"])

    def test_cash_amounts_keep_units_separate(self):
        self.case["comparables"][0].update(issue_amount=1.5, amount_unit="亿元")
        self.case["comparables"][1].update(issue_amount=8000, amount_unit="万元")
        result = PricingEngine(self.case).industry()
        self.assertEqual(result["issue_amount_totals_by_unit"], {"亿元": 1.5, "万元": 8000})
        self.assertEqual(result["issue_amount_missing_count"], 3)


class FinancialTests(unittest.TestCase):
    def test_five_metrics(self):
        values = dict(total_assets=100, total_liabilities=60, interest_bearing_debt=45, unrestricted_cash=5,
                      ebitda=10, ebit=6, interest_expense=2, short_term_debt=20, operating_cash_flow=8)
        metrics, missing = issuer_metrics(values)
        self.assertEqual(list(metrics.values()), [60, 4, 3, .25, .4])
        self.assertEqual(missing, {})

    def test_missing_and_negative_denominator_not_zero_filled(self):
        metrics, missing = issuer_metrics({"ebitda": -1, "unrestricted_cash": 5, "interest_bearing_debt": 10})
        self.assertTrue(all(value is None for value in metrics.values()))
        self.assertIn("分母", missing["net_debt_to_ebitda"])

    def test_stress_recalculates_cash_and_coverage(self):
        result = PricingEngine(original_case()).profile()["stress_test"]
        first, middle, severe = result["scenarios"]
        self.assertAlmostEqual(first["coverage"], 18 / 17.2)
        self.assertAlmostEqual(middle["available"], 16)
        self.assertLess(severe["coverage"], middle["coverage"])

    def test_negative_cash_flows_worsen_under_stress(self):
        case = original_case()
        case["financials"][0]["figures"]["operating_cash_before_interest"] = -5
        record = Financials.parse(case["financials"][0], day(case["as_of"], "as_of"), "simulated")
        base, _, extreme = stress_test(record)["scenarios"]
        self.assertLess(extreme["operating_cash_before_interest"], base["operating_cash_before_interest"])

    def test_issuer_comparison_is_point_in_time(self):
        case = original_case()
        peer = deepcopy(case["financials"][0])
        peer.update(issuer="TEST PEER", evidence=source("TEST ONLY", "2026-10-15", "peer", "2026-09-30"))
        case["financials"].append(peer)
        older = deepcopy(peer)
        older["evidence"] = source("TEST ONLY", "2026-07-15", "prior", "2026-06-30")
        case["financials"].append(older)
        row, = PricingEngine(case).profile()["peers"]
        self.assertEqual(row["financials"]["evidence"]["period_end"], "2026-09-30")
        peer["evidence"]["published_on"] = "2026-12-01"
        with self.assertRaises(InputError):
            PricingEngine(case).profile()


class RiskAndPriceTests(unittest.TestCase):
    def test_market_widening_and_tightening(self):
        base = PricingEngine(case_with_spreads(0)).pricing["fair_yield_pct"]
        for delta in (10, -10):
            with self.subTest(delta=delta):
                engine = PricingEngine(case_with_spreads(delta))
                self.assertEqual(engine.market["status"], "observed")
                self.assertAlmostEqual(engine.market["bp"], delta)
                self.assertAlmostEqual(engine.pricing["fair_yield_pct"] - base, delta / 100)

    def test_market_series_never_silently_uses_a_partial_subset(self):
        case = case_with_spreads(10)
        del case["credit_spreads"][0]
        case.pop("market_fallback")
        engine = PricingEngine(case)
        self.assertEqual(len(engine.market["missing"]), 1)
        self.assertIsNone(engine.pricing["fair_yield_pct"])

    def test_benchmark_shift_is_counted_once(self):
        case = case_with_spreads(10)
        base = PricingEngine(case).pricing["fair_yield_pct"]
        case["benchmarks"][0]["yield_pct"] += .12
        engine = PricingEngine(case)
        self.assertAlmostEqual(engine.market["bp"], 10)
        self.assertAlmostEqual(engine.pricing["fair_yield_pct"], base + .12)

    def test_interval_uses_normalized_issue_spread_variance(self):
        engine = PricingEngine(original_case(), Config(range_multiplier=2))
        fair = engine.pricing["fair_yield_pct"]
        selection = engine.selection
        variance = sum(r["weight"] * (r["issue_spread_bp"] - selection["weighted_spread_bp"]) ** 2
                       for r in selection["entries"] if r["selected"])
        lo, hi = engine.pricing["range_pct"]
        self.assertAlmostEqual(lo, fair - 2 * math.sqrt(variance) / 100)
        self.assertAlmostEqual(hi, fair + 2 * math.sqrt(variance) / 100)
        self.assertEqual(engine.pricing["range_kind"], "参考估值区间")

    def test_sensitivity_uses_bp(self):
        engine = PricingEngine(original_case())
        scenario = engine.sensitivity(-15)
        self.assertAlmostEqual(scenario["scenario_yield_pct"], engine.pricing["fair_yield_pct"] - .15)

    @patch("bond_pricing.engine.beijing_today", return_value=date(2026, 11, 30))
    def test_reliable_real_adjustment_requires_approval(self, _clock):
        case = mark_real_for_validation(case_with_spreads(8))
        result = PricingEngine(case).pricing
        self.assertEqual(result["credit_adjustment"]["status"], "unapproved")
        self.assertIsNone(result["fair_yield_pct"])
        case["credit_adjustment"]["approval"] = approval_record(case)
        self.assertIsNotNone(PricingEngine(case).pricing["fair_yield_pct"])
        self.assertEqual(PricingEngine(case).subscription["status"], "pending_review")

    @patch("bond_pricing.engine.beijing_today", return_value=date(2026, 11, 30))
    def test_unapproved_terms_difference_stays_pending(self, _clock):
        case = mark_real_for_validation(case_with_spreads())
        case["credit_adjustment"]["approval"] = approval_record(case)
        case["target"]["enhancements"] = [{
            "kind": "guarantee", "provider": "TEST PROVIDER", "details": "fixture",
            "evidence": {**source("TEST ONLY", case["as_of"], "terms"), "data_type": "real"},
        }]
        case.pop("terms_adjustment")
        engine = PricingEngine(case)
        self.assertEqual(len(engine.terms["differences"]), 3)
        self.assertIsNone(engine.pricing["fair_yield_pct"])

    def test_ill_scoped_bond_type_does_not_price(self):
        case = original_case()
        case["target"]["options"] = [{"kind": "put", "exercise_year": 2}]
        self.assertIsNone(PricingEngine(case).pricing["fair_yield_pct"])

    def test_invalid_units_boolean_nan_and_date(self):
        for key, value in (("yield_unit", "decimal"), ("spread_unit", "pct"), ("as_of", "20261130")):
            with self.subTest(key=key), self.assertRaises(InputError):
                PricingEngine({**original_case(), key: value})
        for value in (True, float("nan"), -1):
            with self.subTest(value=value), self.assertRaises(InputError):
                case = original_case()
                case["target"]["term_years"] = value
                PricingEngine(case)

    def test_target_actual_result_rejected(self):
        case = original_case()
        case["target"]["actual_yield_pct"] = 2.3
        with self.assertRaisesRegex(InputError, "发行结果"):
            PricingEngine(case)

    def test_target_without_benchmark_blocks(self):
        case = original_case()
        case["benchmarks"].pop(0)
        self.assertIsNone(PricingEngine(case).pricing["fair_yield_pct"])

    def test_simulation_never_receives_approval_status_from_model(self):
        case = original_case()
        case["investment_review"] = {name: approval_record(case) for name in ("credit", "eligibility")}
        result = PricingEngine(case).subscription
        self.assertTrue(result["within_book"])
        self.assertEqual(result["status"], "pending_review")


class BacktestTests(unittest.TestCase):
    def row(self, bond_id, estimated):
        return {
            "bond_id": bond_id, "estimated_on": "2026-11-01", "issued_on": "2026-11-05",
            "estimated_yield_pct": estimated, "actual_yield_pct": 2.10,
            "estimate_evidence": source("TEST ONLY", "2026-11-01", "estimate"),
            "actual_evidence": source("TEST ONLY", "2026-11-05", "outcome"),
        }

    def test_mae_and_rmse_in_bp(self):
        result = validate_outcomes([self.row("A", 2.0), self.row("B", 2.30)], "2026-11-30", "simulated")
        self.assertAlmostEqual(result["mae_bp"], 15)
        self.assertAlmostEqual(result["rmse_bp"], math.sqrt(250))

    def test_no_metrics_for_empty_outcomes(self):
        self.assertIsNone(validate_outcomes([], "2026-11-30", "simulated")["mae_bp"])

    def test_duplicate_or_same_day_estimate_rejected(self):
        row = self.row("A", 2.0)
        with self.assertRaises(InputError):
            validate_outcomes([row, row], "2026-11-30", "simulated")
        row["estimated_on"] = row["issued_on"]
        with self.assertRaises(InputError):
            validate_outcomes([row], "2026-11-30", "simulated")
