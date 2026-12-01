import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from bond_agent.analysis import attributed_analysis
from bond_agent.model import ModelError
from bond_agent.planner import task_for
from bond_agent.runtime import Agent
from bond_agent.tools import Tools
from bond_pricing import InputError, PricingEngine
from bond_pricing.demo import original_case
from bond_pricing.research import CASE_ROOT, ResearchCase, valuation_status
from bond_pricing.verification import post_issue_verification
from tests.test_agent import call
from tests.test_providers import DeepSeekClient, mock_client, wire

FULL = "执行完整科创债打新分析"
EXAMPLE_ANALYSIS = [
    {"topic": "industry", "tools": ["industry_issuance", "comparable_bonds"],
     "text": "样本集中在同一发行人，可以控制主体差异，但会放大发行节奏和承销安排的影响，行业发行台账仅用于描述融资结构。"},
    {"topic": "credit", "tools": ["issuer_credit", "debt_stress", "research_evidence"],
     "text": "资产负债率与同业可比，营业扩张快于经营现金改善。母公司账面余额及授信需要核实调拨条件与提款限制。"},
    {"topic": "market", "tools": ["conditional_pricing", "market_change"],
     "text": "隐含评级曲线取变动作为情景代理，市场流动性与发行供需仍可能使同主体一级票息的传导幅度偏离。"},
    {"topic": "risk", "tools": ["subscription_review", "research_evidence"],
     "text": "优先核实发行前债项评级状态与正式利差依据，再补偿债窗口可用资金和本息台账，之后方可进入人工复核。"},
]


