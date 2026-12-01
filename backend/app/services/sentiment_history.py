"""Append-only research evidence; the news feed may still merge or delete duplicates."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI, beijing_iso, utc_iso
from app.models import NewsItem, SentimentVintage, utcnow


def capture_news(news: NewsItem) -> dict:
    return {
        "id": news.id, "symbol": news.symbol, "kind": news.kind, "title": news.title,
        "content": news.content, "source": news.source, "source_url": news.source_url,
        "content_hash": news.content_hash,
        "published_at": beijing_iso(news.published_at, naive_is_beijing=True),
        "fetched_at": utc_iso(news.fetched_at),
    }


def append_vintage(db: Session, news: dict, analysis, *, provenance: str) -> None:
    published = datetime.fromisoformat(news["published_at"])
    fetched = datetime.fromisoformat(news["fetched_at"])
    analyzed = datetime.fromisoformat(utc_iso(analysis.analyzed_at))
    available_at = max(published, fetched, analyzed).astimezone(UTC).replace(tzinfo=None)
    db.add(SentimentVintage(
        news_id=news["id"], symbol=news["symbol"],
        published_at=published.astimezone(SHANGHAI).replace(tzinfo=None),
        available_at=available_at, data={
            **news, "analyzed_at": utc_iso(analysis.analyzed_at),
            "model": analysis.model, "score": analysis.score, "confidence": analysis.confidence,
            "label": analysis.label, "summary": analysis.summary, "rationale": analysis.rationale,
            "provenance": provenance,
        },
    ))


def archive_legacy(db: Session, news: NewsItem) -> None:
    if news.sentiment is not None and not db.scalar(select(SentimentVintage.id).where(
        SentimentVintage.news_id == news.id,
        SentimentVintage.data["content_hash"].as_string() == news.content_hash,
    ).limit(1)) and not any(
        isinstance(row, SentimentVintage) and row.news_id == news.id
        and row.data["content_hash"] == news.content_hash for row in db.new
    ):
        append_vintage(db, capture_news(news), news.sentiment, provenance="legacy_current")


def retire_news(db: Session, news: NewsItem) -> None:
    archive_legacy(db, news)
    if news.sentiment is not None:
        db.add(SentimentVintage(
            news_id=news.id, symbol=news.symbol, published_at=news.published_at,
            available_at=utcnow(),
            data={**capture_news(news), "model": "", "score": 0, "confidence": 0,
                  "retired": True, "provenance": "deduplicated"},
        ))
