"""Render tool results directly, checking cross-tool numerical consistency."""
from math import fsum, isclose

from bond_pricing.schema import bp_to_pct

FOCUS = {
    "evidence": "证据。核对所列日期、报告期和来源。",
    "market": "市场。所列信用利差变动与基准变动分别计算。",
    "credit": "信用。财务指标与调整审批分别展示。",
    "risk": "复核。结合准入、偿债和簿记逐项审阅。",
}
MISSING = {
    "scope": "请确认目标债券、主体或行业范围。",
    "delta_bp": "请提供利差情景的变动幅度（BP）。",
    "source": "请补充估值日可用的来源与审批资料。",
}


def check_pricing(outputs):
    price = outputs.get("issue_pricing")
    if not price or price["fair_yield_pct"] is None:
        return
    c = price["components"]
    fair = c["benchmark_pct"] + bp_to_pct(fsum(value for key, value in c.items() if key != "benchmark_pct"))
    half = bp_to_pct(price["range_multiplier"] * price["weighted_stddev_bp"])
    pairs = [
        (fair, price["fair_yield_pct"]),
        (fair - half, price["range_pct"][0]),
        (fair + half, price["range_pct"][1]),
        (outputs["comparable_bonds"]["weighted_spread_bp"], c["comparable_spread_bp"]),
        (price["benchmark"]["yield_pct"], c["benchmark_pct"]),
        (outputs["market_change"]["bp"], c["market_adjustment_bp"]),
        (outputs["terms_analysis"]["adjustment"]["bp"], c["terms_adjustment_bp"]),
    ]
    if "subscription_review" in outputs:
        pairs.append((outputs["subscription_review"]["model_yield_pct"], fair))
    if any(left is None or right is None or not isclose(left, right, rel_tol=0, abs_tol=1e-10) for left, right in pairs):
        raise ValueError("定价工具结果一致性校验失败")


def esc(value):
    text = str(value)
    for char in "\\`*_|[]<>":
        text = text.replace(char, "\\" + char)
    return text.replace("\r", " ").replace("\n", " ")


def fmt(value, unit="", places=8):
    return "缺失" if value is None else f"{value:.{places}f}{unit}"


