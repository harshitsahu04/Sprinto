from __future__ import annotations

from datetime import datetime
from sqlalchemy import select

from app.models import Draft, Lead, Message


def test_health_endpoint(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_lead_review_approve_and_message_tracking_flow(client, fake_sender, fake_hubspot):
    # 1. Discover a lead from the configured sources.
    response = client.post(
        "/api/leads/discover",
        json={
            "query": "B2B SaaS funding",
            "sources": ["techcrunch"],
            "limit_per_source": 5,
            "fetch_articles": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 1
    assert body["qualified"] == 1
    lead = body["leads"][0]
    assert lead["company_name"] == "Acme"
    assert lead["status"] == "qualified"
    lead_id = lead["id"]

    # 2. Add the human-researched contact. The scraper never invents an email.
    response = client.patch(
        f"/api/leads/{lead_id}",
        json={
            "contact_name": "Priya Sharma",
            "contact_title": "Head of Security",
            "contact_email": "Priya@Acme.com",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["contact_email"] == "priya@acme.com"

    # 3. Ask the drafting agent for a draft. Nothing is sent yet.
    response = client.post(f"/api/leads/{lead_id}/draft")
    assert response.status_code == 201, response.text
    draft = response.json()
    draft_id = draft["id"]
    assert draft["status"] == "pending_approval"
    assert "Priya" in draft["body"]
    assert "Acme" in draft["body"]
    assert fake_sender.calls == []

    response = client.get("/api/drafts", params={"status": "pending_approval"})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [draft_id]

    response = client.get("/api/messages")
    assert response.status_code == 200
    assert response.json() == []

    # 4. The human edits and approves. Only now does mail go out and HubSpot get updated.
    response = client.post(
        f"/api/drafts/{draft_id}/approve",
        json={
            "subject": "Human-approved subject",
            "body": "Hi Priya,\n\nHuman-approved body.\n\nAsha",
        },
    )
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["draft"]["status"] == "sent"
    assert approved["draft"]["subject"] == "Human-approved subject"
    assert approved["draft"]["original_subject"] != "Human-approved subject"
    assert approved["message"]["crm_status"] == "synced"
    assert fake_sender.calls[0]["to"] == "info@dayoneconsulting.in"
    assert fake_sender.calls[0]["subject"] == "Human-approved subject"
    assert len(fake_hubspot.calls) == 1

    # 5. Sent messages are tracked and visible.
    response = client.get("/api/messages")
    assert response.status_code == 200
    messages = response.json()
    assert len(messages) == 1
    assert messages[0]["subject"] == "Human-approved subject"
    assert messages[0]["to_email"] == "info@dayoneconsulting.in"
    assert messages[0]["crm_status"] == "synced"

    response = client.get(f"/api/messages/{messages[0]['id']}")
    assert response.status_code == 200
    assert response.json()["id"] == messages[0]["id"]

    # 6. A sent draft cannot be approved or rejected again.
    assert client.post(f"/api/drafts/{draft_id}/approve", json={}).status_code == 409
    assert client.post(f"/api/drafts/{draft_id}/reject", json={}).status_code == 409
    assert len(fake_sender.calls) == 1


def test_reject_flow_never_sends(client, fake_sender, fake_hubspot, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    # The fixture's session is separate; use the API to add the contact.
    response = client.patch(
        f"/api/leads/{sample_lead.id}",
        json={"contact_email": "priya@acme.com"},
    )
    # sample_lead is committed in a different SQLite connection, so it is visible here.
    assert response.status_code == 200, response.text

    draft = client.post(f"/api/leads/{sample_lead.id}/draft").json()
    response = client.post(
        f"/api/drafts/{draft['id']}/reject",
        json={"reason": "Tone is too pushy"},
    )
    assert response.status_code == 200, response.text
    rejected = response.json()
    assert rejected["status"] == "rejected"
    assert rejected["review_reason"] == "Tone is too pushy"
    assert fake_sender.calls == []
    assert fake_hubspot.calls == []
    assert client.get("/api/messages").json() == []

    # Rejecting again is a conflict; no send endpoint exists for rejected drafts.
    assert client.post(f"/api/drafts/{draft['id']}/reject", json={}).status_code == 409
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}).status_code == 409


def test_draft_can_be_created_without_contact_email(client, source_client):
    response = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    )
    lead_id = response.json()["leads"][0]["id"]
    response = client.post(f"/api/leads/{lead_id}/draft")
    assert response.status_code == 201, response.text
    assert "Acme" in response.json()["body"]


def test_unknown_ids_return_404_and_bad_ids_are_validated(client):
    assert client.get("/api/leads/nope").status_code == 404
    assert client.get("/api/drafts/nope").status_code == 404
    assert client.get("/api/messages/nope").status_code == 404
    assert client.post("/api/leads/nope/draft").status_code == 404
    assert client.patch("/api/leads/nope", json={"contact_email": "a@b.com"}).status_code == 404


def test_patch_lead_validates_email_and_allows_partial_contact_updates(client, source_client):
    lead_id = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    ).json()["leads"][0]["id"]

    bad = client.patch(f"/api/leads/{lead_id}", json={"contact_email": "not-an-email"})
    assert bad.status_code == 422

    good = client.patch(
        f"/api/leads/{lead_id}",
        json={"contact_name": "Priya Sharma", "contact_email": "priya@acme.com"},
    )
    assert good.status_code == 200
    data = good.json()
    assert data["contact_name"] == "Priya Sharma"
    assert data["contact_title"] is None
    assert data["contact_email"] == "priya@acme.com"

    # Updating a title keeps the existing email.
    response = client.patch(f"/api/leads/{lead_id}", json={"contact_title": "CISO"})
    assert response.status_code == 200
    assert response.json()["contact_title"] == "CISO"
    assert response.json()["contact_email"] == "priya@acme.com"


def test_discovery_endpoint_reports_source_errors_without_failing_other_sources(
    settings, fake_sender, fake_hubspot
):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeSourceClient
    from app.domain import RawCandidate

    sources = FakeSourceClient(
        {
            "tavily": RuntimeError("quota exceeded"),
            "inc42": [
                RawCandidate(
                    source="inc42",
                    title="Acme raises $20M Series A to automate compliance",
                    url="https://inc42.com/buzz/acme-series-a/",
                    snippet="Acme is a B2B SaaS platform for security questionnaires and SOC 2 compliance.",
                )
            ],
        }
    )
    app = create_app(settings=settings, sender=fake_sender, hubspot=fake_hubspot, source_client=sources)
    with TestClient(app) as client:
        response = client.post(
            "/api/leads/discover",
            json={"sources": ["tavily", "inc42"], "limit_per_source": 5, "fetch_articles": False},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 1
    assert body["errors"] == [{"source": "tavily", "message": "quota exceeded"}]


def test_list_leads_filters_by_status_and_limits(client, source_client):
    client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    )
    response = client.get("/api/leads", params={"status": "qualified"})
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert client.get("/api/leads", params={"status": "dropped"}).json() == []
    assert client.get("/api/leads", params={"limit": 1}).status_code == 200


def test_invalid_discover_request_is_rejected(client):
    response = client.post("/api/leads/discover", json={"sources": ["linkedin"], "limit_per_source": 500})
    assert response.status_code == 422


def test_send_failure_returns_502_and_retry_endpoint_finishes_the_send(settings, source_client):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeHubSpot, FakeSender

    sender = FakeSender(fail_times=1)
    hubspot = FakeHubSpot()
    app = create_app(settings=settings, sender=sender, hubspot=hubspot, source_client=source_client)
    with TestClient(app) as client:
        lead_id = client.post(
            "/api/leads/discover",
            json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        ).json()["leads"][0]["id"]
        client.patch(f"/api/leads/{lead_id}", json={"contact_email": "priya@acme.com"})
        draft_id = client.post(f"/api/leads/{lead_id}/draft").json()["id"]

        response = client.post(f"/api/drafts/{draft_id}/approve", json={})
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert "mail server unavailable" in detail["message"]
        assert detail["draft_id"] == draft_id

        draft = client.get(f"/api/drafts/{draft_id}").json()
        assert draft["status"] == "send_failed"
        assert client.get("/api/messages").json() == []

        response = client.post(f"/api/drafts/{draft_id}/retry-send")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["draft"]["status"] == "sent"
        assert body["message"]["crm_status"] == "synced"
        assert len(client.get("/api/messages").json()) == 1


def test_crm_sync_failure_returns_502_and_sync_endpoint_retries(settings, source_client):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeHubSpot, FakeSender

    sender = FakeSender()
    hubspot = FakeHubSpot(fail_times=1)
    app = create_app(settings=settings, sender=sender, hubspot=hubspot, source_client=source_client)
    with TestClient(app) as client:
        lead_id = client.post(
            "/api/leads/discover",
            json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        ).json()["leads"][0]["id"]
        client.patch(f"/api/leads/{lead_id}", json={"contact_email": "priya@acme.com"})
        draft_id = client.post(f"/api/leads/{lead_id}/draft").json()["id"]

        response = client.post(f"/api/drafts/{draft_id}/approve", json={})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["draft"]["status"] == "sent"
        assert body["message"]["crm_status"] == "failed"
        message_id = body["message"]["id"]
        assert len(sender.calls) == 1

        response = client.post(f"/api/messages/{message_id}/sync-crm")
        assert response.status_code == 200, response.text
        assert response.json()["crm_status"] == "synced"
        assert len(sender.calls) == 1
        assert len(hubspot.calls) == 2
