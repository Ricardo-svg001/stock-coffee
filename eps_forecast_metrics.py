"""Metrics derived from cached annual EPS forecasts; no provider requests."""
import math


def future_eps_cagr(estimates, current_year):
    """Use the first three consecutive forecast years at/after current_year."""
    by_year, conflicts = {}, set()
    for row in estimates or []:
        if not isinstance(row, dict):
            continue
        try:
            raw_year = row.get("fiscal_year")
            if isinstance(raw_year, bool):
                continue
            year = int(raw_year)
            if float(raw_year) != year or year < current_year:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        try:
            raw_eps = row.get("eps")
            eps = float(str(raw_eps).replace(",", "").strip())
            if isinstance(raw_eps, bool) or not math.isfinite(eps):
                eps = None
        except (TypeError, ValueError, OverflowError):
            eps = None
        if year in by_year and by_year[year] != eps:
            conflicts.add(year)
        by_year[year] = eps
    years = sorted(by_year)[:3]
    result = {"cagr_pct": None, "cagr_years": years, "cagr_reason": None}
    if len(years) != 3 or years != list(range(years[0], years[0] + 3)):
        result["cagr_reason"] = "缺少連續三個未來年度 EPS"
        return result
    values = [by_year[year] for year in years]
    if conflicts.intersection(years) or any(value is None for value in values):
        result["cagr_reason"] = "EPS 預估無效或同年度資料衝突"
        return result
    if any(value <= 0 for value in values):
        result["cagr_reason"] = "三個年度 EPS 均須大於 0"
        return result
    try:
        cagr = math.expm1((math.log(values[2]) - math.log(values[0])) / 2) * 100
    except OverflowError:
        cagr = float("inf")
    if not math.isfinite(cagr):
        result["cagr_reason"] = "EPS 預估超出可計算範圍"
        return result
    result["cagr_pct"] = cagr
    return result
