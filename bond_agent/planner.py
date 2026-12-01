"""Deterministic task selection for local demonstrations and mock fixtures."""
from dataclasses import dataclass
import re

from bond_pricing.schema import InputError, number

PRICING = ("bond_info", "benchmark_curve", "comparable_bonds", "terms_analysis", "market_change", "issue_pricing")
SHIFTS = re.compile(r"(走宽|拓宽|扩大|收窄|缩窄|widen(?:ing)?|tighten(?:ing)?)\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*(?:BP|bps?|基点)", re.I)
SIGNED_SHIFT = re.compile(r"([+-][0-9]+(?:\.[0-9]+)?)\s*(?:BP|bps?|基点)", re.I)


@dataclass(frozen=True)
class Task:
    intent: str
    calls: tuple


def resolve_entity(query, values, default, field):
    found = sorted((v for v in values if v and v.casefold() in query.casefold()), key=len, reverse=True)
    if found and (len(found) == 1 or all(v in found[0] for v in found[1:])):
        return found[0]
    if len(found) > 1:
        raise InputError(f"任务包含多个{field}，请一次指定一项")
    if any(marker in query for marker in ("目标", "本券", "当前", "该主体", "该行业", "本行业", "所选")):
        return default
    noun = "发行情况" if field == "行业" else "信用资质"
    raise InputError(f"本地无法定位{field}，请明确数据中的名称或输入「分析目标{field}{noun}」")


def scenario_deltas(query):
    shifts = []
    for direction, amount in SHIFTS.findall(query):
        signed = float(amount)
        tightening = direction.casefold().startswith("tighten") or direction in {"收窄", "缩窄"}
        if signed < 0 and not tightening or amount.startswith("+") and tightening:
            raise InputError("利差方向与 BP 符号不一致")
        shifts.append(-abs(signed) if tightening else abs(signed))
    if not shifts:
        shifts = [float(value) for value in SIGNED_SHIFT.findall(query)]
    if len(shifts) > 4:
        raise InputError("每次最多比较四个利差情景")
    return [number(value, "delta_bp", -1000, 1000) for value in shifts]


def task_for(query, engine):
    q = query.casefold()
    target = engine.target
    bond = {"bond_id": target.bond_id}
    misidentified = re.findall(r"\bDEMO-[A-Z0-9-]+\b", query, re.I)
    if any(value.casefold() != target.bond_id.casefold() for value in misidentified):
        raise InputError("任务中的目标券与所选案例不同")
    finance = {"issuer": target.issuer}

    def priced():
        return tuple((name, bond) for name in PRICING)

    if any(word in q for word in ("走宽", "拓宽", "扩大", "收窄", "缩窄", "敏感性", "widen", "tighten", "sensitivity")):
        shifts = scenario_deltas(query)
        if not shifts:
            raise InputError("请明确利差变动幅度，例如「信用利差走宽 10 BP」")
        return Task("sensitivity", (*priced(), *(("pricing_sensitivity", {**bond, "delta_bp": val}) for val in shifts)))
    if any(word in q for word in ("完整", "全流程", "打新分析", "申购分析", "full analysis")):
        return Task("full", (
            ("bond_info", bond), ("industry_issuance", {"industry": target.industry}),
            ("comparable_bonds", bond), ("benchmark_curve", bond),
            ("issuer_credit", finance), ("debt_stress", finance),
            ("terms_analysis", bond), ("market_change", bond), ("issue_pricing", bond), ("subscription_review", bond),
        ))
    if any(word in q for word in ("历史验证", "历史回测", "rmse", "mae", "backtest")):
        return Task("validation", (("historical_validation", {}),))
    if any(word in q for word in ("业务sop", "sop", "检索", "业务规则", "研究材料")):
        return Task("knowledge", (("search_knowledge", {"query": query}),))
    if any(word in q for word in ("行业", "历史发行", "industry")) and any(
        word in q for word in ("发行", "规模", "分布", "industry")
    ):
        values = {target.industry, *(b.industry for _, b, _ in engine.records if b)}
        industry = resolve_entity(query, values, target.industry, "行业")
        return Task("industry", (("industry_issuance", {"industry": industry}),))
    if any(word in q for word in ("信用资质", "偿债", "压力测试", "信用评级", "issuer credit")):
        values = {target.issuer, *(b.issuer for _, b, _ in engine.records if b), *(r.issuer for r in engine.financials)}
        issuer = resolve_entity(query, values, target.issuer, "主体")
        args = {"issuer": issuer}
        return Task("credit", (("issuer_credit", args), ("debt_stress", args)))
    if any(word in q for word in ("定价", "估值", "合理发行利率", "pricing")):
        return Task("pricing", priced())
    if any(word in q for word in ("债券信息", "基本信息", "bond info")):
        return Task("bond_info", (("bond_info", bond),))
    raise InputError("请选择发行统计、主体信用、定价、完整分析或利差敏感性任务")
