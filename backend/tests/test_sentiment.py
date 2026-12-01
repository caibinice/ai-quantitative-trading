from __future__ import annotations

from datetime import datetime, timedelta

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import Base
from app.models import NewsItem, SentimentAnalysis, SentimentVintage
from app.services.sentiment import SentimentAnalyzer, SentimentResult, _extract_json


def test_extract_json_from_markdown_fence() -> None:
    result = _extract_json('```json\n{"label":"利好","score":0.7}\n```')
    assert result["label"] == "利好"
    assert result["score"] == 0.7


def test_heuristic_fallback_is_deterministic() -> None:
    analyzer = SentimentAnalyzer(
        Settings(database_url="sqlite://", llm_enabled=False, credentials_file="missing.ini")
    )
    result = analyzer.analyze("公司中标并计划回购", "业务增长，盈利上调")

    assert result.label == "利好"
    assert result.score > 0
    assert result.model == "heuristic-v1"


def test_deepseek_thinking_request_uses_backup_key_after_quota_error(monkeypatch) -> None:
    calls: list[dict] = []
    responses = [
        httpx.Response(
            429,
            json={"error": {"message": "quota exhausted"}},
            request=httpx.Request("POST", "https://api.deepseek.com/chat/completions"),
        ),
        httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"label":"利好","score":0.6,"confidence":0.8,'
                                '"summary":"订单增长","rationale":"公告披露新增订单"}'
                            )
                        }
                    }
                ]
            },
            request=httpx.Request("POST", "https://api.deepseek.com/chat/completions"),
        ),
    ]

    def fake_post(url, *, headers, json, timeout):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return responses.pop(0)

    monkeypatch.setattr(httpx, "post", fake_post)
    analyzer = SentimentAnalyzer(
        Settings(
            database_url="sqlite://",
            credentials_file="missing.ini",
            llm_enabled=True,
            llm_base_url="https://api.deepseek.com",
            llm_api_key="primary-key",
            llm_api_key_backup="backup-key",
            llm_model="deepseek-v4-flash",
            llm_thinking_enabled=True,
            llm_reasoning_effort="max",
        )
    )

    result = analyzer.analyze("公司中标", "公告披露新增订单")

    assert result.label == "利好"
    assert result.model == "deepseek-v4-flash"
    assert len(calls) == 2
    assert calls[0]["headers"]["Authorization"] == "Bearer primary-key"
    assert calls[1]["headers"]["Authorization"] == "Bearer backup-key"
    assert calls[0]["json"]["thinking"] == {"type": "enabled"}
    assert calls[0]["json"]["reasoning_effort"] == "max"
    assert "temperature" not in calls[0]["json"]


def test_pending_analysis_releases_read_transaction_and_writes_in_batches(
    monkeypatch,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all(
            [
                NewsItem(
                    symbol="600519",
                    kind="news",
                    title=f"测试新闻 {index}",
                    content="公司经营信息",
                    source="test",
                    source_url="",
                    published_at=datetime(2026, 7, 20) - timedelta(days=index),
                    content_hash=f"hash-{index}",
                )
                for index in range(5)
            ]
        )
        db.commit()
        analyzer = SentimentAnalyzer(
            Settings(database_url="sqlite://", llm_enabled=False, credentials_file="missing.ini")
        )
        transaction_states: list[bool] = []

        def fake_analyze(_title: str, _content: str, _kind: str) -> SentimentResult:
            transaction_states.append(db.in_transaction())
            return SentimentResult("中性", 0, 0.8, "摘要", "理由", "test-model")

        monkeypatch.setattr(analyzer, "analyze", fake_analyze)

        count = analyzer.analyze_pending(db, limit=5, write_batch_size=2)

        assert count == 5
        assert transaction_states == [False] * 5
        assert len(db.scalars(select(SentimentAnalysis)).all()) == 5


def test_pending_analysis_calls_model_once_for_same_stock_duplicate(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all(
            [
                NewsItem(
                    symbol="000333",
                    kind="news",
                    title="基金经理二季度集体调仓",
                    content="基金经理减持消费股并增持制造业股票。",
                    source=f"来源{index}",
                    source_url=f"https://source{index}.example.com/story/88",
                    published_at=datetime(2026, 7, 21, 22, index),
                    content_hash=f"duplicate-{index}",
                )
                for index in range(2)
            ]
        )
        db.commit()
        analyzer = SentimentAnalyzer(
            Settings(database_url="sqlite://", llm_enabled=False, credentials_file="missing.ini")
        )
        calls: list[str] = []

        def fake_analyze(title: str, _content: str, _kind: str) -> SentimentResult:
            calls.append(title)
            return SentimentResult("中性", 0, 0.8, "摘要", "理由", "test-model")

        monkeypatch.setattr(analyzer, "analyze", fake_analyze)

        count = analyzer.analyze_pending(db, limit=10)

        assert count == 1
        assert calls == ["基金经理二季度集体调仓"]
        assert len(db.scalars(select(NewsItem)).all()) == 1
        assert len(db.scalars(select(SentimentAnalysis)).all()) == 1


def test_forced_reanalysis_advances_model_availability(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        news = NewsItem(symbol="000001", title="原始事件", published_at=datetime(2025, 1, 1),
                        content_hash="force-test", sentiment=SentimentAnalysis(
                            label="中性", score=0, confidence=0.5, model="old-model",
                            analyzed_at=datetime(2025, 1, 2)))
        db.add(news)
        db.commit()
        analyzer = SentimentAnalyzer(Settings(database_url="sqlite://", llm_enabled=False,
                                              credentials_file="missing.ini"))
        monkeypatch.setattr(analyzer, "analyze", lambda *_args: SentimentResult(
            "利好", 0.5, 0.8, "summary", "rationale", "new-model"))
        analyzer.analyze_pending(db, force=True)
        assert news.sentiment.model == "new-model"
        assert news.sentiment.analyzed_at > datetime(2025, 1, 2)
        versions = list(db.scalars(select(SentimentVintage).order_by(SentimentVintage.id)))
        assert [item.data["model"] for item in versions] == ["old-model", "new-model"]
        assert versions[0].data["provenance"] == "legacy_current"
        assert versions[1].data["provenance"] == "captured_input"
        assert versions[1].data["title"] == "原始事件"
