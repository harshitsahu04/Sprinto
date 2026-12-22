from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.domain import RawCandidate
from app.qualifier import (
    assess_candidate,
    canonicalize_domain,
    extract_company_domain,
    extract_company_name,
    extract_funding_amount,
    extract_funding_stage,
)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Acme raises $20M Series A to automate compliance", "Acme"),
        ("Exclusive: FinEdge raises $12 Mn in Series B funding", "FinEdge"),
        ("Vanta secures $100M Series C for trust management", "Vanta"),
        ("Lattice closes $50M Series E", "Lattice"),
        ("Acme bags $8M to simplify security reviews | TechCrunch", "Acme"),
        ("House Of Brands Kharesiya Raises ₹20 Cr From FAAD", "Kharesiya"),
        ("UK defence AI startup Arondite raises $30M Series A led by HV - The Next Web", "Arondite"),
        ("Egypt’s Trella Raises $22M In Pre-Series C Funding Round - Forbes Middle East", "Trella"),
        ("SaaS startup Acme raises $10M Series A", "Acme"),
    ],
)
def test_extract_company_name_from_funding_headlines(title, expected):
    assert extract_company_name(title) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("raised a pre-seed round", "Pre-seed"),
        ("raised $4M seed funding", "Seed"),
        ("its Series A round", "Series A"),
        ("a $30M series c", "Series C"),
        ("Series D growth round", "Series D"),
        ("no funding stage mentioned", None),
    ],
)
def test_extract_funding_stage(text, expected):
    assert extract_funding_stage(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("raises $20M Series A", "$20M"),
        ("bags $5 Mn in seed funding", "$5 Mn"),
        ("secures €12.5 million", "€12.5 million"),
        ("no amount here", None),
    ],
)
def test_extract_funding_amount(text, expected):
    assert extract_funding_amount(text) == expected


def test_canonicalize_domain_strips_scheme_www_and_path():
    assert canonicalize_domain("https://www.Acme.com/about?x=1") == "acme.com"
    assert canonicalize_domain("acme.com") == "acme.com"
    assert canonicalize_domain("") is None
    assert canonicalize_domain("not a domain") is None


def test_extract_company_domain_prefers_matching_company_link_and_ignores_news_social():
    domain = extract_company_domain(
        article_url="https://techcrunch.com/2026/12/10/acme-series-a/",
        final_url="https://techcrunch.com/2026/12/10/acme-series-a/",
        text="Acme is a B2B SaaS platform. Visit acme.com for details.",
        links=[
            ("https://twitter.com/acme", "Acme on Twitter"),
            ("https://techcrunch.com/tag/funding", "More funding news"),
            ("https://www.acme.com/about", "About Acme"),
            ("https://www.linkedin.com/company/acme", "Acme on LinkedIn"),
        ],
        company_name="Acme",
    )
    assert domain == "acme.com"


def test_extract_company_domain_uses_domain_mentioned_in_text_when_no_links():
    domain = extract_company_domain(
        article_url="https://inc42.com/buzz/finedge-series-b/",
        final_url="https://inc42.com/buzz/finedge-series-b/",
        text="FinEdge (finedge.io) helps finance teams close their books faster.",
        links=[],
        company_name="FinEdge",
    )
    assert domain == "finedge.io"


def test_assess_candidate_qualifies_strong_b2b_saas_series_a_lead():
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    candidate = RawCandidate(
        source="techcrunch",
        title="Acme raises $20M Series A to automate compliance",
        url="https://techcrunch.com/2026/12/10/acme-series-a/",
        snippet="Acme is a B2B SaaS platform for security questionnaires.",
        published_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        article_text=(
            "Acme is a B2B SaaS platform that helps software companies manage security "
            "questionnaires, SOC 2 audits and compliance workflows. The company raised "
            "$20M in Series A funding. Learn more at acme.com."
        ),
        final_url="https://techcrunch.com/2026/12/10/acme-series-a/",
        links=[("https://www.acme.com/about", "About Acme")],
    )

    result = assess_candidate(candidate, now=now)

    assert result.company_name == "Acme"
    assert result.domain == "acme.com"
    assert result.funding_stage == "Series A"
    assert result.funding_amount == "$20M"
    assert result.fit_score >= 70
    assert result.status == "qualified"
    assert "Series A" in result.reason
    assert result.description.startswith("Acme is a B2B SaaS platform")
    assert result.source_url == candidate.url


def test_assess_candidate_flags_seed_consumer_story_for_review():
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    candidate = RawCandidate(
        source="inc42",
        title="Pixie raises $5M seed round to grow its consumer app",
        url="https://inc42.com/buzz/pixie-seed/",
        snippet="Pixie is a consumer app for sharing photos.",
        published_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        article_text=(
            "Pixie is a consumer app for sharing photos with friends. The startup raised "
            "$5M in seed funding to expand its user base."
        ),
    )

    result = assess_candidate(candidate, now=now)

    assert result.funding_stage == "Seed"
    assert 40 <= result.fit_score < 70
    assert result.status == "needs_review"


def test_assess_candidate_drops_old_story_without_stage_or_software_signal():
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    candidate = RawCandidate(
        source="google_news",
        title="OldCo secures investment for its retail stores",
        url="https://example.com/oldco",
        snippet="OldCo operates clothing stores.",
        published_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
        article_text="OldCo operates clothing stores and secured investment.",
    )

    result = assess_candidate(candidate, now=now)

    assert result.fit_score < 40
    assert result.status == "dropped"


def test_assess_candidate_uses_snippet_when_article_is_missing_and_unknown_date_is_neutral():
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    candidate = RawCandidate(
        source="google_news",
        title="FinEdge raises $12M Series B",
        url="https://news.google.com/rss/articles/abc",
        snippet="FinEdge is a B2B SaaS platform for finance teams. It raised $12M.",
        published_at=None,
        article_text="",
    )

    result = assess_candidate(candidate, now=now)

    assert result.company_name == "FinEdge"
    assert result.funding_stage == "Series B"
    assert result.description == candidate.snippet
    assert result.fit_score > 0