class ResearchDataTests(unittest.TestCase):
    def setUp(self):
        self.catl = ResearchCase("catl")
        self.calb = ResearchCase("calb")

    def test_three_valuation_states_and_no_conditional_subscription_floor(self):
        self.assertEqual(valuation_status(PricingEngine(original_case()).pricing)["state"], "formal")
        self.assertEqual(self.catl.valuation()["state"], "conditional")
        self.assertEqual(self.calb.valuation()["state"], "paused")
        for research in (self.catl, self.calb):
            with self.subTest(research=research.key):
                self.assertEqual(research.pricing["status"], "blocked")
                self.assertIsNone(research.pricing["fair_yield_pct"])
                self.assertIsNone(research.subscription["reference_min_yield_pct"])
                self.assertEqual(research.subscription["status"], "pending_review")

    def test_calb_unknown_terms_remain_null_and_no_conditional_tool(self):
        target = self.calb.bond_info()
        for field in ("coupon_type", "options", "enhancements"):
            self.assertIsNone(target[field])
        with self.assertRaises(InputError):
            PricingEngine(self.calb.case)
        with self.assertRaisesRegex(InputError, "暂停条件性估值"):
            self.calb.conditional()
        self.assertFalse({"conditional_pricing", "issue_pricing"} & Tools(None, research=self.calb).specs.keys())

    def test_public_industry_and_candidate_screening(self):
        current, older = self.catl, self.calb
        self.assertEqual((current.industry()["count"], current.industry()["same_issuer_window_size"]), (11, 205))
        entries = {row["bond_id"]: row for row in current.selection["entries"]}
        selected = {key for key, row in entries.items() if row["selected"]}
        self.assertEqual(selected, {"102682370", "102682762", "102683377"})
        self.assertEqual(current.selection["issuer_count"], 1)
        self.assertIn("主体评级AA+", entries["102683380"]["reasons"][0])
        self.assertIn("回售", entries["102682369"]["reasons"][0])
        self.assertEqual((older.industry()["count"], older.industry()["window_count"], older.selection["selected_count"]), (6, 3, 0))

    def test_financial_comparison_uses_report_period_and_currency(self):
        for research, period, initial in ((self.catl, "2026-06-30", 276916.58), (self.calb, "2025-12-31", 44400.067)):
            with self.subTest(research=research.key):
                compare = research.profile()["financial_comparison"]
                self.assertEqual(len(compare), 4)
                self.assertEqual(compare[0]["period_end"], period)
                self.assertEqual(compare[0]["revenue"]["value"], initial)
                self.assertEqual(compare[0]["unit"], "人民币百万元")
                self.assertEqual(len(research.profile()["stress_test"]["missing"]), 6)
                self.assertFalse(research.profile()["stress_test"]["scenarios"])

    def test_credit_comparison_direction_matches_disclosed_values(self):
        order = self.catl.profile()["comparison_order"]
        self.assertEqual(order["debt_ratio_low_to_high"], [
            "惠州亿纬锂能股份有限公司", "宁德时代新能源科技股份有限公司",
            "中创新航科技集团股份有限公司", "国轩高科股份有限公司",
        ])
        self.assertEqual(order["negative_operating_cash_flow"], ["惠州亿纬锂能股份有限公司"])

    def test_conditional_matches_independent_decimal_program_and_frozen_snapshot(self):
        script = self.catl.folder / "verify_pricing.py"
        independent = subprocess.check_output([sys.executable, str(script)])
        self.assertEqual(independent, (self.catl.folder / "conditional_pricing_frozen.json").read_bytes())
        baseline = json.loads(independent)
        price = self.catl.conditional()
        for key in (
            "fair_yield_pct", "flat_market_sensitivity_pct", "weighted_issue_spread_bp",
            "weighted_proxy_market_adjustment_bp", "aligned_stddev_bp", "target_proxy_spread_bp",
        ):
            with self.subTest(key=key):
                self.assertEqual(f"{price[key]:.8f}", baseline[key])
        self.assertEqual([f"{value:.8f}" for value in price["range_pct"]], baseline["range_pct"])
        self.assertEqual({key: f"{value:.8f}" for key, value in price["credit_sensitivity_pct"].items()},
                         baseline["credit_sensitivity_pct"])
        for actual, expected in zip(price["selected"], baseline["selected"], strict=True):
            self.assertEqual(actual["bond_id"], expected["bond_id"])
            for field in ("weight", "issue_spread_bp", "historical_proxy_bp", "market_proxy_change_bp", "aligned_spread_bp"):
                self.assertEqual(f"{actual[field]:.8f}", expected[field])
        self.assertEqual(price["proxy_rating_basis"], "implied")
        self.assertIsNone(price["approval"])

    def test_conditional_missing_proxy_node_fails_closed(self):
        del self.catl.curve_observations[("2026-07-23", 5)]
        with self.assertRaisesRegex(InputError, "同日代理节点"):
            self.catl.conditional()
        self.assertEqual(self.catl.valuation()["state"], "paused")

    def test_conditional_checks_benchmark_pair_consistency(self):
        self.catl.curve_observations[("2026-09-20", 5)]["cgb_yield_pct"] += 0.1
        with self.assertRaisesRegex(InputError, "同日代理节点"):
            self.catl.conditional()

    def test_conditional_checks_existing_sample_gate(self):
        self.catl.engine.case["comparables"].pop()
        self.assertEqual(self.catl.selection["selected_count"], 2)
        with self.assertRaisesRegex(InputError, "至少三只"):
            self.catl.conditional()

    def test_explicit_outcome_comparison_sign_and_no_calb_error(self):
        outcome = post_issue_verification(self.catl)
        self.assertEqual(outcome["actual_yield_pct"], 1.55)
        self.assertEqual(outcome["comparison"]["absolute_error_bp"], 4.24776)
        self.assertEqual(outcome["comparison"]["actual_minus_zero_market_bp"], -0.533886)
        self.assertEqual(outcome["comparison"]["benchmark_aligned_error_bp"], 4.07776)
        self.assertIsNone(post_issue_verification(self.calb)["comparison"])

    def test_reproduction_failure_stops_before_outcome_access(self):
        self.catl.curve_observations[("2026-09-20", 5)]["proxy_yield_pct"] += 0.01
        real = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotEqual(path.name, "outcome.json")
            return real(path, *args, **kwargs)

        with patch.object(Path, "read_text", guarded):
            with self.assertRaisesRegex(InputError, "冻结记录不一致"):
                post_issue_verification(self.catl)


