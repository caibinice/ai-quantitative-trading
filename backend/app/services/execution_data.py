"""Execution data has explicit units and never silently falls back to demo/qfq data."""
from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import ExecutionBar, IndexPrice, TradingCalendar
from app.schemas import PracticeRequest
from app.services.provider import _date, _number
from app.services.tushare_provider import TushareProvider


def sync_execution_data(
    db: Session, request: PracticeRequest, progress: Callable | None = None,
    provider: TushareProvider | None = None,
) -> dict:
    if provider is None:
        settings = get_settings()
        if not settings.tushare_enabled or not settings.tushare_token:
            raise ValueError("执行数据需要配置 Tushare；不会使用合成或复权价格替代")
        provider = TushareProvider(
            settings.tushare_token, settings.tushare_base_url,
            settings.tushare_timeout_seconds, settings.tushare_min_interval_seconds,
        )
    # Include warmup without using a later adjustment anchor.
    start = request.start_date - timedelta(days=request.parameters.momentum_window * 2 + 30)
    params = {"start_date": start.strftime("%Y%m%d"),
              "end_date": request.end_date.strftime("%Y%m%d")}
    calendar = provider.client.query(
        "trade_cal", {**params, "exchange": "SSE"}, ("cal_date", "is_open")
    )
    if not calendar:
        raise ValueError("上游交易日历为空；执行数据同步停止")
    for row in calendar:
        day = _date(row["cal_date"])
        item = db.get(TradingCalendar, day) or TradingCalendar(trade_date=day)
        item.is_open = str(row["is_open"]) == "1"
        item.source = provider.source
        db.add(item)
    db.commit()
    count = 0
    for index, symbol in enumerate(request.symbols):
        if progress:
            progress((index + 0.1) / (len(request.symbols) + 1), f"同步执行数据 {symbol}")
        stock_params = {**params, "ts_code": provider._stock_ts_code(symbol)}
        prices = provider.client.query(
            "daily", stock_params,
            ("trade_date", "open", "high", "low", "close", "vol", "amount"),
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
        existing = {item.trade_date: item for item in db.scalars(select(ExecutionBar).where(
            ExecutionBar.symbol == symbol, ExecutionBar.trade_date >= start,
            ExecutionBar.trade_date <= request.end_date,
        ))}
        for row in prices:
            key = str(row["trade_date"])
            day = _date(key)
            item = existing.get(day) or ExecutionBar(symbol=symbol, trade_date=day)
            limit = limits.get(key, {})
            item.data = {
                **{field: _number(row.get(field)) for field in ("open", "high", "low", "close")},
                "volume_shares": (_number(row.get("vol")) or 0) * 100,
                "amount_cny": (_number(row.get("amount")) or 0) * 1000,
                "up_limit": _number(limit.get("up_limit")),
                "down_limit": _number(limit.get("down_limit")),
                "adj_factor": factors.get(key), "source": provider.source,
                "adjustment": "raw",
            }
            db.add(item)
            count += 1
        db.commit()
    for row in provider.index_prices(request.parameters.benchmark_symbol, start, request.end_date):
        item = db.scalar(select(IndexPrice).where(
            IndexPrice.symbol == row["symbol"], IndexPrice.trade_date == row["trade_date"]
        )) or IndexPrice()
        for field, value in row.items():
            setattr(item, field, value)
        db.add(item)
    db.commit()
    return {"bars": count, "symbols": request.symbols, "source": provider.source}
