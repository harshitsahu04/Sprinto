from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.domain import RawCandidate
from app.sources import SourceClient, SourceError


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def rss_response(items: list[tuple[str, str, str, str]]) -> httpx.Response:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        f"<pubDate>{date}</pubDate><description><![CDATA[{description}]]></description></item>"
        for title, link, date, description in items
    )
    xml = f'<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>{body}</channel></rss>'
    return httpx.Response(200, text=xml, headers={"content-type": "application/rss+xml"})


def test_techcrunch_source_uses_feed_and_keeps_only_funding_stories(settings):
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return rss_response(
            [
                (
                    "Acme raises $20M Series A to automate compliance",
                    "https://techcrunch.com/2026/12/10/acme-series-a/",
                    "Thu, 10 Dec 2026 12:30:00 +0000",
                    "Acme is a B2B SaaS platform for security teams.",
                ),
                (
                    "Why this founder wakes up at 5am",
                    "https://techcrunch.com/2026/12/11/routine/",
                    "Fri, 11 Dec 2026 08:00:00 +0000",
                    "Not a funding story.",
                ),
                (
                    "Earendil releases Pi Roam, an open source agentic operating system",
                    "https://techcrunch.com/2026/12/12/earendil-pi-roam/",
                    "Sat, 12 Dec 2026 09:00:00 +0000",
                    "Earendil, the makers of Pi, has raised $25 million in seed funding.",
                ),
            ]
        )

    with make_client(handler) as http:
        client = SourceClient(settings, http)
        candidates = client.fetch("techcrunch", query="ignored", limit=10)

    assert requested == [settings.techcrunch_rss_url]
    assert len(candidates) == 1
    assert candidates[0].source == "techcrunch"
    assert candidates[0].title.startswith("Acme raises")


def test_inc42_source_uses_configured_feed(settings):
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return rss_response(
            [
                (
                    "Exclusive: FinEdge raises $12 Mn in Series B funding",
                    "https://inc42.com/buzz/finedge-series-b/",
                    "Mon, 15 Dec 2026 06:00:00 GMT",
                    "FinEdge is a B2B SaaS platform for finance teams.",
                )
            ]
        )

    with make_client(handler) as http:
        candidates = SourceClient(settings, http).fetch("inc42", query="ignored", limit=5)

    assert requested == [settings.inc42_rss_url]
    assert len(candidates) == 1
    assert candidates[0].source == "inc42"


def test_google_news_source_builds_search_feed_url_with_query_and_window(settings):
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return rss_response(
            [
                (
                    "Acme raises $20M Series A - Example News",
                    "https://news.google.com/rss/articles/abc",
                    "Thu, 10 Dec 2026 12:30:00 +0000",
                    "Acme is a B2B SaaS platform.",
                )
            ]
        )

    with make_client(handler) as http:
        candidates = SourceClient(settings, http).fetch(
            "google_news", query="B2B SaaS funding", limit=3
        )

    assert len(requested) == 1
    assert requested[0].startswith(settings.google_news_rss_url)
    assert "q=B2B+SaaS+funding" in requested[0]
    assert "when%3A30d" in requested[0] or "when:30d" in requested[0]
    assert len(candidates) == 1


def test_tavily_source_posts_bearer_auth_and_maps_results(settings):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "FinEdge raises $12M Series B to automate finance workflows",
                        "url": "https://example.com/finedge-series-b",
                        "content": "FinEdge is a B2B SaaS platform for finance teams.",
                        "published_date": "2026-12-15T06:00:00Z",
                    },
                    {
                        "title": "Unrelated hardware launch",
                        "url": "https://example.com/hardware",
                        "content": "A new laptop was announced today.",
                    },
                ]
            },
        )

    with make_client(handler) as http:
        candidates = SourceClient(settings, http).fetch(
            "tavily", query="B2B SaaS funding", limit=7
        )

    assert captured["url"] == settings.tavily_api_url
    assert captured["auth"] == "Bearer test-tavily-key"
    assert captured["body"]["query"] == "B2B SaaS funding"
    assert captured["body"]["topic"] == "news"
    assert captured["body"]["search_depth"] == "basic"
    assert captured["body"]["max_results"] == 7
    assert captured["body"]["time_range"] == "month"
    assert "api_key" not in captured["body"]
    assert len(candidates) == 1
    first = candidates[0]
    assert first.source == "tavily"
    assert first.title.startswith("FinEdge raises")
    assert first.published_at == datetime(2026, 12, 15, 6, 0, tzinfo=None)


def test_tavily_source_requires_api_key(settings):
    settings.tavily_api_key = ""
    with make_client(lambda request: httpx.Response(200, json={"results": []})) as http:
        with pytest.raises(SourceError, match="TAVILY_API_KEY"):
            SourceClient(settings, http).fetch("tavily", query="funding", limit=5)


def test_source_raises_readable_error_when_feed_is_unavailable(settings):
    with make_client(lambda request: httpx.Response(500, text="upstream error")) as http:
        with pytest.raises(SourceError, match="techcrunch"):
            SourceClient(settings, http).fetch("techcrunch", query="funding", limit=5)


def test_enrich_fetches_article_and_merges_text_links(settings):
    article_html = """
    <html><body><article>
      <h1>Acme raises $20M Series A</h1>
      <p>Acme is a B2B SaaS platform that helps software teams manage security questionnaires and compliance.</p>
      <p>More at <a href="https://www.acme.com/about">Acme</a>.</p>
    </article></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=article_html, headers={"content-type": "text/html"})

    candidate = RawCandidate(
        source="techcrunch",
        title="Acme raises $20M Series A",
        url="https://techcrunch.com/acme",
        snippet="Short snippet.",
    )
    with make_client(handler) as http:
        enriched = SourceClient(settings, http).enrich(candidate)

    assert enriched.url == candidate.url
    assert enriched.final_url == "https://techcrunch.com/acme"
    assert "B2B SaaS platform" in enriched.article_text
    assert ("https://www.acme.com/about", "Acme") in enriched.links


def test_enrich_keeps_candidate_when_article_fetch_fails(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="missing")

    candidate = RawCandidate(
        source="techcrunch",
        title="Acme raises $20M Series A",
        url="https://techcrunch.com/missing",
        snippet="Acme is a B2B SaaS platform.",
        article_text="",
    )
    with make_client(handler) as http:
        enriched = SourceClient(settings, http).enrich(candidate)

    assert enriched.article_text == ""
    assert enriched.links == []
