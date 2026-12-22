from __future__ import annotations

from app.domain import RawCandidate
from tests.conftest import FakeSourceClient, FakeHubSpot, FakeSender


def _three_candidate_sources() -> FakeSourceClient:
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


def _make_app(settings):
    from app.main import create_app

    sender = FakeSender()
    hubspot = FakeHubSpot()
    app = create_app(
        settings=settings,
        sender=sender,
        hubspot=hubspot,
        source_client=_three_candidate_sources(),
    )
    return app, sender, hubspot


def test_shortlist_keeps_at_least_three_icp_leads_and_drafts_for_each(settings):
    from fastapi.testclient import TestClient

    app, sender, hubspot = _make_app(settings)
    with TestClient(app) as client:
        discovered = client.post(
            "/api/leads/discover",
            json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        )
        assert discovered.status_code == 200, discovered.text
        assert discovered.json()["created"] == 3

        response = client.post("/api/leads/shortlist", json={"limit": 3, "draft": True})
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["leads"]) >= 3
        assert all(lead["status"] == "qualified" for lead in body["leads"])
        assert len(body["drafts"]) >= 3
        assert all(draft["status"] == "pending_approval" for draft in body["drafts"])
        assert body["skipped"] == []

        draft_id = body["drafts"][0]["id"]
        approved = client.post(f"/api/drafts/{draft_id}/approve", json={})
        assert approved.status_code == 200, approved.text
        assert sender.calls[-1]["to"] == "info@dayoneconsulting.in"
        assert approved.json()["message"]["to_email"] == "info@dayoneconsulting.in"
        assert len(hubspot.calls) == 1


def test_shortlist_returns_all_leads_when_fewer_than_three_exist(client):
    client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    )
    response = client.post("/api/leads/shortlist", json={"limit": 3, "draft": True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["leads"]) == 1
    assert body["leads"][0]["status"] == "qualified"
    assert len(body["drafts"]) == 1
