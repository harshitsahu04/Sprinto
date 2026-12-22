from __future__ import annotations

from app.activity import ActivityTracker


def test_activity_tracker_keeps_newest_first_and_respects_limit():
    tracker = ActivityTracker(limit=3)
    for index in range(4):
        tracker.add("info", f"event {index}")

    events = tracker.recent(10)
    assert [event["message"] for event in events] == ["event 3", "event 2", "event 1"]
    assert events[0]["id"] > events[1]["id"]
    assert events[0]["at"].endswith("Z")


def test_live_endpoint_and_dashboard_show_activity(client):
    lead_id = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    ).json()["leads"][0]["id"]
    client.patch(
        f"/api/leads/{lead_id}",
        json={"contact_name": "Priya Sharma", "contact_email": "priya@acme.com"},
    )
    draft = client.post(f"/api/leads/{lead_id}/draft").json()
    client.post(
        f"/dashboard/drafts/{draft['id']}/approve",
        data={"subject": "Hello", "body": "Hello Priya"},
        follow_redirects=False,
    )

    response = client.get("/api/live")
    assert response.status_code == 200
    live = response.json()
    assert live["stats"]["pending"] == 0
    assert live["stats"]["sent"] == 1
    assert live["stats"]["replies"] == 0
    assert live["stats"]["total_usd"] == 0.0
    assert live["costs"]["providers"]
    messages = [event["message"] for event in live["events"]]
    assert any("New lead: Acme" in message for message in messages)
    assert any("Draft created for Acme" in message for message in messages)
    assert any("Email sent for Acme" in message for message in messages)
    assert any("Acme logged in HubSpot" in message for message in messages)
    assert live["events"][0]["id"] == max(event["id"] for event in live["events"])

    page = client.get("/dashboard")
    assert page.status_code == 200
    html = page.text
    assert "Live activity" in html
    assert "/api/live" in html
    assert "id='live-events'" in html
    assert "Email sent for Acme" in html
    assert "id='cost-rows'" in html
    assert "Reload dashboard" in html


def test_live_feed_records_prospect_reply_and_auto_response(client, fake_sender):
    lead_id = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": False},
    ).json()["leads"][0]["id"]
    client.patch(
        f"/api/leads/{lead_id}",
        json={"contact_name": "Priya Sharma", "contact_email": "priya@acme.com"},
    )
    draft = client.post(f"/api/leads/{lead_id}/draft").json()
    sent = client.post(
        f"/api/drafts/{draft['id']}/approve",
        json={"subject": "Hello", "body": "Hello Priya"},
    ).json()

    response = client.post(
        "/api/replies",
        json={
            "message_id": sent["message"]["id"],
            "from_email": "priya@acme.com",
            "subject": "Re: Hello",
            "body": "Yes, can we book a call tomorrow?",
            "provider_message_id": "live-1",
        },
    )
    assert response.status_code == 200
    live = client.get("/api/live").json()
    assert live["stats"]["replies"] == 1
    messages = [event["message"] for event in live["events"]]
    assert any("Reply from priya@acme.com (scheduling)" in message for message in messages)
    assert any("Auto-reply sent to info@dayoneconsulting.in" in message for message in messages)
