"""Streamlit entry point for institutional primary bond pricing research."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

import streamlit as st

from bond_agent import Agent, Limits
from bond_agent.knowledge import CSV_SECTIONS, KnowledgeBase, add_csv_rows, import_case
from bond_agent.model import (
    DEEPSEEK_RESEARCH_MODELS, ModelError, PROVIDERS, REASONING_EFFORTS, model_client, selected_provider,
)
from bond_pricing import InputError, PricingEngine
from bond_pricing.demo import original_case
from bond_pricing.research import BUILTIN_LABELS, ResearchCase, valuation_status
from bond_ui.views import STATUS, credit_page, industry_page, pricing_page, subscription_page, verification_page

AGENT_PAGE = "AI Agent 智能研究"
FULL_TASK = "执行完整科创债打新分析"
PAGES = {
    AGENT_PAGE: None, "行业发行分析": industry_page, "主体信用资质分析": credit_page,
    "信用债发行定价": pricing_page, "打新申购分析": subscription_page, "模型验证与项目说明": verification_page,
}
MODES = {
    "offline": "离线金融工作流演示", "llm": "真实 LLM Agent", "mock": "Mock 自动化测试响应",
}
CSS = """
<style>
.block-container { max-width: 1220px; padding-top: 2.4rem; padding-bottom: 3rem; }
[data-testid="stSidebar"] { border-right: 1px solid #d1dce7; }
[data-testid="stMetric"] {
    background-color: white; border: 1px solid #dce5ef;
    border-radius: 9px; padding: 0.7rem 0.9rem;
}
h1 { letter-spacing: -0.025em; }
.workflow-status {
    display: inline-block; margin: 0.2rem 0 0.7rem; padding: 0.28rem 0.62rem;
    border-radius: 6px; font-weight: 650; font-size: 0.84rem; background: #e7f0f7; color: #173f6b;
}
.workflow-status.conditional { background: #f7ecd9; color: #71481c; }
.workflow-status.paused { background: #f3e7e9; color: #752e42; }
</style>
"""


def serialized(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)


def describe_case(engine):
    if isinstance(engine, ResearchCase):
        return f"{engine.label} · 公开真实案例"
    label = "模拟案例" if engine.data_type == "simulated" else "用户提供的真实资料"
    return f"{engine.target.bond_id} · {label}"


def select_case():
    cases = [PricingEngine(original_case()), *(ResearchCase(key) for key in BUILTIN_LABELS)]
    with st.sidebar.expander("导入本地案例与结构化数据"):
        uploads = st.file_uploader("案例 JSON", type=["json"], accept_multiple_files=True, key="case_upload")
        if len(uploads) > 10:
            raise InputError("最多同时加载十个自备案例")
        for item in uploads:
            try:
                cases.append(PricingEngine(import_case(item.getvalue())))
            except InputError as error:
                st.error(f"{item.name}：{error}")
        section = st.selectbox("CSV 追加表", CSV_SECTIONS, key="csv_section")
        extra = st.file_uploader("结构化记录 CSV", type=["csv"], key="case_csv")
        st.caption("CSV 可追加到模拟或自主导入的案例。来源、日期及计量口径随记录提供。")
    selected = st.sidebar.selectbox(
        "目标债券", list(range(len(cases))), format_func=lambda k: describe_case(cases[k]), key="selected_bond",
    )
    engine = cases[selected]
    if extra is not None and not isinstance(engine, ResearchCase):
        engine = PricingEngine(add_csv_rows(engine.case, section, extra.getvalue()))
    return engine


def collect_documents():
    documents = []
    with st.expander("上传研究材料"):
        uploads = st.file_uploader("发行材料、评级报告或财报", type=["txt", "md", "docx", "pdf"],
                                   accept_multiple_files=True, key="research_uploads")
        if len(uploads) > 6:
            raise InputError("每次最多上传六份研究材料")
        for index, item in enumerate(uploads):
            st.write(item.name)
            date_area, period_area = st.columns(2)
            release = date_area.text_input("发布日期（YYYY-MM-DD）", key=f"release_{index}_{item.name}")
            period = period_area.text_input("报告期末（可选）", key=f"period_{index}_{item.name}")
            documents.append((item, release, period))
        if uploads:
            st.caption("未填写发布日期的材料无法用于估值日检索。")
    return documents


def show_agent_result(result):
    st.subheader(STATUS[result["status"]])
    if result["error"]:
        st.error(result["error"])
    a, b, c, d = st.columns(4)
    a.metric("已执行工具", len(result["events"]))
    b.metric("模型交互轮数", result["model_turns"])
    c.metric("实际 API 请求", result["api_requests"])
    d.metric("已报告 Tokens", result["usage"]["total_tokens"] if result["usage"]["total_tokens"] is not None else "—")
    st.caption(MODES[result["mode"]] + (f' · {result["provider"]} · {result["model"]}' if result["provider"] else ""))
    if result["mode"] == "llm":
        usage = result["usage"]
        summary = "未发起请求"
        if result["http_successes"]:
            summary = "服务已响应"
        elif result["http_responses"]:
            summary = "服务返回错误"
        elif result["api_requests"]:
            summary = "未收到 HTTP 响应"
        st.caption(f'连接状态 {summary} · HTTP 响应 {result["http_responses"]} 次（包含错误）')
        inp = usage["prompt_tokens"] if usage["prompt_tokens"] is not None else "—"
        out = usage["completion_tokens"] if usage["completion_tokens"] is not None else "—"
        st.caption(f'已报告输入 {inp} / 输出 {out} Tokens · {usage["reported_rounds"]} 轮有统计 · {usage["unreported_rounds"]} 轮无统计')
        if result["reasoning_effort"] in {"low", "high", "max"}:
            st.caption(f'思考强度 {result["reasoning_effort"]} · {result["reasoning_responses"]} 轮返回思考字段')
        if result["analysis_retries"]:
            st.caption(f'研究正文校验后重新生成 {result["analysis_retries"]} 次')
    with st.expander("工具执行记录", expanded=True):
        if not result["events"]:
            st.caption("本次运行没有工具调用。")
        for idx, event in enumerate(result["events"], 1):
            with st.expander(f'{idx}. {event["tool"]} · {STATUS[event["status"]]}'):
                round_label = f' · 模型第 {event["model_turn"]} 轮' if "model_turn" in event else ""
                date = datetime.fromisoformat(event["timestamp_utc"]).astimezone(timezone(timedelta(hours=8)))
                st.caption(date.isoformat(timespec="seconds") + round_label)
                st.write("输入参数")
                st.json(event["arguments"], expanded=False)
                st.write("输出与数据来源")
                st.json({"result": event["result"], "sources": event["sources"]}, expanded=False)
                if event["exception_reason"]:
                    st.warning(event["exception_reason"])
                if event["human_review"]:
                    st.write(event["human_review"])
    if result.get("case_label") and result["mode"] == "llm" and not result["interpretation"].get("analysis"):
        st.caption("本次无通过校验的大模型分析。下方呈现已核实的工具结果。")
    st.markdown(result["report_md"])
    left, right = st.columns(2)
    left.download_button("导出报告 Markdown", result["report_md"], file_name="bond-research.md", mime="text/markdown",
                         key="report_download", on_click="ignore")
    right.download_button("导出计算与执行明细 JSON", serialized(result), file_name="bond-research.json",
                          mime="application/json", key="details_download", on_click="ignore")


def agent_page(engine):
    research = engine if isinstance(engine, ResearchCase) else None
    if research:
        st.caption("估值日证据 · 研究工具只能访问本案例的事前资料。发行结果在模型验证页独立核对。")
    mode = st.selectbox("Agent 运行模式", list(MODES), format_func=MODES.get, key="mode")
    client = None
    provider = None
    can_run = True
    if mode == "llm":
        try:
            default = selected_provider()
        except ModelError:
            default = "deepseek"
            st.warning("供应商环境配置无效，可在下方明确选择。")
        choices = list(PROVIDERS)
        provider = st.selectbox("模型供应商", choices, index=choices.index(default),
                                format_func=lambda name: PROVIDERS[name].label, key="provider")
        try:
            client = model_client(provider)
            if research and provider == "deepseek":
                options = list(dict.fromkeys((client.model, *DEEPSEEK_RESEARCH_MODELS)))
                model = st.selectbox("DeepSeek 研究模型", options, key="research_model")
                effort = st.selectbox(
                    "DeepSeek 思考强度", REASONING_EFFORTS, index=REASONING_EFFORTS.index(client.reasoning_effort),
                    format_func=lambda value: "关闭" if value == "disabled" else value, key="research_reasoning",
                )
                if (model, effort) != (client.model, client.reasoning_effort):
                    client = model_client(provider, model=model, reasoning_effort=effort)
        except ModelError as error:
            st.caption(f"{PROVIDERS[provider].label} · 服务端未配置凭证或配置无效")
            st.caption(str(error))
        else:
            st.caption(f"{PROVIDERS[provider].label} · {client.model} · 配置可用（本页尚未主动请求）")
        can_run = client is not None and st.checkbox("同意将本次任务及必要工具结果发送至所选服务", key="llm_consent")
    else:
        st.caption("仅执行本地工具，模型 API 请求为 0。")
    task = st.text_area("研究任务", value=FULL_TASK, max_chars=1000, key="task")
    documents = [] if research else collect_documents()
    digest = hashlib.sha256()
    digest.update(serialized(engine.case).encode("utf-8"))
    model_config = (client.model, client.reasoning_effort) if client else None
    file_dates = [(item.name, release, period) for item, release, period in documents]
    digest.update(serialized([mode, provider, model_config, task, file_dates]).encode("utf-8"))
    for item, _, _ in documents:
        digest.update(item.getvalue())
    signature = digest.hexdigest()
    if st.button("运行分析", type="primary", disabled=not can_run, key="run_agent"):
        try:
            library = KnowledgeBase.for_case(engine) if research is None else None
            for item, release, period in documents:
                library.add_document(item.name, item.getvalue(), {
                    "source": item.name, "published_on": release, "period_end": period or None,
                    "position": "用户上传材料", "data_type": engine.data_type,
                })
            limits = Limits.from_env() if mode == "llm" else None
            with st.spinner("正在执行任务"):
                pricer = research.engine if research else engine
                result = Agent(pricer, library, limits, research=research).run(task, mode=mode, client=client)
            st.session_state["analysis"] = (signature, result)
        except (InputError, ModelError) as error:
            st.session_state.pop("analysis", None)
            st.error(str(error))
    last = st.session_state.get("analysis")
    if last is not None and last[0] == signature:
        show_agent_result(last[1])
    if research is not None and research.key == "catl":
        with st.expander("已验收的旗舰思考研究"):
            st.markdown((research.folder / "Agent事前研究报告.md").read_text(encoding="utf-8"))


def main():
    st.set_page_config(page_title="科创债一级市场定价", page_icon="📊", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    st.sidebar.title("科创债定价研究")
    page = st.sidebar.radio("功能页面", list(PAGES), key="page")
    st.title(page)
    try:
        engine = select_case()
        bond = engine.target
        market = "银行间" if bond.market == "interbank" else "交易所"
        st.caption(f"{describe_case(engine)} · 估值截止 {engine.as_of.isoformat()}（北京） · {market} / {bond.bond_type}")
        if isinstance(engine, ResearchCase):
            valuation = engine.valuation()
        else:
            try:
                valuation = valuation_status(engine.pricing)
            except InputError as error:
                valuation = valuation_status({"status": "blocked", "fair_yield_pct": None, "review": [str(error)]})
        label = valuation["label"]
        if engine.data_type == "simulated":
            if valuation["state"] == "formal":
                label = "模拟估值 · 完整定价流程"
            st.info("当前案例使用模拟数据。")
        st.markdown(f'<span class="workflow-status {valuation["state"]}">{label}</span>', unsafe_allow_html=True)
        view = PAGES[page] or agent_page
        view(engine)
    except InputError as error:
        st.error(f"输入待核对：{error}")


if __name__ == "__main__":
    main()
