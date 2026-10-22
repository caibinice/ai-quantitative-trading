from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.models import (
    ExecutionBar,
    IndexPrice,
    NewsItem,
    PracticeRun,
    SentimentAnalysis,
    Stock,
    TradingCalendar,
)
from app.schemas import ExecutionPolicy, PracticeRequest, StrategyParameters
from app.services.execution import simulate_execution
from app.services.execution_data import sync_execution_data
from app.services.practice import (
    inspect_snapshot,
    load_snapshot,
    review_evidence,
    run_practice,
    snapshot_digest,
)
from app.services.task_queue import enqueue_task
from scripts.replay_practice import replay_bundle


def fixture_data(**execution):
    days = pd.bdate_range("2025-01-02", periods=100).strftime("%Y-%m-%d").tolist()
    parameters = StrategyParameters(momentum_window=5, minimum_momentum=-1,
                                    sentiment_threshold=-1, top_n=1)
    policy = ExecutionPolicy(commission_rate=0, minimum_commission=0, sell_tax_rate=0,
                             slippage_bps=0, max_position_weight=1, cash_buffer=0,
                             rebalance_days=1, **execution)
    request = PracticeRequest(symbols=["000001"], start_date=days[10], end_date=days[-1],
                              parameters=parameters, execution=policy)
    snapshot = {"calendar": days, "calendar_records": [
        {"date": str(day.date()), "is_open": day.weekday() < 5, "source": "tushare-pro"}
        for day in pd.date_range(days[0], days[-1])],
        "bars": {"000001": [{"date": day, "open": 10.0, "close": 10.0, "high": 11.0,
                             "low": 9.0, "volume_shares": 1_000_000, "amount_cny": 10_000_000,
                             "up_limit": 11.0, "down_limit": 9.0, "adj_factor": 1.0,
                             "source": "tushare-pro", "adjustment": "raw"} for day in days]},
        "events": [], "benchmark": [{"date": day, "close": 100.0, "source": "tushare-pro"}
                                     for day in days]}
    return snapshot, request


def test_open_execution_does_not_earn_pre_entry_overnight_gap():
    snapshot, request = fixture_data()
    snapshot["bars"]["000001"][10].update(open=10.5, close=10.5)
    result = simulate_execution(snapshot, request)
    assert result["orders"][0]["signal_date"] < result["orders"][0]["date"]
    assert result["orders"][0]["price"] == 10.5
    assert result["ledger"][0]["equity"] == 100_000


def test_lots_capacity_and_cash_are_enforced_without_today_volume_lookahead():
    snapshot, request = fixture_data()
    snapshot["bars"]["000001"][10]["volume_shares"] = 1_000_000_000
    request.parameters.initial_capital = 1_000_000
    result = simulate_execution(snapshot, request)
    assert result["orders"][0]["filled"] == 10_000
    assert result["orders"][0]["status"] == "partial"
    for entry in result["ledger"]:
        assert entry["cash"] >= 0
        assert entry["equity"] == pytest.approx(entry["cash"] + entry["market_value"], abs=0.001)
        assert all(quantity % 100 == 0 for quantity in entry["positions"].values())


def test_expensive_stock_does_not_create_fractional_shares():
    snapshot, request = fixture_data()
    request.parameters.initial_capital = 500
    result = simulate_execution(snapshot, request)
    assert result["metrics"]["filled_orders"] == 0
    assert result["ledger"][-1]["cash"] == 500


@pytest.mark.parametrize("change,reason", [
    ({"open": 11}, "open_at_price_limit"),
    ({"volume_shares": 0}, "suspended_or_missing_bar"),
    ({"up_limit": None}, "missing_price_limits"),
])
def test_unfillable_orders_are_rejected(change, reason):
    snapshot, request = fixture_data()
    snapshot["bars"]["000001"][10].update(change)
    result = simulate_execution(snapshot, request)
    assert result["orders"][0]["filled"] == 0
    assert result["orders"][0]["reason"] == reason
    assert result["ledger"][0]["cash"] == 100_000


def test_missing_bar_is_not_a_forward_filled_fill():
    snapshot, request = fixture_data()
    del snapshot["bars"]["000001"][10]
    result = simulate_execution(snapshot, request)
    assert result["orders"][0]["reason"] == "suspended_or_missing_bar"
    assert result["ledger"][0]["market_value"] == 0


