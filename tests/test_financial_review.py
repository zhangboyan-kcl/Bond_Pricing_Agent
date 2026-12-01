"""Boundary cases built from simulated inputs. No live financial or model services."""
from copy import deepcopy
from datetime import date, timedelta
import json
from math import fsum, sqrt
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bond_agent import Agent
from bond_agent.knowledge import import_case
from bond_agent.model import DeepSeekClient, MockClient
from bond_agent.planner import task_for
from bond_pricing import Config, InputError, PricingEngine
from bond_pricing.backtest import validate_outcomes
from bond_pricing.demo import ROOT, original_case, source
from tests.fixtures import approval_record, case_with_spreads, mark_real_for_validation
from tests.test_agent import call, final, response
from tests.test_providers import mock_client, wire


class ComparableAndCurveBoundaries(unittest.TestCase):
    def test_lookback_and_tenor_boundaries_are_inclusive(self):
        case = original_case()
        for index, (age, term) in enumerate(((90, 4.0), (91, 3.0), (30, 4.001))):
            observed = (date.fromisoformat(case["as_of"]) - timedelta(days=age)).isoformat()
            row, point = case["comparables"][index], case["benchmarks"][index + 1]
            evidence = source("TEST ONLY", observed, "window and term boundary")
            row.update(issue_date=observed, term_years=term, evidence=evidence)
            point.update(date=observed, term_years=term, evidence=evidence)
        results = {row["bond_id"]: row for row in PricingEngine(case).selection["entries"]}
        self.assertTrue(results["A"]["selected"])
        self.assertIn("超出历史发行窗口", results["B"]["reasons"])
        self.assertIn("期限超出允许偏差", results["C"]["reasons"])
        self.assertEqual(fsum(row["weight"] for row in results.values()), 1)

    def test_case_input_is_a_point_in_time_snapshot(self):
        case = original_case()
        engine = PricingEngine(case)
        case["benchmarks"][0]["yield_pct"] = 2.9
        case["comparables"].clear()
        self.assertEqual(engine.benchmark()["yield_pct"], 1.7)
        self.assertEqual(engine.selection["selected_count"], 3)

    def test_curve_value_cannot_be_published_before_observation(self):
        case = original_case()
        case["benchmarks"][0]["evidence"]["published_on"] = "2026-11-29"
        with self.assertRaisesRegex(InputError, "早于观测日"):
            PricingEngine(case).benchmark()

    def test_market_mixing_benchmark_curves_leaves_pair_missing(self):
        case = case_with_spreads(12)
        case["credit_spreads"][0]["benchmark_series"] = "TEST-INCOMPATIBLE"
        engine = PricingEngine(case)
        self.assertEqual(engine.market["status"], "scenario")
        self.assertEqual(engine.market["bp"], 3)
        missing, = engine.market["missing"]
        self.assertEqual(missing["bond_id"], "A")
        self.assertIn("CGB", missing["reason"])
        self.assertEqual(engine.pricing["weighted_stddev_bp"], engine.selection["weighted_stddev_bp"])
        case.pop("market_fallback")
        self.assertIsNone(PricingEngine(case).pricing["fair_yield_pct"])

    def test_market_curve_must_name_underlying_benchmark(self):
        case = case_with_spreads()
        del case["credit_spreads"][0]["benchmark_series"]
        with self.assertRaisesRegex(InputError, "curve.benchmark_series"):
            PricingEngine(case).market

    def test_mixed_reference_nodes_cannot_make_a_bracket(self):
        case = case_with_spreads()
        row = case["credit_spreads"][-1]
        row["term_years"] = 2
        case["credit_spreads"].append({**row, "term_years": 4, "benchmark_series": "TEST-INCOMPATIBLE"})
        engine = PricingEngine(case)
        self.assertEqual(engine.market["status"], "scenario")
        self.assertEqual(len(engine.market["missing"]), 3)
        self.assertIn("夹点", engine.market["missing"][0]["reason"])

    def test_range_is_calculated_on_current_market_spreads(self):
        case = case_with_spreads(0)
        for row, spread in zip(case["credit_spreads"], [37, 41, 49, 40], strict=True):
            row["spread_bp"] = spread
        engine = PricingEngine(case)
        data = {
            row["bond_id"]: row["weight"] for row in engine.selection["entries"] if row["selected"]
        }
        aligned = dict(A=48, B=49, C=46)
        avg = fsum(data[bond] * value for bond, value in aligned.items())
        deviation = sqrt(fsum(data[bond] * (value - avg) ** 2 for bond, value in aligned.items()))
        pricing = engine.pricing
        self.assertEqual(engine.market["status"], "observed")
        self.assertAlmostEqual(pricing["fair_yield_pct"], 1.7 + (avg + 5) / 100)
        self.assertAlmostEqual(pricing["weighted_stddev_bp"], deviation)
        self.assertAlmostEqual(pricing["range_pct"][1] - pricing["range_pct"][0], 2 * deviation / 100)
        self.assertGreater(pricing["raw_weighted_stddev_bp"], deviation)

    def test_identical_aligned_spreads_and_zero_multiplier(self):
        case = case_with_spreads(0)
        for row, spread in zip(case["credit_spreads"], [35, 40, 45, 40], strict=True):
            row["spread_bp"] = spread
        pricing = PricingEngine(case).pricing
        self.assertAlmostEqual(pricing["weighted_stddev_bp"], 0)
        self.assertAlmostEqual(pricing["range_pct"][0], pricing["range_pct"][1])
        ordinary = PricingEngine(original_case(), Config(range_multiplier=0)).pricing
        self.assertEqual(ordinary["range_pct"], [ordinary["fair_yield_pct"]] * 2)


