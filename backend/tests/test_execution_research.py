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
    ExecutionBarVersion,
    IndexPrice,
    NewsItem,
    PracticeRun,
    SentimentAnalysis,
    SentimentVintage,
    Stock,
    TradingCalendar,
)
from app.schemas import ExecutionPolicy, PracticeRequest, StrategyParameters
from app.services.corporate_actions import normalize_actions
from app.services.execution import signal_impact, simulate_execution
from app.services.execution_data import sync_execution_data
from app.services.execution_walkforward import run_execution_walk_forward
from app.services.practice import (
    inspect_snapshot,
    load_snapshot,
    review_evidence,
    run_practice,
    snapshot_digest,
)
from app.services.sentiment_history import append_vintage, capture_news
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
        replay = simulate_execution(deepcopy(run.snapshot), PracticeRequest(**run.request),
                                    explain_signals=True)
        assert replay == run.result["execution"]
        bundle = {"snapshot": run.snapshot, "snapshot_hash": run.snapshot_hash}
        assert replay_bundle(bundle)["signal_impact"] == run.result["evidence"]["signal_impact"]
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
                "dividend": [],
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
        versions = list(db.scalars(select(ExecutionBarVersion)))
        assert len(versions) == 1  # A byte-for-byte equivalent re-sync is not a revision.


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


def corporate_fixture():
    snapshot, request = fixture_data()
    request.execution.rebalance_days = 60
    days = snapshot["calendar"]
    event = {"record_date": days[11], "ex_date": days[12], "pay_date": days[15],
             "share_list_date": days[16], "announced_date": days[7],
             "cash_per_share": 0.65, "shares_per_share": 0.1}
    snapshot["corporate_actions"] = {"000001": [event]}
    for bar in snapshot["bars"]["000001"][12:]:
        bar.update(open=8.5, close=8.5, low=8.0, high=9.0, up_limit=9.35, down_limit=7.65,
                   pre_close=8.5, adj_factor=10 / 8.5)
    return snapshot, request


def test_distributions_are_reconciled_and_only_settle_on_the_right_day():
    snapshot, request = corporate_fixture()
    report = inspect_snapshot(snapshot, request)
    assert report["passed"], report
    result = simulate_execution(snapshot, request)
    ex = result["ledger"][2]
    assert ex["positions"]["000001"] == 10_000
    assert ex["locked_shares"]["000001"] == 1000
    assert ex["dividend_receivable"] == 5200
    assert ex["cash"] == 0
    # 11,000 economic shares × 8.50 + 6,500 gross cash − 1,300 simulated tax.
    assert ex["equity"] == 98_700
    assert result["ledger"][5]["cash"] == 5200
    assert result["ledger"][5]["dividend_receivable"] == 0
    assert result["ledger"][6]["positions"]["000001"] == 11_000
    assert result["ledger"][6]["equity"] == ex["equity"]
    assert [event["type"] for event in result["corporate_actions"]] == [
        "entitlement", "cash_credit", "share_credit"
    ]


def test_ex_date_buyer_does_not_receive_distribution():
    snapshot, request = corporate_fixture()
    request.start_date = date.fromisoformat(snapshot["calendar"][12])
    assert not simulate_execution(snapshot, request)["corporate_actions"]


def test_unexplained_rights_like_adjustment_and_conflicts_are_blocked():
    snapshot, request = corporate_fixture()
    event = snapshot["corporate_actions"]["000001"][0]
    event["cash_per_share"] = 0.30
    problems = inspect_snapshot(snapshot, request)["problems"]
    assert "000001:corporate_action_factor_mismatch" in problems
    snapshot["corporate_actions"]["000001"].append({**event, "cash_per_share": 0.65})
    assert "000001:corporate_action_conflicting_source" in inspect_snapshot(snapshot, request)[
        "problems"]


def test_tushare_identical_implementations_are_not_double_counted():
    base = {"div_proc": "实施", "record_date": "20260625", "ex_date": "20260626",
            "pay_date": "20260626", "ann_date": "20260417", "imp_ann_date": "20260622",
            "stk_div": 0, "cash_div_tax": 28.02423}
    results = normalize_actions([base, {**base, "ann_date": "20260612"},
                                 {**base, "div_proc": "预案"}])
    assert len(results) == 1
    assert results[0]["cash_per_share"] == 28.02423
    assert results[0]["record_date"] == "2026-06-25"