def test_drawdown_stop_is_next_day_and_sell_tax_is_asymmetric():
    snapshot, request = fixture_data()
    request.execution.minimum_commission = 5
    request.execution.sell_tax_rate = 0.0005
    request.execution.max_drawdown = 0.05
    snapshot["bars"]["000001"][10].update(close=9)
    snapshot["bars"]["000001"][11].update(open=9, down_limit=8)
    result = simulate_execution(snapshot, request)
    first, second = result["orders"][:2]
    assert first["side"] == "buy" and first["tax"] == 0 and first["commission"] == 5
    assert second["side"] == "sell" and second["date"] > first["date"]
    assert second["tax"] == pytest.approx(second["filled"] * second["price"] * 0.0005)
    assert result["ledger"][0]["positions"]["000001"] > 0
    assert result["ledger"][1]["positions"]["000001"] == 0
    assert result["metrics"]["max_drawdown"] < -0.05


def test_limit_down_retains_position_until_sell_can_fill():
    snapshot, request = fixture_data()
    request.execution.max_drawdown = 0.05
    snapshot["bars"]["000001"][10].update(close=9)
    snapshot["bars"]["000001"][11].update(open=9)
    result = simulate_execution(snapshot, request)
    assert result["orders"][1]["reason"] == "open_at_price_limit"
    assert result["ledger"][1]["positions"]["000001"] > 0
    assert result["ledger"][2]["positions"]["000001"] == 0


def test_after_close_or_late_model_event_cannot_drive_next_open():
    snapshot, request = fixture_data()
    request.parameters.sentiment_threshold = 0.5
    prior = snapshot["calendar"][9]
    event = {"symbol": "000001", "score": 1.0, "confidence": 1.0, "model": "real-model",
             "source": "exchange", "published_at": f"{prior}T15:30:00+08:00",
             "available_at": f"{prior}T15:31:00+08:00"}
    snapshot["events"] = [event]
    result = simulate_execution(snapshot, request)
    assert result["ledger"][0]["positions"]["000001"] == 0
    assert result["ledger"][1]["positions"]["000001"] > 0
    event["published_at"] = f"{prior}T10:00:00+08:00"
    event["available_at"] = "2026-01-01T00:00:00Z"
    assert simulate_execution(snapshot, request)["metrics"]["filled_orders"] == 0


def test_heuristic_and_demo_events_do_not_masquerade_as_model_factor():
    snapshot, request = fixture_data()
    request.parameters.sentiment_threshold = 0.5
    prior = snapshot["calendar"][9]
    for model, source in [("heuristic-v1", "exchange"), ("model", "demo")]:
        snapshot["events"] = [{"symbol": "000001", "score": 1, "confidence": 1,
                               "model": model, "source": source,
                               "published_at": f"{prior}T10:00:00+08:00",
                               "available_at": f"{prior}T10:01:00+08:00"}]
        assert simulate_execution(snapshot, request)["metrics"]["filled_orders"] == 0


@pytest.mark.parametrize("field,value", [("adj_factor", 2), ("up_limit", None),
                                         ("source", "demo"), ("open", -1)])
def test_data_gate_rejects_actions_missing_limits_demo_and_invalid_prices(field, value):
    snapshot, request = fixture_data()
    snapshot["bars"]["000001"][15][field] = value
    assert not inspect_snapshot(snapshot, request)["passed"]


def test_missing_benchmark_and_calendar_fail_closed():
    snapshot, request = fixture_data()
    assert inspect_snapshot(snapshot, request)["passed"]
    snapshot["benchmark"].pop()
    snapshot["calendar_records"].pop()
    quality = inspect_snapshot(snapshot, request)
    assert "incomplete_real_index_benchmark" in quality["problems"]
    assert "incomplete_calendar" in quality["problems"]


def memory_session():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return Session(engine, expire_on_commit=False)


def save_snapshot(db, snapshot):
    for row in snapshot["calendar_records"]:
        db.add(TradingCalendar(trade_date=date.fromisoformat(row["date"]),
                               is_open=row["is_open"], source=row["source"]))
    for symbol, bars in snapshot["bars"].items():
        for bar in bars:
            db.add(ExecutionBar(symbol=symbol, trade_date=date.fromisoformat(bar["date"]),
                                data={key: value for key, value in bar.items() if key != "date"}))
    for row in snapshot["benchmark"]:
        db.add(IndexPrice(symbol="000300", trade_date=date.fromisoformat(row["date"]),
                          open=row["close"], high=row["close"], low=row["close"],
                          close=row["close"], source=row["source"]))
    db.commit()


