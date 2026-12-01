"""Financial views backed by the same Python tool results as the Agent."""
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from bond_agent.knowledge import import_case
from bond_pricing.backtest import validate_outcomes
from bond_pricing.demo import ROOT
from bond_pricing.schema import InputError

NAVY = "#173f6b"
MARK = "#807047"
STATUS = {
    "pending_review": "待人工复核", "eligible_for_human_review": "可进入人工申购复核",
    "reference": "参考估值", "blocked": "已拦截", "ok": "已执行", "error": "异常",
    "quarantined": "结果隔离", "completed": "完成", "review": "待复核", "partial": "部分完成", "failed": "失败",
}
METRICS = {
    "debt_to_assets_pct": ("资产负债率", "%"),
    "net_debt_to_ebitda": ("净债务 / EBITDA", " 倍"),
    "interest_coverage": ("利息保障倍数", " 倍"),
    "short_debt_cash_coverage": ("短债现金覆盖率", " 倍"),
    "operating_cf_debt_coverage": ("经营现金流覆盖率", " 倍"),
}


def fmt(value, unit="", places=4):
    return "待补充" if value is None else f"{value:,.{places}f}{unit}"


def table(rows):
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.caption("当前案例无可展示记录。")


def document(label, value):
    with st.expander(label):
        st.json(value, expanded=False)


def hist(records, field, label, color=NAVY):
    values = pd.DataFrame({label: [row[field] for row in records if row[field] is not None]})
    if values.empty:
        st.caption(f"缺少可用的{label}。")
        return
    chart = alt.Chart(values).mark_bar(color=color).encode(
        x=alt.X(label, type="quantitative", bin=alt.Bin(maxbins=14), title=label),
        y=alt.Y("count()", title="发行只数"),
        tooltip=[alt.Tooltip("count()", title="发行只数")],
    ).properties(height=180)
    st.altair_chart(chart, width="stretch")


def distribution(values, label):
    data = pd.DataFrame([{label: name, "只数": count} for name, count in values.items()])
    if data.empty:
        st.caption(f"缺少{label}分布。")
        return
    chart = alt.Chart(data).mark_bar(color=NAVY).encode(
        y=alt.Y(label, type="nominal", sort="-x"), x="只数:Q", tooltip=[f"{label}:N", "只数:Q"],
    ).properties(height=160)
    st.altair_chart(chart, width="stretch")


def industry_page(engine):
    summary, selection = engine.industry(), engine.selection
    a, b, c = st.columns(3)
    a.metric("本地发行样本", f'{summary["count"]} 只')
    b.metric("定价可比样本", f'{selection["selected_count"]} 只')
    c.metric("发行规模缺失", f'{summary["issue_amount_missing_count"]} 只')
    st.caption(summary["sample_scope"])
    for unit, amount in summary["issue_amount_totals_by_unit"].items():
        st.write(f"已披露发行规模合计　{fmt(amount, ' ' + unit, 2)}")
    rows = summary["rows"]
    left, right = st.columns(2)
    with left:
        hist(rows, "issue_yield_pct", "发行利率（%）")
        distribution(summary["rating_distribution"], "主体评级")
    with right:
        hist(rows, "spread_bp", "发行利差（BP）", MARK)
        distribution(summary["tenor_distribution"], "期限（年）")
    st.subheader("历史发行明细")
    table([{
        "债券": r["bond_id"], "发行日": r["issue_date"], "主体评级": r["subject_rating"], "期限（年）": r["term_years"],
        "发行规模": fmt(r["issue_amount"], " " + (r["amount_unit"] or ""), 2),
        "利率（%）": r["issue_yield_pct"], "利差（BP）": r["spread_bp"],
    } for r in rows])
    st.subheader("可比券筛选及权重")
    table([{
        "债券": r["bond_id"], "状态": "入选" if r["selected"] else "排除", "原因": "、".join(r["reasons"]),
        "相似度": r["similarity"], "权重": r["weight"], "发行利差（BP）": r["issue_spread_bp"],
    } for r in selection["entries"]])
    document("筛选证据及权重构成", selection)


