from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models import PaperPortfolio
from app.services.automation import get_automation_settings
from app.services.task_queue import enqueue_task

SHANGHAI = ZoneInfo("Asia/Shanghai")
NEWS_JOB_ID = "news_analysis"
scheduler = BackgroundScheduler(timezone=SHANGHAI)

def scheduled_market_sync() -> None:
    with SessionLocal() as db:
        enqueue_task(
            db,
            "market_sync",
            {"include_financials": True, "include_news": False, "include_notices": False},
        )


def scheduled_news_analysis() -> None:
    with SessionLocal() as db:
        enqueue_task(db, "sentiment_pipeline", {"analysis_limit": 200})


def scheduled_scoring() -> None:
    with SessionLocal() as db:
        enqueue_task(db, "factor_scoring")


def scheduled_infrastructure_sync() -> None:
    with SessionLocal() as db:
        enqueue_task(db, "infrastructure_sync", priority=120)


def scheduled_data_quality() -> None:
    with SessionLocal() as db:
        enqueue_task(db, "data_quality", priority=130)


def scheduled_paper() -> None:
    with SessionLocal() as db:
        for identifier in list(db.scalars(select(PaperPortfolio.id)
                                          .where(PaperPortfolio.active.is_(True)))):
            enqueue_task(db, "paper_advance", {"portfolio_id": identifier}, priority=85)


def _news_next_run(interval_hours: int, now: datetime | None = None) -> datetime:
    current = now or datetime.now(SHANGHAI)
    candidate = current + timedelta(hours=interval_hours)
    if interval_hours % 6 == 0:
        # Production defaults to a six-hour cadence. Anchor that cadence to
        # 00/06/12/18 Beijing time so every DeepSeek batch starts off peak.
        slot = candidate.replace(minute=0, second=0, microsecond=0)
        while slot < candidate or slot.hour not in {0, 6, 12, 18}:
            slot += timedelta(hours=1)
        return slot
    if 9 <= candidate.hour < 12:
        return candidate.replace(hour=12, minute=0, second=0, microsecond=0)
    if 14 <= candidate.hour < 18:
        return candidate.replace(hour=18, minute=0, second=0, microsecond=0)
    return candidate


def reschedule_news_analysis(
    interval_hours: int, enabled: bool, *, start_after_interval: bool = True
) -> datetime | None:
    existing = scheduler.get_job(NEWS_JOB_ID)
    if not enabled:
        if existing is not None:
            scheduler.remove_job(NEWS_JOB_ID)
        return None
    next_run = _news_next_run(interval_hours) if start_after_interval else datetime.now(SHANGHAI)
    scheduler.add_job(
        scheduled_news_analysis,
        IntervalTrigger(hours=interval_hours, timezone=SHANGHAI),
        id=NEWS_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=next_run,
    )
    return next_run


def news_scheduler_state() -> datetime | None:
    job = scheduler.get_job(NEWS_JOB_ID)
    return job.next_run_time if job is not None else None


def start_scheduler() -> None:
    settings = get_settings()
    if not settings.scheduler_enabled or scheduler.running:
        return
    scheduler.add_job(
        scheduled_market_sync,
        CronTrigger.from_crontab(settings.price_sync_cron, timezone="Asia/Shanghai"),
        id="market_sync",
        replace_existing=True,
        max_instances=1,
    )
    with SessionLocal() as db:
        automation = get_automation_settings(db)
        reschedule_news_analysis(
            automation.news_analysis_interval_hours,
            automation.news_analysis_enabled,
        )
    scheduler.add_job(
        scheduled_scoring,
        CronTrigger.from_crontab(settings.score_cron, timezone="Asia/Shanghai"),
        id="factor_scoring",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        scheduled_infrastructure_sync,
        CronTrigger.from_crontab(settings.infrastructure_cron, timezone="Asia/Shanghai"),
        id="infrastructure_sync",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        scheduled_data_quality,
        CronTrigger.from_crontab(settings.data_quality_cron, timezone="Asia/Shanghai"),
        id="data_quality",
        replace_existing=True,
        max_instances=1,
    )
    for hour, minute in ((19, 25), (22, 5)):
        scheduler.add_job(
            scheduled_paper, CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute,
                                         timezone=SHANGHAI),
            id=f"paper-{hour}", replace_existing=True, max_instances=1, coalesce=True,
            misfire_grace_time=1800,
        )
    scheduler.start()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
