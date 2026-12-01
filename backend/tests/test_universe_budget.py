from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_execution_research import fixture_data, memory_session
from test_paper import after_close, paper_fixture

from app.api.paper import detail
from app.api.practice import preview_universe
from app.services.execution import engine_version, simulate_execution
from app.services.market_revisions import read_revisions, record_revisions
from app.services.paper import advance_paper
from app.services.practice import inspect_snapshot
from app.services.universe import (
    INDEX,
    MODE,
    frozen_reference,
    industry_on,
    normalize_industry,
    normalize_weights,
    prior_month,
    sector_weights,
    seed_from_start,
    sync_reference,
)


def report_rows(stamp="20250131"):
    return [{"index_code": INDEX, "trade_date": stamp,
             "con_code": f"{600000+i}.SH", "weight": 100 / 300} for i in range(300)]


@pytest.mark.parametrize("fault", ["duplicate", "missing", "index", "date", "nan", "total"])
def test_only_complete_consistent_month_ends_are_accepted(fault):
    rows = report_rows()
    if fault == "duplicate":
        rows[-1] = rows[0]
    elif fault == "missing":
        rows.pop()
    elif fault == "index":
        rows[0]["index_code"] = "other"
    elif fault == "date":
        rows[0]["trade_date"] = "20250130"
    elif fault == "nan":
        rows[0]["weight"] = float("nan")
    else:
        rows[0]["weight"] = 15
    with pytest.raises(ValueError):
        normalize_weights(rows, "20250131")


def test_archive_keeps_real_observation_time_and_candidate_projection():
    t = datetime(2025, 2, 5, tzinfo=UTC)
    rows = report_rows()
    r = normalize_weights(rows, "20250131")
    with memory_session() as db:
        record_revisions(db, "index_members", INDEX, {"2025-01": r}, observed_at=t)
        db.commit()
        rows[0]["con_code"] = "000002.SZ"
        changed = normalize_weights(rows, "20250131")
        record_revisions(db, "index_members", INDEX, {"2025-01": changed},
                         observed_at=t + timedelta(days=1))
        db.commit()
        symbols = ["600000", "000002"]
        def fetch(cutoff):
            return frozen_reference(db, symbols, "2025-02-01", "2025-02-28", cutoff)["months"]
        assert not fetch(t - timedelta(seconds=1))
        assert list(fetch(t)["2025-01"]["weights"]) == ["600000"]
        assert list(fetch(None)["2025-01"]["weights"]) == ["000002"]
        assert fetch(None)["2025-01"]["total_members"] == 300
        preview = preview_universe(date(2025, 2, 5), ",".join(symbols), t, db)
        assert [c["member"] for c in preview["candidates"]] == [True, False]
        unknown = preview_universe(date(2025, 3, 1), ",".join(symbols), None, db)
        assert unknown["report"] is None and unknown["candidates"][0]["member"] is None


def test_seed_uses_actual_previous_session_not_first_execution_month():
    with memory_session() as db:
        days = [date(2025, 1, 30) + timedelta(days=i) for i in range(6)]
        record_revisions(db, "calendar", "SSE", {str(d): {"is_open": d.weekday() < 5}
                                                  for d in days})
        for month in ["2024-12", "2025-01"]:
            rows = report_rows()
            rows[0].update(con_code="688001.SH", weight=1)
            rows[1]["weight"] = rows[2]["weight"] = 0.001
            r = normalize_weights(rows, "20250131")
            r["date"] = "2024-12-31" if month == "2024-12" else "2025-01-31"
            record_revisions(db, "index_members", INDEX, {month: r})
        db.commit()
        seed = seed_from_start(db, date(2025, 2, 1), 10, None)
        assert (seed["execution_day"], seed["signal_day"], seed["report_date"]) == (
            "2025-02-03", "2025-01-31", "2024-12-31")
        assert [r["symbol"] for r in seed["members"]] == [str(i) for i in range(600003, 600013)]
        assert seed_from_start(db, date(2025, 3, 3), 10, None)["status"] == "missing_calendar"


def test_rebalance_gates_on_previous_signal_month_and_exits_on_next_rebalance():
    snapshot, request = fixture_data()
    request.universe_mode = MODE
    assert not inspect_snapshot(snapshot, request)["passed"]
    months = {prior_month(d) for d in snapshot["calendar"]}
    snapshot["reference"] = {"months": {m: {"date": m + "-28", "total_members": 300,
        "weights": {"000001": 1.5} if m == "2024-12" else {}, "observed_at": "later"}
        for m in months}, "industries": {}}
    assert inspect_snapshot(snapshot, request)["passed"]
    result = simulate_execution(snapshot, request)
    ledger = {r["date"]: r for r in result["ledger"]}
    assert ledger["2025-02-03"]["positions"]["000001"] > 0
    assert ledger["2025-02-04"]["positions"]["000001"] == 0
    assert result["engine_version"] == engine_version(request)
    request.seed_rule = "prior_month_top10"
    assert "candidate_seed_mismatch" in inspect_snapshot(snapshot, request)["problems"]


def test_industries_are_effective_dated_with_conflicts_kept_unclassified():
    r = {"ts_code": "000001.SZ", "l1_code": "A", "l1_name": "old",
         "in_date": "20200101", "out_date": "20250201"}
    b = {**r, "l1_code": "B", "l1_name": "new", "in_date": "20250201", "out_date": None}
    intervals = normalize_industry([r, b, r], "000001.SZ")
    ref = {"industries": {"000001": {"intervals": intervals}}}
    assert industry_on(ref, "000001", "2025-01-31")[0] == "A"
    assert industry_on(ref, "000001", "2025-02-01")[0] == "B"
    exposures = sector_weights(ref, "2025-02-01", {"000001": 300, "600519": 150}, 1000)
    assert [(r["code"], r["weight"]) for r in exposures] == [("B", .3), ("unclassified", .15)]
    intervals[0]["end"] = None
    assert industry_on(ref, "000001", "2025-02-01")[0] == "unclassified"


