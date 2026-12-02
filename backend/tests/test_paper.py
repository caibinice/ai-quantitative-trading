from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_execution_research import corporate_fixture, fixture_data, memory_session, save_snapshot

from app.core.database import get_db
from app.core.time import SHANGHAI
from app.main import app
from app.models import PaperPortfolio, PaperSession
from app.schemas import PaperPortfolioRequest
from app.services.dividend_tax import add_lot, allocate_dividend, dividend_rate, sell_fifo
from app.services.execution import simulate_execution
from app.services.market_revisions import read_revisions, record_revisions
from app.services.paper import advance_paper, paper_comparison


def test_fifo_natural_month_year_and_partial_sales():
    assert dividend_rate("2024-01-31", "2024-02-29") == Decimal("0.2")
    assert dividend_rate("2024-01-31", "2024-03-01") == Decimal("0.1")
    assert dividend_rate("2024-02-29", "2025-02-28") == Decimal("0.1")
    assert dividend_rate("2024-02-29", "2025-03-01") == Decimal(0)
    lots = []
    add_lot(lots, "2024-01-01", 100)
    add_lot(lots, "2025-02-10", 200)
    allocate_dividend(lots, "2025-02-20", Decimal("1.25"))
    details = sell_fifo(lots, 250, "2025-02-21")
    assert [(row["shares"], row["cash_tax"]) for row in details] == [(100, 0), (150, 37.5)]
    assert lots[0]["shares"] == 50
    assert sell_fifo(lots, 50, "2025-03-15")[0]["cash_tax"] == 6.25


def test_corporate_cash_received_gross_and_fifo_debited_when_shares_later_sell():
    snapshot, request = corporate_fixture()
    request.execution.dividend_tax_mode = "cn_individual_fifo"
    request.execution.rebalance_days = 2
    request.execution.max_drawdown = 0.01
    row = snapshot["bars"]["000001"][17]
    row.update(close=8.0)
    events = simulate_execution(snapshot, request)["corporate_actions"]
    cash = next(row for row in events if row["type"] == "cash_credit")
    assert cash["net_cash"] == 6500
    assert cash["cash_tax"] == 0
    tax = [row for row in events if row["type"] == "dividend_tax_debited"]
    assert tax and tax[0]["date"] > cash["date"] and tax[0]["cash_tax"] == 1300


def test_rights_halt_charge_and_listing_credit():
    snapshot, request = fixture_data()
    request.execution.rebalance_days = 60
    request.execution.max_position_weight = 0.5
    days = snapshot["calendar"]
    rights = {"kind": "rights", "record_date": days[11], "ex_date": days[15],
              "pay_start": days[12], "pay_end": days[14], "share_list_date": days[18],
              "announced_date": days[8], "ratio": 0.4, "pricing_ratio": 0.37, "price": 5,
              "cash_per_share": 0, "shares_per_share": 0,
              "source_url": "https://static.cninfo.com.cn/official.pdf"}
    snapshot["corporate_actions"] = {"000001": [rights]}
    bars = snapshot["bars"]["000001"]
    reference = (10 + 0.37 * 5) / 1.37
    for bar in bars[15:]:
        bar.update(open=8.65, close=8.65, low=8, high=9, up_limit=9.5, down_limit=7.8,
                   pre_close=round(reference, 2), adj_factor=10 / reference)
    del bars[12:15]
    from app.services.practice import inspect_snapshot

    assert inspect_snapshot(snapshot, request)["passed"]
    result = simulate_execution(snapshot, request)
    sub, listing = result["corporate_actions"]
    assert sub["subscribed_shares"] == 2000 and sub["cash_paid"] == 10000
    assert result["ledger"][2]["rights_pending_cost"] == 10000
    assert result["ledger"][2]["equity"] == 100000
    assert result["ledger"][5]["locked_shares"]["000001"] == 2000
    assert listing["date"] == days[18]
    assert result["ledger"][8]["positions"]["000001"] == 7000
    request.execution.rights_policy = "skip"
    declined = simulate_execution(snapshot, request)["corporate_actions"]
    assert len(declined) == 1 and declined[0]["subscribed_shares"] == 0


def test_market_revisions_cutoff_and_repeat_are_stable():
    dates = [datetime(2026, 1, 2, 10, 0, 0, micro, tzinfo=UTC) for micro in (10, 20, 30)]
    with memory_session() as db:
        for kind, series, data, revision in [
            ("calendar", "SSE", {"is_open": False}, {"is_open": True}),
            ("index", "000300", {"close": 100}, {"close": 99}),
            ("dividend", "000001", {"events": []}, {"events": [{"cash": 1}]}),
            ("rights", "000001", {"ratio": 0.4}, {"ratio": 0.3}),
        ]:
            key = "2026-01-02" if kind != "dividend" else "feed"
            assert record_revisions(db, kind, series, {key: data}, observed_at=dates[0]) == 1
            db.commit()
            assert record_revisions(db, kind, series, {key: revision}, observed_at=dates[1]) == 1
            db.commit()
            assert record_revisions(db, kind, series, {key: revision}, observed_at=dates[2]) == 0
            assert read_revisions(db, kind, [series], as_of=dates[0])[(series, key)] | {
                "observed_at": None} == data | {"observed_at": None}