class ApprovalAndLiquidityBoundaries(unittest.TestCase):
    def setUp(self):
        self.case = mark_real_for_validation(case_with_spreads(8))
        self.value_date = date.fromisoformat(self.case["as_of"])
        self.case["credit_adjustment"]["approval"] = approval_record(self.case)
        self.case["investment_review"] = {kind: approval_record(self.case) for kind in ("credit", "eligibility")}
        self.case["financials"][0]["figures"].update(
            total_assets=100, total_liabilities=40, interest_bearing_debt=18, unrestricted_cash=20,
            ebitda=15, ebit=10, interest_expense=2, short_term_debt=16, operating_cash_flow=5,
        )
        self.clock = patch("bond_pricing.engine.beijing_today", return_value=self.value_date)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_explicit_nonapproval_cannot_enter_real_price(self):
        for fields in ({"status": "rejected"}, {"status": "pending"}, {"status": "revoked"}, {"approved": False}):
            with self.subTest(fields=fields):
                case = deepcopy(self.case)
                case["credit_adjustment"]["approval"].update(fields)
                price = PricingEngine(case).pricing
                self.assertEqual(price["credit_adjustment"]["status"], "unapproved")
                self.assertIsNone(price["fair_yield_pct"])

    def test_approval_may_not_predate_basis_document(self):
        self.case["credit_adjustment"]["approval"]["approved_on"] = (self.value_date - timedelta(days=1)).isoformat()
        with self.assertRaisesRegex(InputError, "审批早于调整依据"):
            PricingEngine(self.case).pricing

    def test_real_market_fallback_requires_separate_approval(self):
        self.case["credit_spreads"][0]["benchmark_series"] = "TEST-INCOMPATIBLE"
        result = PricingEngine(self.case).pricing
        self.assertEqual(result["market"]["status"], "unapproved")
        self.assertIsNone(result["fair_yield_pct"])
        self.case["market_fallback"]["approval"] = approval_record(self.case)
        result = PricingEngine(self.case).pricing
        self.assertEqual(result["market"]["bp"], 3)
        self.assertEqual(result["market"]["status"], "approved")
        self.assertFalse(result["market"]["complete_observations"])

    def test_both_book_ceiling_and_internal_minimum_accept_equality(self):
        quote = self.case["book"]["quote_pct"]
        self.case["book"].update(high_pct=quote, internal_floor_pct=quote)
        result = PricingEngine(self.case).subscription
        self.assertEqual(result["status"], "eligible_for_human_review")
        self.assertTrue(result["within_book"])
        self.assertTrue(result["meets_reference_yield"])
        self.case["book"]["quote_pct"] = quote - 0.0001
        decision = PricingEngine(self.case).subscription
        self.assertFalse(decision["meets_reference_yield"])
        self.assertEqual(decision["status"], "pending_review")

    def test_rejected_eligibility_or_nonpositive_debt_fails_closed(self):
        result = PricingEngine(self.case).subscription
        self.assertEqual(result["status"], "eligible_for_human_review")
        self.case["investment_review"]["eligibility"]["status"] = "rejected"
        self.assertEqual(PricingEngine(self.case).subscription["status"], "pending_review")
        self.case["investment_review"]["eligibility"]["status"] = "approved"
        self.case["financials"][0]["figures"].update(principal_due=0, interest_due=0)
        engine = PricingEngine(self.case)
        self.assertFalse(engine.profile()["stress_test"]["scenarios"])
        self.assertEqual(engine.subscription["status"], "pending_review")

    def test_moderate_coverage_at_one_passes_and_below_one_blocks(self):
        self.case["financials"][0]["figures"]["unrestricted_cash"] = 13.2
        engine = PricingEngine(self.case)
        self.assertEqual(engine.profile()["stress_test"]["scenarios"][1]["coverage"], 1)
        self.assertEqual(engine.subscription["status"], "eligible_for_human_review")
        self.case["financials"][0]["figures"]["unrestricted_cash"] -= .01
        engine = PricingEngine(self.case)
        self.assertGreater(engine.profile()["stress_test"]["scenarios"][0]["coverage"], 1)
        self.assertEqual(engine.subscription["status"], "pending_review")

    def test_prior_day_book_can_be_combined_with_current_quote_evidence(self):
        self.case["book"]["evidence"]["published_on"] = (self.value_date - timedelta(days=1)).isoformat()
        decision = PricingEngine(self.case).subscription
        self.assertEqual(decision["status"], "pending_review")
        self.assertIn("询价早于估值日", " ".join(decision["review_items"]))
        self.case["book"]["quote_evidence"] = {**self.case["book"]["evidence"], "published_on": self.case["as_of"]}
        result = PricingEngine(self.case).subscription
        self.assertEqual(result["status"], "eligible_for_human_review")
        self.assertNotEqual(result["book_evidence"]["published_on"], result["quote_evidence"]["published_on"])

    def test_historical_as_of_keeps_price_but_requires_current_review(self):
        with patch("bond_pricing.engine.beijing_today", return_value=self.value_date + timedelta(days=1)):
            engine = PricingEngine(self.case)
        self.assertEqual(engine.pricing["status"], "reference")
        self.assertEqual(engine.subscription["status"], "pending_review")
        self.assertIn("当前北京时间", " ".join(engine.subscription["review_items"]))

    def test_future_real_dates_are_refused(self):
        previous_day = self.value_date - timedelta(days=1)
        with patch("bond_pricing.engine.beijing_today", return_value=previous_day):
            with self.assertRaisesRegex(InputError, "真实估值日晚于"):
                PricingEngine(self.case)
        with patch("bond_pricing.backtest.beijing_today", return_value=previous_day):
            with self.assertRaisesRegex(InputError, "真实验证日期晚于"):
                validate_outcomes([], self.case["as_of"], "real")


