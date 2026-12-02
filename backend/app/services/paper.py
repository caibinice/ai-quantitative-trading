"""A paper account consumes only signals persisted before the target session."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI
from app.models import PaperPortfolio, PaperSession
from app.schemas import PracticeRequest
from app.services.execution import engine_version, simulate_execution
from app.services.execution_data import sync_execution_data
from app.services.market_revisions import read_revisions
from app.services.practice import inspect_snapshot, load_snapshot, snapshot_digest
from app.services.universe import sector_weights


def request_for(portfolio: PaperPortfolio, day: date) -> PracticeRequest:
    return PracticeRequest(**portfolio.config, start_date=day - timedelta(days=1), end_date=day)


def last_session(db: Session, identifier: int) -> PaperSession | None:
    return db.scalar(select(PaperSession).where(PaperSession.portfolio_id == identifier)
                     .order_by(PaperSession.trade_date.desc()).limit(1))


def advance_paper(db: Session, identifier: int, *, now: datetime | None = None,
                  industry_sync: str = "archived") -> dict:
    local = (now or datetime.now(UTC)).astimezone(SHANGHAI)
    today = local.date()
    portfolio = db.scalar(select(PaperPortfolio).where(PaperPortfolio.id == identifier)
                          .with_for_update())
    if portfolio is None or not portfolio.active:
        return {"status": "inactive", "portfolio_id": identifier}
    if local.hour < 18 or today < portfolio.start_date:
        return {"status": "waiting_for_close", "portfolio_id": identifier}
    last = last_session(db, identifier)
    if last and last.trade_date == today:
        return {"status": "already_booked", "portfolio_id": identifier, "session_id": last.id}
    calendar = read_revisions(db, "calendar", ["SSE"], str(today),
                              str(today + timedelta(days=20)))
    current_session = calendar.get(("SSE", str(today)))
    if not current_session:
        raise ValueError("paper_calendar_not_published")
    if not current_session["is_open"]:
        return {"status": "market_closed", "portfolio_id": identifier}
    next_day = next((day for (_, day), row in sorted(calendar.items())
                     if day > str(today) and row["is_open"]), None)
    if not next_day:
        raise ValueError("paper_next_session_unknown")
    request = request_for(portfolio, today).model_copy(update={"start_date": today})
    snapshot = load_snapshot(db, request)
    quality = inspect_snapshot(snapshot, request, min_sessions=1)
    if not quality["passed"]:
        raise ValueError("paper_data_blocked: " + ", ".join(quality["problems"]))
    first = last is None
    if last and (last.signal["execution_date"] != str(today)
                 or str(last.trade_date) != snapshot["calendar"][-2]):
        raise ValueError("paper_signal_gap: 没有按时冻结该交易日的信号，暂停记账，不倒填")
    if last and last.signal.get("engine_version") != engine_version(request):
        raise ValueError("paper_engine_changed: 旧信号需旧版引擎，请另建组合")
    settlement_snapshot = snapshot
    if last:
        # Historical liquidity and prior marks were frozen with the actual orders, not restated.
        frozen_bars = last.signal["prior_bars"]
        prior_days = set(last.signal["prior_days"])
        settlement_snapshot = {**snapshot, "bars": {symbol: [
            *[bar for bar in bars if bar["date"] not in prior_days and bar["date"] < str(today)],
            *frozen_bars[symbol], *[bar for bar in bars if bar["date"] == str(today)],
        ] for symbol, bars in snapshot["bars"].items()}}
    settled = simulate_execution(settlement_snapshot, request,
                                 initial_state=last.result["state"] if last else {},
                                 frozen_signal=last.signal if last else {"rebalance": False})
    ledger = settled["ledger"][-1]
    feeds = (read_revisions(db, "sw_l1", request.symbols, as_of=local)
             if industry_sync != "unavailable" else {})
    industries = {symbol: row for (symbol, _), row in feeds.items()}
    ledger["sectors"] = sector_weights({"industries": industries}, str(today),
                                       ledger["position_values"], ledger["equity"])
    ledger["sector_source"] = {"sync": industry_sync, "versions": {
        symbol: row["observed_at"] for symbol, row in industries.items()}}
    # A virtual next session has only a calendar date. No price, event or outcome enters the signal.
    next_request = request.model_copy(update={"start_date": date.fromisoformat(next_day),
                                              "end_date": date.fromisoformat(next_day)})
    signal = simulate_execution({**snapshot, "calendar": [*snapshot["calendar"], next_day],
                                 "corporate_actions": {}}, next_request,
                                initial_state=settled["state"], signal_only=True,
                                explain_signals=True)
    prior_days = snapshot["calendar"][-20:]
    benchmark = next(row["close"] for row in snapshot["benchmark"] if row["date"] == str(today))
    base_close = last.result["benchmark_base_close"] if last else benchmark
    settled.update({
        "start_cash_observation": first, "settlement_hash": snapshot_digest(settlement_snapshot),
        "benchmark_base_close": base_close,
        "benchmark_equity": round(request.parameters.initial_capital * benchmark / base_close, 4),
    })
    signal.update(engine_version=engine_version(request), input_hash=snapshot_digest(snapshot),
                  prior_days=prior_days, prior_bars={
                      symbol: [bar for bar in bars if bar["date"] in prior_days]
                      for symbol, bars in snapshot["bars"].items()
                  })
    row = PaperSession(portfolio_id=identifier, trade_date=today, signal=signal, result=settled,
                       frozen_at=local.astimezone(UTC).replace(tzinfo=None))
    db.add(row)
    db.commit()
    return {"status": "booked", "portfolio_id": identifier, "session_id": row.id,
            "signal_date": str(today), "execution_date": next_day}


def sync_and_advance_paper(db: Session, identifier: int) -> dict:
    now = datetime.now(SHANGHAI)
    portfolio = db.get(PaperPortfolio, identifier)
    if portfolio is None or not portfolio.active or now.hour < 18:
        return advance_paper(db, identifier, now=now)
    if (previous := last_session(db, identifier)) and previous.trade_date == now.date():
        return advance_paper(db, identifier, now=now)
    synced = sync_execution_data(db, request_for(portfolio, now.date()),
                                 calendar_end=now.date() + timedelta(days=20))
    finished = datetime.now(SHANGHAI)
    if finished.date() != now.date():
        raise ValueError("paper_sync_missed_close_window")
    return advance_paper(db, identifier, now=finished, industry_sync=synced["industry_sync"])


def paper_comparison(db: Session, portfolio: PaperPortfolio) -> dict:
    # Compare from inception without pretending latest revisions were live inputs.
    rows = list(db.scalars(select(PaperSession).where(PaperSession.portfolio_id == portfolio.id)
                          .order_by(PaperSession.trade_date).limit(251)))
    if not 2 <= len(rows) <= 250:
        return {"status": "not_enough_sessions" if len(rows) < 2 else "comparison_budget"}
    request = request_for(portfolio, rows[-1].trade_date).model_copy(update={
        "start_date": rows[1].trade_date,
    })
    snapshot = load_snapshot(db, request)
    quality = inspect_snapshot(snapshot, request, min_sessions=1)
    if not quality["passed"]:
        return {"status": "data_blocked", "problems": quality["problems"]}
    replay = simulate_execution(snapshot, request)
    actual = {str(row.trade_date): row.result["ledger"][-1]["equity"] for row in rows[1:]}
    curve = [{"date": row["date"], "paper": actual[row["date"]],
              "restated": row["equity"]} for row in replay["ledger"] if row["date"] in actual]
    return {"status": "completed", "observed_sessions": len(curve), "curve": curve,
            "paper_ending_equity": rows[-1].result["ledger"][-1]["equity"],
            "restated_ending_equity": replay["ledger"][-1]["equity"],
            "paper_filled": sum(order["filled"] > 0 for row in rows[1:]
                                for order in row.result["orders"]),
            "restated_filled": replay["metrics"]["filled_orders"]}
