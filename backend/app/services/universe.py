"""Historic CSI 300 month-end eligibility and SW level-1 classification evidence."""
from __future__ import annotations

import math
import re
from calendar import monthrange
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.services.market_revisions import read_revisions, record_revisions

INDEX = "399300.SZ"
MODE = "csi300_previous_month"


def prior_month(day: str) -> str:
    return str(date.fromisoformat(day).replace(day=1) - timedelta(days=1))[:7]


def normalize_weights(rows: list[dict], stamp: str) -> dict:
    weights = {}
    for row in rows:
        code = str(row.get("con_code") or "")
        if (row.get("index_code") != INDEX or str(row.get("trade_date")) != stamp
                or not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code) or code[:6] in weights):
            raise ValueError("沪深300成分的指数、日期或证券代码不一致")
        weight = float(row["weight"])
        if not math.isfinite(weight) or not 0 <= weight <= 100:
            raise ValueError("指数权重无效")
        weights[code[:6]] = weight
    if len(weights) != 300 or abs(sum(weights.values()) - 100) > 0.5:
        raise ValueError(f"{stamp} 沪深300成分快照不完整：{len(weights)} 只")
    return {"date": date.fromisoformat(stamp).isoformat(), "index": INDEX,
            "weights": dict(sorted(weights.items())), "source": "tushare-pro/index_weight"}


def normalize_industry(rows: list[dict], ts_code: str) -> list[dict]:
    # Overlapping intervals are retained; contradictory L1 assignments are reported as unknown.
    unique = set()
    for row in rows:
        if row.get("ts_code") != ts_code or not row.get("l1_code") or not row.get("l1_name"):
            raise ValueError("申万行业记录缺少证券或一级行业")
        start = date.fromisoformat(str(row["in_date"])).isoformat()
        end = date.fromisoformat(str(row["out_date"])).isoformat() if row.get("out_date") else ""
        if end and end < start:
            raise ValueError("申万行业区间日期错误")
        unique.add((start, end, row["l1_code"], row["l1_name"]))
    return [{"start": start, "end": end or None, "code": code, "name": name}
            for start, end, code, name in sorted(unique)]


def sync_reference(db: Session, provider, months: list[str], symbols: list[str]) -> dict:
    # Validate a complete month's calendar before treating a weight report as month-end.
    weight_series = {}
    for month in sorted(set(months)):
        start = date.fromisoformat(month + "-01")
        end = start.replace(day=monthrange(start.year, start.month)[1])
        cal = provider.client.query("trade_cal", {
            "exchange": "SSE", "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d")}, ("cal_date", "is_open"))
        flags = {str(row["cal_date"]): str(row["is_open"]) for row in cal}
        if set(flags) != {(start + timedelta(days=i)).strftime("%Y%m%d")
                          for i in range(end.day)} or not set(flags.values()) <= {"0", "1"}:
            raise ValueError("无法核实成分报告的月末交易日")
        stamp = max(day for day, flag in flags.items() if flag == "1")
        rows = provider.client.query("index_weight", {"index_code": INDEX, "trade_date": stamp},
                                     ("index_code", "con_code", "trade_date", "weight"))
        weight_series[month] = normalize_weights(rows, stamp)
    industries = {}
    for symbol in symbols:
        code = provider._stock_ts_code(symbol)
        rows = []
        for latest in ("Y", "N"):
            batch = provider.client.query("index_member_all", {"ts_code": code, "is_new": latest},
                                          ("ts_code", "l1_code", "l1_name", "in_date", "out_date"))
            if len(batch) >= 2000:
                raise ValueError("申万行业历史可能被截断")
            rows.extend(batch)
        industries[symbol] = normalize_industry(rows, code)
    changes = record_revisions(db, "index_members", INDEX, weight_series)
    for symbol, intervals in industries.items():
        changes += record_revisions(db, "sw_l1", symbol, {"history": {"intervals": intervals,
                                    "source": "tushare-pro/index_member_all"}})
    db.commit()
    return {"months": sorted(weight_series), "industry_symbols": len(industries),
            "versions_added": changes}


def frozen_reference(db: Session, symbols: list[str], lower: str, upper: str,
                     cutoff: datetime | None) -> dict:
    reports = read_revisions(db, "index_members", [INDEX], prior_month(lower),
                             prior_month(upper), cutoff)
    selected = set(symbols)
    return {"months": {month: {**report, "total_members": len(report["weights"]),
                               "weights": {symbol: weight for symbol, weight
                                           in report["weights"].items() if symbol in selected}}
                       for (_, month), report in reports.items()},
            "industries": {symbol: row for (symbol, _), row in read_revisions(
                db, "sw_l1", symbols, as_of=cutoff).items()}}


def membership(snapshot: dict, signal_day: str) -> dict | None:
    return snapshot.get("reference", {}).get("months", {}).get(prior_month(signal_day))


def industry_on(reference: dict, symbol: str, day: str) -> tuple:
    rows = reference.get("industries", {}).get(symbol, {}).get("intervals", [])
    codes = {(r["code"], r["name"]) for r in rows if r["start"] <= day
             and (not r["end"] or day < r["end"])}
    return next(iter(codes)) if len(codes) == 1 else ("unclassified", "")


def sector_weights(reference: dict, day: str, values: dict, nav: float) -> list[dict]:
    buckets = {}
    for symbol, value in values.items():
        if not value:
            continue
        key = industry_on(reference, symbol, day)
        buckets[key] = buckets.get(key, 0.0) + value
    return [{"code": code, "name": name, "value": round(value, 4),
             "weight": value / nav if nav > 0 else None}
            for (code, name), value in sorted(buckets.items(), key=lambda x: (-x[1], x[0]))]


def seed_from_start(db: Session, start: date, limit: int, cutoff: datetime | None) -> dict:
    from app.schemas import PracticeRequest

    # Start may be a holiday or the first session of a month. Find the actual
    # prior signal session from an unbroken archived exchange calendar.
    records = read_revisions(db, "calendar", ["SSE"], str(start - timedelta(days=20)),
                             str(start + timedelta(days=20)), cutoff)
    days = sorted(key for (_, key), r in records.items() if r["is_open"])
    first = next((d for d in days if d >= str(start)), None)
    signal = next((d for d in reversed(days) if d < str(start)), None)
    if not signal or not first:
        return {"status": "missing_calendar"}
    left, right = date.fromisoformat(signal), date.fromisoformat(first)
    if any(("SSE", str(left + timedelta(days=i))) not in records
           for i in range((right - left).days + 1)):
        return {"status": "missing_calendar"}
    month = prior_month(signal)
    report = read_revisions(db, "index_members", [INDEX], month, month, cutoff).get((INDEX, month))
    if not report:
        return {"status": "missing_report", "signal_day": signal, "report_month": month}
    members = []
    for symbol, weight in sorted(report["weights"].items(), key=lambda p: (-p[1], p[0])):
        try:
            PracticeRequest.validate_practice_symbols([symbol])
        except ValueError:
            continue
        members.append({"symbol": symbol, "weight_pct": weight})
        if len(members) == limit:
            break
    return {"status": "ready", "execution_day": first, "signal_day": signal,
            "report_date": report["date"], "observed_at": report["observed_at"], "members": members}
