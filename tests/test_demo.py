from __future__ import annotations

from app.domain import RawCandidate
from tests.conftest import FakeHubSpot, FakeSender, FakeSourceClient


def _demo_sources() -> FakeSourceClient:
    return FakeSourceClient(
        {
            "techcrunch": [
                RawCandidate(
                    source="techcrunch",
                    title="Alpha raises $5M Series A funding",
                    url="https://techcrunch.com/2026/12/10/alpha/",
                    article_text="Alpha is a software platform. Alpha raises $5M Series A funding.",
                ),
                RawCandidate(
                    source="techcrunch",
                    title="Beta raises $8M Series B funding",
                    url="https://techcrunch.com/2026/12/11/beta/",
                    article_text="Beta is a software platform. Beta raises $8M Series B funding.",
                ),
                RawCandidate(
                    source="techcrunch",
                    title="Gamma raises $3M Seed funding",
                    url="https://techcrunch.com/2026/12/12/gamma/",
                    article_text="Gamma is a new company. Gamma raises $3M Seed funding.",
                ),
            ]
        }
    )


def _make_app(settings, sources=None):
    from app.main import create_app

    sender = FakeSender()
    hubspot = FakeHubSpot()
    app = create_app(
        settings=settings,
        sender=sender,
        hubspot=hubspot,
        source_client=sources or _demo_sources(),
    )
    return app, sender, hubspot


def test_demo_endpoint_runs_discovery_shortlist_and_drafts_for_dashboard_review(settings):
    from fastapi.testclient import TestClient

    app, sender, hubspot = _make_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/demo/run",
            json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        )
        assert response.status_code == 200, response.text
        body = response.json()

        assert body["created"] == 3
        assert len(body["leads"]) >= 3
        assert all(lead["status"] == "qualified" for lead in body["leads"])
        assert len(body["drafts"]) >= 3
        assert all(draft["status"] == "pending_approval" for draft in body["drafts"])
        assert body["skipped"] == []
        assert body["dashboard_url"] == "/dashboard"
        # Nothing is sent until a human approves.
        assert sender.calls == []
        assert hubspot.calls == []

        page = client.get(body["dashboard_url"])
        assert page.status_code == 200
        for draft in body["drafts"]:
            assert draft["id"] in page.text
            assert f"/dashboard/drafts/{draft['id']}/approve" in page.text

        draft_id = body["drafts"][0]["id"]
        approve = client.post(
            f"/dashboard/drafts/{draft_id}/approve",
            data={"subject": "Demo subject", "body": "Demo body"},
            follow_redirects=False,
        )
        assert approve.status_code == 303
        assert sender.calls[-1]["to"] == "info@dayoneconsulting.in"
        assert sender.calls[-1]["subject"] == "Demo subject"
        assert len(hubspot.calls) == 1


def test_demo_endpoint_returns_422_when_no_leads_are_found(settings):
    from fastapi.testclient import TestClient

    app, _sender, _hubspot = _make_app(settings, FakeSourceClient({}))
    with TestClient(app) as client:
        response = client.post("/api/demo/run", json={"sources": ["techcrunch", "inc42"]})
        assert response.status_code == 422
        assert "No leads were found" in response.json()["detail"]