class FinancialEntryPointAndAgentTests(unittest.TestCase):
    def test_cli_and_upload_reject_duplicate_and_nonfinite_json(self):
        for raw, message in [
            ('{"as_of":"first","as_of":"second"}', "重复字段"),
            ('{"yield_pct":1e999}', "非有限数值"),
        ]:
            with self.subTest(raw=raw), TemporaryDirectory() as directory:
                local_case = Path(directory) / "case.json"
                local_case.write_text(raw, encoding="utf-8")
                process = subprocess.run([sys.executable, "-m", "bond_pricing", "--case", str(local_case)],
                                         cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(process.returncode, 2)
                self.assertIn(message, process.stderr)
                with self.assertRaisesRegex(InputError, message):
                    import_case(raw.encode())

    def test_tool_benchmark_mismatch_quarantines_pricing(self):
        engine = PricingEngine(original_case())
        quote = engine.benchmark()
        with patch.object(engine, "benchmark", side_effect=[{**quote, "yield_pct": 0.99}, quote]):
            result = Agent(engine).run("测算目标科创债发行定价")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("issue_pricing", result["outputs"])
        self.assertEqual(result["events"][-1]["status"], "quarantined")

    def test_later_alternate_tenor_does_not_replace_pricing_evidence(self):
        case = original_case()
        case["benchmarks"].append({**case["benchmarks"][0], "term_years": 5, "yield_pct": 1.9})
        engine = PricingEngine(case)
        task = task_for("测算目标科创债发行定价", engine)
        batch = response(*(call(f"pricing-{i}", tool, args) for i, (tool, args) in enumerate(task.calls)))
        other = response(call("separate-curve", "benchmark_curve", {"bond_id": engine.target.bond_id, "term_years": 5}))
        result = Agent(engine).run("测算目标科创债发行定价", mode="mock", client=MockClient([batch, other, final()]))
        self.assertIsNone(result["error"])
        self.assertEqual(result["outputs"]["benchmark_curve"]["yield_pct"], 1.9)
        self.assertEqual(result["outputs"]["issue_pricing"]["components"]["benchmark_pct"], 1.7)

    def test_invalid_sensitivity_is_withdrawn_from_structured_result(self):
        engine = PricingEngine(original_case())
        shock = engine.sensitivity(10)
        shock["scenario_yield_pct"] = 6
        with patch.object(engine, "sensitivity", return_value=shock):
            result = Agent(engine).run("信用利差走宽 10 BP")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("pricing_sensitivity", result["outputs"])
        self.assertNotIn("6.00000000%", result["report_md"])
        self.assertEqual(result["events"][-1]["status"], "quarantined")

    def test_invalid_book_minimum_quarantines_the_reported_decision(self):
        engine = PricingEngine(original_case())
        engine.subscription = {**engine.subscription, "reference_min_yield_pct": 1}
        result = Agent(engine).run("完整科创债打新分析")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("subscription_review", result["outputs"])
        self.assertEqual(result["events"][-1]["status"], "quarantined")

    def test_model_completion_with_no_tool_evidence_requires_review(self):
        client = MockClient([final()])
        outcome = Agent(PricingEngine(original_case())).run("请定价", mode="mock", client=client)
        self.assertEqual(outcome["status"], "review")
        self.assertIn("未获得", outcome["error"])
        self.assertFalse(outcome["outputs"])

    def test_deepseek_stub_full_pricing_matches_python_and_tool_messages(self):
        engine = PricingEngine(case_with_spreads())
        task = task_for("测算目标科创债发行定价", engine)
        steps = [call(f"step-{i}", tool, args) for i, (tool, args) in enumerate(task.calls)]
        turns = [response(*steps[:3]), response(*steps[3:]), final()]
        replies = [wire(turn.message, finish_reason="tool_calls" if turn.message.get("tool_calls") else "stop") for turn in turns]
        client, stub = mock_client(DeepSeekClient, replies)
        outcome = Agent(engine).run("请测算目标科创债公允发行利率", mode="llm", client=client)
        self.assertEqual(outcome["status"], "completed")
        price = outcome["outputs"]["issue_pricing"]
        self.assertEqual(price, engine.pricing)
        model_tool_output = json.loads(stub.requests[-1]["payload"]["messages"][-1]["content"])
        self.assertEqual(model_tool_output["result"], price)
        self.assertIn(f'{price["fair_yield_pct"]:.8f}%', outcome["report_md"])
