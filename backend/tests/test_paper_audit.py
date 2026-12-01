from datetime import date, datetime, timedelta

import pytest
from test_execution_research import memory_session

from app.api.paper import detail
from app.models import PaperPortfolio, PaperSession
from app.services.paper_audit import audit_latest


def close(day, *, first=False):
    return PaperSession(
        portfolio_id=1, trade_date=day, frozen_at=datetime(2026, 1, 1),
        # This target is for the next day. Never subtract it from today's position.
        signal={"execution_date": str(day + timedelta(days=1)), "rebalance": True,
                "targets": {"000001": 900}},
        result={"start_cash_observation": first, "state": {"peak": 10000},
                "ledger": [{"equity": 9000, "positions": {"000001": 350},
                            "locked_shares": {"000001": 50}, "market_value": 3960,
                            "risk_stop": False}], "orders": [], "benchmark_equity": 10000,
                "corporate_actions": []},
    )


def test_audit_matches_yesterdays_target_and_includes_locked_shares():
    day = date(2026, 3, 4)
    prior, today = close(day), close(day + timedelta(days=1))
    prior.signal["targets"]["000001"] = 600
    today.result["orders"] = [
        {"requested": 400, "filled": 300, "reason": "cash_lot_or_capacity"},
        {"requested": 100, "filled": 0, "reason": "open_at_price_limit"},
    ]
    audit = audit_latest(today, prior)
    assert audit["signal_date"] == str(day)
    assert audit["positions"] == [{"symbol": "000001", "target": 600, "listed": 350,
                                   "locked": 50, "gap": -200}]
    assert audit["fill_ratio"] == 0.6
    assert audit["shortfall_reasons"] == {"cash_lot_or_capacity": 1, "open_at_price_limit": 1}
    assert audit["equity_exposure"] == pytest.approx(0.44)
    assert audit["drawdown"] == pytest.approx(0.1)


@pytest.mark.parametrize("mode", ["hold", "first_freeze", "missing_baseline"])
def test_missing_target_is_not_reported_as_zero(mode):
    day = date(2026, 3, 3)
    prior = close(day)
    prior.signal.update(rebalance=False, targets={})
    today = close(day + timedelta(days=1 if mode == "hold" else 5), first=mode == "first_freeze")
    audit = audit_latest(today, prior if mode != "first_freeze" else None)
    assert audit["target_status"] == mode
    assert audit["fill_ratio"] is None
    assert audit["positions"][0]["target"] is None and audit["positions"][0]["gap"] is None


def test_observation_counts_all_booked_days_not_just_the_detail_window():
    day = date(2026, 1, 1)
    with memory_session() as db:
        db.add(PaperPortfolio(id=1, name="audit case", config={}, start_date=day))
        db.commit()
        empty = detail(1, db)
        assert empty["audit"] is None
        assert empty["observation"]["execution_days"] == 0
        db.add_all(close(day + timedelta(days=i), first=i == 0) for i in range(123))
        db.commit()
        payload = detail(1, db)
        assert len(payload["sessions"]) == 120
        assert payload["observation"] == {"booked_closes": 123, "execution_days": 122,
                                          "review_after": 60}
        assert payload["audit"]["as_of"] == str(day + timedelta(days=122))
