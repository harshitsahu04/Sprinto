from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.discovery import discover_leads
from app.domain import RawCandidate
from app.models import Lead


def make_candidate(**overrides) -> RawCandidate:
    values = dict(
        source="techcrunch",
        title="Acme raises $20M Series A to automate compliance",
        url="https://techcrunch.com/2026/12/10/acme-series-a/",
        snippet="Acme is a B2B SaaS platform for security questionnaires and SOC 2 compliance.",
        published_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
    )
    values.update(overrides)
    return RawCandidate(**values)


def test_discover_qualifies_dedupes_and_stores_leads(session):
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    from tests.conftest import FakeSourceClient

    sources = FakeSourceClient(
        {
            "techcrunch": [
                make_candidate(),
                make_candidate(
                    source="techcrunch",
                    title="Acme raises another $10M Series B",
                    url="https://techcrunch.com/2026/12/12/acme-series-b/",
                    snippet="Acme is a B2B SaaS platform. Series B funding.",
                ),
            ],
            "inc42": [
                make_candidate(
                    source="inc42",
                    title="Acme raises $20M Series A to automate compliance",
                    url="https://inc42.com/buzz/acme-series-a/",
                ),
                make_candidate(
                    source="inc42",
                    title="Pixie raises $5M seed round to grow its consumer app",
                    url="https://inc42.com/buzz/pixie-seed/",
                    snippet="Pixie is a consumer app for sharing photos.",
                    article_text="Pixie is a consumer app for sharing photos. It raised $5M in seed funding.",
                    published_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                ),
            ],
        }
    )

    result = discover_leads(
        session,
        sources,
        query="B2B SaaS funding",
        source_names=["techcrunch", "inc42"],
        limit_per_source=10,
        fetch_articles=True,
        now=now,
    )

    assert result.fetched == 4
    assert result.created == 2
    assert result.duplicates == 2
    assert result.qualified == 1
    assert result.needs_review == 1
    assert result.dropped == 0
    assert result.errors == []
    assert sources.fetched == [("techcrunch", "B2B SaaS funding", 10), ("inc42", "B2B SaaS funding", 10)]

    leads = session.scalars(select(Lead).order_by(Lead.company_name)).all()
    assert [lead.company_name for lead in leads] == ["Acme", "Pixie"]
    acme = leads[0]
    assert acme.domain == "acme.com"
    assert acme.status == "qualified"
    assert acme.source == "techcrunch"
    assert acme.source_url == "https://techcrunch.com/2026/12/10/acme-series-a/"
    assert acme.source_title.startswith("Acme raises")
    assert acme.contact_email is None


def test_discover_continues_when_one_source_fails_and_reports_error(session):
    from tests.conftest import FakeSourceClient

    sources = FakeSourceClient(
        {
            "tavily": RuntimeError("tavily quota exceeded"),
            "techcrunch": [make_candidate()],
        }
    )

    result = discover_leads(
        session,
        sources,
        query="funding",
        source_names=["tavily", "techcrunch"],
        limit_per_source=5,
        fetch_articles=False,
    )

    assert result.created == 1
    assert len(result.errors) == 1
    assert result.errors[0].source == "tavily"
    assert "quota" in result.errors[0].message


def test_discover_skips_article_fetch_when_disabled(session):
    from tests.conftest import FakeSourceClient

    sources = FakeSourceClient({"techcrunch": [make_candidate()]})
    discover_leads(
        session,
        sources,
        query="funding",
        source_names=["techcrunch"],
        limit_per_source=5,
        fetch_articles=False,
    )
    assert sources.enriched == []


def test_discover_drops_unqualified_candidates_but_stores_them_for_visibility(session):
    from tests.conftest import FakeSourceClient

    sources = FakeSourceClient(
        {
            "google_news": [
                make_candidate(
                    source="google_news",
                    title="OldCo secures investment for retail stores",
                    url="https://example.com/oldco",
                    snippet="OldCo operates clothing stores.",
                    published_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
                )
            ]
        }
    )

    result = discover_leads(
        session,
        sources,
        query="funding",
        source_names=["google_news"],
        limit_per_source=5,
        fetch_articles=False,
        now=datetime(2026, 12, 22, tzinfo=timezone.utc),
    )

    assert result.created == 1
    assert result.dropped == 1
    lead = session.scalar(select(Lead))
    assert lead.status == "dropped"


def test_discover_rejects_unknown_source(session):
    from tests.conftest import FakeSourceClient

    import pytest

    with pytest.raises(ValueError, match="Unsupported source"):
        discover_leads(
            session,
            FakeSourceClient({}),
            query="funding",
            source_names=["unknown"],
            limit_per_source=5,
            fetch_articles=False,
        )
