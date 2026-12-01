"""Verified rights terms from official announcements, separate from dividend feeds."""
from app.schemas import BonusTaxBasisInput, RightsIssueInput
from app.services.market_revisions import read_revisions, record_revisions

VERIFIED_ISSUES = (RightsIssueInput(
    symbol="300176", announced_date="2026-08-10", record_date="2026-08-12",
    pay_start="2026-08-13", pay_end="2026-08-19", ex_date="2026-08-21",
    share_list_date="2026-09-02", ratio=0.4, pricing_ratio=144_173_119 / 387_280_800,
    price=3.36, source_url="https://static.cninfo.com.cn/finalpage/2026-08-10/1225464992.PDF",
    listing_source_url="https://static.cninfo.com.cn/finalpage/2026-10-27/1225624968.PDF",
),)
VERIFIED_BONUS = (BonusTaxBasisInput(
    symbol="002594", ex_date="2025-07-29", par_value=1,
    source_url="https://static.cninfo.com.cn/finalpage/2026-03-27/1225048871.PDF#page=84",
),)


def record_rights(db, request: RightsIssueInput) -> int:
    if request.pricing_ratio and request.pricing_ratio > request.ratio:
        raise ValueError("实际发行比例高于可认购比例")
    if request.share_list_date and (
        request.share_list_date < request.ex_date or not request.listing_source_url
    ):
        raise ValueError("上市日期须晚于或等于除权日并附公告")
    data = request.model_dump(mode="json")
    data.update(kind="rights", source="exchange:manual_verified",
                cash_per_share=0, shares_per_share=0)
    return record_revisions(db, "rights", request.symbol, {str(request.record_date): data})


def record_bonus_basis(db, request: BonusTaxBasisInput) -> int:
    return record_revisions(db, "bonus_basis", request.symbol, {
        str(request.ex_date): request.model_dump(mode="json"),
    })


def seed_verified_rights(db, symbol: str) -> None:
    existing = read_revisions(db, "rights", [symbol])
    for issue in VERIFIED_ISSUES:
        if issue.symbol == symbol and (symbol, str(issue.record_date)) not in existing:
            record_rights(db, issue)
    bases = read_revisions(db, "bonus_basis", [symbol])
    for event in VERIFIED_BONUS:
        if event.symbol == symbol and (symbol, str(event.ex_date)) not in bases:
            record_bonus_basis(db, event)


def seed_cash_reference(db, symbol: str) -> None:
    # Implementation notice, pp. 1 and 3. Repurchased shares do not receive the dividend.
    if symbol != "000333":
        return
    ex_date = "2026-11-30"
    basis = {"record_date": "2026-11-27", "ex_date": ex_date, "pay_date": ex_date,
             "announced_date": "2026-11-24", "cash_per_share": 0.5,
             "price_cash_per_share": 0.4847312, "eligible_shares": 6766394731,
             "total_a_shares": 6979532488, "source_url":
             "https://static.cninfo.com.cn/finalpage/2026-11-24/1225684380.PDF"}
    if not read_revisions(db, "cash_reference", [symbol], ex_date, ex_date):
        record_revisions(db, "cash_reference", symbol, {ex_date: basis})
