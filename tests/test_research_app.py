import os
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None


@unittest.skipUnless(AppTest, "Install requirements.txt to execute Streamlit integration tests")
class RealResearchStreamlitTests(unittest.TestCase):
    def setUp(self):
        self.at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()

    def set_case(self, index):
        self.at.selectbox(key="selected_bond").set_value(index).run()

    def page(self, name):
        self.at.radio(key="page").set_value(name).run()
        self.assertFalse(self.at.exception)
        self.assertFalse(self.at.error)
        self.assertEqual(self.at.title[0].value, name)

    def metrics(self):
        return {m.label: m.value for m in self.at.metric}

    def test_two_real_cases_render_all_six_pages(self):
        for case in (1, 2):
            self.set_case(case)
            for page in self.at.radio(key="page").options:
                with self.subTest(case=case, page=page):
                    self.page(page)

    def test_catl_conditional_and_negative_shock(self):
        self.set_case(1)
        self.page("信用债发行定价")
        self.assertEqual(self.metrics()["条件性估值中枢"], "1.50752240%")
        self.assertEqual(self.metrics()["参考区间 · 样本离散"], "1.50463021%–1.51041458%")
        self.assertEqual(self.metrics()["市场利差变化取零"], "1.55533886%")
        self.at.number_input(key="condition_shock").set_value(-5.0).run()
        self.assertEqual(self.metrics()["条件情景中枢"], "1.45752240%")

    def test_calb_credit_and_pricing_are_readable_without_synthesized_terms(self):
        self.set_case(2)
        self.page("主体信用资质分析")
        self.assertIn("同行业财务横向比较", [h.value for h in self.at.subheader])
        self.assertTrue(any("票息类型" in warning.value for warning in self.at.warning))
        self.page("信用债发行定价")
        self.assertIn("暂停定价", [h.value for h in self.at.subheader])
        self.assertNotIn("条件性估值中枢", self.metrics())
        self.page("打新申购分析")
        self.assertEqual(self.metrics()["最低可接受收益率参考"], "待补充")

    def test_explicit_reveal_and_valuation_rerun_isolated(self):
        self.set_case(1)
        self.page("模型验证与项目说明")
        self.assertNotIn("实际发行利率", self.metrics())
        self.at.checkbox(key="result_catl").check().run()
        self.assertEqual(self.metrics()["实际发行利率"], "1.55%")
        self.assertEqual(self.metrics()["绝对误差"], "4.24776 BP")
        self.page("AI Agent 智能研究")
        self.at.button(key="run_agent").click().run()
        self.assertFalse(self.at.exception)
        self.assertNotIn("实际发行利率", self.metrics())
        self.assertEqual(self.metrics()["实际 API 请求"], "0")
        self.assertTrue(any("1.50752240%" in md.value for md in self.at.markdown))

    def test_preissue_interface_does_not_open_the_outcome_file(self):
        real = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotEqual(path.name, "outcome.json")
            return real(path, *args, **kwargs)

        with patch.object(Path, "read_text", guarded):
            self.set_case(1)
            self.page("模型验证与项目说明")
            self.page("信用债发行定价")
            self.page("AI Agent 智能研究")
            self.at.button(key="run_agent").click().run()
        self.assertFalse(self.at.exception)

    def test_case_change_invalidates_agent_display(self):
        self.set_case(1)
        self.at.button(key="run_agent").click().run()
        self.assertEqual(self.metrics()["已执行工具"], "12")
        self.set_case(2)
        self.assertFalse(self.at.get("download_button"))
        self.at.button(key="run_agent").click().run()
        self.assertFalse(self.at.exception)
        self.assertTrue(any("暂停定价" in md.value for md in self.at.markdown))

    def test_deepseek_flash_default_and_explicit_flagship_selection(self):
        with patch.dict(os.environ, {
            "BOND_MODEL_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "unit-test-credential",
            "DEEPSEEK_MODEL": "deepseek-flash",
        }), patch("bond_agent.model.build_opener") as opener:
            self.set_case(1)
            self.at.selectbox(key="mode").set_value("llm").run()
            selector = self.at.selectbox(key="research_model")
            self.assertEqual(selector.value, "deepseek-flash")
            self.assertIn("deepseek-v4-pro", selector.options)
            self.assertEqual(self.at.selectbox(key="research_reasoning").value, "disabled")
            selector.set_value("deepseek-v4-pro").run()
            self.at.selectbox(key="research_reasoning").set_value("high").run()
            self.assertTrue(any("deepseek-v4-pro" in caption.value for caption in self.at.caption))
            self.assertTrue(self.at.button(key="run_agent").proto.disabled)
            opener.return_value.open.assert_not_called()
