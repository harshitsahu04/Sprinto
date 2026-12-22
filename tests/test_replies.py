from __future__ import annotations

from app.config import FIXED_RECIPIENT
from app.replies import ReplyAgent


def _sent_message(client) -> str:
    lead_id = client.post(
        "/api/leads/discover",
        json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
    ).json()["leads"][0]["id"]
    client.patch(
        f"/api/leads/{lead_id}",
        json={"contact_name": "Priya Sharma", "contact_email": "priya@acme.com"},
    )
    draft_id = client.post(f"/api/leads/{lead_id}/draft").json()["id"]
    approved = client.post(f"/api/drafts/{draft_id}/approve", json={}).json()
    return approved["message"]["id"]


def test_reply_agent_moves_replies_toward_a_call(settings):
    agent = ReplyAgent(settings)
    scheduling = agent.compose(
        inbound_subject="Acme and security reviews",
        inbound_body="Yes, interested. Can we book a call tomorrow at 3pm?",
    )
    assert scheduling.intent == "scheduling"
    assert scheduling.subject == "Re: Acme and security reviews"
    assert "15-minute call" in scheduling.body
    assert settings.calendar_booking_url in scheduling.body

    interested = agent.compose(
        inbound_subject="Re: Acme", inbound_body="Sounds good, tell me more"
    )
    assert interested.intent == "interested"
    assert settings.calendar_booking_url in interested.body

    negative = agent.compose(
        inbound_subject="Re: Acme", inbound_body="Not interested, please remove me"
    )
    assert negative.intent == "not_interested"
    assert "will not follow up" in negative.body

    ooo = agent.compose(
        inbound_subject="Re: Acme", inbound_body="I am out of office until Monday"
    )
    assert ooo.intent == "out_of_office"
    assert ooo.should_send is False


