"""Versioned, source-backed company outlooks. Requests read local files only."""
from datetime import date, datetime
from html import escape
import json
from pathlib import Path
import re
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

DATA_DIR = Path(__file__).resolve().parent / "research" / "outlooks"
SECTIONS = (("industry_trends", "產業趨勢變化"),
            ("company_direction", "公司決策方向"),
            ("product_roadmap", "未來產品線規劃"))
US_ALIASES = {"GOOG": "GOOGL"}


def canonical_symbol(market, symbol):
    code = str(symbol or "").strip().upper()
    return US_ALIASES.get(code, code) if market == "us" else code


def select_companies(market, stocks):
    """First 50 distinct companies, retaining the original security rank."""
    selected, seen = [], set()
    for rank, stock in enumerate(stocks or [], 1):
        if market == "tw":
            if not isinstance(stock, (list, tuple)) or len(stock) < 2:
                continue
            symbol, name = str(stock[0]), str(stock[1])
            if not re.fullmatch(r"\d{4}", symbol):
                continue
        else:
            if not isinstance(stock, dict):
                continue
            symbol = str(stock.get("symbol") or "").strip().upper()
            name = str(stock.get("name_zh") or stock.get("name") or symbol)
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", symbol):
                continue
        canonical = canonical_symbol(market, symbol)
        if canonical in seen:
            continue
        seen.add(canonical)
        selected.append({"symbol": canonical, "name": name,
                         "company_rank": len(selected) + 1, "market_rank": rank})
        if len(selected) == 50:
            break
    return selected


def text_length(report):
    sections = report.get("sections") or {}
    return len(re.sub(r"\s+", "", "".join(
        str((sections.get(key) or {}).get("text") or "") for key, _ in SECTIONS)))


def _valid_date(value, today):
    try:
        return date.fromisoformat(str(value)) <= today
    except (TypeError, ValueError):
        return False


def validate_report(report, today=None):
    """Reject incomplete/unreviewed drafts instead of publishing filler text."""
    today = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    errors = []
    if not isinstance(report, dict):
        return ["展望必須是物件"]
    if report.get("status") != "published":
        errors.append("文章尚未完成查核")
    if not _valid_date(report.get("updated_at"), today):
        errors.append("更新日期無效或晚於今天")
    sources = report.get("sources") or []
    if not isinstance(sources, list):
        return errors + ["來源格式無效"]
    ids, primary = set(), False
    for source in sources:
        if not isinstance(source, dict):
            errors.append("來源格式無效")
            continue
        sid = source.get("id")
        try:
            parsed = urlparse(str(source.get("url") or ""))
            hostname = parsed.hostname
        except ValueError:
            parsed, hostname = urlparse(""), None
        if (not isinstance(sid, str) or not sid or sid in ids
                or parsed.scheme != "https" or not hostname
                or parsed.username or parsed.password
                or not source.get("title") or not source.get("publisher")
                or not _valid_date(source.get("accessed_at"), today)):
            errors.append("來源須包含唯一編號、HTTPS 網址、標題、發布者與查核日期")
        if source.get("published_at") and not _valid_date(source["published_at"], today):
            errors.append("來源發布日期無效")
        if isinstance(sid, str):
            ids.add(sid)
        primary = primary or source.get("primary") is True
    if len(sources) < 2 or not primary:
        errors.append("至少需要兩個查核來源，其中一個為公司或監管機關原始資料")
    sections = report.get("sections") or {}
    if not isinstance(sections, dict):
        return errors + ["段落格式無效"]
    for key, label in SECTIONS:
        section = sections.get(key)
        if not isinstance(section, dict) or not isinstance(section.get("text"), str) or not section["text"].strip():
            errors.append(label + "尚未完成")
            continue
        refs = section.get("source_ids")
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in ids for ref in refs):
            errors.append(label + "缺少有效來源")
    if not errors and not 400 <= text_length(report) <= 650:
        errors.append("全文須約 500 字（400–650 字，不含空白）")
    return errors


def _mapping(value):
    return value if isinstance(value, dict) else {}


def read_archives(today=None):
    """Newest first. A draft month never hides an older reviewed report."""
    today = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    if not DATA_DIR.is_dir():
        return []
    latest = today.strftime("%Y-%m")
    paths = sorted((p for p in DATA_DIR.glob("*.json")
                    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", p.stem)
                    and p.stem <= latest), reverse=True)
    archives = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("month") == path.stem:
            archives.append(data)
    return archives


