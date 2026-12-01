"""Render tool results directly, checking cross-tool numerical consistency."""
from math import fsum, isclose
from urllib.parse import urlsplit

from bond_pricing.comparables import market_aligned_deviation
from bond_pricing.schema import bp_to_pct, yield_difference_bp

from .planner import scenario_delta_missing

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


def unresolved_scope(query, target, events):
    known = {field: {getattr(target, field).casefold()} for field in ("bond_id", "issuer", "industry")}
    for event in events:
        for field, values in known.items():
            if isinstance(value := event["result"].get(field), str):
                values.add(value.casefold())

    task = query.casefold()
    unrecognized = {}
    for field, values in known.items():
        remaining = task
        for name in sorted(values, key=len, reverse=True):
            remaining = remaining.replace(name, "")
        unrecognized[field] = remaining

    for event in events:
        arguments = event["arguments"]
        if event["result"].get("error", {}).get("type") != "invalid_input" or not isinstance(arguments, dict):
            continue
        # A model-invented argument cannot make the user's requested scope ambiguous.
        for field, remaining in unrecognized.items():
            if isinstance(value := arguments.get(field), str) and value.strip() and value.strip().casefold() in remaining:
                return True
    return False


def has_source_gap(outputs):
    if any(result.get("missing") or result.get("missing_metrics") for result in outputs.values()):
        return True
    if (selection := outputs.get("comparable_bonds")) and not selection["eligible"]:
        return True
    if (industry := outputs.get("industry_issuance")) and (
        not industry["count"] or industry["issue_amount_missing_count"]
    ):
        return True
    if (terms := outputs.get("terms_analysis")) and terms["adjustment"]["bp"] is None:
        return True
    if (pricing := outputs.get("issue_pricing")) and (
        pricing["benchmark"] is None or any(
            pricing[key]["status"] in {"missing", "unapproved", "scenario"}
            for key in ("credit_adjustment", "terms_adjustment", "market")
        )
    ):
        return True
    if (subscription := outputs.get("subscription_review")) and (
        not all(subscription["reviews"].values()) or not subscription["quote_evidence"]
    ):
        return True
    if (search := outputs.get("search_knowledge")) and not search["hits"]:
        return True
    return False


def verified_missing(proposed, query, target, shifts, outputs, events):
    verified = {
        "scope": "scope" in proposed and unresolved_scope(query, target, events),
        "delta_bp": "delta_bp" in proposed and scenario_delta_missing(query, shifts),
        "source": "source" in proposed and has_source_gap(outputs),
    }
    return [label for label in proposed if verified[label]]


def check_pricing(outputs, events):
    price = outputs.get("issue_pricing")
    if not price:
        return
    subscription = outputs.get("subscription_review")
    if price["fair_yield_pct"] is None:
        if subscription and (
            subscription["model_yield_pct"] is not None or subscription["reference_min_yield_pct"] is not None
            or subscription["status"] != "pending_review"
        ):
            raise ValueError("缺少有效估值时申购结论不一致")
        return

    price_call = next((i for i in range(len(events) - 1, -1, -1)
                       if events[i]["tool"] == "issue_pricing" and events[i]["status"] == "ok"), None)
    if price_call is None:
        raise ValueError("缺少定价工具记录")
    target = events[price_call]["arguments"]
    quote = next((e["result"] for e in reversed(events[:price_call]) if e["tool"] == "benchmark_curve"
                  and e["status"] == "ok" and e["arguments"] == target), None)
    if quote is None or any(quote[key] != price["benchmark"][key] for key in ("date", "term_years", "market", "series")):
        raise ValueError("定价使用的基准口径与目标曲线工具不一致")

    c = price["components"]
    fair = c["benchmark_pct"] + bp_to_pct(fsum(value for key, value in c.items() if key != "benchmark_pct"))
    half = bp_to_pct(price["range_multiplier"] * price["weighted_stddev_bp"])
    comparable, market = outputs["comparable_bonds"], outputs["market_change"]
    pairs = [
        (fair, price["fair_yield_pct"]),
        (comparable["weighted_spread_bp"], c["comparable_spread_bp"]),
        (market_aligned_deviation(comparable, market), price["weighted_stddev_bp"]),
        (quote["yield_pct"], c["benchmark_pct"]),
        (price["benchmark"]["yield_pct"], c["benchmark_pct"]),
        (market["bp"], c["market_adjustment_bp"]),
        (price["credit_adjustment"]["bp"], c["credit_adjustment_bp"]),
        (outputs["terms_analysis"]["adjustment"]["bp"], c["terms_adjustment_bp"]),
    ]
    pairs.extend(zip(price["range_pct"], (fair - half, fair + half), strict=True))
    if subscription:
        floor, inquiry = subscription["internal_floor_pct"], subscription["quote_pct"]
        minimum = max(fair, floor) if floor is not None else fair
        gap = yield_difference_bp(inquiry, fair) if inquiry is not None else None
        pairs.extend(((subscription["model_yield_pct"], fair), (subscription["reference_min_yield_pct"], minimum),
                      (subscription["quote_gap_bp"], gap)))
    for event in events:
        if event["tool"] == "pricing_sensitivity" and event["status"] == "ok":
            shock = event["arguments"]["delta_bp"]
            scenario, shift = event["result"], bp_to_pct(shock)
            pairs.extend(((scenario["delta_bp"], shock), (scenario["base_yield_pct"], fair),
                          (scenario["scenario_yield_pct"], fair + shift)))
            pairs.extend(zip(scenario["scenario_range_pct"], (fair - half + shift, fair + half + shift), strict=True))
    if any(
        not (left is None and right is None)
        and (left is None or right is None or not isclose(left, right, rel_tol=0, abs_tol=1e-10))
        for left, right in pairs
    ):
        raise ValueError("定价工具结果一致性校验失败")


