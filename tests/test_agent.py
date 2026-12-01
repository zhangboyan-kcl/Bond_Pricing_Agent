from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from bond_agent import Agent, Limits
from bond_agent.knowledge import KnowledgeBase, add_csv_rows, import_case
from bond_agent.model import MockClient, ModelError, ModelTurn
from bond_agent.planner import task_for
from bond_agent.runtime import final_interpretation
from bond_agent.tools import Tools
from bond_pricing import InputError, PricingEngine
from bond_pricing.demo import original_case, source


def call(identifier, name, arguments):
    return {
        "id": identifier, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def response(*calls):
    return ModelTurn({"role": "assistant", "content": None, "tool_calls": list(calls)})


def final():
    return ModelTurn({"role": "assistant", "content": '{"focus":["evidence"],"missing":[]}'})


class RecordingMock(MockClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.history = []

    def complete(self, messages, tools):
        self.history.append(deepcopy(messages))
        return super().complete(messages, tools)


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.engine = PricingEngine(original_case())
        self.agent = Agent(self.engine)

    def test_five_task_types_use_only_necessary_tools(self):
        cases = (
            ("查询高端装备制造行业历史发行情况", "industry", {"industry_issuance"}),
            ("分析模拟科技制造公司信用资质和偿债能力", "credit", {"issuer_credit", "debt_stress"}),
            ("测算目标科创债合理发行利率", "pricing", {"issue_pricing"}),
            ("执行完整科创债打新分析", "full", {"industry_issuance", "subscription_review"}),
            ("信用利差走宽 10 BP 会怎样", "sensitivity", {"pricing_sensitivity"}),
        )
        for text, intent, required in cases:
            with self.subTest(intent=intent):
                result = self.agent.run(text)
                found = {e["tool"] for e in result["events"]}
                self.assertEqual(result["intent"], intent)
                self.assertTrue(required <= found)
                self.assertEqual(result["api_requests"], 0)
                if intent in {"credit", "industry"}:
                    self.assertEqual(required, found)

    def test_preferred_prerequisite_order(self):
        names = [name for name, _ in task_for("完整打新分析", self.engine).calls]
        for earlier, later in (
            ("bond_info", "benchmark_curve"), ("comparable_bonds", "market_change"),
            ("market_change", "issue_pricing"), ("issuer_credit", "debt_stress"), ("issue_pricing", "subscription_review"),
        ):
            self.assertLess(names.index(earlier), names.index(later))

    def test_unknown_entities_and_unknown_bp_request_parameters(self):
        for query in ("分析未知主体信用资质", "统计未知行业历史发行", "定价 DEMO-OTHER", "利差收窄会怎样"):
            with self.subTest(query=query):
                self.assertEqual(self.agent.run(query)["status"], "failed")

    def test_dual_scenario_matches_engine_and_report(self):
        result = self.agent.run("信用利差走宽 8 BP 和收窄 8 BP")
        shifts = [e["result"] for e in result["events"] if e["tool"] == "pricing_sensitivity"]
        self.assertEqual([s["delta_bp"] for s in shifts], [8, -8])
        for item in shifts:
            self.assertEqual(item, self.engine.sensitivity(item["delta_bp"]))
            self.assertIn(f'{item["scenario_yield_pct"]:.8f}%', result["report_md"])


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.engine = PricingEngine(original_case())
        self.tools = Tools(self.engine)
        self.id = {"bond_id": self.engine.target.bond_id}

    def test_tool_schema_is_closed(self):
        self.assertEqual(len(self.tools.schemas()), 13)
        for schema in self.tools.schemas():
            self.assertFalse(schema["function"]["parameters"]["additionalProperties"])

    def test_parameters_and_wrong_instrument_rejected(self):
        for params in ("{", {"bond_id": "elsewhere"}, {"bond_id": self.id, "rate": 10}, {}, {"bond_id": True}):
            with self.subTest(params=params):
                record = self.tools.call("test", "bond_info", params)
                self.assertEqual(record["status"], "error")
                self.assertTrue(record["exception_reason"])

    def test_price_cannot_bypass_prerequisites(self):
        record = self.tools.call("test", "issue_pricing", self.id)
        self.assertEqual(record["result"]["error"]["type"], "dependency")
        self.assertNotIn("issue_pricing", self.tools.outputs)

    def test_missing_target_rate_never_yields_pricing(self):
        case = original_case()
        case["benchmarks"].pop(0)
        result = Agent(PricingEngine(case)).run("完整打新分析")
        self.assertTrue(any(e["tool"] == "benchmark_curve" and e["status"] == "error" for e in result["events"]))
        self.assertNotIn("issue_pricing", result["outputs"])
        self.assertNotIn("subscription_review", result["outputs"])

    def test_insufficient_comparables_retains_risk_notice(self):
        case = original_case()
        case["comparables"] = case["comparables"][:2]
        result = Agent(PricingEngine(case)).run("完整打新分析")
        self.assertIsNone(result["outputs"]["issue_pricing"]["fair_yield_pct"])
        self.assertIn("有效可比不足", result["report_md"])
        self.assertEqual(result["outputs"]["subscription_review"]["status"], "pending_review")

    def test_callback_failure_does_not_expose_internals(self):
        with patch.object(self.engine, "benchmark", side_effect=RuntimeError("local private file")):
            self.tools.call("a", "bond_info", self.id)
            error = self.tools.call("b", "benchmark_curve", self.id)
        self.assertEqual(error["result"]["error"]["type"], "internal")
        self.assertNotIn("local private file", json.dumps(error))


class ModelLoopTests(unittest.TestCase):
    def setUp(self):
        self.engine = PricingEngine(original_case())
        self.agent = Agent(self.engine)
        self.tp = {"bond_id": self.engine.target.bond_id}

    def test_returned_tool_result_reaches_next_model_turn(self):
        client = RecordingMock((
            response(call("c1", "bond_info", self.tp)),
            response(call("c2", "benchmark_curve", self.tp)),
            final(),
        ))
        out = self.agent.run("请查询目标券信息和基准", mode="mock", client=client)
        self.assertEqual(out["model_turns"], 3)
        self.assertEqual(out["api_requests"], 0)
        self.assertIsNone(out["usage"]["total_tokens"])
        self.assertEqual(client.history[1][-1]["role"], "tool")
        self.assertEqual(client.history[1][-1]["tool_call_id"], "c1")
        self.assertEqual(json.loads(client.history[2][-1]["content"])["result"]["yield_pct"], 1.7)

    def test_failed_dep_can_be_repaired_by_next_model_turn(self):
        client = RecordingMock((
            response(call("c1", "benchmark_curve", self.tp)),
            response(call("c2", "bond_info", self.tp), call("c3", "benchmark_curve", self.tp)),
            final(),
        ))
        outcome = self.agent.run("查基准", mode="mock", client=client)
        self.assertEqual([e["status"] for e in outcome["events"]], ["blocked", "ok", "ok"])
        self.assertEqual(json.loads(client.history[1][-1]["content"])["status"], "blocked")

    def test_duplicate_call_ids_stop_loop(self):
        client = MockClient((response(call("c1", "bond_info", self.tp)), response(call("c1", "benchmark_curve", self.tp))))
        result = self.agent.run("查询目标基准", mode="mock", client=client)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["events"]), 1)
        self.assertIn("重复", result["error"])

    def test_upper_rounds_and_tools_stop_without_executing_extra_calls(self):
        mock = MockClient((response(call("a", "bond_info", self.tp)),))
        result = Agent(self.engine, limits=Limits(max_rounds=1)).run("查询", mode="mock", client=mock)
        self.assertIn("轮数", result["error"])
        mock = MockClient((response(call("a", "bond_info", self.tp), call("b", "benchmark_curve", self.tp)),))
        result = Agent(self.engine, limits=Limits(max_tools=1)).run("查询", mode="mock", client=mock)
        self.assertIn("工具调用次数", result["error"])
        self.assertFalse(result["events"])

    def test_missing_delta_cannot_be_filled_by_model(self):
        client = MockClient((response(call("a", "pricing_sensitivity", {**self.tp, "delta_bp": -25})), final()))
        out = self.agent.run("利差收窄的影响", mode="mock", client=client)
        self.assertIn("明确指定", out["events"][0]["exception_reason"])

    def test_configuration_error_without_fallback(self):
        result = self.agent.run("定价", mode="llm")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["events"])

    def test_final_message_disallows_freeform_financial_figures(self):
        with self.assertRaises(ModelError):
            final_interpretation('{"fair_yield_pct":7.35}')
        client = MockClient((response(call("c1", "bond_info", self.tp)), ModelTurn({"role": "assistant", "content": "编造 7.35%"})))
        result = self.agent.run("请查券", mode="mock", client=client)
        self.assertNotIn("7.35", result["report_md"])
        self.assertEqual(result["mode"], "mock")
        self.assertEqual(result["status"], "partial")


