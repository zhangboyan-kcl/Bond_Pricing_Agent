"""Financial views backed by the same Python tool results as the Agent."""

import altair as alt
import pandas as pd
import streamlit as st

from bond_agent.knowledge import import_case
from bond_pricing.backtest import validate_outcomes
from bond_pricing.demo import ROOT
from bond_pricing.research import ResearchCase
from bond_pricing.verification import post_issue_verification

from .references import repository_document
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
        links = {"来源": st.column_config.LinkColumn("来源", display_text="查看披露")} if "来源" in rows[0] else None
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", column_config=links)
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
    if "window_count" in summary:
        st.caption(f'估值窗口内 {summary["window_count"]} 条已定界记录 · 同主体 {summary["same_issuer_window_count"]} 只'
                   f' · 同主体窗口内已披露规模 {summary["same_issuer_window_size"]:,.2f} 亿元')
    for unit, amount in summary["issue_amount_totals_by_unit"].items():
        st.write(f"已披露发行规模合计　{fmt(amount, ' ' + unit, 2)}")
    rows = summary["rows"]
    left, right = st.columns(2)
    with left:
        hist(rows, "issue_yield_pct", "发行利率（%）")
        distribution(summary["rating_distribution"], "主体评级")
    with right:
        hist(rows, "spread_bp", "发行利差（BP）", MARK)
        distribution(summary["tenor_distribution"], "披露期限" if "window_count" in summary else "期限（年）")
    st.subheader("历史发行明细")
    table([{
        "债券": r.get("display_name", r["bond_id"]), "发行日": r["issue_date"], "主体评级": r["subject_rating"],
        "披露期限": r.get("term_label", r.get("term_years")),
        "发行规模": fmt(r["issue_amount"], " " + (r["amount_unit"] or ""), 2),
        "利率（%）": r["issue_yield_pct"], "利差（BP）": r["spread_bp"],
        **({"窗口内": r["in_window"], "来源": r["evidence"][0]["source"]} if "in_window" in r else {}),
    } for r in rows])
    st.subheader("可比券筛选及权重")
    table([{
        "债券": r.get("display_name", r["bond_id"]), "状态": "入选" if r["selected"] else "排除",
        "原因": "、".join(r["reasons"]), "相似度": r["similarity"], "权重": f'{r["weight"]:.2%}',
        "发行利差（BP）": r["issue_spread_bp"],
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
    if comparison := credit.get("financial_comparison"):
        table([{
            "主体": row["issuer"], "报告期末": row["period_end"],
            "营业收入（亿元）": (row["revenue"]["value"] / 100) if row["revenue"] else None,
            "归母净利润（亿元）": (row["net_income"]["value"] / 100) if row["net_income"] else None,
            "资产负债率": fmt(row["debt_to_assets_pct"], "%", 2),
            "经营净现金流（亿元）": safe_yi(row["operating_cash_flow"]),
            "来源": row["evidence"]["source"],
        } for row in comparison])
        order = credit["comparison_order"]["debt_ratio_low_to_high"]
        if order:
            st.caption("资产负债率由低至高　" + " → ".join(order))
        document("同行报表字段与证据", comparison)
    else:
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
    if isinstance(engine, ResearchCase):
        research_credit_context(engine.research_evidence)
        st.subheader("增信和条款")
        if engine.engine is None:
            st.warning("票息类型、含权及增信条款待复核。")
            document("目标事前条款与来源", engine.bond_info())
            return
        engine = engine.engine
    else:
        st.subheader("增信和条款")
    terms = engine.terms
    if not terms["target_enhancements"]:
        st.caption("当前输入未列增信措施。")
    document("增信条款差异与调整依据", terms)


def safe_yi(value):
    return None if value is None else value / 100


def research_credit_context(context):
    st.subheader("信用观察与补证")
    table([{
        "观察": row["finding"], "复核": row.get("review"),
        "来源": row["evidence"][0]["source"] if row["evidence"] else None,
    } for row in context["credit_context"]])
    if items := context.get("supplemental_credit"):
        table([{
            "资料": row["item"], "报告期末": row["evidence"]["period_end"],
            "披露余额（亿元）": safe_yi(row["value_cny_mn"]), "口径": row["scope"], "复核": row["review"],
            "来源": row["evidence"]["source"],
        } for row in items])
    if history := context.get("historical_stress"):
        st.markdown("**历史现金流情景**")
        st.caption(history["scope"])
        table([{
            "情景": row["scenario"], "经营净现金流折减": fmt(row["ocf_drop_pct"], "%", 0),
            "扣历史资本支出后（亿元）": safe_yi(row["cash_after_capex_cny_mn"]),
            "来源": history["evidence"]["source"],
        } for row in history["rows"]])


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
    if isinstance(engine, ResearchCase):
        research_pricing_page(engine)
        return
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


def research_pricing_page(research):
    state = research.valuation()
    if state["state"] == "formal":
        pricing_page(research.engine)
        return
    if state["state"] == "paused":
        st.subheader("暂停定价")
        st.caption(f'合格可比券 {research.selection["selected_count"]} 只 · 模型至少需要 {research.selection["required_count"]} 只')
        for note in state["review_items"]:
            st.warning(note)
        document("已验证的发行前条款", research.bond_info())
        return

    priced = research.conditional()
    a, b = st.columns((1, 2))
    a.metric("条件性估值中枢", fmt(priced["fair_yield_pct"], "%", 8))
    b.metric("参考区间 · 样本离散", "–".join(fmt(value, "%", 8) for value in priced["range_pct"]))
    st.warning("正式定价闸门仍在拦截。条件估值用于研究比较，申购阈值仍待复核。")
    st.subheader("定价分解")
    st.code(priced["formula"], language=None)
    table([
        {"成分": "估值日国债基准（%）", "数值": fmt(priced["benchmark_pct"], "%", 4)},
        {"成分": "可比加权发行利差（BP）", "数值": fmt(priced["weighted_issue_spread_bp"], " BP", 4)},
        {"成分": "市场利差代理调整（BP）", "数值": fmt(priced["weighted_proxy_market_adjustment_bp"], " BP", 4)},
        {"成分": "信用差异情景假设（BP）", "数值": fmt(priced["assumed_credit_adjustment_bp"], " BP", 2)},
        {"成分": "条款差异（BP）", "数值": fmt(priced["matching_structure_adjustment_bp"], " BP", 2)},
    ])
    st.caption(priced["proxy_series"])
    table([{
        "可比券代码": row["bond_id"], "发行日": row["issue_date"], "权重": f'{row["weight"]:.2%}',
        "发行利差（BP）": round(row["issue_spread_bp"], 4), "代理变化（BP）": round(row["market_proxy_change_bp"], 4),
        "对齐后利差（BP）": round(row["aligned_spread_bp"], 4), "来源": row["evidence"]["source"],
    } for row in priced["selected"]])
    st.subheader("基准曲线")
    plot_curve(priced["baseline"])
    document("精确基准节点及出处", priced["baseline"])

    st.subheader("敏感性分析")
    st.metric("市场利差变化取零", fmt(priced["flat_market_sensitivity_pct"], "%", 8))
    shock = st.number_input("额外信用利差（BP）", value=5.0, min_value=-1000.0, max_value=1000.0, step=1.0, key="condition_shock")
    scenario = research.sensitivity(shock)
    st.metric("条件情景中枢", fmt(scenario["scenario_yield_pct"], "%", 8))
    st.caption("情景参考区间　" + "–".join(fmt(value, "%", 8) for value in scenario["scenario_range_pct"]))
    table([{"信用利差变化（BP）": int(delta), "条件估计": fmt(value, "%", 8)}
           for delta, value in priced["credit_sensitivity_pct"].items()])
    with st.expander("假设、适用范围和正式定价拦截原因"):
        for note in [*priced["assumptions"], *priced["limitations"], *state["review_items"]]:
            st.write(note)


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
    if isinstance(engine, ResearchCase):
        st.caption("此处的簿记区间为发行前披露。现有资料不足以确认可执行询价、申购收益率门槛及准入。")
    st.caption("系统仅支持研究和人工复核。")
    document("簿记及审批明细", decision)


def research_verification(research):
    if not st.checkbox("读取独立的事后发行结果", key=f"result_{research.key}"):
        st.caption("验证前保留事前证据边界。打开后在本页独立读取发行完成数据。")
        return
    result = post_issue_verification(research)
    comparison = result["comparison"]
    if comparison is None:
        st.metric("实际发行利率", fmt(result["actual_yield_pct"], "%", 2))
        st.info("估值日暂停定价，缺少可比较的事前中枢。")
    else:
        a, b, c = st.columns(3)
        a.metric("冻结条件中枢", fmt(comparison["conditional_yield_pct"], "%", 8))
        b.metric("实际发行利率", fmt(result["actual_yield_pct"], "%", 2))
        c.metric("绝对误差", fmt(comparison["absolute_error_bp"], " BP", 5))
        st.caption("历史回溯 · 单券误差按实际减估计计算。")
        table([
            {"事后分解": "实际减条件中枢（BP）", "数值": comparison["actual_minus_estimate_bp"]},
            {"事后分解": "市场变化取零情景（%）", "数值": comparison["zero_market_adjustment_yield_pct"]},
            {"事后分解": "实际减市场变化取零情景（BP）", "数值": comparison["actual_minus_zero_market_bp"]},
            {"事后分解": "日终国债基准对齐后误差（BP）", "数值": comparison["benchmark_aligned_error_bp"]},
            {"事后分解": "年票息差（人民币元）", "数值": comparison["annual_coupon_difference_cny"]},
        ])
    st.caption(f'发行日 {result["issued_on"]} · 公告披露 {result["evidence"]["published_on"]}')
    st.link_button("查看实际发行披露", result["evidence"]["source"])
    document("事后数据、冻结版本及披露日期", result)


def verification_page(engine, *, allow_upload=True):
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
    curated = isinstance(engine, ResearchCase)
    if curated:
        st.subheader("真实发行验证")
        research_verification(engine)
    if allow_upload:
        st.subheader("自备历史样本验证" if curated else "历史发行定价验证")
        uploaded = st.file_uploader("事后发行结果 JSON", type=["json"], key="outcomes_upload")
        if uploaded:
            payload = import_case(uploaded.getvalue())
            validated = validate_outcomes(payload.get("outcomes"), payload.get("evaluation_date"), payload.get("data_type"))
            st.caption("数据类别 " + ("模拟" if validated["data_type"] == "simulated" else "用户提供的真实资料"))
        else:
            validated = None if curated else validate_outcomes([], engine.as_of.isoformat(), engine.data_type)
        if validated is not None:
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
            st.markdown(repository_document(path))
