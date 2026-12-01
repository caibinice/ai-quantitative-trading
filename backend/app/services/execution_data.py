"""Execution data has explicit units and never silently falls back to demo/qfq data."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import (
    CompanyActionFeed,
    ExecutionBar,
    ExecutionBarVersion,
    IndexPrice,
    TradingCalendar,
)
from app.schemas import PracticeRequest
from app.services.corporate_actions import normalize_actions
from app.services.market_revisions import read_revisions, record_revisions
from app.services.provider import _date, _number
from app.services.rights_registry import seed_cash_reference, seed_verified_rights
from app.services.tushare_provider import TushareError, TushareProvider
from app.services.universe import MODE, prior_month, sync_reference


def configured_provider() -> TushareProvider:
    settings = get_settings()
    if not settings.tushare_enabled or not settings.tushare_token:
        raise ValueError("执行数据需要配置 Tushare；不会使用合成或复权价格替代")
    return TushareProvider(settings.tushare_token, settings.tushare_base_url,
                           settings.tushare_timeout_seconds, settings.tushare_min_interval_seconds)


def sync_seed_reference(db: Session, start: date, provider: TushareProvider | None = None) -> dict:
    from app.services.universe import seed_from_start

    provider = provider or configured_provider()
    lower, upper = start - timedelta(days=20), start + timedelta(days=20)
    rows = provider.client.query("trade_cal", {"exchange": "SSE",
        "start_date": lower.strftime("%Y%m%d"), "end_date": upper.strftime("%Y%m%d")},
        ("cal_date", "is_open"))
    flags = {str(_date(row["cal_date"])): str(row["is_open"]) for row in rows}
    if (not all(str(lower) <= day <= str(upper) for day in flags)
        or not set(flags.values()) <= {"0", "1"}):
        raise ValueError("起始日历不完整")
    signal = max((day for day, flag in flags.items() if day < str(start) and flag == "1"),
                 default=None)
    first = min((day for day, flag in flags.items() if day >= str(start) and flag == "1"),
                default=None)
    if signal is None or first is None:
        raise ValueError("起始日历缺少相邻交易日")
    left, right = date.fromisoformat(signal), date.fromisoformat(first)
    if any(str(left + timedelta(days=i)) not in flags for i in range((right - left).days + 1)):
        raise ValueError("起始日历不完整")
    record_revisions(db, "calendar", "SSE", {day: {"date": day, "is_open": flag == "1",
                     "source": provider.source} for day, flag in flags.items()})
    sync_reference(db, provider, [prior_month(signal)], [])
    return seed_from_start(db, start, 10, None)


def sync_execution_data(
    db: Session, request: PracticeRequest, progress: Callable | None = None,
    provider: TushareProvider | None = None, *, calendar_end: date | None = None,
) -> dict:
    provider = provider or configured_provider()
    # Include warmup without using a later adjustment anchor.
    start = warmup_start(request)
    params = {"start_date": start.strftime("%Y%m%d"),
              "end_date": request.end_date.strftime("%Y%m%d")}
    calendar = provider.client.query(
        "trade_cal", {**params, "exchange": "SSE",
                      "end_date": (calendar_end or request.end_date).strftime("%Y%m%d")},
        ("cal_date", "is_open")
    )
    if not calendar:
        raise ValueError("上游交易日历为空；执行数据同步停止")
    reference = None
    industry_sync = "not_requested"
    if request.universe_mode == MODE:
        opens = sorted(str(_date(row["cal_date"])) for row in calendar
                       if str(row["is_open"]) == "1")
        months = {prior_month(opens[i-1]) for i, day in enumerate(opens)
                  if i and str(request.start_date) <= day <= str(request.end_date)}
        reference = sync_reference(db, provider, sorted(months), request.symbols)
        industry_sync = "checked"
    elif calendar_end is not None:
        # Paper classification is reporting-only. A vendor outage must not lose a frozen signal.
        try:
            sync_reference(db, provider, [], request.symbols)
            industry_sync = "checked"
        except (TushareError, ValueError, KeyError, TypeError):
            db.rollback()
            industry_sync = "unavailable"
    for row in calendar:
        day = _date(row["cal_date"])
        item = db.get(TradingCalendar, day) or TradingCalendar(trade_date=day)
        item.is_open = str(row["is_open"]) == "1"
        item.source = provider.source
        db.add(item)
    record_revisions(db, "calendar", "SSE", {str(_date(row["cal_date"])): {
        "date": str(_date(row["cal_date"])), "is_open": str(row["is_open"]) == "1",
        "source": provider.source,
    } for row in calendar})
    db.commit()
    count = action_count = rights_count = 0
    for index, symbol in enumerate(request.symbols):
        if progress:
            progress((index + 0.1) / (len(request.symbols) + 1), f"同步执行数据 {symbol}")
        stock_params = {**params, "ts_code": provider._stock_ts_code(symbol)}
        prices = provider.client.query(
            "daily", stock_params,
            ("trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount"),
        )
        limits = {str(row["trade_date"]): row for row in provider.client.query(
            "stk_limit", stock_params, ("trade_date", "up_limit", "down_limit")
        )}
        factors = {str(row["trade_date"]): _number(row.get("adj_factor"))
                   for row in provider.client.query(
                       "adj_factor", stock_params, ("trade_date", "adj_factor")
                   )}
        if not prices:
            raise ValueError(f"{symbol} 上游未返回执行行情")
        action_rows = provider.client.query("dividend", {"ts_code": stock_params["ts_code"]}, (
            "ann_date", "div_proc", "stk_div", "cash_div_tax", "record_date", "ex_date",
            "pay_date", "div_listdate", "imp_ann_date", "stk_bo_rate",
        ))
        # Tushare may encode an explicitly absent component as null on stock-only distributions.
        for row in action_rows:
            for field in ("stk_div", "cash_div_tax"):
                row[field] = 0 if row.get(field) is None else _number(row[field])
        actions = normalize_actions(action_rows)
        db.merge(CompanyActionFeed(symbol=symbol, events=actions))
        record_revisions(db, "dividend", symbol, {"feed": {"events": actions}})
        seed_verified_rights(db, symbol)
        seed_cash_reference(db, symbol)
        action_count += sum(str(request.start_date) <= event["ex_date"] <= str(request.end_date)
                            for event in actions)
        existing = {item.trade_date: item for item in db.scalars(select(ExecutionBar).where(
            ExecutionBar.symbol == symbol, ExecutionBar.trade_date >= start,
            ExecutionBar.trade_date <= request.end_date,
        ))}
        for row in prices:
            key = str(row["trade_date"])
            day = _date(key)
            item = existing.get(day) or ExecutionBar(symbol=symbol, trade_date=day)
            limit = limits.get(key, {})
            values = {
                **{field: _number(row.get(field)) for field in ("open", "high", "low", "close")},
                "volume_shares": (_number(row.get("vol")) or 0) * 100,
                "amount_cny": (_number(row.get("amount")) or 0) * 1000,
                "up_limit": _number(limit.get("up_limit")),
                "down_limit": _number(limit.get("down_limit")),
                "adj_factor": factors.get(key), "source": provider.source,
                "adjustment": "raw",
                "pre_close": _number(row.get("pre_close")),
            }
            # On the first upgrade retain the last previously known value as a legacy baseline.
            if item.id and item.data != values and not db.scalar(select(
                ExecutionBarVersion.id
            ).where(ExecutionBarVersion.symbol == symbol,
                    ExecutionBarVersion.trade_date == day).limit(1)):
                db.add(ExecutionBarVersion(symbol=symbol, trade_date=day,
                                           observed_at=item.updated_at, data=item.data))
            if item.data != values:
                db.add(ExecutionBarVersion(symbol=symbol, trade_date=day, data=values))
                item.data = values
            db.add(item)
            count += 1
        db.commit()
        rights_count += sum(
            str(request.start_date) <= event["ex_date"] <= str(request.end_date)
            for event in read_revisions(db, "rights", [symbol]).values()
        )
    benchmark = provider.index_prices(request.parameters.benchmark_symbol, start, request.end_date)
    record_revisions(db, "index", request.parameters.benchmark_symbol, {
        str(row["trade_date"]): {**row, "trade_date": str(row["trade_date"])}
        for row in benchmark
    })
    for row in benchmark:
        item = db.scalar(select(IndexPrice).where(
            IndexPrice.symbol == row["symbol"], IndexPrice.trade_date == row["trade_date"]
        )) or IndexPrice()
        for field, value in row.items():
            setattr(item, field, value)
        db.add(item)
    db.commit()
    return {"bars": count, "company_actions": action_count + rights_count,
            "rights_actions": rights_count, "symbols": request.symbols,
            "source": provider.source, "reference": reference, "industry_sync": industry_sync}


def warmup_start(request: PracticeRequest) -> date:
    windows = [request.parameters.momentum_window]
    if request.walk_forward:
        windows.extend(request.walk_forward.momentum_windows)
    calendar_days = max(max(windows) * 2 + 30, request.parameters.sentiment_lookback_days + 10)
    return request.start_date - timedelta(days=calendar_days)