class ResearchAgentTests(unittest.TestCase):
    def setUp(self):
        self.case = ResearchCase("catl")
        self.agent = Agent(self.case.engine, research=self.case)

    def model(self, *analyses):
        plan = task_for(FULL, self.case, research=self.case)
        batch = {
            "role": "assistant", "content": None,
            "tool_calls": [call(f"public-{idx}", name, args) for idx, (name, args) in enumerate(plan.calls)],
        }
        endings = [wire({
            "role": "assistant", "content": json.dumps({"analysis": analysis}),
        }) for analysis in analyses]
        return mock_client(DeepSeekClient, [wire(batch, finish_reason="tool_calls"), *endings])

    def test_full_online_contract_uses_tool_results_and_preserves_blockers(self):
        client, stub = self.model(EXAMPLE_ANALYSIS)
        result = self.agent.run(FULL, mode="llm", client=client)
        self.assertEqual(result["status"], "review")
        self.assertIsNone(result["error"])
        self.assertEqual(result["http_successes"], 2)
        self.assertEqual(result["valuation"]["state"], "conditional")
        self.assertEqual({row["topic"] for row in result["interpretation"]["analysis"]}, {"industry", "credit", "market", "risk"})
        for text in ("1.50752240%", "1.50463021%", "1.51041458%", "1.55533886%", "生成的研究分析", "正式估值未形成"):
            self.assertIn(text, result["report_md"])
        self.assertTrue(all(note["sources"] for note in result["interpretation"]["analysis"]))
        self.assertIn("资产负债率由低至高 惠州亿纬锂能股份有限公司 → 宁德时代新能源科技股份有限公司 → 中创新航科技集团股份有限公司",
                      result["report_md"])
        synthesis = stub.requests[1]["payload"]
        self.assertNotIn("tools", synthesis)
        self.assertIn("综合研究所需的工具证据", synthesis["messages"][-1]["content"])
        self.assertEqual(synthesis["messages"][-2]["role"], "tool")
        self.assertIsNone(result["outputs"]["subscription_review"]["reference_min_yield_pct"])

    def test_run_reads_only_preissue_files_and_keeps_target_outcome_out_of_messages(self):
        reads = []
        real = Path.open

        def track(path, *args, **kwargs):
            if CASE_ROOT in path.parents:
                reads.append(path.name)
            return real(path, *args, **kwargs)

        with patch.object(Path, "open", track):
            case = ResearchCase("catl")
            client, stub = self.model(EXAMPLE_ANALYSIS)
            result = Agent(case.engine, research=case).run(FULL, mode="llm", client=client)
        self.assertTrue(reads)
        self.assertTrue({"verified_curves.csv", "case_snapshot_verified.json", "financials.csv"} <= set(reads))
        self.assertFalse({"outcome.json", "conditional_pricing_frozen.json", "market_reference_after_cutoff.csv"} & set(reads))
        self.assertFalse(any(path.endswith(".md") for path in reads))
        payload = json.dumps(stub.requests[-1]["payload"], ensure_ascii=False)
        for value in ("102683751", "1225577258", "actual_yield_pct", "historical_validation"):
            self.assertNotIn(value, payload)
        self.assertIn('"issue_yield_pct": 1.55', payload.replace("\\\"", '"'))
        for source in result["sources"]:
            if source["published_on"]:
                self.assertLessEqual(source["published_on"], result["as_of"])

    def test_actual_result_task_is_stopped_before_model(self):
        client, stub = self.model(EXAMPLE_ANALYSIS)
        result = self.agent.run("查看实际发行利率或按1.55%重校准", mode="llm", client=client)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["api_requests"], 0)
        self.assertFalse(stub.requests)
        self.assertNotIn("1.55", json.dumps(result))

    def test_attempt_to_use_actual_tool_is_logged_but_blocked(self):
        case = self.case
        tools = Tools(case.engine, research=case)
        self.assertNotIn("historical_validation", tools.specs)
        self.assertEqual(tools.call("bad", "historical_validation", {})["status"], "error")

    def test_real_generic_agent_does_not_accept_validation_tool(self):
        engine = PricingEngine(self.case.case)
        engine.case["validation"] = {"outcomes": [{"actual_yield_pct": 1.55}]}
        self.assertNotIn("historical_validation", Tools(engine).specs)
        result = Agent(engine).run("历史验证")
        self.assertEqual(result["status"], "failed")
        self.assertIn("独立核对", result["error"])

    def test_model_cannot_supply_parameters_for_frozen_scenario(self):
        tools = Tools(self.case.engine, research=self.case)
        invalid = tools.call("bad-shift", "conditional_pricing", {"bond_id": self.case.target.bond_id, "market_bp": 0})
        self.assertEqual(invalid["status"], "error")
        valid = tools.call("premature", "conditional_pricing", {"bond_id": self.case.target.bond_id})
        self.assertEqual(valid["status"], "blocked")

    def test_wrong_qualitative_number_retried_then_removed(self):
        bad = [dict(note) for note in EXAMPLE_ANALYSIS]
        bad[1]["text"] = "宁德时代的经营现金流达到六十点二亿元，报表能够提供资产质量信息，授信仅能作为待确认的补充证据。"
        client, _ = self.model(bad, EXAMPLE_ANALYSIS)
        result = self.agent.run(FULL, mode="llm", client=client)
        self.assertEqual(result["analysis_retries"], 1)
        self.assertEqual(result["http_successes"], 3)
        self.assertEqual(result["status"], "review")
        self.assertNotIn("六十点二亿元", result["report_md"])

    def test_invalid_numeric_or_approval_claim_never_published(self):
        for claim in ("收益率预估为1.94%", "发行估值已获批，建议直接申购", "经营净现金流六十亿元"):
            with self.subTest(claim=claim):
                result = self.agent.run(FULL)
                fabricated = dict(EXAMPLE_ANALYSIS[1], text=f"现金与授信须按实体区分，目前有效证据仍有缺项。{claim}，这些事项仍须跟踪。")
                with self.assertRaises(ModelError):
                    attributed_analysis([fabricated], result["outputs"], result["events"])

    def test_unsupported_coverage_comparison_is_withheld(self):
        outcome = self.agent.run(FULL)
        note = dict(EXAMPLE_ANALYSIS[1], text=
            "发行人对债务的覆盖能力好于部分同行。资金归集与授信条件仍需核实，历史经营现金流和资本支出有明确报告期，偿债窗口仍待核对。")
        result, = attributed_analysis([note], outcome["outputs"], outcome["events"])
        self.assertIn("隔离", result["withheld"])
        self.assertNotIn("好于", result["text"])
        self.assertIn("偿债窗口仍待核对", result["text"])

    def test_reversed_peer_direction_is_rejected_instead_of_published(self):
        outcome = self.agent.run(FULL)
        false_credit = dict(EXAMPLE_ANALYSIS[1], text=
            "宁德时代的资产负债率高于中创新航，资本结构与授信的可用性仍需结合偿债窗口核实，留存依据后再进入复核。")
        with self.assertRaisesRegex(ModelError, "Python 排序表"):
            attributed_analysis([false_credit], outcome["outputs"], outcome["events"])

    def test_model_cannot_cite_an_unexecuted_tool(self):
        result = self.agent.run("查询目标行业发行情况")
        with self.assertRaises(ModelError):
            attributed_analysis(EXAMPLE_ANALYSIS[:1], result["outputs"], result["events"])

    def test_conditional_bad_payload_is_quarantined(self):
        real = self.case.conditional
        faulty = {**real(), "fair_yield_pct": 9.2}
        with patch.object(self.case, "conditional", side_effect=[faulty, real()]):
            result = self.agent.run("发行定价")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("conditional_pricing", result["outputs"])
        self.assertNotIn("9.2", result["report_md"])
        self.assertEqual(result["events"][-1]["status"], "quarantined")

    def test_pending_case_offline_shows_risk_without_rate(self):
        calb = ResearchCase("calb")
        result = Agent(None, research=calb).run(FULL)
        self.assertEqual(result["valuation"]["state"], "paused")
        self.assertNotIn("conditional_pricing", result["outputs"])
        self.assertNotIn("2.16000000%", result["report_md"])
        self.assertIn("暂停定价", result["report_md"])
