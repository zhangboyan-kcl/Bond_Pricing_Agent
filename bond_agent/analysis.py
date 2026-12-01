"""Validation of qualitative, tool-attributed research written by the model."""

import re

from .events import redact, sources
from .model import ModelError

TOPICS = {
    "industry": ("发行结构与样本代表性", {"industry_issuance", "comparable_bonds"}),
    "credit": ("主体信用与偿债风险", {"issuer_credit", "debt_stress", "research_evidence"}),
    "market": ("市场代理及估值约束", {"conditional_pricing", "market_change", "valuation_status", "issue_pricing"}),
    "risk": ("复核重点", {"subscription_review", "research_evidence", "valuation_status"}),
}
REQUIRED_TOOLS = {
    "bond_info", "industry_issuance", "comparable_bonds", "issuer_credit", "debt_stress", "research_evidence", "subscription_review",
}
UNSUPPORTED = re.compile(
    r"https?://|[<>`]|\[[^\]]*\]|已(?:获得?批准|获批|获准|通过审批)|(?:可|建议)直接申购|正式估值已通过"
    r"|事后验证(?:显示|确认|证明)|(?:实际|最终)(?:发行)?(?:利率|票息)(?:为|是|达到)",
)
QUANTITATIVE = re.compile(
    r"\d|[%％]|(?:[零〇一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾佰仟点．]+)"
    r"(?:个基点|个样本|个百分点|百分比|亿元|万元|元|年|月|日|只|次|期|成|倍|笔|家|天|基点|BP)"
    r"|百分之|半数|过半|翻番"
)
NAMED_LEVERAGE_ORDER = re.compile(
    r"(?:资产负债率|负债率|杠杆)[^。！？；]*?(?:高于|低于|优于|差于|仅次于|高过|超过|最低|最高)"
)
UNVERIFIED_COVERAGE = re.compile(
    r"(?:偿债覆盖|债务的覆盖|本息覆盖)[^。！？；，]{0,18}(?:好于|优于|高于|低于|充足|充裕|足够)"
)
OUTCOME_TASK = re.compile(
    r"发行结果|事后验证|历史回测|实际(?:发行|票息|利率)|最终(?:发行利率|票息)|[%％]"
)


def protect_preissue_task(query):
    for clause in re.split(r"[。；;！!?？\n]", query):
        if OUTCOME_TASK.search(clause) and (
            re.search(r"\d|[%％]", clause) or not re.match(r"\s*(?:请)?(?:不要|勿|请勿|不读取|不使用|无需|禁止)", clause)
        ):
            raise ModelError("事前研究只接收研究任务。实际发行结果或数值请在模型验证页独立核对。")


def missing_research_tools(outputs, events, issuer, *, conditional=False, shifts=()):
    required = REQUIRED_TOOLS | ({"conditional_pricing", "issue_pricing"} if conditional else {"valuation_status"})
    missing = required - outputs.keys()
    if outputs.get("issuer_credit", {}).get("issuer") != issuer:
        missing.add("issuer_credit")
    if not any(event["tool"] == "debt_stress" and event["arguments"] == {"issuer": issuer} and event["status"] == "ok"
               for event in events):
        missing.add("debt_stress")
    executed = {event["arguments"]["delta_bp"] for event in events
                if event["tool"] == "pricing_sensitivity" and event["status"] == "ok"}
    if conditional and set(shifts) - executed:
        missing.add("pricing_sensitivity")
    return missing


def attributed_analysis(raw, outputs, events, *, complete=False):
    if not isinstance(raw, list) or len(raw) > len(TOPICS):
        raise ModelError("模型研究段落格式不符")
    notes = []
    seen = set()
    for note in raw:
        if not isinstance(note, dict) or note.keys() != {"topic", "text", "tools"}:
            raise ModelError("模型研究段落字段不符")
        topic, content, refs = note["topic"], note["text"], note["tools"]
        if not isinstance(topic, str) or topic not in TOPICS or topic in seen:
            raise ModelError("研究段落的主题无效或重复")
        title, anchors = TOPICS[topic]
        if not isinstance(content, str) or not 35 <= len(content.strip()) <= 330:
            raise ModelError(f"{title}段需要三十五至三百三十个字的具体分析")
        safe_tenor = {3: "三年", 5: "五年"}.get(outputs.get("bond_info", {}).get("term_years"), "")
        screened = re.sub(r"\s+", "", content)
        if safe_tenor:
            screened = screened.replace(safe_tenor, "")
        if QUANTITATIVE.search(screened):
            raise ModelError(f"{title}段含金额、计数、利率或幅度。请只写因果解释。金额、计数和利差由 Python 附表提供")
        if topic == "credit" and NAMED_LEVERAGE_ORDER.search(screened):
            raise ModelError("信用段须将杠杆高低方向交由 Python 排序表，正文解释杠杆结构和偿债影响")
        if redact(content) != content or UNSUPPORTED.search(content):
            raise ModelError(f"{title}段包含外部链接、事后结果用语或未经确认的审批判断")
        if (
            not isinstance(refs, list) or not 1 <= len(refs) <= 4
            or any(not isinstance(ref, str) or ref not in outputs for ref in refs)
            or not anchors.intersection(refs)
        ):
            raise ModelError(f"{title}段须引用一至四个已执行工具，至少包含该主题的工具证据")
        links = []
        for ref in dict.fromkeys(refs):
            citation = next((event for event in reversed(events) if event["tool"] == ref and
                             event["status"] in {"ok", "blocked"} and event["result"] == outputs[ref]), None)
            if citation is None:
                raise ModelError("模型引用了未执行或已隔离的工具")
            links.extend(sources(citation["result"]))
        text = content.strip()
        withheld = None
        if topic in {"credit", "risk"} and not outputs.get("debt_stress", {}).get("scenarios"):
            sentences = re.split(r"(?<=[。！？；])", text)
            verified = "".join(sentence for sentence in sentences if not UNVERIFIED_COVERAGE.search(sentence)).strip()
            if verified != text:
                if len(verified) < 35:
                    raise ModelError("偿债结论缺少同一窗口数据，请解释资金口径与待核证据")
                text = verified
                withheld = "已隔离缺少同一窗口证据的偿债覆盖比较。"
        seen.add(topic)
        notes.append({"topic": topic, "title": title, "text": text, "tools": list(dict.fromkeys(refs)),
                      "sources": links, **({"withheld": withheld} if withheld else {})})
    if complete and seen != TOPICS.keys():
        raise ModelError("综合研究需要行业、信用、市场与复核四个有证据的分析段落")
    return notes
