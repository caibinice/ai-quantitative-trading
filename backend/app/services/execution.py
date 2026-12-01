"""Deterministic long-only daily execution simulator (not a broker adapter)."""
from __future__ import annotations

import math
from collections import Counter
from copy import deepcopy
from decimal import Decimal

import pandas as pd

from app.schemas import PracticeRequest, StrategyParameters
from app.services.backtest import performance_from_returns
from app.services.corporate_actions import money
from app.services.dividend_tax import add_lot, allocate_dividend, sell_fifo

ENGINE_VERSION = "daily-open-v3"


def simulate_execution(snapshot: dict, request: PracticeRequest, *, use_sentiment: bool = True,
                       cost_multiplier: float = 1.0,
                       parameter_schedule: dict[str, StrategyParameters] | None = None,
                       initial_state: dict | None = None, frozen_signal: dict | None = None,
                       signal_only: bool = False) -> dict:
    policy, parameters = request.execution, request.parameters
    symbols = sorted(request.symbols)  # Stable tie-breaking, independent of DB row order.
    calendar = snapshot["calendar"]
    dates = [day for day in calendar if str(request.start_date) <= day <= str(request.end_date)]
    by_symbol = {symbol: {bar["date"]: bar for bar in snapshot["bars"].get(symbol, [])}
                 for symbol in symbols}
    closes = pd.DataFrame({symbol: {day: bar["close"] for day, bar in bars.items()}
                           for symbol, bars in by_symbol.items()}).reindex(calendar)
    # Forward filling is valuation-only; neither signals nor execution uses a fabricated bar.
    marks = closes.ffill()
    factors = pd.DataFrame({symbol: {day: bar["adj_factor"] for day, bar in bars.items()}
                            for symbol, bars in by_symbol.items()}).reindex(calendar)
    adjusted = closes * factors
    window_sizes = {parameters.momentum_window} | {
        item.momentum_window for item in (parameter_schedule or {}).values()
    }
    momentums = {size: adjusted.pct_change(size, fill_method=None) for size in window_sizes}
    cash = float(parameters.initial_capital)
    fifo = policy.dividend_tax_mode == "cn_individual_fifo"
    quantities = dict.fromkeys(symbols, 0)
    settled = dict.fromkeys(symbols, 0)
    tax_lots = {symbol: [] for symbol in symbols}
    tax_due = 0.0
    orders, ledger, navs, turnovers = [], [], [], []
    action_ledger, receivables, share_entitlements = [], [], []
    actions: dict[str, dict] = {}
    subscriptions: dict[str, dict] = {}
    rights_to_pay: dict[str, list] = {}
    rights_listing: dict[tuple, str | None] = {}
    for symbol in symbols:
        for action in snapshot.get("corporate_actions", {}).get(symbol, []):
            actions.setdefault(action["ex_date"], {})[symbol] = action
            if action.get("kind") == "rights":
                rights_to_pay.setdefault(action["pay_start"], []).append((symbol, action))
                rights_listing[symbol, action["record_date"]] = action["share_list_date"]
    peak = cash
    previous_nav = cash
    stopped = False
    events: dict[str, dict] = {symbol: {} for symbol in symbols}
    for event in snapshot["events"]:
        if event["symbol"] not in events or "demo" in event.get("source", "").lower():
            continue
        if request.sentiment_model and event["model"] != request.sentiment_model and not (
            event.get("retired")
        ):
            continue
        identity = event.get("content_hash") or event.get("id", -(len(events[event["symbol"]]) + 1))
        events[event["symbol"]].setdefault(identity, []).append((
            pd.Timestamp(event["available_at"]), pd.Timestamp(event["published_at"]),
            event["score"], event["confidence"],
            event.get("retired") or event["model"].startswith("heuristic"),
        ))
    for identities in events.values():
        for vintages in identities.values():
            vintages.reverse()  # Prefer the higher version ID when timestamps tie.
            vintages.sort(key=lambda row: row[0], reverse=True)

    last_rebalance = -policy.rebalance_days
    sessions = 0
    if initial_state:
        state = deepcopy(initial_state)
        cash, previous_nav, peak = state["cash"], state["nav"], state["peak"]
        quantities, stopped = state["positions"], state["risk_stop"]
        last_rebalance, sessions = state["last_rebalance"], state["sessions"]
        receivables = [(due, identity, Decimal(gross), Decimal(tax))
                       for due, identity, gross, tax in state["receivables"]]
        share_entitlements = [tuple(row) for row in state["shares_pending"]]
        subscriptions, tax_lots = state["subscriptions"], state["tax_lots"]
        tax_due = state["tax_due"]
    for day_number, day in enumerate(dates, start=sessions):
        position = calendar.index(day)
        previous_day = calendar[position - 1] if position else None
        if parameter_schedule and day in parameter_schedule:
            parameters = parameter_schedule[day]
            # Apply parameter changes at the first test open, paying fills from the existing book.
            last_rebalance = day_number - policy.rebalance_days
        # New sale assessments become payable the following exchange session. Accrue on
        # trade day for NAV and reserve buying power until a debit can be made.
        mature_tax = tax_due
        if mature_tax and not signal_only:
            withheld = min(math.floor(cash * 100 + 1e-7) / 100, mature_tax)
            if withheld:
                cash -= withheld
                mature_tax = round(mature_tax - withheld, 2)
                tax_due = mature_tax
                action_ledger.append({"date": day, "type": "dividend_tax_debited",
                                      "cash_tax": withheld})
        reference_marks = {}
        for symbol, action in rights_to_pay.get(day, []):
            eligible = quantities[symbol]  # Quote is halted since the record-date close.
            size = int(Decimal(str(action["ratio"])) * eligible)
            cost = money(Decimal(str(action["price"])) * size)
            funded = (cash - tax_due >= float(cost)
                      and policy.rights_policy == "subscribe_if_funded" and not stopped)
            if eligible:
                action_ledger.append({"symbol": symbol, "date": day, "type": "rights_subscription",
                                      "record_date": action["record_date"], "eligible_shares": size,
                                      "subscribed_shares": size if funded else 0,
                                      "cash_paid": float(cost) if funded else 0,
                                      "reason": "funded" if funded else "declined_or_unfunded",
                                      "source_url": action["source_url"]})
            if funded and size:
                cash -= float(cost)
                subscriptions[symbol] = {"cash_paid": float(cost), "shares": size,
                                         "ex_date": action["ex_date"]}
        for symbol, action in actions.get(day, {}).items():
            if action.get("kind") == "rights":
                claim = subscriptions.pop(symbol, None)
                if claim:
                    share_entitlements.append((action["share_list_date"], {
                        "symbol": symbol, "ex_date": day, "record_date": action["record_date"],
                        "kind": "rights",
                    }, claim["shares"]))
                continue
            # Data gate requires the immediately preceding session to be the record date.
            eligible = quantities[symbol] if action["record_date"] == previous_day else 0
            reference_marks[symbol] = (
                (float(marks.loc[previous_day, symbol]) - action["cash_per_share"])
                / (1 + action["shares_per_share"])
            )
            if not eligible:
                continue
            gross = money(Decimal(str(action["cash_per_share"])) * eligible)
            tax = (Decimal(0) if fifo
                   else money(gross * Decimal(str(policy.dividend_withholding_rate))))
            shares = int(Decimal(str(action["shares_per_share"])) * eligible)
            if fifo:
                taxable = Decimal(str(action["cash_per_share"])) + (
                    Decimal(str(action.get("bonus_shares_per_share") or 0))
                    * Decimal(str(action.get("bonus_par_value") or 0))
                )
                if taxable:
                    allocate_dividend(tax_lots[symbol], day, taxable)
            identity = {"symbol": symbol, "ex_date": day, "record_date": action["record_date"]}
            action_ledger.append({**identity, "date": day, "type": "entitlement",
                                  "eligible_shares": eligible, "gross_cash": float(gross),
                                  "cash_tax": float(tax), "new_shares": shares})
            if gross:
                receivables.append((action["pay_date"], identity, gross, tax))
            if shares:
                share_entitlements.append((action["share_list_date"], identity, shares))
        for due, identity, shares in share_entitlements[:]:
            scheduled_date = due
            if scheduled_date is None and identity.get("kind") == "rights" and not signal_only:
                scheduled_date = rights_listing.get((identity["symbol"], identity["record_date"]))
            if scheduled_date is not None and scheduled_date <= day:
                quantities[identity["symbol"]] += shares
                if fifo:
                    add_lot(tax_lots[identity["symbol"]], day, shares)
                action_ledger.append({**identity, "date": day, "scheduled_date": scheduled_date,
                                      "type": "share_credit", "shares": shares})
                share_entitlements.remove((due, identity, shares))
        locked = dict.fromkeys(symbols, 0)
        for _, identity, shares in share_entitlements:
            locked[identity["symbol"]] += shares
        settled.update(quantities)  # Yesterday's buys become sellable on the next session.
        rebalance = day_number - last_rebalance >= policy.rebalance_days or stopped
        desired = quantities.copy()
        if rebalance and frozen_signal is None:
            last_rebalance = day_number
            cutoff = pd.Timestamp(f"{previous_day}T15:00:00+08:00") if previous_day else None
            candidates = []
            for symbol in symbols:
                if cutoff is None or previous_day not in by_symbol[symbol]:
                    continue
                mom = momentums[parameters.momentum_window].loc[previous_day, symbol]
                if not math.isfinite(mom) or mom <= parameters.minimum_momentum:
                    continue
                start = cutoff - pd.Timedelta(days=parameters.sentiment_lookback_days)
                observations = []
                if use_sentiment:
                    for vintages in events[symbol].values():
                        for available, published, score, confidence, inactive in vintages:
                            if available <= cutoff:
                                if not inactive and start <= published <= cutoff:
                                    observations.append((score, confidence))
                                break  # Exactly one version of each event at the cutoff.
                confidence = sum(confidence for _, confidence in observations)
                sentiment = (sum(score * confidence for score, confidence in observations)
                             / confidence if confidence else 0.0)
                if use_sentiment and sentiment < parameters.sentiment_threshold:
                    continue
                candidates.append((symbol, mom, sentiment))
            ranks = pd.Series({symbol: mom for symbol, mom, _ in candidates}).rank(pct=True)
            mw = parameters.momentum_weight if use_sentiment else 1
            sw = parameters.sentiment_weight if use_sentiment else 0
            ranked = sorted(candidates, key=lambda row: (
                -(float(ranks[row[0]]) * mw + (row[2] + 1) / 2 * sw), row[0]
            ))[:parameters.top_n]
            weight = min(policy.max_position_weight,
                         (1 - policy.cash_buffer) / len(ranked)) if ranked else 0
            desired = dict.fromkeys(symbols, 0)
            if not stopped:
                for symbol, _, _ in ranked:
                    # Desired lots depend on yesterday's known mark and NAV, not today's close.
                    price = reference_marks.get(symbol, marks.loc[previous_day, symbol])
                    desired[symbol] = max(0, int(previous_nav * weight / price / 100) * 100
                                          - locked[symbol])
        if signal_only:
            return {"rebalance": rebalance, "targets": {
                symbol: desired[symbol] + locked[symbol] for symbol in symbols
            } if rebalance else {},
                    "signal_date": previous_day, "execution_date": day,
                    "last_rebalance": last_rebalance}
        if frozen_signal is not None:
            # A frozen target tracks economic shares, including locked grants.
            desired = ({symbol: max(0, frozen_signal["targets"][symbol] - locked[symbol])
                        for symbol in symbols} if frozen_signal.get("rebalance")
                       else quantities.copy())
            last_rebalance = frozen_signal.get("last_rebalance", last_rebalance)

        traded_value = 0.0
        # Sell first. Each symbol has at most one order per session: T+1 cannot be bypassed.
        changes = [(symbol, desired[symbol] - quantities[symbol]) for symbol in symbols]
        for symbol, delta in sorted(changes, key=lambda row: (row[1] > 0, row[0])):
            if delta == 0:
                continue
            side = "buy" if delta > 0 else "sell"
            order = {"id": len(orders) + 1, "date": day, "signal_date": previous_day,
                     "symbol": symbol, "side": side, "requested": abs(delta), "filled": 0,
                     "price": None, "commission": 0.0, "tax": 0.0,
                     "status": "rejected", "reason": ""}
            orders.append(order)
            bar = by_symbol[symbol].get(day)
            if not bar or bar["volume_shares"] <= 0:
                order["reason"] = "suspended_or_missing_bar"
                continue
            if bar.get("up_limit") is None or bar.get("down_limit") is None:
                order["reason"] = "missing_price_limits"
                continue
            if (side == "buy" and bar["open"] >= bar["up_limit"] - 0.005) or (
                side == "sell" and bar["open"] <= bar["down_limit"] + 0.005
            ):
                order["reason"] = "open_at_price_limit"
                continue
            prior_dates = calendar[max(0, position - 20):position]
            history = [by_symbol[symbol][prior] for prior in prior_dates
                       if prior in by_symbol[symbol]]
            if len(history) < 5:
                order["reason"] = "insufficient_liquidity_history"
                continue
            # Capacity uses only previous sessions; today's full-day volume is not known at open.
            share_capacity = sum(row["volume_shares"] for row in history) / len(history)
            amount_capacity = sum(row["amount_cny"] for row in history) / len(history)
            slip = policy.slippage_bps * cost_multiplier / 10_000
            price = round(bar["open"] * (1 + slip if side == "buy" else 1 - slip), 2)
            if price <= 0 or not (bar["low"] - 0.005 <= price <= bar["high"] + 0.005) or not (
                bar["down_limit"] - 0.005 <= price <= bar["up_limit"] + 0.005
            ):
                order["reason"] = "slippage_outside_bar"
                continue
            share_cap = int(min(share_capacity, amount_capacity / price)
                            * policy.max_participation)
            cap = share_cap // 100 * 100
            quantity = min(abs(delta), cap)
            if side == "sell":
                sellable = settled[symbol]
                quantity = min(abs(delta), sellable, share_cap)
                odd_lot = sellable % 100
                # A remainder can leave only as a whole, not as several odd-lot fills.
                if quantity != sellable:
                    lots_only = quantity // 100 * 100
                    with_odd_lot = ((quantity - odd_lot) // 100 * 100 + odd_lot
                                    if 0 < odd_lot <= quantity else 0)
                    quantity = max(lots_only, with_odd_lot)
            else:
                # Include the minimum ticket fee and keep the configured cash reserve.
                budget = max(0, cash - tax_due - previous_nav * policy.cash_buffer)
                affordable = max(0, int((budget - policy.minimum_commission * cost_multiplier)
                                       / (price * (1 + policy.commission_rate * cost_multiplier))
                                       / 100) * 100)
                exposure_budget = max(0, previous_nav * policy.max_position_weight
                                      - (quantities[symbol] + locked[symbol]) * price)
                exposure_lots = int(exposure_budget / price / 100) * 100
                quantity = min(quantity, affordable, exposure_lots)
            if quantity <= 0:
                order["reason"] = "cash_lot_or_capacity"
                continue
            value = price * quantity
            commission = max(policy.minimum_commission,
                             value * policy.commission_rate) * cost_multiplier
            tax = value * policy.sell_tax_rate * cost_multiplier if side == "sell" else 0.0
            cash += (value if side == "sell" else -value) - commission - tax
            quantities[symbol] += quantity if side == "buy" else -quantity
            if side == "sell":
                settled[symbol] -= quantity
                if fifo:
                    for detail in sell_fifo(tax_lots[symbol], quantity, day):
                        tax_due += detail["cash_tax"]
                        action_ledger.append({"symbol": symbol, "date": day,
                                              "type": "dividend_tax_assessed", **detail})
            elif fifo:
                add_lot(tax_lots[symbol], day, quantity)
            traded_value += value
            order.update(filled=quantity, price=price, commission=round(commission, 4),
                         tax=round(tax, 4),
                         status="filled" if quantity == abs(delta) else "partial",
                         reason="" if quantity == abs(delta) else "cash_lot_or_capacity")

        # A payment date has no intraday timestamp; release its buying power after the open.
        for due, identity, gross, tax in receivables[:]:
            if due <= day:
                cash += float(gross - tax)
                action_ledger.append({**identity, "date": day, "scheduled_date": due,
                                      "type": "cash_credit", "gross_cash": float(gross),
                                      "cash_tax": float(tax), "net_cash": float(gross - tax)})
                receivables.remove((due, identity, gross, tax))
        withheld = min(math.floor(cash * 100 + 1e-7) / 100, mature_tax) if mature_tax else 0
        if withheld:
            cash -= withheld
            tax_due = round(max(0, tax_due - withheld), 2)
            action_ledger.append({"date": day, "type": "dividend_tax_debited",
                                  "cash_tax": withheld})
        receivable_value = float(sum((gross - tax for _, _, gross, tax in receivables), Decimal(0)))
        rights_paid = sum(item["cash_paid"] for item in subscriptions.values())
        market_value = sum((quantities[symbol] + locked[symbol]) * (
            float(marks.loc[day, symbol]) if pd.notna(marks.loc[day, symbol]) else 0
        ) for symbol in symbols)
        nav = cash + market_value + receivable_value + rights_paid - tax_due
        peak = max(peak, nav)
        if nav / peak - 1 <= -policy.max_drawdown:
            stopped = True  # Trigger at close; liquidation is attempted from the NEXT open.
        if cash < -0.001 or any(value < 0 for value in quantities.values()):
            raise ValueError("执行账本违反现金或持仓约束")
        ledger.append({"date": day, "cash": round(cash, 4), "market_value": round(market_value, 4),
                       "dividend_receivable": receivable_value, "locked_shares": locked,
                       "rights_pending_cost": round(rights_paid, 2), "dividend_tax_due": tax_due,
                       "equity": round(nav, 4), "positions": quantities.copy(),
                       "risk_stop": stopped})
        navs.append(nav)
        turnovers.append(traded_value / previous_nav if previous_nav else 0)
        previous_nav = nav

    state = {"cash": cash, "nav": previous_nav, "peak": peak, "positions": quantities,
             "risk_stop": stopped, "last_rebalance": last_rebalance,
             "sessions": sessions + len(dates),
             "receivables": [[due, identity, str(gross), str(tax)]
                             for due, identity, gross, tax in receivables],
             "shares_pending": share_entitlements, "subscriptions": subscriptions,
             "tax_lots": tax_lots, "tax_due": tax_due}
    if initial_state is not None or frozen_signal is not None:
        return {"orders": orders, "ledger": ledger, "corporate_actions": action_ledger,
                "state": state}

    index = pd.to_datetime(dates)
    nav_series = pd.Series(navs, index=index, dtype=float)
    returns = nav_series.pct_change(fill_method=None).fillna(0.0)
    if len(returns):
        returns.iloc[0] = navs[0] / parameters.initial_capital - 1
    benchmark = pd.Series({row["date"]: row["close"] for row in snapshot["benchmark"]})
    benchmark.index = pd.to_datetime(benchmark.index)
    # First day's benchmark includes the move from the preceding known close too.
    benchmark_returns = benchmark.sort_index().pct_change(fill_method=None).reindex(index)
    performance = performance_from_returns(returns, benchmark_returns, parameters.initial_capital,
                                           pd.Series(turnovers, index=index))
    # Unlike the teaching engine, every row here is a full exposed session (including row 0).
    total_return = navs[-1] / parameters.initial_capital - 1
    performance["metrics"]["annualized_return"] = round(
        (1 + total_return) ** (252 / len(dates)) - 1, 6
    ) if total_return > -1 else -1.0
    # The shared teaching metric counts DAYS with turnover, not individual fills.
    # Give the model an unambiguous name instead of describing 10 days as 10 trades.
    performance["metrics"]["traded_sessions"] = performance["metrics"].pop("trade_count")
    rejects = Counter(order["reason"] for order in orders if order["status"] != "filled")
    performance["metrics"].update(
        filled_orders=sum(order["filled"] > 0 for order in orders),
        rejected_orders=sum(order["filled"] == 0 for order in orders),
        total_commission=round(sum(order["commission"] for order in orders), 4),
        total_sell_tax=round(sum(order["tax"] for order in orders), 4), risk_stop=stopped,
        final_cash=round(cash, 4),
        dividend_cash_credited=round(sum(row.get("net_cash", 0) for row in action_ledger), 2),
        dividend_tax_debited=round(sum(row["cash_tax"] for row in action_ledger
                                     if row["type"] == "dividend_tax_debited"), 2),
    )
    return {**performance, "orders": orders, "ledger": ledger, "corporate_actions": action_ledger,
            "rejection_reasons": dict(rejects), "engine_version": ENGINE_VERSION}