def report(outcome):
    outputs = outcome["outputs"]
    label = {"offline": "离线金融工作流演示", "mock": "Mock 自动化响应", "llm": "LLM Agent"}[outcome["mode"]]
    sections = [
        "# 科创债一级发行研究", "",
        f"- 执行模式 {label}", f'- 数据类别 {"模拟" if outcome["data_type"] == "simulated" else "用户提供的真实资料"}',
        f'- 估值日 {outcome["as_of"]}', f'- 运行状态 {outcome["status"]}',
    ]

    def part(title):
        sections.extend(("", f"## {title}", ""))

    if outcome.get("error"):
        sections.append(f'- 运行异常 {esc(outcome["error"])}')
    for theme in outcome["interpretation"]["focus"]:
        sections.append(f"- {FOCUS[theme]}")
    for item in outcome["interpretation"]["missing"]:
        sections.append(f"- {MISSING[item]}")

    if bond := outputs.get("bond_info"):
        part("债券基本信息")
        sections.extend((
            f'- {esc(bond["bond_id"])} · {esc(bond["issuer"])} · {esc(bond["industry"])}',
            f'- {esc(bond["market"])} / {esc(bond["bond_type"])} · {fmt(bond["term_years"], " 年", 2)} · 计划发行 {bond["issue_date"]}',
            f'- 主体 / 债项评级 {esc(bond["subject_rating"])} / {esc(bond["bond_rating"] or "待确认")}',
        ))
    if industry := outputs.get("industry_issuance"):
        part("行业发行情况")
        sections.append(f'- {esc(industry["industry"])} · 本地样本 {industry["count"]} 只 · 规模缺失 {industry["issue_amount_missing_count"]} 只')
        for unit, value in industry["issue_amount_totals_by_unit"].items():
            sections.append(f"- 已披露规模 {fmt(value, ' ' + esc(unit), 2)}")
    if comparable := outputs.get("comparable_bonds"):
        part("可比券筛选与权重")
        sections.extend(("| 债券 | 状态与原因 | 相似度 | 权重 | 发行利差 BP |", "| --- | --- | ---: | ---: | ---: |"))
        for row in comparable["entries"]:
            reason = ("入选 · " if row["selected"] else "排除 · ") + "、".join(row["reasons"])
            sections.append(f'| {esc(row["bond_id"])} | {esc(reason)} | {fmt(row["similarity"])} | {fmt(row["weight"])} | {fmt(row["issue_spread_bp"])} |')
    if credit := outputs.get("issuer_credit"):
        part("主体信用及同行比较")
        labels = {
            "debt_to_assets_pct": "资产负债率", "net_debt_to_ebitda": "净债务 / EBITDA",
            "interest_coverage": "利息保障倍数", "short_debt_cash_coverage": "短债现金覆盖率",
            "operating_cf_debt_coverage": "经营现金流覆盖率",
        }
        for key, value in credit["metrics"].items():
            sections.append(f"- {labels[key]} {fmt(value, '%' if key.endswith('_pct') else ' 倍')}")
        sections.append(f'- 同行业财务记录 {len(credit["peers"])} 家')
    if stress := outputs.get("debt_stress"):
        part("偿债压力测试")
        for scenario in stress["scenarios"]:
            sections.append(f'- {scenario["name"]} · 覆盖 {fmt(scenario["coverage"], " 倍")} · 余缺 {fmt(scenario["surplus"])}')
        if stress["missing"]:
            sections.append(f'- 待补齐 {esc("、".join(stress["missing"]))}')
    if terms := outputs.get("terms_analysis"):
        part("增信与条款")
        for item in terms["target_enhancements"]:
            sections.append(f'- {esc(item["kind"])} · {esc(item["provider"])} · {esc(item["details"])}')
        sections.append(f'- 入选券条款差异 {len(terms["differences"])} 项，调整状态 {esc(terms["adjustment"]["status"])}')
    if price := outputs.get("issue_pricing"):
        part("发行估值与计算过程")
        sections.append(esc(price["formula"]))
        labels = {
            "benchmark_pct": ("目标基准", "%"), "comparable_spread_bp": ("可比加权利差", " BP"),
            "market_adjustment_bp": ("市场调整", " BP"), "credit_adjustment_bp": ("信用调整", " BP"),
            "terms_adjustment_bp": ("条款调整", " BP"),
        }
        for key, (label, unit) in labels.items():
            sections.append(f'- {label} {fmt(price["components"][key], unit)}')
        sections.append(f'- 合理发行利率 {fmt(price["fair_yield_pct"], "%")}')
        if price["range_pct"] is not None:
            sections.append(f'- {price["range_kind"]} {" – ".join(fmt(value, "%") for value in price["range_pct"])}')
            sections.append(f'- 加权发行利差标准差 {fmt(price["weighted_stddev_bp"], " BP")}，区间乘数 {fmt(price["range_multiplier"], places=2)}')
        for note in price["review"]:
            sections.append(f"- {esc(note)}")
    if sensitivity := [e["result"] for e in outcome["events"] if e["tool"] == "pricing_sensitivity" and e["status"] == "ok"]:
        part("信用利差敏感性")
        for item in sensitivity:
            sections.append(f'- {fmt(item["delta_bp"], " BP", 2)} → {fmt(item["scenario_yield_pct"], "%")}')
    if subscription := outputs.get("subscription_review"):
        part("簿记及人工复核")
        sections.append(f'- 最低可接受收益率参考 {fmt(subscription["reference_min_yield_pct"], "%")}')
        if subscription["book_range_pct"] is not None:
            sections.append(f'- 簿记区间 {" – ".join(fmt(value, "%") for value in subscription["book_range_pct"])}')
        sections.append(f'- 当前询价 {fmt(subscription["quote_pct"], "%")} · {subscription["status"]}')
        for note in subscription["review_items"]:
            sections.append(f"- {esc(note)}")
    if validation := outputs.get("historical_validation"):
        part("历史样本验证")
        sections.append(f'- 样本 {validation["sample_size"]} · MAE {fmt(validation["mae_bp"], " BP")} · RMSE {fmt(validation["rmse_bp"], " BP")}')
    if knowledge := outputs.get("search_knowledge"):
        part("资料检索")
        sections.append("- 检索方法为本地词项匹配")
        for hit in knowledge["hits"]:
            citation = hit["citation"]
            sections.append(f'- {esc(citation["source"])} · {esc(citation["position"])} · {esc(hit["excerpt"])}')
    errors = [item for item in outcome["events"] if item["exception_reason"]]
    if errors:
        part("执行异常与依赖")
        for item in errors:
            sections.append(f'- {esc(item["tool"])} · {esc(item["exception_reason"])}')
    if outcome["sources"]:
        part("来源与位置")
        for citation in outcome["sources"]:
            published = citation["published_on"] or "发布日期未载"
            period = citation.get("period_end") or "报告期未载"
            sections.append(f'- {esc(citation["source"])} · {esc(citation["position"])} · {published} · {period}')
    return "\n".join(sections) + "\n"