class MissingReportTests(unittest.TestCase):
    def setUp(self):
        case = original_case()
        case["target"]["bond_id"] = "BOND-2026-ACCEPTANCE"
        self.engine = PricingEngine(case)
        self.bond = {"bond_id": self.engine.target.bond_id}
        self.lookup = call("bond", "bond_info", self.bond)

    def run_model(self, query, missing, *calls):
        final_turn = ModelTurn({
            "role": "assistant", "content": json.dumps({"focus": ["evidence"], "missing": missing}),
        })
        return Agent(self.engine).run(query, mode="mock", client=MockClient((response(*calls), final_turn)))

    def test_full_report_filters_scope_and_delta_but_preserves_evidence_and_review(self):
        query = f"为 {self.engine.target.bond_id} 进行完整打新分析及偿债压力测试"
        calls = [call(f"tool-{i}", name, params) for i, (name, params) in enumerate(task_for(query, self.engine).calls)]
        result = self.run_model(query, ["scope", "delta_bp", "source"], *calls)
        self.assertEqual(result["interpretation"]["missing"], ["source"])
        self.assertEqual(result["outputs"]["issue_pricing"], self.engine.pricing)
        self.assertEqual(result["outputs"]["subscription_review"]["status"], "pending_review")
        self.assertEqual(result["status"], "review")
        self.assertIn("请补充估值日可用的来源与审批资料", result["report_md"])
        self.assertIn("待完成主体信用及内部准入审批", result["report_md"])
        self.assertNotIn("请确认目标债券", result["report_md"])
        self.assertNotIn("请提供利差情景", result["report_md"])

    def test_successful_scope_without_evidence_gap_does_not_require_review(self):
        result = self.run_model("查询所选债券信息", ["scope", "source"], self.lookup)
        self.assertEqual(result["interpretation"]["missing"], [])
        self.assertEqual(result["status"], "completed")

    def test_scope_gap_requires_rejected_scope_that_was_requested(self):
        rejected = call("unknown", "bond_info", {"bond_id": "UNKNOWN-MTN"})
        for query, expected in (
            ("请查询 UNKNOWN-MTN 的债券信息", ["scope"]),
            (f"请查询 {self.engine.target.bond_id} 的债券信息", []),
        ):
            with self.subTest(query=query):
                result = self.run_model(query, ["scope"], rejected)
                self.assertEqual(result["interpretation"]["missing"], expected)
                self.assertEqual(result["events"][0]["status"], "error")

    def test_successful_lookup_resolves_another_requested_issuer(self):
        issuer = "另一测试发行主体"
        case = original_case()
        case["financials"].append({**case["financials"][0], "issuer": issuer})
        self.engine = PricingEngine(case)
        rejected = call("wrong", "issuer_credit", {"issuer": issuer, "extra": 1})
        corrected = call("correct", "issuer_credit", {"issuer": issuer})
        result = self.run_model(f"分析{issuer}信用资质", ["scope"], rejected, corrected)
        self.assertEqual(result["interpretation"]["missing"], [])
        self.assertEqual(result["outputs"]["issuer_credit"]["issuer"], issuer)

    def test_delta_gap_requires_a_spread_scenario_with_incomplete_input(self):
        for query, expected in (
            ("仅执行内置偿债压力测试", []),
            ("仅分析经营现金流敏感性", []),
            ("进行偿债压力测试，无需额外信用利差敏感性分析", []),
            ("请测算信用利差收窄的影响", ["delta_bp"]),
            ("请测算信用利差走宽 10 BP、收窄的影响", ["delta_bp"]),
            ("请测算信用利差走宽 10 BP、收窄 5 BP", []),
            ("做利差敏感性分析，情景为 +10 BP 和 -5 BP", []),
        ):
            with self.subTest(query=query):
                result = self.run_model(query, ["delta_bp"], self.lookup)
                self.assertEqual(result["interpretation"]["missing"], expected)


