"""Roll execution parameters forward without resetting the test account between folds."""
from __future__ import annotations

from app.schemas import PracticeRequest
from app.services.execution import simulate_execution

MAX_TRAINING_FITS = 120


def run_execution_walk_forward(snapshot: dict, request: PracticeRequest) -> dict:
    policy = request.walk_forward
    if policy is None:
        raise ValueError("未配置执行版 Walk-forward")
    dates = [day for day in snapshot["calendar"]
             if str(request.start_date) <= day <= str(request.end_date)]
    if len(dates) < policy.train_sessions + policy.test_sessions:
        return {"status": "insufficient_sessions", "required_sessions":
                policy.train_sessions + policy.test_sessions, "available_sessions": len(dates)}
    fits = ((len(dates) - policy.train_sessions) // policy.test_sessions
            * len(policy.momentum_windows))
    if fits > MAX_TRAINING_FITS:
        return {"status": "training_budget_exceeded", "required_fits": fits,
                "max_fits": MAX_TRAINING_FITS}

    folds = []
    schedule = {}
    for test_index in range(policy.train_sessions, len(dates) - policy.test_sessions + 1,
                            policy.test_sessions):
        train_start = dates[test_index - policy.train_sessions]
        train_end = dates[test_index - 1]
        tests = dates[test_index:test_index + policy.test_sessions]
        candidates = []
        for window in policy.momentum_windows:
            params = request.parameters.model_copy(update={"momentum_window": window})
            result = simulate_execution(snapshot, request.model_copy(update={
                "start_date": train_start, "end_date": train_end, "parameters": params,
            }))
            metrics = result["metrics"]
            candidates.append({"momentum_window": window, "sharpe_ratio": metrics["sharpe_ratio"],
                               "total_return": metrics["total_return"],
                               "filled_orders": metrics["filled_orders"]})
        best = max(candidates, key=lambda row: (bool(row["filled_orders"]), row["sharpe_ratio"],
                                               row["total_return"], -row["momentum_window"]))
        schedule[tests[0]] = request.parameters.model_copy(
            update={"momentum_window": best["momentum_window"]})
        folds.append({"train_start": train_start, "train_end": train_end, "test_start": tests[0],
                      "test_end": tests[-1], "selected_window": best["momentum_window"],
                      "candidates": candidates})

    evaluation = simulate_execution(snapshot, request.model_copy(update={
        "start_date": folds[0]["test_start"], "end_date": folds[-1]["test_end"],
    }), parameter_schedule=schedule)
    ledger = {row["date"]: row for row in evaluation["ledger"]}
    fills = evaluation["orders"]
    initial = request.parameters.initial_capital
    for index, fold in enumerate(folds):
        prior = ledger[folds[index - 1]["test_end"]] if index else None
        fold["starting_equity"] = prior["equity"] if prior else initial
        fold["starting_cash"] = prior["cash"] if prior else initial
        fold["starting_positions"] = prior["positions"] if prior else {}
        fold["starting_locked_shares"] = prior["locked_shares"] if prior else {}
        fold["starting_dividend_receivable"] = prior["dividend_receivable"] if prior else 0
        fold["ending_equity"] = ledger[fold["test_end"]]["equity"]
        relevant = [order for order in fills if fold["test_start"] <= order["date"]
                    <= fold["test_end"] and order["filled"]]
        fold["filled_orders"] = len(relevant)
        fold["first_session_costs"] = round(sum(order["commission"] + order["tax"]
                                                for order in relevant
                                                if order["date"] == fold["test_start"]), 4)
    return {"status": "completed", "windows": folds, "execution": evaluation,
            "unused_tail_sessions": sum(day > folds[-1]["test_end"] for day in dates)}