def test_pending_rights_become_sellable_only_after_listing_revision():
    snapshot, request = fixture_data()
    days = snapshot["calendar"]
    action = {"kind": "rights", "record_date": days[10], "pay_start": days[11],
              "pay_end": days[11], "ex_date": days[12], "share_list_date": None,
              "ratio": 0.4, "pricing_ratio": 0.4, "price": 5,
              "cash_per_share": 0, "shares_per_share": 0,
              "source_url": "https://static.cninfo.com.cn/official.pdf"}
    request.execution.max_position_weight = 0.5
    snapshot["corporate_actions"] = {"000001": [action]}
    state = {}
    for i in range(10, 15):
        day = date.fromisoformat(days[i])
        if i == 14:
            action["share_list_date"] = days[14]
        result = simulate_execution(snapshot, request.model_copy(update={
            "start_date": day, "end_date": day,
        }), initial_state=state, frozen_signal={"rebalance": i == 10,
                                                "targets": {"000001": 5000}})
        state = result["state"]
        if i == 13:
            assert state["positions"]["000001"] == 5000 and state["shares_pending"]
    assert state["positions"]["000001"] == 7000 and not state["shares_pending"]


def test_unbounded_revision_lookup_does_not_assume_punctuation_sorts_last():
    with memory_session() as db:
        for key in ("2026-08-21", "feed", "中证"):
            record_revisions(db, "mixed", "SSE", {key: {"value": key}})
        db.commit()
        assert set(read_revisions(db, "mixed", ["SSE"])) == {
            ("SSE", "2026-08-21"), ("SSE", "feed"), ("SSE", "中证"),
        }


def paper_fixture(db):
    snapshot, request = fixture_data()
    save_snapshot(db, snapshot)
    record_revisions(db, "calendar", "SSE", {row["date"]: row
                                             for row in snapshot["calendar_records"]})
    config = PaperPortfolioRequest(symbols=request.symbols, parameters=request.parameters,
                                   execution=request.execution)
    portfolio = PaperPortfolio(name=config.name, start_date=request.start_date,
                               config=config.model_dump(mode="json"))
    db.add(portfolio)
    db.commit()
    return portfolio, snapshot["calendar"][10:16]


def after_close(day: str) -> datetime:
    return datetime.fromisoformat(f"{day}T19:25:00").replace(tzinfo=SHANGHAI)


def test_paper_uses_frozen_targets_and_skips_duplicates():
    from app.models import ExecutionBar

    with memory_session() as db:
        portfolio, days = paper_fixture(db)
        early = after_close(days[0]).replace(hour=12)
        assert advance_paper(db, portfolio.id, now=early)["status"] == "waiting_for_close"
        assert advance_paper(db, portfolio.id, now=after_close(days[0]))["status"] == "booked"
        first = db.scalar(select(PaperSession))
        assert first.result["orders"] == []
        assert first.signal["execution_date"] == days[1]
        audit = first.signal["decision_audit"]
        assert audit["signal_date"] == days[0] and audit["execution_date"] == days[1]
        assert audit["candidates"][0]["target_shares"] == first.signal["targets"]["000001"]
        frozen = deepcopy(first.signal)
        previous = db.scalar(select(ExecutionBar).where(
            ExecutionBar.trade_date == date.fromisoformat(days[0])))
        # Changing T's quote after cutoff must not change the stored target or liquidity inputs.
        previous.data = {**previous.data, "volume_shares": 0, "amount_cny": 0}
        db.commit()
        repeated = advance_paper(db, portfolio.id, now=after_close(days[0]))
        assert repeated["status"] == "already_booked"
        assert advance_paper(db, portfolio.id, now=after_close(days[1]))["status"] == "booked"
        rows = list(db.scalars(select(PaperSession).order_by(PaperSession.trade_date)))
        assert rows[0].signal == frozen
        assert len(rows) == 2
        assert rows[1].result["orders"][0]["requested"] == frozen["targets"]["000001"]
        assert rows[1].result["orders"][0]["signal_date"] == days[0]
        assert rows[1].result["orders"][0]["filled"] > 0
        comparison = paper_comparison(db, portfolio)
        assert comparison["status"] == "completed" and comparison["observed_sessions"] == 1


def test_paper_gap_blocks_without_fabricating_a_session():
    with memory_session() as db:
        portfolio, days = paper_fixture(db)
        advance_paper(db, portfolio.id, now=after_close(days[0]))
        with pytest.raises(ValueError, match="paper_signal_gap"):
            advance_paper(db, portfolio.id, now=after_close(days[2]))
        assert len(list(db.scalars(select(PaperSession)))) == 1


def test_trading_calendar_tracks_the_actual_weekend_boundary():
    with memory_session() as db:
        portfolio, days = paper_fixture(db)
        friday = next(day for day in days if date.fromisoformat(day).weekday() == 4)
        saturday = str(date.fromisoformat(friday) + timedelta(days=1))
        booked = advance_paper(db, portfolio.id, now=after_close(friday))
        assert pd.Timestamp(booked["execution_date"]).weekday() == 0
        closed = advance_paper(db, portfolio.id, now=after_close(saturday))
        assert closed["status"] == "market_closed"


def test_paper_writes_require_site_action_auth():
    with memory_session() as db:
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            assert client.get("/api/paper").status_code == 200
            assert client.post("/api/paper", json={"symbols": ["000001"]}).status_code == 401
            assert client.post("/api/paper/rights", json={}).status_code == 401
            assert client.post("/api/paper/1/run").status_code == 401
            assert client.post("/api/paper/1/stop").status_code == 401
        finally:
            app.dependency_overrides.clear()