def test_workflow_persists_real_observations_idempotently_and_deterministic_replay():
    snapshot, request = fixture_data()
    with memory_session() as db:
        save_snapshot(db, snapshot)
        run = run_practice(db, request, 1)
        assert run.status == "completed"
        assert len(run.events) == 6
        assert run.result["review"]["status"] == "skipped"
        assert not run.result["evidence"]["risk_gate"]["live_trading_approved"]
        reasons = run.result["evidence"]["risk_gate"]["reasons"]
        assert "ai_incremental_value_not_demonstrated" in reasons
        replay = simulate_execution(deepcopy(run.snapshot), PracticeRequest(**run.request))
        assert replay == run.result["execution"]
        assert run.snapshot_hash == snapshot_digest(run.snapshot)
        assert run_practice(db, request, 1).id == run.id
        assert len(db.scalars(select(PracticeRun)).all()) == 1
        bar = db.scalar(select(ExecutionBar))
        bar.data = {**bar.data, "close": 999}
        db.commit()
        assert snapshot_digest(run.snapshot) == run.snapshot_hash


def test_blocked_workflow_never_calls_model_or_simulator(monkeypatch):
    with memory_session() as db:
        monkeypatch.setattr("app.services.practice.simulate_execution",
                            lambda *_args, **_kwargs: pytest.fail("must not execute"))
        monkeypatch.setattr("app.services.practice.review_evidence",
                            lambda *_args: pytest.fail("must not call model"))
        _, request = fixture_data()
        request.ai_review = True
        run = run_practice(db, request, 9)
        assert run.status == "blocked"
        assert len(run.events) == 1
        assert run.result["decision"] == "repair_data_first"


def test_snapshot_availability_includes_ingestion_and_analysis_time():
    _, request = fixture_data()
    with memory_session() as db:
        db.add(Stock(symbol="000001"))
        db.add(NewsItem(symbol="000001", title="test", published_at=datetime(2025, 1, 20, 10),
                        fetched_at=datetime(2025, 1, 20, 3), content_hash="hash",
                        sentiment=SentimentAnalysis(score=0.8, confidence=0.9, label="利好",
                            model="model-v1", analyzed_at=datetime(2025, 2, 1, 1))))
        db.commit()
        event = load_snapshot(db, request)["events"][0]
        assert pd.Timestamp(event["available_at"]) == pd.Timestamp("2025-02-01T01:00:00Z")
        assert event["published_at"].endswith("+08:00")


def test_model_review_rejects_unknown_evidence_and_does_not_invent_fallback(monkeypatch):
    settings = SimpleNamespace(llm_enabled=True, llm_api_key="secret", llm_api_key_backup="",
                               llm_model="test-model", llm_thinking_enabled=False,
                               llm_base_url="https://example.invalid", llm_timeout_seconds=10)
    monkeypatch.setattr("app.services.practice.get_settings", lambda: settings)
    def fake_post(*_args, **_kwargs):
        return httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"), json={
            "choices": [{"message": {"content": '{"summary":"test","claims":'
                '[{"text":"fake","evidence_ids":["invented"]}],"next_experiments":[]}'}}]})
    monkeypatch.setattr("app.services.practice.httpx.post", fake_post)
    result = review_evidence({"execution": {"total_return": 0}})
    assert result["status"] == "unavailable"
    assert result["model"] is None
    assert "secret" not in str(result)


def test_execution_task_dedup_and_api_auth_validation():
    _, request = fixture_data()
    with memory_session() as db:
        first = enqueue_task(db, "practice_research", request.model_dump(mode="json"))
        second = enqueue_task(db, "practice_research", request.model_dump(mode="json"))
        assert first.id == second.id
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            response = client.post("/api/practice/runs", json=request.model_dump(mode="json"))
            assert response.status_code == 401
            assert client.get("/api/practice/coverage").json() == []
            assert client.get("/api/practice/runs/999").status_code == 404
        finally:
            app.dependency_overrides.clear()


@pytest.mark.parametrize("symbols", [["688001"], ["830001"], ["000001;DROP"], []])
def test_unsupported_instruments_and_invalid_symbols_are_rejected(symbols):
    _, request = fixture_data()
    with pytest.raises(ValueError):
        PracticeRequest(**{**request.model_dump(), "symbols": symbols})