def credit_page(engine):
    credit = engine.profile()
    bond = engine.bond_info()
    st.subheader(bond["issuer"])
    a, b = st.columns(2)
    a.metric("主体评级", bond["subject_rating"])
    b.metric("债项评级", bond["bond_rating"] or "待确认")
    financial = credit["financials"]
    if financial:
        st.caption(f'资料 {financial["evidence"]["source"]} · 报告期 {financial["evidence"]["period_end"] or "未提供"}')
        document("财务输入及原始出处", financial)
    table([{
        "指标": name, "目标主体": fmt(credit["metrics"][key], unit),
        "待核实事项": credit["missing_metrics"].get(key, ""),
    } for key, (name, unit) in METRICS.items()])
    st.subheader("同行业财务横向比较")
    st.caption(credit["comparison_note"])
    table([{
        "主体": row["financials"]["issuer"], "报告期": row["financials"]["evidence"]["period_end"],
        **{name: fmt(row["metrics"][key], unit) for key, (name, unit) in METRICS.items()},
    } for row in credit["peers"]])
    st.subheader("偿债压力测试")
    stress = credit["stress_test"]
    if stress["unit"]:
        st.caption(f'金额单位 {stress["unit"]}')
    table([{
        "情景": {"base": "基准", "moderate": "中度", "severe": "重度"}[row["name"]],
        "经营现金流下降": fmt(row["operating_cash_drop_fraction"] * 100, "%", 0),
        "授信折减": fmt(row["available_credit_drop_fraction"] * 100, "%", 0),
        "可用资金": row["available"], "到期本息": row["due"], "覆盖倍数": row["coverage"], "资金余缺": row["surplus"],
    } for row in stress["scenarios"]])
    if stress["missing"]:
        st.warning("待补齐 " + "、".join(stress["missing"]))
    st.subheader("增信和条款")
    terms = engine.terms
    if not terms["target_enhancements"]:
        st.caption("当前输入未列增信措施。")
    document("增信条款差异与调整依据", terms)


def plot_curve(quote):
    values = pd.DataFrame(quote["curve"])
    dots = alt.Chart(values).mark_line(point=True, color=NAVY).encode(
        x=alt.X("term_years:Q", title="期限（年）"), y=alt.Y("yield_pct:Q", title="基准收益率（%）", scale=alt.Scale(zero=False)),
        tooltip=["term_years:Q", "yield_pct:Q"],
    )
    target = pd.DataFrame([{"term_years": quote["term_years"], "yield_pct": quote["yield_pct"]}])
    marker = alt.Chart(target).mark_point(shape="diamond", size=135, color=MARK, filled=True).encode(
        x="term_years:Q", y="yield_pct:Q", tooltip=["term_years:Q", "yield_pct:Q"],
    )
    st.altair_chart((dots + marker).properties(height=220), width="stretch")


def pricing_page(engine):
    priced = engine.pricing
    a, b = st.columns((1, 2))
    a.metric("合理发行利率", fmt(priced["fair_yield_pct"], "%", 8))
    b.metric(priced["range_kind"], " – ".join(fmt(v, "%", 8) for v in priced["range_pct"]) if priced["range_pct"] else "待补充")
    st.subheader("定价公式")
    st.code(priced["formula"], language=None)
    labels = {
        "benchmark_pct": "当前基准（%）", "comparable_spread_bp": "可比加权发行利差（BP）",
        "market_adjustment_bp": "市场变动（BP）", "credit_adjustment_bp": "信用差异（BP）", "terms_adjustment_bp": "条款差异（BP）",
    }
    table([{"成分": labels[key], "原值": value} for key, value in priced["components"].items()])
    st.caption(f'市场对齐后加权利差标准差 {fmt(priced["weighted_stddev_bp"], " BP", 8)} · 区间乘数 {priced["range_multiplier"]:g}')
    for item in priced["review"]:
        st.warning(item)
    st.subheader("基准曲线与插值")
    if quote := priced["benchmark"]:
        plot_curve(quote)
        st.write(f'{quote["series"]} · {quote["date"]} · {"精确节点" if quote["method"] == "exact" else "线性插值"}')
        document("插值节点、比例和原始来源", quote)
    else:
        st.caption("缺少可用基准。")
    document("可比券发行利差", engine.selection)
    document("市场信用利差动态计算或情景依据", priced["market"])
    document("信用资质调整与审批", priced["credit_adjustment"])
    document("增信条款调整与审批", priced["terms_adjustment"])
    if priced["fair_yield_pct"] is not None:
        st.subheader("信用利差变化敏感性")
        shock = st.number_input("信用利差扰动（BP）", value=10.0, min_value=-1000.0, max_value=1000.0, step=1.0, key="shock")
        scenario = engine.sensitivity(shock)
        st.metric("情景发行利率", fmt(scenario["scenario_yield_pct"], "%", 8))
        st.caption(scenario["scenario"])
        table([{
            "基准估值": fmt(scenario["base_yield_pct"], "%", 8),
            "情景区间": " – ".join(fmt(v, "%", 8) for v in scenario["scenario_range_pct"]),
        }])


