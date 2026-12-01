"""Date- and segment-specific curves with traceable interpolation."""
from bisect import bisect_left
from collections import defaultdict

from .schema import Evidence, InputError, MARKETS, RATINGS, array, day, mapping, number, string


class CurveBook:
    def __init__(self, rows, cutoff, data_type, *, credit=False):
        self.groups = defaultdict(dict)
        self.credit = credit
        for raw in array(rows, "credit_spreads" if credit else "benchmarks"):
            obj = mapping(raw, "curve point")
            market = string(obj.get("market"), "curve.market", MARKETS)
            observed = day(obj.get("date"), "curve.date")
            if observed > cutoff:
                raise InputError("曲线含未来观测日")
            series = string(obj.get("series"), "curve.series")
            rating = string(obj.get("subject_rating"), "curve.subject_rating", RATINGS) if credit else None
            if credit and obj.get("rating_basis") != "subject":
                raise InputError("市场信用利差须明确为主体评级口径")
            benchmark_series = string(obj.get("benchmark_series"), "curve.benchmark_series") if credit else None
            term = number(obj.get("term_years"), "curve.term_years", 1 / 365, 50)
            field = "spread_bp" if credit else "yield_pct"
            value = number(obj.get(field), field, -1000 if credit else -5, 5000 if credit else 30)
            evidence = Evidence.parse(obj.get("evidence"), observed, data_type, "curve.evidence")
            if evidence.published_on < observed:
                raise InputError("曲线观测值的发布日期早于观测日")
            group = self.groups[(market, observed, series, rating, benchmark_series)]
            if term in group:
                raise InputError("曲线存在重复市场、日期、系列、评级、基准及期限节点")
            group[term] = {"term_years": term, field: value, "evidence": evidence.view()}

    def interpolate(self, market, observed, series, term, rating=None, *, benchmark_series=None):
        term = number(term, "interpolation.term_years", 1 / 365, 50)
        group = self.groups.get((market, observed, series, rating, benchmark_series))
        if not group:
            reference = f"（基准 {benchmark_series}）" if self.credit else ""
            raise InputError(f"{observed.isoformat()} 缺少对应市场及口径的曲线{reference}")
        terms = sorted(group)
        i = bisect_left(terms, term)
        field = "spread_bp" if self.credit else "yield_pct"
        if i < len(terms) and terms[i] == term:
            nodes, fraction, value, method = [group[term]], 0.0, group[term][field], "exact"
        elif 0 < i < len(terms):
            left, right = terms[i - 1], terms[i]
            lo, hi = group[left][field], group[right][field]
            fraction = (term - left) / (right - left)
            nodes, value, method = [group[left], group[right]], lo + fraction * (hi - lo), "linear"
        else:
            raise InputError(f"{observed.isoformat()} 的曲线缺少期限 {term:g} 年所需的夹点")
        return {
            "market": market, "date": observed.isoformat(), "series": series, "subject_rating": rating,
            "benchmark_series": benchmark_series if self.credit else series,
            "term_years": term, "method": method, "fraction": fraction, "nodes": nodes, field: value,
        }

    def points(self, market, observed, series, rating=None, *, benchmark_series=None):
        group = self.groups.get((market, observed, series, rating, benchmark_series), {})
        return [group[term] for term in sorted(group)]
