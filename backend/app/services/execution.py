"""Deterministic long-only daily execution simulator (not a broker adapter)."""
from __future__ import annotations

import math
from collections import Counter

import pandas as pd

from app.schemas import PracticeRequest
from app.services.backtest import performance_from_returns

ENGINE_VERSION = "daily-open-v1"


def simulate_execution(snapshot: dict, request: PracticeRequest, *, use_sentiment: bool = True,
                       cost_multiplier: float = 1.0) -> dict:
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
    momentum = (closes * factors).pct_change(parameters.momentum_window, fill_method=None)
    cash = float(parameters.initial_capital)
    quantities = dict.fromkeys(symbols, 0)
    settled = dict.fromkeys(symbols, 0)
    orders, ledger, navs, turnovers = [], [], [], []
    peak = cash
    previous_nav = cash
    stopped = False
    events = {symbol: [] for symbol in symbols}
    for event in snapshot["events"]:
        if (event["symbol"] in events and not event["model"].startswith("heuristic")
                and "demo" not in event.get("source", "").lower()):
            events[event["symbol"]].append((pd.Timestamp(event["published_at"]),
                pd.Timestamp(event["available_at"]), event["score"], event["confidence"]))

    for day_number, day in enumerate(dates):
        position = calendar.index(day)
        previous_day = calendar[position - 1] if position else None
        settled.update(quantities)  # Yesterday's buys become sellable on the next session.
        rebalance = day_number % policy.rebalance_days == 0 or stopped
        desired = quantities.copy()
        if rebalance:
            cutoff = pd.Timestamp(f"{previous_day}T15:00:00+08:00") if previous_day else None
            candidates = []
            for symbol in symbols:
                if cutoff is None or previous_day not in by_symbol[symbol]:
                    continue
                mom = momentum.loc[previous_day, symbol]
                if not math.isfinite(mom) or mom <= parameters.minimum_momentum:
                    continue
                start = cutoff - pd.Timedelta(days=parameters.sentiment_lookback_days)
                observations = [(score, confidence) for published, available, score, confidence
                                in events[symbol] if start <= published <= cutoff
                                and available <= cutoff]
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
                    price = marks.loc[previous_day, symbol]
                    desired[symbol] = int(previous_nav * weight / price / 100) * 100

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
            cap = int(min(share_capacity, amount_capacity / price)
                      * policy.max_participation / 100) * 100
            quantity = min(abs(delta), cap)
            if side == "sell":
                quantity = min(quantity, settled[symbol])
            else:
                # Include the minimum ticket fee and keep the configured cash reserve.
                budget = max(0, cash - previous_nav * policy.cash_buffer)
                affordable = max(0, int((budget - policy.minimum_commission * cost_multiplier)
                                       / (price * (1 + policy.commission_rate * cost_multiplier))
                                       / 100) * 100)
                exposure_budget = max(0, previous_nav * policy.max_position_weight
                                      - quantities[symbol] * price)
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
            traded_value += value
            order.update(filled=quantity, price=price, commission=round(commission, 4),
                         tax=round(tax, 4),
                         status="filled" if quantity == abs(delta) else "partial",
                         reason="" if quantity == abs(delta) else "cash_lot_or_capacity")

        market_value = sum(quantities[symbol] * (
            float(marks.loc[day, symbol]) if pd.notna(marks.loc[day, symbol]) else 0
        ) for symbol in symbols)
        nav = cash + market_value
        peak = max(peak, nav)
        if nav / peak - 1 <= -policy.max_drawdown:
            stopped = True  # Trigger at close; liquidation is attempted from the NEXT open.
        if cash < -0.001 or any(value < 0 for value in quantities.values()):
            raise ValueError("执行账本违反现金或持仓约束")
        ledger.append({"date": day, "cash": round(cash, 4), "market_value": round(market_value, 4),
                       "equity": round(nav, 4), "positions": quantities.copy(),
                       "risk_stop": stopped})
        navs.append(nav)
        turnovers.append(traded_value / previous_nav if previous_nav else 0)
        previous_nav = nav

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
    )
    return {**performance, "orders": orders, "ledger": ledger,
            "rejection_reasons": dict(rejects), "engine_version": ENGINE_VERSION}
