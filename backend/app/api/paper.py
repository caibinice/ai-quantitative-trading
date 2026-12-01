from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.tasks import task_payload
from app.core.database import get_db
from app.core.time import SHANGHAI, utc_iso
from app.models import PaperPortfolio, PaperSession, ResearchTask
from app.schemas import BonusTaxBasisInput, PaperPortfolioRequest, RightsIssueInput
from app.services.paper import paper_comparison
from app.services.paper_audit import audit_latest
from app.services.rights_registry import record_bonus_basis, record_rights
from app.services.task_queue import enqueue_task

router = APIRouter(prefix="/paper", tags=["paper"])


def portfolio_payload(item: PaperPortfolio) -> dict:
    return {"id": item.id, "name": item.name, "active": item.active,
            "start_date": item.start_date, "created_at": utc_iso(item.created_at),
            "config": item.config}


def find_portfolio(identifier: int, db: Session) -> PaperPortfolio:
    item = db.get(PaperPortfolio, identifier)
    if not item:
        raise HTTPException(status_code=404, detail="纸面组合不存在")
    return item


@router.get("")
def portfolios(db: Session = Depends(get_db)) -> list:
    return [portfolio_payload(item) for item in db.scalars(select(PaperPortfolio)
                                                          .order_by(PaperPortfolio.id.desc()))]


@router.post("", status_code=201)
def create_portfolio(payload: PaperPortfolioRequest, db: Session = Depends(get_db)) -> dict:
    if len(list(db.scalars(select(PaperPortfolio.id).where(PaperPortfolio.active)))) >= 5:
        raise HTTPException(status_code=409, detail="同时启用的纸面组合最多五个")
    item = PaperPortfolio(name=payload.name, config=payload.model_dump(mode="json"),
                          start_date=datetime.now(SHANGHAI).date())
    db.add(item)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="纸面组合名称已存在") from exc
    return portfolio_payload(item)


@router.post("/rights")
def import_rights(payload: RightsIssueInput, db: Session = Depends(get_db)) -> dict:
    try:
        count = record_rights(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return {"versions_added": count, "symbol": payload.symbol, "ex_date": payload.ex_date}


@router.post("/bonus-tax-basis")
def import_bonus_basis(payload: BonusTaxBasisInput, db: Session = Depends(get_db)) -> dict:
    count = record_bonus_basis(db, payload)
    db.commit()
    return {"versions_added": count, "symbol": payload.symbol, "ex_date": payload.ex_date}


@router.get("/{identifier}")
def detail(identifier: int, db: Session = Depends(get_db)) -> dict:
    item = find_portfolio(identifier, db)
    rows = list(db.scalars(select(PaperSession).where(PaperSession.portfolio_id == identifier)
                          .order_by(PaperSession.trade_date.desc()).limit(120)))
    total = db.scalar(select(func.count(PaperSession.id)).where(
        PaperSession.portfolio_id == identifier)) or 0
    public = []
    for row in reversed(rows):
        signal = {key: value for key, value in row.signal.items()
                  if key not in {"prior_bars", "prior_days"}}
        public.append({"date": row.trade_date, "frozen_at": utc_iso(row.frozen_at),
                       "signal": signal, "ledger": row.result["ledger"][-1],
                       "orders": row.result["orders"],
                       "corporate_actions": row.result["corporate_actions"],
                       "benchmark_equity": row.result["benchmark_equity"]})
    task = db.scalar(select(ResearchTask).where(
        ResearchTask.task_type == "paper_advance",
        ResearchTask.payload["portfolio_id"].as_integer() == identifier,
    ).order_by(ResearchTask.id.desc()).limit(1))
    return {**portfolio_payload(item), "sessions": public,
            "observation": {"booked_closes": total, "execution_days": max(0, total - 1),
                            "review_after": 60},
            "audit": audit_latest(rows[0], rows[1] if len(rows) > 1 else None) if rows else None,
            "last_task": {"id": task.id, "status": task.status, "error": task.error,
                          "outcome": task.result.get("status")} if task else None}


@router.get("/{identifier}/comparison")
def compare(identifier: int, db: Session = Depends(get_db)) -> dict:
    return paper_comparison(db, find_portfolio(identifier, db))


@router.post("/{identifier}/run", status_code=202)
def run(identifier: int, db: Session = Depends(get_db)) -> dict:
    if not find_portfolio(identifier, db).active:
        raise HTTPException(status_code=409, detail="纸面组合已停止")
    task = enqueue_task(db, "paper_advance", {"portfolio_id": identifier}, priority=85)
    return task_payload(task)


@router.post("/{identifier}/stop")
def stop(identifier: int, db: Session = Depends(get_db)) -> dict:
    item = db.scalar(select(PaperPortfolio).where(PaperPortfolio.id == identifier)
                     .with_for_update())
    if not item:
        raise HTTPException(status_code=404, detail="纸面组合不存在")
    item.active = False
    db.commit()
    return portfolio_payload(item)
