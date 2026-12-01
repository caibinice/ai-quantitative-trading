"""Ordinary unrestricted A-share cash-dividend lots; oldest acquired shares sell first."""
from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal

from app.services.corporate_actions import money


def anniversary(acquired: date, months: int) -> date:
    offset = acquired.month - 1 + months
    year = acquired.year + offset // 12
    month = offset % 12 + 1
    return date(year, month, min(acquired.day, monthrange(year, month)[1]))


def dividend_rate(acquired: str, sold: str) -> Decimal:
    start, end = date.fromisoformat(acquired), date.fromisoformat(sold)
    if end <= anniversary(start, 1):
        return Decimal("0.20")
    if end <= anniversary(start, 12):
        return Decimal("0.10")
    return Decimal(0)


def add_lot(lots: list[dict], day: str, shares: int) -> None:
    if shares:
        lots.append({"acquired": day, "shares": shares, "dividends": {}})


def allocate_dividend(lots: list[dict], ex_day: str, taxable_per_share: Decimal) -> None:
    for lot in lots:
        lot["dividends"][ex_day] = str(taxable_per_share)


def sell_fifo(lots: list[dict], shares: int, day: str) -> list[dict]:
    realized = []
    while shares and lots:
        lot = lots[0]
        consumed = min(shares, lot["shares"])
        rate = dividend_rate(lot["acquired"], day)
        for action_date, value in lot["dividends"].items():
            basis = Decimal(value) * consumed
            realized.append({"acquired": lot["acquired"], "shares": consumed,
                             "ex_date": action_date, "basis": float(basis),
                             "rate": float(rate), "cash_tax": float(money(basis * rate))})
        lot["shares"] -= consumed
        shares -= consumed
        if not lot["shares"]:
            lots.pop(0)
    if shares:
        raise ValueError("持股批次与卖出股份不一致")
    return realized
