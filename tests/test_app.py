import os
import unittest
from unittest.mock import patch

from bond_pricing import PricingEngine
from bond_pricing.demo import original_case

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None


@unittest.skipUnless(AppTest, "Install requirements.txt to execute Streamlit integration tests")
class StreamlitTests(unittest.TestCase):
    def setUp(self):
        self.at = AppTest.from_string("from app import main\nmain(public=False)", default_timeout=20).run()
        self.engine = PricingEngine(original_case())

    def page(self, name):
        self.at.radio(key="page").set_value(name).run()
        self.assertFalse(self.at.exception)
        self.assertFalse(self.at.error)
        self.assertEqual(self.at.title[0].value, name)

    def metrics(self):
        return {m.label: m.value for m in self.at.metric}

    def run_agent(self):
        self.at.button(key="run_agent").click().run()
        self.assertFalse(self.at.exception)

    def test_all_six_pages_render(self):
        options = self.at.radio(key="page").options
        self.assertEqual(len(options), 6)
        for page in options:
            with self.subTest(page=page):
                self.page(page)
        self.assertEqual(self.metrics()["验证样本"], "0")
        self.assertEqual(self.metrics()["MAE"], "待补充")
        self.assertEqual(self.metrics()["RMSE"], "待补充")

    def test_industry_counts_come_from_model(self):
        self.page("行业发行分析")
        self.assertEqual(self.metrics()["本地发行样本"], "5 只")
        self.assertEqual(self.metrics()["定价可比样本"], "3 只")
        self.assertEqual(self.metrics()["发行规模缺失"], "5 只")

    def test_altair_serializes_industry_and_benchmark_charts(self):
        import json

        for page, count in (("行业发行分析", 4), ("信用债发行定价", 1)):
            with self.subTest(page=page):
                self.page(page)
                charts = self.at.get("vega_lite_chart") or self.at.get("arrow_vega_lite_chart")
                self.assertEqual(len(charts), count)
                for chart in charts:
                    spec = json.loads(chart.proto.spec)
                    self.assertTrue("encoding" in spec or "layer" in spec)

    def test_pricing_and_signed_sensitivity(self):
        self.page("信用债发行定价")
        self.assertEqual(self.metrics()["合理发行利率"], f'{self.engine.pricing["fair_yield_pct"]:.8f}%')
        self.at.number_input(key="shock").set_value(-15.0).run()
        self.assertFalse(self.at.exception)
        self.assertEqual(self.metrics()["情景发行利率"], f'{self.engine.sensitivity(-15)["scenario_yield_pct"]:.8f}%')

    def test_subscription_shows_manual_review(self):
        self.page("打新申购分析")
        self.assertIn("待人工复核", [item.value for item in self.at.subheader])
        self.assertTrue(self.at.warning)

    def test_offline_workflow_report_and_downloads(self):
        self.run_agent()
        self.assertFalse(self.at.error)
        self.assertEqual(self.metrics()["已执行工具"], "10")
        self.assertEqual(self.metrics()["实际 API 请求"], "0")
        self.assertTrue(any(f'{self.engine.pricing["fair_yield_pct"]:.8f}%' in row.value for row in self.at.markdown))
        self.assertEqual(len(self.at.get("download_button")), 2)

    def test_natural_language_industry_avoids_pricing_tools(self):
        self.at.text_area(key="task").set_value("查询目标行业历史发行情况").run()
        self.run_agent()
        self.assertEqual(self.metrics()["已执行工具"], "1")
        self.assertEqual(self.metrics()["模型交互轮数"], "0")
        self.assertFalse(any("## 发行估值与计算过程" in x.value for x in self.at.markdown))

    def test_mock_badge_responses_and_no_actual_requests(self):
        self.at.selectbox(key="mode").set_value("mock").run()
        self.run_agent()
        self.assertEqual(self.metrics()["模型交互轮数"], "2")
        self.assertEqual(self.metrics()["实际 API 请求"], "0")
        self.assertEqual(self.metrics()["已报告 Tokens"], "—")
        self.assertTrue(any("Mock" in row.value for row in self.at.caption))

    def test_changing_task_hides_prior_report(self):
        self.run_agent()
        self.at.text_area(key="task").set_value("信用利差收窄后会怎样").run()
        self.assertFalse(self.at.get("download_button"))
        self.run_agent()
        self.assertIn("请明确利差变动幅度", self.at.error[0].value)
        self.assertEqual(self.metrics()["实际 API 请求"], "0")

    def test_unconfigured_llm_mode_never_runs_offline(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": ""}):
            self.at.selectbox(key="mode").set_value("llm").run()
            self.assertTrue(self.at.button(key="run_agent").proto.disabled)
            self.assertTrue(any("服务端未配置凭证" in x.value for x in self.at.caption))
        self.assertFalse(self.at.get("download_button"))

    def test_server_provider_selector_does_not_call_or_show_key(self):
        with patch.dict(os.environ, {
            "BOND_MODEL_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "unit-test-credential",
            "OPENAI_API_KEY": "", "DEEPSEEK_MODEL": "deepseek-flash",
        }, clear=True), patch("bond_agent.model.build_opener") as opener:
            self.at.selectbox(key="mode").set_value("llm").run()
            self.assertEqual(self.at.selectbox(key="provider").value, "deepseek")
            self.assertTrue(self.at.button(key="run_agent").proto.disabled)
            self.assertTrue(any("deepseek-flash" in c.value for c in self.at.caption))
            self.assertFalse(any("unit-test-credential" in c.value for c in self.at.caption))
            self.at.selectbox(key="provider").set_value("openai").run()
            self.assertTrue(any("OPENAI_API_KEY" in c.value for c in self.at.caption))
            opener.return_value.open.assert_not_called()

    def test_connected_path_shows_api_counters_and_tokens_from_stub(self):
        from tests.test_providers import StubOpener, wire
        # The server-side LLM transport is intercepted. This test performs no HTTP request.
        stub = StubOpener(wire())
        with patch.dict(os.environ, {"BOND_MODEL_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "unit-test-credential"}, clear=True):
            with patch("bond_agent.model.build_opener", return_value=stub):
                self.at.selectbox(key="mode").set_value("llm").run()
                self.at.checkbox(key="llm_consent").check().run()
                self.run_agent()
        self.assertEqual(self.metrics()["实际 API 请求"], "1")
        self.assertEqual(self.metrics()["已报告 Tokens"], "133")
        self.assertTrue(any("服务已响应" in c.value for c in self.at.caption))