class KnowledgeAndReportTests(unittest.TestCase):
    def setUp(self):
        self.engine = PricingEngine(original_case())

    def test_lexical_search_has_original_locations(self):
        search = KnowledgeBase.for_case(self.engine).search("偿债可用资金", 3)
        self.assertEqual(search["method"], "lexical_keyword_overlap")
        self.assertTrue(search["hits"])
        self.assertTrue(search["hits"][0]["citation"]["position"].startswith("第"))

    def test_uploaded_document_and_post_cutoff_source(self):
        base = KnowledgeBase(self.engine.as_of, self.engine.data_type)
        base.add_document("说明.md", "标题\n发行工具排序\n".encode(), source("TEST ONLY", "2026-11-15", "测试附录", "2026-09-30"))
        refs = base.search("发行工具排序")["hits"]
        self.assertEqual(refs[0]["citation"]["position"], "第 2 行")
        self.assertEqual(refs[0]["citation"]["period_end"], "2026-09-30")
        with self.assertRaises(InputError):
            base.add_document("说明.md", b"future", source("TEST ONLY", "2026-12-01", "post-date"))

    def test_case_import_rejects_duplicate_keys_and_invalid_csv(self):
        with self.assertRaises(InputError):
            import_case(b'{"a":1,"a":2}')
        with self.assertRaises(InputError):
            add_csv_rows(original_case(), "benchmarks", b"market,date\ninterbank,2026-11-30,extra")

    def test_case_import_and_structured_table_are_independent_of_text_search(self):
        case = original_case()
        imported = import_case(json.dumps(case).encode())
        new_case = add_csv_rows(imported, "benchmarks", b"market,term_years,yield_pct\ninterbank,4,2.01\n")
        self.assertEqual(new_case["benchmarks"][-1]["yield_pct"], 2.01)
        self.assertEqual(imported, case)

    def test_full_report_matches_engine_and_has_actual_logs(self):
        outcome = Agent(self.engine).run("执行完整科创债打新分析")
        value = self.engine.pricing["fair_yield_pct"]
        self.assertEqual(outcome["outputs"]["issue_pricing"]["fair_yield_pct"], value)
        self.assertIn(f"{value:.8f}%", outcome["report_md"])
        self.assertEqual(len(outcome["events"]), 10)
        self.assertEqual(outcome["events"][-1]["status"], "blocked")
        self.assertTrue(outcome["sources"])
        self.assertTrue(outcome["human_review"])
        self.assertTrue(all(e["timestamp_utc"] and "arguments" in e and "result" in e for e in outcome["events"]))

    def test_inconsistent_numbers_fail_closed_and_keep_audit_line(self):
        faulty = {**self.engine.pricing, "fair_yield_pct": 9.2}
        self.engine.pricing = faulty
        outcome = Agent(self.engine).run("测算目标科创债发行定价")
        self.assertEqual(outcome["status"], "failed")
        self.assertNotIn("issue_pricing", outcome["outputs"])
        self.assertNotIn("9.2", outcome["report_md"])
        self.assertEqual(outcome["events"][-1]["status"], "quarantined")

    def test_credentials_are_removed_from_execution_log(self):
        sample = "sk-" + "d" * 50
        result = Agent(self.engine).run("请查询目标债券基本信息 " + sample)
        self.assertNotIn(sample, json.dumps(result))
        self.assertIn("[REDACTED]", result["task"])


if __name__ == "__main__":
    unittest.main()
