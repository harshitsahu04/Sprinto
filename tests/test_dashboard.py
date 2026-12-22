from __future__ import annotations

from app.models import Draft


def _make_draft(client) -> tuple[str, str]:
    lead_id = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    ).json()["leads"][0]["id"]
    client.patch(
        f"/api/leads/{lead_id}",
        json={"contact_name": "Priya Sharma", "contact_email": "priya@acme.com"},
    )
    draft = client.post(f"/api/leads/{lead_id}/draft").json()
    return lead_id, draft["id"]


def test_dashboard_lists_pending_drafts_with_edit_and_review_controls(client):
    _lead_id, draft_id = _make_draft(client)

    response = client.get("/dashboard")
    assert response.status_code == 200
    html = response.text
    assert "Draft review" in html
    assert "Acme" in html
    assert "priya@acme.com" in html
    assert "info@dayoneconsulting.in" in html
    assert draft_id in html
    assert "Approve and send" in html
    assert "Reject" in html
    assert f"/dashboard/drafts/{draft_id}/approve" in html
    assert f"/dashboard/drafts/{draft_id}/reject" in html
    assert "name='subject'" in html
    assert "name='body'" in html


def test_dashboard_approve_sends_edited_copy_and_removes_draft(client, fake_sender, fake_hubspot):
    _lead_id, draft_id = _make_draft(client)

    response = client.post(
        f"/dashboard/drafts/{draft_id}/approve",
        data={
            "subject": "Edited in dashboard",
            "body": "Hi Priya,\n\nEdited in the dashboard.\n\nAsha",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/dashboard?notice=")
    assert fake_sender.calls == [
        {
            "to": "info@dayoneconsulting.in",
            "subject": "Edited in dashboard",
            "body": "Hi Priya,\n\nEdited in the dashboard.\n\nAsha",
        }
    ]
    assert len(fake_hubspot.calls) == 1

    draft = client.get(f"/api/drafts/{draft_id}").json()
    assert draft["status"] == "sent"
    assert draft["subject"] == "Edited in dashboard"
    assert draft["original_subject"] != "Edited in dashboard"

    page = client.get("/dashboard")
    assert draft_id not in page.text
    assert "No drafts are waiting for review." in page.text


def test_dashboard_reject_never_sends(client, fake_sender, fake_hubspot):
    _lead_id, draft_id = _make_draft(client)

    response = client.post(
        f"/dashboard/drafts/{draft_id}/reject",
        data={"reason": "Not relevant"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/dashboard?notice=")
    assert fake_sender.calls == []
    draft = client.get(f"/api/drafts/{draft_id}").json()
    assert draft["status"] == "rejected"
    assert draft["review_reason"] == "Not relevant"
    assert draft_id not in client.get("/dashboard").text


def test_dashboard_shows_error_and_keeps_draft_when_approval_fails(client, fake_sender):
    _lead_id, draft_id = _make_draft(client)

    response = client.post(
        f"/dashboard/drafts/{draft_id}/approve",
        data={"subject": "  ", "body": "Body"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    location = response.headers["location"]
    assert "error=" in location
    assert fake_sender.calls == []

    page = client.get(location)
    assert draft_id in page.text
    assert "Subject cannot be empty" in page.text


def test_dashboard_shows_failed_send_with_retry(settings, source_client):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeHubSpot, FakeSender

    sender = FakeSender(fail_times=1)
    hubspot = FakeHubSpot()
    app = create_app(settings=settings, sender=sender, hubspot=hubspot, source_client=source_client)
    with TestClient(app) as client:
        _lead_id, draft_id = _make_draft(client)
        response = client.post(
            f"/dashboard/drafts/{draft_id}/approve",
            data={"subject": "Hello", "body": "Hello Priya"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        page = client.get(response.headers["location"])
        assert "Retry send" in page.text
        assert f"/dashboard/drafts/{draft_id}/retry-send" in page.text

        response = client.post(f"/dashboard/drafts/{draft_id}/retry-send", follow_redirects=False)
        assert response.status_code == 303
        assert "notice=" in response.headers["location"]
        assert len(sender.calls) == 2
        assert client.get(f"/api/drafts/{draft_id}").json()["status"] == "sent"
