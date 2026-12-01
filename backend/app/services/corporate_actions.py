"""Cash/share entitlements using implemented, independently reconciled company actions."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def price_cash(event: dict) -> float:
    """The ex-price deduction is not necessarily the cash paid to an eligible shareholder."""
    if "price_basis" not in event:
        return event["cash_per_share"]
    basis = event["price_basis"]
    if (any(event.get(key) != basis.get(key)
            for key in ("record_date", "ex_date", "pay_date", "cash_per_share"))
        or event["shares_per_share"] != 0
        or not 0 < basis["price_cash_per_share"] <= event["cash_per_share"]):
        raise ValueError("corporate_action_conflicting_source")
    return basis["price_cash_per_share"]


def _iso(value) -> str | None:
    return date.fromisoformat(str(value)).isoformat() if value else None


def normalize_actions(rows: list[dict]) -> list[dict]:
    """One canonical record per identical entitlement; keep conflicts for the quality gate."""
    events: dict[tuple, dict] = {}
    for row in rows:
        if row.get("div_proc") != "实施" or not row.get("ex_date"):
            continue

        event = {
            "record_date": _iso(row.get("record_date")), "ex_date": _iso(row.get("ex_date")),
            "pay_date": _iso(row.get("pay_date")), "share_list_date": _iso(row.get("div_listdate")),
            "announced_date": _iso(row.get("imp_ann_date") or row.get("ann_date")),
            "cash_per_share": row.get("cash_div_tax"),
            "shares_per_share": row.get("stk_div"),
            "bonus_shares_per_share": row.get("stk_bo_rate"),
            "source": "tushare-pro:dividend",
        }
        # The provider repeats identical implementations for earlier proposal dates.
        key = tuple(value for name, value in event.items() if name != "announced_date")
        prior = events.get(key)
        if prior is None or (event["announced_date"] or "") > (prior["announced_date"] or ""):
            events[key] = event
    return sorted(events.values(), key=lambda event: (event["ex_date"], str(event)))


def action_problems(bars: list[dict], actions: list[dict], calendar: list[str],
                    start: str, end: str, *, tax_mode: str = "fixed") -> list[str]:
    by_ex = defaultdict(list)
    problems = set()
    for event in actions:
        if start <= event["ex_date"] <= end:
            by_ex[event["ex_date"]].append(event)
        if (event.get("kind") == "rights"
            and event["pay_start"] <= end and event["ex_date"] >= start):
            observed = {bar["date"] for bar in bars
                        if start <= bar["date"] <= end
                        and event["pay_start"] <= bar["date"] < event["ex_date"]}
            if observed:
                problems.add("rights_halt_conflicts_with_traded_bar")
    first_board_eligible = sum(day < start for day in calendar)
    session_positions = {day: pos for pos, day in enumerate(calendar)}
    checked = set()
    for previous, bar in zip(bars, bars[1:], strict=False):
        day = bar["date"]
        if not start <= day <= end:
            continue
        old, new = previous["adj_factor"], bar["adj_factor"]
        changed = not math.isclose(old, new, rel_tol=1e-8)
        events = by_ex.get(day, [])
        if not changed and not events:
            continue
        checked.add(day)
        if not events:
            problems.add("corporate_action_requires_cash_share_ledger")
            continue
        if len(events) != 1:
            problems.add("corporate_action_conflicting_source")
            continue
        event = events[0]
        rights = event.get("kind") == "rights"
        cash, shares = (event[field] for field in ("cash_per_share", "shares_per_share"))
        record = event["record_date"]
        position = session_positions.get(day, 0)
        if (
            not all(isinstance(value, int | float) and math.isfinite(value) and value >= 0
                    for value in (cash, shares))
            or not (cash or shares or rights) or cash >= previous["close"]
            or not record or position == 0 or (not rights and calendar[position - 1] != record)
            or previous["date"] != record or position < first_board_eligible
            or not event["announced_date"] or event["announced_date"] > record
            or (cash and (not event["pay_date"] or event["pay_date"] < day))
            or (shares and (not event["share_list_date"] or event["share_list_date"] < day))
        ):
            problems.add("corporate_action_incomplete")
            continue
        if rights:
            if (not (record < event["pay_start"] <= event["pay_end"] < day)
                or not event["pricing_ratio"] or (event.get("share_list_date")
                                                  and event["share_list_date"] < day)):
                problems.add("corporate_action_incomplete")
                continue
            ratio = event["pricing_ratio"]
            reference_price = (previous["close"] + ratio * event["price"]) / (1 + ratio)
        else:
            try:
                reference_price = (previous["close"] - price_cash(event)) / (1 + shares)
            except ValueError:
                problems.add("corporate_action_conflicting_source")
                continue
            if tax_mode == "cn_individual_fifo" and shares and (
                event.get("bonus_shares_per_share") != 0
                and event.get("bonus_par_value") is None
            ):
                problems.add("stock_bonus_tax_basis_unverified")
        factor_implied = previous["close"] * old / new
        # Factors from Tushare can be rounded to four decimals, and the displayed
        # pre-close/differently rounded dividend can differ by a cent.
        factor_rounding = factor_implied * 0.00005 * (1 / old + 1 / new)
        if abs(reference_price - factor_implied) > 0.015 + factor_rounding or (
            bar.get("pre_close") is not None
            and abs(reference_price - bar["pre_close"]) > 0.015
        ):
            problems.add("corporate_action_factor_mismatch")
    if set(by_ex) - checked:
        problems.add("corporate_action_incomplete")
    chronological = [events[0] for _, events in sorted(by_ex.items()) if len(events) == 1]
    for first, second in zip(chronological, chronological[1:], strict=False):
        if first.get("share_list_date") and second.get("record_date") and (
            first["share_list_date"] > second["record_date"]
        ):
            problems.add("corporate_action_overlapping_share_entitlements")
    return sorted(problems)