def test_walk_forward_keeps_book_and_training_ends_before_every_test():
    snapshot, request = fixture_data()
    request = PracticeRequest(**{**request.model_dump(), "walk_forward": {
        "train_sessions": 20, "test_sessions": 10, "momentum_windows": [5, 6]
    }})
    request.execution.minimum_commission = 5
    result = run_execution_walk_forward(snapshot, request)
    assert result["status"] == "completed"
    assert len(result["windows"]) == 7
    assert all(fold["train_end"] < fold["test_start"] for fold in result["windows"])
    assert result["windows"][1]["starting_positions"]["000001"] != 0
    assert result["windows"][1]["starting_equity"] == result["windows"][0]["ending_equity"]
    assert result["windows"][0]["first_session_costs"] == 5
    assert result["windows"][1]["first_session_costs"] == 0
    changed = deepcopy(snapshot)
    for bar in changed["bars"]["000001"][30:]:
        bar.update(open=9.5, close=9.5)
    revised = run_execution_walk_forward(changed, request)
    assert result["windows"][0]["candidates"] == revised["windows"][0]["candidates"]


def test_walk_forward_forced_parameter_swap_sells_then_buys_with_costs(monkeypatch):
    snapshot, request = fixture_data()
    snapshot["bars"]["000002"] = deepcopy(snapshot["bars"]["000001"])
    dates = snapshot["calendar"]
    request = PracticeRequest(**{**request.model_dump(), "symbols": ["000001", "000002"],
                                "walk_forward": {"train_sessions": 20, "test_sessions": 10,
                                                 "momentum_windows": [5, 10]}})
    request.execution.minimum_commission = 5
    # Arrange different winners for the two candidate windows at the second test boundary.
    b = snapshot["bars"]["000002"]
    b[39].update(close=10.25)
    b[29].update(close=9.25)
    b[34].update(close=10.9)

    def controlled_training(data, req, **kwargs):
        if "parameter_schedule" in kwargs:
            return simulate_execution(data, req, **kwargs)
        best = 5 if str(req.start_date) == dates[10] else 10
        return {"metrics": {"filled_orders": 1, "total_return": 0,
                            "sharpe_ratio": float(req.parameters.momentum_window == best)}}

    monkeypatch.setattr(
        "app.services.execution_walkforward.simulate_execution", controlled_training
    )
    report = run_execution_walk_forward(snapshot, request)
    second = report["windows"][1]
    assert second["starting_positions"]["000001"] > 0
    assert second["selected_window"] == 10
    fills = [row for row in report["execution"]["orders"]
             if row["date"] == second["test_start"] and row["filled"]]
    assert [(row["side"], row["symbol"]) for row in fills] == [
        ("sell", "000001"), ("buy", "000002")
    ]
    assert second["first_session_costs"] == 10


def test_immutable_news_versions_are_selected_by_decision_time_and_model():
    snapshot, request = fixture_data()
    days = snapshot["calendar"]
    request.parameters.sentiment_threshold = 0.5
    initial = {"id": 8, "symbol": "000001", "source": "notice", "model": "model-a",
               "published_at": f"{days[9]}T10:00:00+08:00",
               "available_at": f"{days[9]}T11:00:00+08:00", "score": 1, "confidence": 1}
    snapshot["events"] = [initial, {**initial, "model": "model-b", "score": -1,
                                   "available_at": f"{days[10]}T11:00:00+08:00"}]
    baseline = simulate_execution(snapshot, request)
    assert baseline["orders"][0]["side"] == "buy"
    assert baseline["orders"][1]["side"] == "sell"
    request.sentiment_model = "model-a"
    fixed_model = simulate_execution(snapshot, request)
    assert fixed_model["ledger"][1]["positions"]["000001"] > 0