def subscription_page(engine):
    decision = engine.subscription
    st.subheader(STATUS[decision["status"]])
    a, b, c = st.columns(3)
    a.metric("模型中枢", fmt(decision["model_yield_pct"], "%", 8))
    b.metric("最低可接受收益率参考", fmt(decision["reference_min_yield_pct"], "%", 8))
    c.metric("当前询价", fmt(decision["quote_pct"], "%"))
    flags = {None: "待核实", True: "符合", False: "未符合"}
    table([
        {"申购条件": "簿记区间（%）", "结果": " – ".join(fmt(v, "%") for v in decision["book_range_pct"]) if decision["book_range_pct"] else "待补充"},
        {"申购条件": "询价在簿记区间内", "结果": flags[decision["within_book"]]},
        {"申购条件": "询价达到最低参考收益率", "结果": flags[decision["meets_reference_yield"]]},
        {"申购条件": "询价相对模型中枢", "结果": fmt(decision["quote_gap_bp"], " BP")},
    ])
    st.subheader("风险和人工复核")
    for note in decision["review_items"]:
        st.warning(note)
    st.caption("系统仅支持研究和人工复核。")
    document("簿记及审批明细", decision)


def verification_page(engine):
    from bond_pricing import PricingEngine
    from bond_pricing.demo import original_case

    original = import_case((ROOT / "demo_result.json").read_bytes())
    rebuilt = PricingEngine(original_case()).pricing
    historical = 2.26035
    table([
        {"版本": "原始原型", "模拟中枢（%）": original["fair_yield_pct"], "来源": "原始脚本回归"},
        {"版本": "历史 V2.0", "模拟中枢（%）": historical, "来源": "历史验收记录"},
        {"版本": "重建 V2.0", "模拟中枢（%）": rebuilt["fair_yield_pct"], "来源": "原附件衍生案例重算"},
    ])
    st.caption(f'重建与历史 V2.0 的差值 {(rebuilt["fair_yield_pct"] - historical) * 100:+.5f} BP。实际测试见下方重建记录。')
    st.subheader("历史发行定价验证")
    uploaded = st.file_uploader("事后发行结果 JSON", type=["json"], key="outcomes_upload")
    if uploaded:
        payload = import_case(uploaded.getvalue())
        validated = validate_outcomes(payload.get("outcomes"), payload.get("evaluation_date"), payload.get("data_type"))
        st.caption("数据类别 " + ("模拟" if validated["data_type"] == "simulated" else "用户提供的真实资料"))
    else:
        validated = validate_outcomes([], engine.as_of.isoformat(), engine.data_type)
    a, b, c = st.columns(3)
    a.metric("验证样本", validated["sample_size"])
    b.metric("MAE", fmt(validated["mae_bp"], " BP"))
    c.metric("RMSE", fmt(validated["rmse_bp"], " BP"))
    document("事后误差与证据", validated)
    for label, path in (
        ("业务 SOP", "AGENTS.md"), ("Agent 工作流", "docs/工具调用流程.md"),
        ("技术架构", "docs/Agent技术架构.md"), ("金融模型说明与局限性", "docs/金融模型说明.md"),
        ("重建记录与测试", "docs/重建记录.md"),
    ):
        with st.expander(label):
            st.markdown((ROOT / Path(path)).read_text(encoding="utf-8"))
