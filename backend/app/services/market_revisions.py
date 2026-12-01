"""Append-only source observations for execution inputs (UTC microsecond cutoff)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import MarketRevision

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def micros(value: datetime) -> int:
    delta = value.astimezone(UTC) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def read_revisions(db: Session, stream: str, series: list[str], lower: str | None = None,
                   upper: str | None = None, as_of: datetime | None = None) -> dict:
    filters = [MarketRevision.stream == stream, MarketRevision.series.in_(series)]
    # Do not use string sentinels: SQL collations disagree on punctuation ordering.
    if lower is not None:
        filters.append(MarketRevision.key >= lower)
    if upper is not None:
        filters.append(MarketRevision.key <= upper)
    if as_of:
        filters.append(MarketRevision.observed_us <= micros(as_of))
    ranked = select(MarketRevision.id, func.row_number().over(
        partition_by=(MarketRevision.series, MarketRevision.key),
        order_by=(MarketRevision.observed_us.desc(), MarketRevision.id.desc()),
    ).label("position")).where(*filters).subquery()
    rows = db.scalars(select(MarketRevision).join(ranked, ranked.c.id == MarketRevision.id)
                      .where(ranked.c.position == 1))
    return {(row.series, row.key): {**row.data, "observed_at": (
        EPOCH + timedelta(microseconds=row.observed_us)).isoformat()} for row in rows}


def record_revisions(db: Session, stream: str, series: str, rows: dict[str, dict],
                     *, observed_at: datetime | None = None) -> int:
    if not rows:
        return 0
    existing = read_revisions(db, stream, [series], min(rows), max(rows))
    timestamp = micros(observed_at or datetime.now(UTC))
    count = 0
    for key, data in rows.items():
        prior = {name: value for name, value in existing.get((series, key), {}).items()
                 if name != "observed_at"}
        if data != prior:
            db.add(MarketRevision(stream=stream, series=series, key=key,
                                  observed_us=timestamp, data=data))
            count += 1
    return count