def esc(value):
    text = str(value)
    for char in "\\`*_|[]<>":
        text = text.replace(char, "\\" + char)
    return text.replace("\r", " ").replace("\n", " ")


def fmt(value, unit="", places=8):
    return "缺失" if value is None else f"{value:.{places}f}{unit}"


def research_sources(citations, limit=3):
    links = {}
    for item in citations:
        url = item["source"]
        if urlsplit(url).scheme == "https" and url not in links:
            links[url] = f'[证据 {len(links) + 1}](<{url}>)'
            if len(links) >= limit:
                break
    return " · ".join(links.values())


def report(outcome):
    outputs = outcome["outputs"]
    label = {"offline": "离线金融工作流演示", "mock": "Mock 自动化响应", "llm": "LLM Agent"}[outcome["mode"]]
    category = "模拟" if outcome["data_type"] == "simulated" else "用户提供的真实资料"
    if "case_label" in outcome:
        category = "公开真实资料 · 历史回溯的事前证据"
    sections = [
        "# 科创债一级发行研究", "",
        f"- 执行模式 {label}", f"- 数据类别 {category}",
        f'- 估值日 {outcome["as_of"]}', f'- 运行状态 {outcome["status"]}',
    ]
    if valuation := outcome.get("valuation"):
        sections.append(f'- 估值状态 {valuation["label"]} · 正式闸门 {"已拦截" if valuation["formal_gate"] == "blocked" else "可计算"}')

    def part(title):
        sections.extend(("", f"## {title}", ""))

    if outcome.get("error"):
        sections.append(f'- 运行异常 {esc(outcome["error"])}')
    for theme in outcome["interpretation"]["focus"]:
        sections.append(f"- {FOCUS[theme]}")
    for item in outcome["interpretation"]["missing"]:
        sections.append(f"- {MISSING[item]}")

    if analysis := outcome["interpretation"].get("analysis"):
        part(f'{outcome["provider"]} · {outcome["model"]} 生成的研究分析')
        for item in analysis:
            sections.extend((
                f'### {item["title"]}', "",
                f'{esc(item["text"])} {research_sources(item["sources"])}'.rstrip(), "",
                "工具依据 " + "、".join(f"`{tool}`" for tool in item["tools"]), "",
            ))
            if item.get("withheld"):
                sections.extend((item["withheld"], ""))
        sections.append("下文数值由 Python 计算，估值与申购状态由确定性规则返回。")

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
        if "window_count" in industry:
            sections.append(f'- 窗口内已知 {industry["window_count"]} 只，同主体 {industry["same_issuer_window_count"]} 只')
            sections.append(f'- {esc(industry["sample_scope"])}')
    if comparable := outputs.get("comparable_bonds"):
        part("可比券筛选与权重")
        sections.extend(("| 债券 | 状态与原因 | 相似度 | 权重 | 发行利差 BP |", "| --- | --- | ---: | ---: | ---: |"))
        for row in comparable["entries"]:
            reason = ("入选 · " if row["selected"] else "排除 · ") + "、".join(row["reasons"])
            sections.append(f'| {esc(row.get("display_name", row["bond_id"]))} | {esc(reason)} | {fmt(row["similarity"])} | {fmt(row["weight"])} | {fmt(row["issue_spread_bp"])} |')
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
        if comparison := credit.get("financial_comparison"):
            sections.extend(("", "| 主体 | 期末 | 营业收入（亿元） | 归母净利润（亿元） | 资产负债率 | 经营净现金流（亿元） |",
                             "| --- | --- | ---: | ---: | ---: | ---: |"))
            for row in comparison:
                values = [
                    (row["revenue"] or {}).get("value"), (row["net_income"] or {}).get("value"),
                    row["operating_cash_flow"],
                ]
                revenue, income, ocf = (fmt(value / 100 if value is not None else None, places=2) for value in values)
                sections.append(f'| {esc(row["issuer"])} | {row["period_end"]} | {revenue} | {income} | {fmt(row["debt_to_assets_pct"], "%", 2)} | {ocf} |')
            sections.extend(("", esc(credit["comparison_note"])))
            order = credit.get("comparison_order", {}).get("debt_ratio_low_to_high", [])
            if order:
                sections.append("- 资产负债率由低至高 " + " → ".join(esc(issuer) for issuer in order))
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
        if price["fair_yield_pct"] is None:
            sections.append("- 正式估值未形成")
        else:
            sections.append(f'- 合理发行利率 {fmt(price["fair_yield_pct"], "%")}')
        if price["range_pct"] is not None:
            sections.append(f'- {price["range_kind"]} {" – ".join(fmt(value, "%") for value in price["range_pct"])}')
            sections.append(f'- 市场对齐后加权利差标准差 {fmt(price["weighted_stddev_bp"], " BP")}，区间乘数 {fmt(price["range_multiplier"], places=2)}')
        for note in price["review"]:
            sections.append(f"- {esc(note)}")
    if conditional := outputs.get("conditional_pricing"):
        part("条件性估值 · Python 复算")
        sections.extend((
            f'- 条件性估值中枢 {fmt(conditional["fair_yield_pct"], "%")}',
            f'- 参考区间 {"–".join(fmt(value, "%") for value in conditional["range_pct"])}',
            f'- 目标国债基准 {fmt(conditional["benchmark_pct"], "%")}',
            f'- 可比加权发行利差 {fmt(conditional["weighted_issue_spread_bp"], " BP")}',
            f'- {conditional["proxy_series"]}利差变动 {fmt(conditional["weighted_proxy_market_adjustment_bp"], " BP")}',
            f'- 零市场调整情景 {fmt(conditional["flat_market_sensitivity_pct"], "%")}',
        ))
        for note in conditional["assumptions"] + conditional["limitations"]:
            sections.append(f"- {esc(note)}")
        sections.extend(("", "| 额外信用利差（BP） | 条件收益率 |", "| ---: | ---: |"))
        for delta, value in conditional["credit_sensitivity_pct"].items():
            sections.append(f"| {delta} | {fmt(value, '%')} |")
    if status := outputs.get("valuation_status"):
        part("确定性定价状态")
        sections.append(f'- {status["label"]}')
        for note in status["review_items"]:
            sections.append(f"- {esc(note)}")
    if context := outputs.get("research_evidence"):
        part("信用与偿债证据")
        for row in context["credit_context"]:
            sections.append(f'- {esc(row["finding"])} {research_sources(row["evidence"])}')
        for row in context.get("supplemental_credit", []):
            value = row["value_cny_mn"]
            display = f' {fmt(value / 100, " 亿元", 2)}' if value is not None else ""
            sections.append(f'- {esc(row["item"])}{display} · {esc(row["scope"])}。{esc(row["review"])}')
        if historical := context.get("historical_stress"):
            sections.append(f'- {historical["scope"]} ' + "、".join(
                f'{row["scenario"]} {fmt(row["cash_after_capex_cny_mn"] / 100, " 亿元", 2)}'
                for row in historical["rows"]
            ))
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