def test_raw_execution_sync_converts_hands_and_thousands_to_shares_and_cny():
    _, request = fixture_data()
    day = request.start_date
    class FakeClient:
        def query(self, name, *_args):
            return {
                "trade_cal": [{"cal_date": day.strftime("%Y%m%d"), "is_open": 1}],
                "daily": [{"trade_date": day.strftime("%Y%m%d"), "open": 10, "high": 11,
                           "low": 9, "close": 10, "vol": 123, "amount": 456}],
                "adj_factor": [{"trade_date": day.strftime("%Y%m%d"), "adj_factor": 2}],
                "stk_limit": [{"trade_date": day.strftime("%Y%m%d"), "up_limit": 11,
                               "down_limit": 9}],
            }[name]
    provider = SimpleNamespace(client=FakeClient(), source="tushare-pro",
                               _stock_ts_code=lambda value: value + ".SZ",
                               index_prices=lambda *_args: [])
    with memory_session() as db:
        sync_execution_data(db, request, provider=provider)
        sync_execution_data(db, request, provider=provider)
        items = db.scalars(select(ExecutionBar)).all()
        assert len(items) == 1
        assert items[0].data["volume_shares"] == 12300
        assert items[0].data["amount_cny"] == 456000
        assert items[0].data["open"] == 10  # Not qfq 20.


def test_snapshot_api_offline_replay_and_tamper_detection():
    snapshot, request = fixture_data()
    with memory_session() as db:
        save_snapshot(db, snapshot)
        run = run_practice(db, request, 1)
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            history = client.get("/api/practice/runs").json()
            assert history[0]["id"] == run.id
            assert "snapshot" not in history[0]
            detail = client.get(f"/api/practice/runs/{run.id}").json()
            assert "snapshot" not in detail
            assert detail["events"][0]["output"]["passed"]
            bundle = client.get(f"/api/practice/runs/{run.id}/snapshot").json()
            assert replay_bundle(bundle)["execution"] == run.result["execution"]
            bundle["snapshot"]["bars"]["000001"][0]["close"] = 999
            with pytest.raises(ValueError, match="SHA-256"):
                replay_bundle(bundle)
        finally:
            app.dependency_overrides.clear()


def test_buy_order_respects_position_budget_after_opening_gap():
    snapshot, request = fixture_data()
    request.execution.max_position_weight = 0.3
    snapshot["bars"]["000001"][10].update(open=10.9, close=10.9)
    first = simulate_execution(snapshot, request)["orders"][0]
    assert first["filled"] * first["price"] <= 30_000
    metrics = simulate_execution(snapshot, request)["metrics"]
    assert "trade_count" not in metrics
    assert metrics["traded_sessions"] <= metrics["filled_orders"]


def test_future_changes_do_not_affect_earlier_order_ledger():
    snapshot, request = fixture_data()
    original = simulate_execution(snapshot, request)
    changed = deepcopy(snapshot)
    for bar in changed["bars"]["000001"][60:]:
        bar.update(open=9.5, close=9.5)
    perturbed = simulate_execution(changed, request)
    cutoff = snapshot["calendar"][60]
    assert [row for row in original["ledger"] if row["date"] < cutoff] == [
        row for row in perturbed["ledger"] if row["date"] < cutoff]


def test_valid_model_review_records_actual_model_usage_and_known_evidence(monkeypatch):
    settings = SimpleNamespace(llm_enabled=True, llm_api_key="secret", llm_api_key_backup="",
                               llm_model="test-model", llm_thinking_enabled=True,
                               llm_base_url="https://example.invalid", llm_timeout_seconds=10,
                               llm_reasoning_effort="max")
    monkeypatch.setattr("app.services.practice.get_settings", lambda: settings)
    def fake_post(*_args, **kwargs):
        assert kwargs["json"]["thinking"] == {"type": "enabled"}
        return httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"), json={
            "choices": [{"message": {"content": '{"summary":"test","claims":'
                '[{"text":"observed","evidence_ids":["execution"]}],"next_experiments":[]}'}}],
            "usage": {"total_tokens": 123}})
    monkeypatch.setattr("app.services.practice.httpx.post", fake_post)
    review = review_evidence({"execution": {"total_return": 0}})
    assert review["status"] == "completed"
    assert review["model"] == "test-model"
    assert review["usage"]["total_tokens"] == 123
