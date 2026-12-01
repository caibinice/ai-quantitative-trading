"""Read-only diagnostics from booked paper sessions; never revalue with current quotes."""
from __future__ import annotations

from collections import Counter

from app.models import PaperSession


def audit_latest(row: PaperSession, previous: PaperSession | None) -> dict:
    ledger = row.result["ledger"][-1]
    equity, peak = ledger["equity"], row.result["state"]["peak"]
    orders = row.result["orders"]
    requested = sum(order["requested"] for order in orders)
    filled = sum(order["filled"] for order in orders)
    reasons = Counter(order["reason"] for order in orders if order["filled"] < order["requested"])

    # Today's frozen signal is for TOMORROW. Only the previous booking may supply
    # a target for this close. A hold instruction does not mean zero target shares.
    baseline = previous.signal if previous is not None else None
    if row.result["start_cash_observation"]:
        status = "first_freeze"
    elif baseline is None or baseline["execution_date"] != str(row.trade_date):
        status = "missing_baseline"
    else:
        status = "rebalance" if baseline["rebalance"] else "hold"
    positions = []
    for symbol, listed in sorted(ledger["positions"].items()):
        locked = ledger["locked_shares"].get(symbol, 0)
        target = baseline["targets"][symbol] if status == "rebalance" else None
        positions.append({"symbol": symbol, "listed": listed, "locked": locked,
                          "target": target,
                          "gap": listed + locked - target if target is not None else None})
    return {
        "as_of": str(row.trade_date), "target_status": status, "positions": positions,
        "signal_date": str(previous.trade_date) if status in {"hold", "rebalance"} else None,
        "equity": equity, "market_value": ledger["market_value"],
        "equity_exposure": ledger["market_value"] / equity if equity > 0 else None,
        "drawdown": max(0.0, 1 - equity / peak) if peak > 0 else None,
        "risk_stop": ledger["risk_stop"],
        "requested_shares": requested, "filled_shares": filled,
        "fill_ratio": filled / requested if requested else None,
        "shortfall_reasons": dict(sorted(reasons.items())),
    }