def test_webhook_reply_triggers_autonomous_response_to_fixed_recipient(client, fake_sender):
    message_id = _sent_message(client)
    assert len(fake_sender.calls) == 1

    response = client.post(
        "/api/replies",
        json={
            "message_id": message_id,
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme and security reviews",
            "body": "Yes, interested. Can we book a call tomorrow at 3pm?",
            "provider_message_id": "webhook-1",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["inbound"]["direction"] == "inbound"
    assert body["inbound"]["intent"] == "scheduling"
    assert body["outbound"]["direction"] == "outbound"
    assert body["outbound"]["to_email"] == FIXED_RECIPIENT == "info@dayoneconsulting.in"
    assert body["outbound"]["body"] == fake_sender.calls[1]["body"]

    assert len(fake_sender.calls) == 2
    assert fake_sender.calls[1]["to"] == "info@dayoneconsulting.in"
    assert fake_sender.calls[1]["subject"].startswith("Re: ")
    assert "15-minute call" in fake_sender.calls[1]["body"]

    # A retried webhook with the same provider id does not send twice.
    duplicate = client.post(
        "/api/replies",
        json={
            "message_id": message_id,
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme and security reviews",
            "body": "Yes, interested. Can we book a call tomorrow at 3pm?",
            "provider_message_id": "webhook-1",
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["outbound"]["id"] == body["outbound"]["id"]
    assert len(fake_sender.calls) == 2

    replies = client.get("/api/replies", params={"message_id": message_id}).json()
    assert [item["direction"] for item in replies] == ["inbound", "outbound"]
    assert len(client.get(f"/api/messages/{message_id}/replies").json()) == 2

    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "Reply from prospect" in page.text
    assert "Agent auto-response" in page.text


def test_webhook_handles_not_interested_and_out_of_office(client, fake_sender):
    message_id = _sent_message(client)
    response = client.post(
        "/api/replies",
        json={
            "message_id": message_id,
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme",
            "body": "Not interested, please remove me.",
        },
    )
    assert response.status_code == 200
    assert response.json()["outbound"]["intent"] == "not_interested"
    assert len(fake_sender.calls) == 2

    response = client.post(
        "/api/replies",
        json={
            "message_id": message_id,
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme",
            "body": "I am out of office until Monday.",
        },
    )
    assert response.status_code == 200
    assert response.json()["outbound"] is None
    assert len(fake_sender.calls) == 2


def test_webhook_reply_needs_a_sent_message(client):
    response = client.post(
        "/api/replies",
        json={
            "from_email": "prospect@acme.com",
            "subject": "Re: Hello",
            "body": "Interested, let's talk",
        },
    )
    assert response.status_code == 404


def test_webhook_reply_without_message_id_uses_latest_sent_message(client, fake_sender):
    _sent_message(client)
    response = client.post(
        "/api/replies",
        json={
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme",
            "body": "Interested, let's schedule a call.",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["outbound"] is not None
    assert len(fake_sender.calls) == 2


def test_auto_reply_stops_after_max_turns(settings, source_client, fake_hubspot):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeSender

    settings.reply_max_turns = 1
    sender = FakeSender()
    app = create_app(settings=settings, sender=sender, hubspot=fake_hubspot, source_client=source_client)
    with TestClient(app) as client:
        message_id = _sent_message(client)
        first = client.post(
            "/api/replies",
            json={
                "message_id": message_id,
                "from_email": "prospect@acme.com",
                "subject": "Re: Acme",
                "body": "Interested, let's talk.",
            },
        )
        assert first.status_code == 200
        assert first.json()["outbound"] is not None
        assert len(sender.calls) == 2

        second = client.post(
            "/api/replies",
            json={
                "message_id": message_id,
                "from_email": "prospect@acme.com",
                "subject": "Re: Acme",
                "body": "Tomorrow at 3pm works.",
            },
        )
        assert second.status_code == 200
        assert second.json()["outbound"] is None
        assert len(sender.calls) == 2


class FakeGmailSender:
    def __init__(self):
        self.calls: list[dict[str, str]] = []
        self.unread = [
            {
                "id": "g1",
                "thread_id": "",
                "from_email": "prospect@acme.com",
                "subject": "Re: Acme",
                "body": "Yes, let's book a call.",
            }
        ]
        self.read: list[str] = []

    def send(self, *, to: str, subject: str, body: str):
        from app.domain import SendResult

        self.calls.append({"to": to, "subject": subject, "body": body})
        return SendResult(provider="fake-gmail", provider_message_id=f"f-{len(self.calls)}", sender="growth@example.com")

    def list_unread(self):
        return list(self.unread)

    def mark_read(self, message_id: str):
        self.read.append(message_id)


def test_poll_replies_reads_unread_mail_and_auto_replies(settings, source_client, fake_hubspot):
    from fastapi.testclient import TestClient
    from app.main import create_app

    sender = FakeGmailSender()
    app = create_app(settings=settings, sender=sender, hubspot=fake_hubspot, source_client=source_client)
    with TestClient(app) as client:
        # Polling before any sent message is a safe no-op.
        early = client.post("/api/replies/poll")
        assert early.status_code == 200
        assert early.json()["processed"] == 0
        assert sender.read == ["g1"]

        _sent_message(client)
        sender.calls.clear()
        sender.unread = [
            {
                "id": "g2",
                "thread_id": "",
                "from_email": "prospect@acme.com",
                "subject": "Re: Acme",
                "body": "Interested. Can we schedule a call?",
            }
        ]
        response = client.post("/api/replies/poll")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["processed"] == 1
        assert body["replies"][0]["outbound"]["to_email"] == FIXED_RECIPIENT
        assert sender.calls[0]["to"] == FIXED_RECIPIENT
        assert "15-minute call" in sender.calls[0]["body"]
        assert sender.read[-1] == "g2"

        # Polling again does not answer the same Gmail message twice.
        again = client.post("/api/replies/poll")
        assert again.status_code == 200
        assert len(sender.calls) == 1


def test_poll_requires_gmail_capable_sender(client):
    response = client.post("/api/replies/poll")
    assert response.status_code == 422
    assert "gmail" in response.json()["detail"].lower()
