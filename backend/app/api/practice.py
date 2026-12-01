from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.api.tasks import task_payload
from app.core.database import get_db
from app.core.time import utc_iso
from app.models import ExecutionBar, PracticeRun
from app.schemas import PracticeRequest, SeedSyncRequest
from app.services.task_queue import enqueue_task
from app.services.universe import frozen_reference, industry_on, prior_month, seed_from_start

router = APIRouter(prefix="/practice", tags=["execution research"])


@router.get("/universe")
def preview_universe(signal_day: date, symbols: str = Query(min_length=6, max_length=209),
                     data_as_of: datetime | None = None, db: Session = Depends(get_db)) -> dict:
    """Preview only the caller's candidate set. Reading never triggers a vendor sync."""
    if not 1990 <= signal_day.year <= 2100:
        raise HTTPException(422, "日期超出研究范围")
    if data_as_of is not None and data_as_of.utcoffset() is None:
        raise HTTPException(422, "行情版本截止时间必须带时区")
    try:
        candidates = PracticeRequest.validate_practice_symbols(symbols.split(","))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    day = str(signal_day)
    reference = frozen_reference(db, candidates, day, day, data_as_of)
    month = prior_month(day)
    report = reference["months"].get(month)
    return {"signal_day": day, "report_month": month, "report": report,
            "candidates": [{"symbol": symbol,
                            "member": symbol in report["weights"] if report else None,
                            "sector": industry_on(reference, symbol, day)[1] or None}
                           for symbol in candidates]}


@router.get("/candidate-seed")
def candidate_seed(start_date: date, limit: int = Query(default=10, ge=1, le=30),
                   data_as_of: datetime | None = None, db: Session = Depends(get_db)) -> dict:
    if not 1990 <= start_date.year <= 2100:
        raise HTTPException(422, "日期超出研究范围")
    if data_as_of is not None and data_as_of.utcoffset() is None:
        raise HTTPException(422, "行情版本截止时间必须带时区")
    return seed_from_start(db, start_date, limit, data_as_of)


def run_payload(run: PracticeRun, *, detail: bool = True) -> dict:
    value = {"id": run.id, "task_id": run.task_id, "status": run.status,
             "request": run.request, "snapshot_hash": run.snapshot_hash,
             "created_at": utc_iso(run.created_at), "finished_at": utc_iso(run.finished_at)}
    if detail:
        value.update(result=run.result, events=run.events)
    else:
        value["decision"] = run.result.get("decision")
    return value


@router.get("/coverage")
def coverage(db: Session = Depends(get_db)) -> list[dict]:
    from sqlalchemy import func

    return [{"symbol": symbol, "bars": count, "start_date": start, "end_date": end}
            for symbol, count, start, end in db.execute(select(
                ExecutionBar.symbol, func.count(), func.min(ExecutionBar.trade_date),
                func.max(ExecutionBar.trade_date),
            ).group_by(ExecutionBar.symbol).order_by(ExecutionBar.symbol))]


@router.post("/sync", status_code=202)
def sync(payload: PracticeRequest, db: Session = Depends(get_db)) -> dict:
    return task_payload(enqueue_task(db, "execution_sync", payload.model_dump(mode="json")))


@router.post("/seed-sync", status_code=202)
def prepare_seed(payload: SeedSyncRequest, db: Session = Depends(get_db)) -> dict:
    return task_payload(enqueue_task(db, "universe_seed_sync", payload.model_dump(mode="json")))


@router.post("/runs", status_code=202)
def create_run(payload: PracticeRequest, db: Session = Depends(get_db)) -> dict:
    return task_payload(enqueue_task(db, "practice_research", payload.model_dump(mode="json"),
                                     max_attempts=1))


@router.get("/runs")
def list_runs(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(select(
        PracticeRun.id, PracticeRun.task_id, PracticeRun.status, PracticeRun.request,
        PracticeRun.snapshot_hash, PracticeRun.created_at, PracticeRun.finished_at,
        PracticeRun.result["decision"].as_string().label("decision"),
    ).order_by(PracticeRun.id.desc()).limit(30)).mappings()
    return [{**row, "created_at": utc_iso(row["created_at"]),
             "finished_at": utc_iso(row["finished_at"])} for row in rows]


def find_run(db: Session, run_id: int, *, with_snapshot: bool = False) -> PracticeRun:
    query = select(PracticeRun).where(PracticeRun.id == run_id)
    if not with_snapshot:
        query = query.options(defer(PracticeRun.snapshot))
    run = db.scalar(query)
    if run is None:
        raise HTTPException(status_code=404, detail="研究实验不存在")
    return run


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db)) -> dict:
    return run_payload(find_run(db, run_id))


@router.get("/runs/{run_id}/snapshot")
def get_snapshot(run_id: int, db: Session = Depends(get_db)) -> JSONResponse:
    run = find_run(db, run_id, with_snapshot=True)
    return JSONResponse({"snapshot_hash": run.snapshot_hash, "snapshot": run.snapshot},
                        headers={"Content-Disposition":
                                 f'attachment; filename="research-{run_id}.json"'})
