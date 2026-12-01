"""Validated input records. Yields use percentage points and spreads use basis points."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from math import isfinite


class InputError(ValueError):
    """A data field is missing, invalid, ambiguous or unavailable on the valuation date."""


RATINGS = tuple("AAA AA+ AA AA- A+ A A- BBB+ BBB BBB- BB+ BB BB- B+ B B- CCC CC C NR".split())
MARKETS = ("interbank", "exchange")
BOND_TYPES = ("MTN", "CP", "SCP", "corporate", "enterprise")
DATA_TYPES = ("simulated", "real")


def mapping(value, field):
    if not isinstance(value, dict):
        raise InputError(f"{field} 必须为 JSON 对象")
    return value


def array(value, field):
    if not isinstance(value, list):
        raise InputError(f"{field} 必须为列表")
    return value


def string(value, field, allowed=None):
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise InputError(f"{field} 必须为非空文本（最多 1000 字符）")
    value = value.strip()
    if allowed is not None and value not in allowed:
        raise InputError(f"{field} 不在支持范围")
    return value


def flag(value, field):
    if type(value) is not bool:
        raise InputError(f"{field} 必须为布尔值")
    return value


def number(value, field, low=None, high=None):
    if type(value) not in (int, float):
        raise InputError(f"{field} 必须为有限数值")
    try:
        result = float(value)
    except OverflowError:
        raise InputError(f"{field} 必须为有限数值") from None
    if not isfinite(result):
        raise InputError(f"{field} 必须为有限数值")
    if (low is not None and result < low) or (high is not None and result > high):
        raise InputError(f"{field} 超出允许范围")
    return result


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise InputError(f"{field} 必须是 {low}–{high} 的整数")
    return value


def day(value, field):
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
            if result.isoformat() == value:
                return result
        except ValueError:
            pass
    raise InputError(f"{field} 必须为 YYYY-MM-DD 日期")


def beijing_today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def load_json(text):
    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise InputError("JSON 包含重复字段")
        return result

    def reject_constant(_):
        raise InputError("JSON 不支持非有限数值")

    def finite_float(value):
        result = float(value)
        if not isfinite(result):
            reject_constant(value)
        return result

    try:
        return json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant, parse_float=finite_float)
    except InputError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise InputError("JSON 格式不正确") from None


def optional(value, field, validator=string):
    return None if value is None else validator(value, field)


@dataclass(frozen=True)
class Evidence:
    source: str
    published_on: date
    position: str
    data_type: str
    period_end: date | None

    @classmethod
    def parse(cls, raw, cutoff, data_type, field="evidence"):
        obj = mapping(raw, field)
        published = day(obj.get("published_on"), f"{field}.published_on")
        if published > cutoff:
            raise InputError(f"{field} 的发布时间晚于可用截止日")
        kind = string(obj.get("data_type"), f"{field}.data_type", DATA_TYPES)
        if kind != data_type:
            raise InputError(f"{field} 的数据类别与案例不一致")
        period = optional(obj.get("period_end"), f"{field}.period_end", day)
        if period is not None and period > published:
            raise InputError(f"{field} 的报告期间晚于发布日期")
        return cls(
            string(obj.get("source"), f"{field}.source"),
            published,
            string(obj.get("position"), f"{field}.position"),
            kind,
            period,
        )

    def view(self):
        return {
            "source": self.source,
            "published_on": self.published_on.isoformat(),
            "position": self.position,
            "data_type": self.data_type,
            "period_end": self.period_end.isoformat() if self.period_end else None,
        }


@dataclass(frozen=True)
class Bond:
    bond_id: str
    issuer: str | None
    industry: str
    market: str
    bond_type: str
    issue_date: date
    term_years: float
    subject_rating: str
    bond_rating: str | None
    coupon_type: str
    options: tuple
    enhancements: tuple
    is_innovation: bool | None
    evidence: Evidence
    issue_yield_pct: float | None
    issue_amount: float | None
    amount_unit: str | None

    @classmethod
    def parse(cls, raw, cutoff, data_type, *, historical=False):
        obj = mapping(raw, "bond")
        issued = day(obj.get("issue_date"), "issue_date")
        if historical and issued >= cutoff:
            raise InputError("发行日达到或晚于估值日，排除潜在未来数据")
        if not historical and issued < cutoff:
            raise InputError("目标发行日早于估值日，超出一级发行定价范围")
        term = number(obj.get("term_years"), "term_years", 1 / 365, 50)
        issuer = optional(obj.get("issuer"), "issuer")
        if not historical and issuer is None:
            raise InputError("缺少目标发行主体 issuer")
        if "bond_rating" not in obj:
            raise InputError("缺少 bond_rating，未评级或待确认可显式填 null")
        rating = optional(obj.get("bond_rating"), "bond_rating", lambda v, k: string(v, k, RATINGS))
        options = []
        for row in array(obj.get("options"), "options"):
            option = mapping(row, "option")
            options.append((
                string(option.get("kind"), "option.kind", ("put", "call", "reset", "other")),
                number(option.get("exercise_year"), "option.exercise_year", 1 / 365, term),
            ))
        if len(set(options)) != len(options):
            raise InputError("含权条款重复")
        enhancements = []
        for row in array(obj.get("enhancements"), "enhancements"):
            item = mapping(row, "enhancement")
            term_key = (
                string(item.get("kind"), "enhancement.kind", ("guarantee", "mortgage", "pledge", "other")),
                string(item.get("provider"), "enhancement.provider"),
                string(item.get("details"), "enhancement.details"),
            )
            evidence = Evidence.parse(item.get("evidence"), issued if historical else cutoff, data_type, "enhancement.evidence")
            enhancements.append((*term_key, evidence))
        if len({row[:3] for row in enhancements}) != len(enhancements):
            raise InputError("增信措施重复")
        amount = optional(obj.get("issue_amount"), "issue_amount", lambda v, k: number(v, k, 0, 1e12))
        unit = optional(obj.get("amount_unit"), "amount_unit")
        if (amount is None) != (unit is None) or amount == 0:
            raise InputError("发行规模必须为正，且需要明确单位")
        return cls(
            string(obj.get("bond_id"), "bond_id"), issuer,
            string(obj.get("industry"), "industry"), string(obj.get("market"), "market", MARKETS),
            string(obj.get("bond_type"), "bond_type", BOND_TYPES), issued, term,
            string(obj.get("subject_rating"), "subject_rating", RATINGS), rating,
            string(obj.get("coupon_type"), "coupon_type", ("fixed", "floating", "zero")),
            tuple(sorted(options)), tuple(sorted(enhancements, key=lambda row: row[:3])),
            optional(obj.get("is_innovation"), "is_innovation", flag) if historical else flag(obj.get("is_innovation"), "is_innovation"),
            Evidence.parse(obj.get("evidence"), cutoff, data_type, "bond.evidence"),
            number(obj.get("issue_yield_pct"), "issue_yield_pct", -5, 50) if historical else None,
            amount, unit,
        )

    @property
    def enhancement_key(self):
        return tuple(row[:3] for row in self.enhancements)

    def view(self):
        return {
            "bond_id": self.bond_id, "issuer": self.issuer, "industry": self.industry,
            "market": self.market, "bond_type": self.bond_type, "issue_date": self.issue_date.isoformat(),
            "term_years": self.term_years, "subject_rating": self.subject_rating, "bond_rating": self.bond_rating,
            "coupon_type": self.coupon_type,
            "options": [{"kind": kind, "exercise_year": year} for kind, year in self.options],
            "enhancements": [
                {"kind": kind, "provider": provider, "details": details, "evidence": evidence.view()}
                for kind, provider, details, evidence in self.enhancements
            ],
            "is_innovation": self.is_innovation, "evidence": self.evidence.view(),
            "issue_yield_pct": self.issue_yield_pct, "issue_amount": self.issue_amount, "amount_unit": self.amount_unit,
        }


@dataclass(frozen=True)
class Config:
    lookback_days: int = 90
    term_tolerance_years: float = 1.0
    min_comparables: int = 3
    range_multiplier: float = 1.0
    same_issuer_boost: float = 2.0
    min_spread_bp: float = -500.0
    max_spread_bp: float = 1000.0

    def __post_init__(self):
        integer(self.lookback_days, "lookback_days", 1, 730)
        integer(self.min_comparables, "min_comparables", 3, 500)
        number(self.term_tolerance_years, "term_tolerance_years", 0, 10)
        number(self.range_multiplier, "range_multiplier", 0, 10)
        number(self.same_issuer_boost, "same_issuer_boost", 1, 10)
        number(self.min_spread_bp, "min_spread_bp", -2000, 0)
        number(self.max_spread_bp, "max_spread_bp", 1, 5000)


def yield_difference_bp(issue_yield_pct, benchmark_pct):
    return (issue_yield_pct - benchmark_pct) * 100.0


def bp_to_pct(bp):
    return bp / 100.0