def validate_month(data, today=None, require_complete=False):
    """Validate archives before release, including coverage of both company lists."""
    today = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    if not isinstance(data, dict):
        return ["月度資料必須是物件"]
    require_complete = require_complete or data.get("publication_status") == "published"
    errors = []
    month = data.get("month")
    if (not isinstance(month, str)
            or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month)
            or month > today.strftime("%Y-%m")):
        errors.append("月份無效或晚於本月")
    if data.get("schema_version") != 1:
        errors.append("版本格式無效")
    selection = _mapping(data.get("selection"))
    reports = _mapping(data.get("reports"))
    for market in ("tw", "us"):
        selected = _mapping(selection.get(market))
        companies = selected.get("companies")
        if not _valid_date(selected.get("as_of"), today):
            errors.append(market + " 名單日期無效")
        if not isinstance(companies, list) or len(companies) != 50:
            errors.append(market + " 須有 50 家公司")
            companies = companies if isinstance(companies, list) else []
        seen = set()
        for rank, company in enumerate(companies, 1):
            if not isinstance(company, dict):
                errors.append(market + " 公司格式無效")
                continue
            symbol = company.get("symbol")
            pattern = r"\d{4}" if market == "tw" else r"[A-Z0-9][A-Z0-9.-]{0,19}"
            if (not isinstance(symbol, str) or not re.fullmatch(pattern, symbol)
                    or canonical_symbol(market, symbol) != symbol or symbol in seen
                    or company.get("company_rank") != rank
                    or not isinstance(company.get("name"), str) or not company["name"]):
                errors.append(market + " 公司代碼、名稱或順位無效")
                continue
            seen.add(symbol)
        market_reports = reports.get(market)
        if not isinstance(market_reports, dict):
            errors.append(market + " 文章格式無效")
            continue
        for symbol, report in market_reports.items():
            if canonical_symbol(market, symbol) != symbol:
                errors.append(market + "/" + symbol + " 須使用標準公司代碼")
            if not isinstance(report, dict):
                errors.append(market + "/" + symbol + " 文章格式無效")
                continue
            if report.get("status") == "published":
                errors.extend(market + "/" + symbol + ": " + error
                              for error in validate_report(report, today))
                if str(report.get("updated_at", ""))[:7] != month:
                    errors.append(market + "/" + symbol + " 更新日期須屬於檔案月份")
            elif require_complete and symbol in seen:
                errors.append(market + "/" + symbol + " 尚未完成")
        if require_complete:
            for symbol in sorted(seen):
                if symbol not in market_reports:
                    errors.append(market + "/" + symbol + " 缺少文章")
    return errors


def get_outlook(market, symbol, stocks=None, today=None):
    today = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    if market not in ("tw", "us"):
        return {"eligible": False, "status": "outside_scope"}
    archives = read_archives(today)
    data = archives[0] if archives else {}
    code = canonical_symbol(market, symbol)
    selection = _mapping(_mapping(data.get("selection")).get(market))
    if stocks:
        companies = select_companies(market, stocks)
        basis, as_of = "current_cache", None
    else:
        companies = selection.get("companies") or []
        companies = companies[:50] if isinstance(companies, list) else []
        basis, as_of = "monthly_snapshot", selection.get("as_of")
    company = next((r for r in companies
                    if isinstance(r, dict) and r.get("symbol") == code), None)
    if not company:
        return {"eligible": False, "status": "outside_scope"}
    result = {"eligible": True, "status": "pending", "symbol": str(symbol).upper(),
              "canonical_symbol": code, "company_rank": company.get("company_rank"),
              "month": today.strftime("%Y-%m"), "selection_basis": basis,
              "selection_as_of": as_of}
    for archive in archives:
        report = _mapping(_mapping(archive.get("reports")).get(market)).get(code)
        if not report or validate_report(report, today):
            continue
        if str(report.get("updated_at", ""))[:7] != archive["month"]:
            continue
        return {**result, "status": "published", "report_month": archive["month"],
                "updated_at": report["updated_at"],
                "needs_update": archive["month"] < today.strftime("%Y-%m"),
                "sections": report["sections"], "sources": report["sources"],
                "text_length": text_length(report)}
    return result


def render_outlook(outlook, market):
    if not outlook.get("eligible"):
        return ""
    cls = "card" if market == "tw" else "panel"
    opening = ('<section class="%s stock-outlook-card" style="grid-column:1/-1" '
               'aria-label="未來展望"><h2>未來展望</h2>') % cls
    basis = ""
    if outlook.get("selection_basis") == "monthly_snapshot":
        basis = '<p style="color:var(--mocha);font-size:12px">名單基準：%s 的市值前 50 大公司。</p>' % escape(str(outlook.get("selection_as_of") or "最近研究名單"))
    if outlook.get("status") != "published":
        return (opening + basis
                + '<p style="line-height:1.9;color:var(--mocha)">本月展望尚未更新。'
                '完成資料查核後，將提供約 500 字的產業趨勢、公司決策方向與未來產品線規劃。</p></section>')
    updated = escape(str(outlook["updated_at"]))
    label = "本月尚待更新 · " if outlook.get("needs_update") else ""
    parts = [opening, basis, '<p style="color:var(--mocha);font-size:12px">%s更新日期：%s · %s 字</p>' % (
        label, updated, outlook["text_length"])]
    parts.append('<div style="max-width:76ch;line-height:1.95;overflow-wrap:anywhere">')
    for key, title in SECTIONS:
        section = outlook["sections"][key]
        parts.append('<h3 style="font-size:16px;margin:18px 0 6px">%s</h3><p style="margin:0">%s</p>' % (
            title, escape(section["text"]).replace("\n", "<br>")))
    parts.append('</div><div style="margin-top:18px;padding-top:12px;border-top:1px solid var(--grounds);font-size:12px;line-height:1.8"><b>資料來源</b><ul>')
    for source in outlook["sources"]:
        parts.append('<li><a href="%s" target="_blank" rel="noopener noreferrer" style="color:var(--caramel)">%s</a> · %s%s</li>' % (
            escape(source["url"], quote=True), escape(source["title"]),
            escape(source["publisher"]),
            " · " + escape(str(source["published_at"])) if source.get("published_at") else ""))
    parts.append('</ul><p>依公開資料整理；產業展望為研究判斷，產品時程以公司公告為準。</p></div></section>')
    return "".join(parts)