def test_snapshot_reads_old_raw_revision_and_archived_article_without_exposing_content():
    snapshot, request = fixture_data()
    with memory_session() as db:
        save_snapshot(db, snapshot)
        bar = db.scalar(select(ExecutionBar).order_by(ExecutionBar.trade_date))
        db.add(ExecutionBarVersion(symbol=bar.symbol, trade_date=bar.trade_date,
                                   data=bar.data, observed_at=datetime(2025, 6, 1)))
        bar.data = {**bar.data, "close": 11}
        bar.updated_at = datetime(2025, 6, 5)
        db.add(Stock(symbol="000001"))
        news = NewsItem(symbol="000001", title="original", content="Original archived body",
                        published_at=datetime(2025, 1, 20, 10), content_hash="history",
                        fetched_at=datetime(2025, 1, 20, 3))
        db.add(news)
        db.flush()
        analysis = SentimentAnalysis(model="model-a", score=1, confidence=1,
                                     label="利好", analyzed_at=datetime(2025, 1, 20, 4))
        append_vintage(db, capture_news(news), analysis, provenance="captured_input")
        db.delete(news)
        db.commit()
        request.data_as_of = pd.Timestamp("2025-06-03T00:00:00Z").to_pydatetime()
        result = load_snapshot(db, request)
        assert result["bars"]["000001"][0]["close"] == 10
        assert result["events"][0]["model"] == "model-a"
        assert "content" not in result["events"][0]
        assert db.scalar(select(SentimentVintage)).data["content"] == "Original archived body"

def test_signal_audit_distinguishes_model_input_scoring_and_removed_rules():
    snapshot, request = fixture_data()
    signal_day = snapshot["calendar"][9]
    request.symbols = ["000001", "000002", "000003", "000004"]
    for symbol in request.symbols[1:]:
        snapshot["bars"][symbol] = deepcopy(snapshot["bars"]["000001"])
    snapshot["bars"]["000001"][9]["close"] = 10.5
    snapshot["bars"]["000003"][9]["close"] = 9.8
    del snapshot["bars"]["000004"][9]
    request.parameters.minimum_momentum = -0.01
    request.parameters.sentiment_threshold = 0.5
    snapshot["events"] = [
        {"id": 1, "symbol": "000002", "source": "notice", "model": "model-a",
         "published_at": signal_day + "T09:00:00+08:00",
         "available_at": signal_day + "T14:59:00+08:00", "score": 0.8000000000000002,
         "confidence": 1},
        {"id": 2, "symbol": "000001", "source": "notice", "model": "model-a",
         "published_at": signal_day + "T09:00:00+08:00",
         "available_at": signal_day + "T15:01:00+08:00", "score": 1, "confidence": 1},
    ]
    plain = simulate_execution(snapshot, request)
    traced = simulate_execution(snapshot, request, explain_signals=True)
    days = traced.pop("signal_audit")
    assert traced == plain
    first = days[0]
    assert first["with_ai"] == ["000002"]
    assert first["neutral"] == []
    assert first["without_ai"] == ["000001"]
    assert signal_impact([first])["days_scores_changed_selection"] == 1
    r = {row["symbol"]: row for row in first["candidates"]}
    assert r["000001"]["reason"] == "below_sentiment_floor"
    assert r["000001"]["sentiment"] == r["000001"]["model_events"] == 0
    assert r["000002"]["reason"] == "selected" and r["000002"]["model_events"] == 1
    assert r["000002"]["sentiment"] == 0.8
    assert r["000003"]["reason"] == "below_momentum_floor"
    assert r["000004"]["reason"] == "missing_signal_bar"
    snapshot["events"] = []
    empty = simulate_execution(snapshot, request, explain_signals=True)["signal_audit"][0]
    stats = signal_impact([empty])
    assert empty["with_ai"] == empty["neutral"] == []
    assert stats["days_with_selection_change"] == stats["days_empty_with_ai"] == 1
    assert stats["days_scores_changed_selection"] == stats["days_with_model_input"] == 0


@pytest.mark.parametrize("archived", [True, False])
def test_snapshot_global_observation_cutoff_excludes_later_event_even_if_historical(archived):
    _, request = fixture_data()
    with memory_session() as db:
        db.add(Stock(symbol="000001"))
        news = NewsItem(symbol="000001", title="announcement", content="source body",
                        published_at=datetime(2025, 1, 14, 10), content_hash="t0",
                        fetched_at=datetime(2025, 1, 14, 3),
                        sentiment=SentimentAnalysis(score=1, confidence=1, label="利好",
                                                    model="model-a",
                                                    analyzed_at=datetime(2025, 1, 14, 5)))
        db.add(news)
        db.flush()
        if archived:
            append_vintage(db, capture_news(news), news.sentiment, provenance="captured_input")
        db.commit()
        request.data_as_of = pd.Timestamp("2025-01-14T04:59:59Z").to_pydatetime()
        assert load_snapshot(db, request)["events"] == []
        request.data_as_of = pd.Timestamp("2025-01-14T05:00:00Z").to_pydatetime()
        events = load_snapshot(db, request)["events"]
        assert len(events) == 1 and events[0]["score"] == 1