def test_partial_calendar_does_not_publish_partial_reports():
    class Client:
        def query(self, name, params, fields):
            return [{"cal_date": "20250131", "is_open": "1"}]
    with memory_session() as db, pytest.raises(ValueError, match="月末"):
        try:
            sync_reference(db, SimpleNamespace(client=Client()), ["2025-01"], [])
        finally:
            assert not read_revisions(db, "index_members", [INDEX])


def test_turnover_budget_is_shared_by_buy_and_sell_and_stop_has_priority():
    snapshot, request = fixture_data(daily_turnover_cap=.15)
    request.execution.max_position_weight = .8
    snapshot["bars"]["000002"] = deepcopy(snapshot["bars"]["000001"])
    request.symbols.append("000002")
    days = snapshot["calendar"][10:16]
    def one(i, targets, state):
        day = date.fromisoformat(days[i])
        return simulate_execution(snapshot, request.model_copy(update={"start_date": day,
            "end_date": day}), initial_state=state,
            frozen_signal={"rebalance": True, "targets": targets})
    a = one(0, {"000001": 5000, "000002": 5000}, {})
    assert [o["filled"] for o in a["orders"]] == [1500, 0]
    assert a["ledger"][0]["gross_turnover"] == pytest.approx(.15)
    b = one(1, {"000001": 500, "000002": 5000}, a["state"])
    assert [(o["side"], o["filled"]) for o in b["orders"]] == [("sell", 1000), ("buy", 500)]
    assert b["orders"][1]["reason"] == "daily_turnover_budget"
    request.execution.daily_turnover_cap = .01
    b["state"]["risk_stop"] = True
    c = one(2, {"000001": 0, "000002": 0}, b["state"])
    assert c["ledger"][0]["turnover_exempt"] and c["ledger"][0]["gross_turnover"] > .01
    assert sum(c["state"]["positions"].values()) == 0


def test_paper_freezes_sector_names_and_values_without_later_reclassification():
    with memory_session() as db:
        portfolio, days = paper_fixture(db)
        when = after_close(days[0]) - timedelta(hours=2)
        record_revisions(db, "sw_l1", "000001", {"history": {"intervals": [
            {"start": "2000-01-01", "end": None, "code": "BANK", "name": "银行"}
        ]}}, observed_at=when)
        db.commit()
        for day in days[:2]:
            advance_paper(db, portfolio.id, now=after_close(day))
        ledger = detail(portfolio.id, db)["sessions"][-1]["ledger"]
        assert ledger["sectors"][0]["name"] == "银行"
        assert ledger["sectors"][0]["value"] == pytest.approx(ledger["market_value"])
        record_revisions(db, "sw_l1", "000001", {"history": {"intervals": []}})
        db.commit()
        assert detail(portfolio.id, db)["sessions"][-1]["ledger"] == ledger


def test_differential_dividend_reference_is_not_the_account_entitlement():
    snapshot, request = fixture_data()
    days = snapshot["calendar"]
    request.execution.rebalance_days = 60
    event = {"record_date": days[11], "ex_date": days[12], "pay_date": days[12],
             "share_list_date": None, "announced_date": days[7],
             "cash_per_share": .5, "shares_per_share": 0.0}
    snapshot["corporate_actions"] = {"000001": [event]}
    for bar in snapshot["bars"]["000001"][12:]:
        bar.update(open=9.52, close=9.52, pre_close=9.52, adj_factor=10 / 9.52)
    problems = inspect_snapshot(snapshot, request)["problems"]
    assert "000001:corporate_action_factor_mismatch" in problems
    event["price_basis"] = {**event, "price_cash_per_share": .4847312, "source_url": "notice"}
    assert inspect_snapshot(snapshot, request)["passed"]
    entitlement = simulate_execution(snapshot, request)["corporate_actions"][0]
    assert entitlement["gross_cash"] == entitlement["eligible_shares"] * .5
    assert entitlement["price_cash_per_share"] == .4847312
    event["cash_per_share"] = .49
    problems = inspect_snapshot(snapshot, request)["problems"]
    assert "000001:corporate_action_conflicting_source" in problems


def test_sparse_paper_budget_does_not_reset_fifo_policy():
    from app.schemas import PaperPortfolioRequest
    book = PaperPortfolioRequest(symbols=["000001"], execution={"daily_turnover_cap": .12})
    assert book.execution.daily_turnover_cap == .12
    assert book.execution.dividend_tax_mode == "cn_individual_fifo"


def test_seed_bootstrap_needs_no_watchlist_and_reads_only_calendar_and_constituents():
    from app.services.execution_data import sync_seed_reference

    calls = []
    class Client:
        def query(self, name, params, fields):
            calls.append((name, params))
            if name == "index_weight":
                return report_rows(params["trade_date"])
            lo = date.fromisoformat(params["start_date"])
            hi = date.fromisoformat(params["end_date"])
            days = (lo + timedelta(days=i) for i in range((hi - lo).days + 1))
            return [{"cal_date": d.strftime("%Y%m%d"), "is_open": str(int(d.weekday() < 5))}
                    for d in days]
    with memory_session() as db:
        s = sync_seed_reference(db, date(2025, 2, 3),
                                SimpleNamespace(client=Client(), source="tushare-pro"))
        assert s["signal_day"] == "2025-01-31" and s["report_date"] == "2024-12-31"
        assert len(s["members"]) == 10
        assert [c[0] for c in calls] == ["trade_cal", "trade_cal", "index_weight"]
