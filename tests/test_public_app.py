import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest.mock import patch

from bond_agent.model import ModelError
from bond_pricing.research import ResearchCase

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None

from bond_ui.public_access import (
    PROCESS_REQUESTS, PROCESS_TOKENS, REQUESTS_PER_RUN, TOKENS_PER_RUN,
    PublicQuota, read_live_settings,
)
from bond_ui.references import repository_document

OPERATOR = "A" * 43
BAD_OPERATOR = "B" * 43
TEST_CREDENTIAL = "unit-test-only-credential"
CONFIG = {
    "enabled": True, "api_key": TEST_CREDENTIAL,
    "operator_token_sha256": hashlib.sha256(OPERATOR.encode("ascii")).hexdigest(),
}
ROOT = Path(__file__).resolve().parents[1]


class PublicAccessTests(unittest.TestCase):
    def setUp(self):
        self.settings = read_live_settings({"public_live": CONFIG})
        self.pool = PublicQuota()

    def test_service_config_requires_explicit_opt_in_and_both_secrets(self):
        for section in ({}, {**CONFIG, "enabled": "true"}, {**CONFIG, "api_key": ""},
                        {**CONFIG, "operator_token_sha256": ""}, {**CONFIG, "api_key": "spaces invalid"}):
            with self.subTest(section=section["enabled"] if "enabled" in section else "missing"):
                self.assertIsNone(read_live_settings({"public_live": section}))
        self.assertIsNone(read_live_settings({}))
        self.assertNotIn(TEST_CREDENTIAL, repr(self.settings))
        self.assertNotIn(CONFIG["operator_token_sha256"], repr(self.settings))

    def test_unauthorized_admission_does_not_spend_budget(self):
        for value in ("", BAD_OPERATOR, OPERATOR + "x", "中" * 43):
            with self.assertRaisesRegex(ModelError, "需要授权"), self.pool.admit(self.settings, value):
                self.fail("Unauthorized admission")
        with self.assertRaisesRegex(ModelError, "需要授权"), self.pool.admit(None, OPERATOR):
            self.fail("Disabled admission")
        for _ in range(PROCESS_REQUESTS // REQUESTS_PER_RUN):
            with self.pool.admit(self.settings, OPERATOR):
                pass
        with self.assertRaisesRegex(ModelError, "预算已用完"), self.pool.admit(self.settings, OPERATOR):
            self.fail("Request budget bypassed")

    def test_concurrent_admission_fails_across_threads(self):
        def other_session():
            with self.pool.admit(self.settings, OPERATOR):
                self.fail("Concurrent request was accepted")

        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.pool.admit(self.settings, OPERATOR):
                with self.assertRaisesRegex(ModelError, "已有授权研究"):
                    worker.submit(other_session).result(timeout=5)
        # Releasing the active slot allows the next run.
        with self.pool.admit(self.settings, OPERATOR):
            pass

    def test_token_quota_is_independent_and_reserves_failed_runs(self):
        self.assertGreaterEqual(PROCESS_TOKENS, TOKENS_PER_RUN)
        with patch("bond_ui.public_access.PROCESS_TOKENS", TOKENS_PER_RUN):
            with self.assertRaisesRegex(RuntimeError, "upstream unavailable"), self.pool.admit(self.settings, OPERATOR):
                raise RuntimeError("upstream unavailable")
            with self.assertRaisesRegex(ModelError, "预算已用完"), self.pool.admit(self.settings, OPERATOR):
                self.fail("Token budget bypassed")

    def test_public_client_ignores_configurable_environment_endpoints(self):
        with patch.dict(os.environ, {"DEEPSEEK_BASE_URL": "https://example.invalid",
                                    "DEEPSEEK_MODEL": "unexpected-model", "BOND_LLM_MAX_REQUESTS": "40"}):
            client = self.settings.client()
        self.assertEqual(client.url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(client.model, "deepseek-v4-pro")
        self.assertEqual(client.reasoning_effort, "high")
        self.assertEqual((client.max_requests, client.max_total_tokens, client.max_retries),
                         (REQUESTS_PER_RUN, TOKENS_PER_RUN, 0))


class PublicArchiveTests(unittest.TestCase):
    def test_only_historical_trace_allowlist_is_public(self):
        path = ResearchCase("catl").folder / "historical_live_trace.json"
        trace = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(trace["record_type"], "historical_live")
        self.assertEqual(trace["api_requests"], trace["successful_responses"])
        self.assertEqual(len(trace["events"]), 13)
        self.assertEqual({row["tool"] for row in trace["events"] if row["status"] == "blocked"},
                         {"issue_pricing", "subscription_review"})
        for row in trace["events"]:
            self.assertEqual(set(row), {"time_cst", "round", "tool", "status"})

    def test_report_links_work_outside_github(self):
        report = repository_document("docs/real_cases/catl-2026-mtn007b/Agent事前研究报告.md")
        self.assertIn("blob/main/docs/real_cases/catl-2026-mtn007b/verified_curves.csv", report)
        self.assertIn("https://www.shclearing.com.cn/", report)
        self.assertNotIn("](verified_curves.csv)", report)


@unittest.skipUnless(AppTest, "Install requirements.txt to execute Streamlit integration tests")
class PublicStreamlitTests(unittest.TestCase):
    def app(self):
        return AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()

    def test_default_public_case_and_archive_with_no_secrets(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": TEST_CREDENTIAL}, clear=True):
            with patch("bond_ui.public_access.DeepSeekClient") as model:
                at = self.app()
                self.assertFalse(at.exception)
                self.assertEqual(at.selectbox(key="selected_bond").value, 1)
                self.assertEqual(at.selectbox(key="mode").options, ["离线金融工作流演示"])
                self.assertTrue(any("历史真实运行" in exp.label for exp in at.expander))
                self.assertTrue(any("1.50752240%" == metric.value for metric in at.metric))
                self.assertFalse(at.get("file_uploader"))
                self.assertNotIn(TEST_CREDENTIAL, str(at))
                at.button(key="run_agent").click().run()
                self.assertEqual(next(m.value for m in at.metric if m.label == "实际 API 请求"), "0")
                model.assert_not_called()

    def test_six_public_pages_for_all_builtin_cases(self):
        at = self.app()
        pages = at.radio(key="page").options
        self.assertEqual(len(pages), 6)
        for index in range(3):
            at.selectbox(key="selected_bond").set_value(index).run()
            for page in pages:
                with self.subTest(case=index, page=page):
                    at.radio(key="page").set_value(page).run()
                    self.assertFalse(at.exception)
                    self.assertFalse(at.error)
                    self.assertFalse(at.get("file_uploader"))

    def test_public_paid_button_requires_operator_and_consent(self):
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20)
        at.secrets["public_live"] = CONFIG
        with patch("bond_ui.public_access.DeepSeekClient") as model:
            at.run()
            at.selectbox(key="mode").set_value("llm").run()
            self.assertTrue(at.button(key="run_agent").proto.disabled)
            at.checkbox(key="llm_consent").check().run()
            at.text_input(key="operator_token").set_value(BAD_OPERATOR).run()
            self.assertTrue(at.button(key="run_agent").proto.disabled)
            at.text_input(key="operator_token").set_value(OPERATOR).run()
            self.assertFalse(at.button(key="run_agent").proto.disabled)
            browser_messages = b"".join(
                element.proto.SerializeToString() for element in at if getattr(element, "proto", None) is not None
            )
            self.assertNotIn(TEST_CREDENTIAL.encode(), browser_messages)
            self.assertNotIn(CONFIG["operator_token_sha256"].encode(), browser_messages)
            at.selectbox(key="selected_bond").set_value(2).run()
            self.assertEqual(at.selectbox(key="mode").options, ["离线金融工作流演示"])
            model.assert_not_called()

    def test_one_authorized_run_uses_fixed_public_task_and_omits_operator_token(self):
        from app import FULL_TASK
        from bond_agent import Agent

        research = ResearchCase("catl")
        offline_report = Agent(research.engine, research=research).run(FULL_TASK)
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20)
        at.secrets["public_live"] = CONFIG
        at.run()
        at.selectbox(key="mode").set_value("llm").run()
        at.checkbox(key="llm_consent").check().run()
        at.text_input(key="operator_token").set_value(OPERATOR).run()
        self.assertFalse(at.text_area)
        with patch.object(Agent, "run", return_value=offline_report) as executor:
            at.button(key="run_agent").click().run()
            self.assertFalse(at.exception)
            self.assertFalse(at.error)
            executor.assert_called_once()
            self.assertEqual(executor.call_args.args, (FULL_TASK,))
            self.assertEqual(executor.call_args.kwargs["mode"], "llm")
            client = executor.call_args.kwargs["client"]
            self.assertEqual(client.request_count, 0)
            self.assertEqual(client.max_requests, REQUESTS_PER_RUN)
        exported = at.session_state["analysis"][1]
        self.assertNotIn(OPERATOR, json.dumps(exported))
        self.assertNotIn(TEST_CREDENTIAL, json.dumps(exported))
