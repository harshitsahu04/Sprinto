from __future__ import annotations

import httpx

from app.config import Settings
from app.usage import UsageTracker


def test_usage_tracker_counts_credits_calls_and_cost():
    settings = Settings(_env_file=None, tavily_credit_usd=0.008, apollo_credit_usd=0.02)
    tracker = UsageTracker(settings)

    tracker.record("tavily", "search_basic", credits=1.0)
    tracker.record("tavily", "search_basic", credits=1.0)
    tracker.record("apollo", "people_search")
    tracker.record("apollo", "people_match", credits=1.0)
    tracker.record("hubspot", "crm_request")

    summary = tracker.summary()
    rows = {row["provider"]: row for row in summary["providers"]}

    assert summary["currency"] == "USD"
    assert summary["total_calls"] == 5
    assert summary["total_usd"] == 0.036
    assert rows["tavily"]["calls"] == 2
    assert rows["tavily"]["credits"] == 2.0
    assert rows["tavily"]["cost_usd"] == 0.016
    assert rows["apollo"]["calls"] == 2
    assert rows["apollo"]["credits"] == 1.0
    assert rows["apollo"]["cost_usd"] == 0.02
    assert rows["hubspot"]["calls"] == 1
    assert rows["hubspot"]["cost_usd"] == 0.0
    # Every known provider is listed, even when it was not called.
    assert rows["gmail"]["calls"] == 0
    assert rows["web"]["calls"] == 0


def test_costs_endpoint_reports_tavily_and_web_calls(settings, fake_sender, fake_hubspot):
    from fastapi.testclient import TestClient
    from app.main import create_app

    rss = (
        "<rss><channel><item>"
        "<title>Acme raises $20M Series A to automate compliance</title>"
        "<link>https://techcrunch.com/2026/12/10/acme-series-a/</link>"
        "<description>Acme is a B2B SaaS platform for security questionnaires.</description>"
        "</item></channel></rss>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Beta raises $10M Series A for compliance software",
                            "url": "https://example.com/beta-series-a",
                            "content": "Beta is a B2B SaaS platform.",
                            "published_date": "2026-12-10T00:00:00Z",
                        }
                    ]
                },
            )
        if request.url.host in {"techcrunch.com", "inc42.com", "news.google.com"}:
            return httpx.Response(200, text=rss)
        if request.url.host == "example.com":
            return httpx.Response(200, text="<html><body><p>Beta raises $10M Series A.</p></body></html>")
        raise AssertionError(f"Unexpected request: {request.url}")

    app = create_app(
        settings=settings,
        sender=fake_sender,
        hubspot=fake_hubspot,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/leads/discover",
            json={"sources": ["tavily", "techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        )
        assert response.status_code == 200, response.text

        costs = client.get("/api/costs")
        assert costs.status_code == 200
        payload = costs.json()
        rows = {row["provider"]: row for row in payload["providers"]}
        assert rows["tavily"]["calls"] == 1
        assert rows["tavily"]["credits"] == 1.0
        assert rows["tavily"]["cost_usd"] == 0.008
        assert rows["web"]["calls"] >= 2  # two RSS feeds plus article fetches
        assert rows["web"]["cost_usd"] == 0.0
        assert payload["total_usd"] == 0.008

        page = client.get("/dashboard")
        assert page.status_code == 200
        html = page.text
        assert "API costs" in html
        assert "Tavily search" in html
        assert "HubSpot CRM" in html
        assert "$0.0080" in html
