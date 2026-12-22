from __future__ import annotations

import base64
import email
from email import policy
import json

import httpx
import pytest

from app.senders import GmailSender, OutboxSender, SendError


def test_gmail_sender_refreshes_token_and_sends_mime_message(settings):
    settings.email_transport = "gmail"
    settings.gmail_sender = "growth@example.com"
    settings.gmail_client_id = "client-id"
    settings.gmail_client_secret = "client-secret"
    settings.gmail_refresh_token = "refresh-token"
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if str(request.url) == "https://oauth2.googleapis.com/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            assert form == {
                "client_id": "client-id",
                "client_secret": "client-secret",
                "refresh_token": "refresh-token",
                "grant_type": "refresh_token",
            }
            return httpx.Response(200, json={"access_token": "access-123", "expires_in": 3600})
        if str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send":
            assert request.headers["authorization"] == "Bearer access-123"
            payload = json.loads(request.content)
            raw = payload["raw"]
            decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
            parsed = email.message_from_bytes(decoded, policy=policy.default)
            assert parsed["To"] == "priya@acme.com"
            assert parsed["From"] == "growth@example.com"
            assert parsed["Subject"] == "Quick question"
            assert "Hi Priya" in parsed.get_content()
            return httpx.Response(200, json={"id": "gmail-msg-1", "threadId": "thread-1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = GmailSender(settings, http).send(
            to="priya@acme.com", subject="Quick question", body="Hi Priya, worth a short call?"
        )

    assert result.provider == "gmail"
    assert result.provider_message_id == "gmail-msg-1"
    assert result.sender == "growth@example.com"
    assert result.thread_id == "thread-1"
    assert len(requests) == 2


def test_gmail_sender_requires_oauth_configuration(settings):
    settings.email_transport = "gmail"
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as http:
        with pytest.raises(SendError, match="Gmail"):
            GmailSender(settings, http).send(to="a@b.com", subject="Hi", body="Hello")


def test_gmail_sender_wraps_api_errors(settings):
    settings.email_transport = "gmail"
    settings.gmail_sender = "growth@example.com"
    settings.gmail_client_id = "client-id"
    settings.gmail_client_secret = "client-secret"
    settings.gmail_refresh_token = "refresh-token"

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "access-123"})
        return httpx.Response(403, json={"error": {"message": "Gmail API not enabled"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(SendError, match="403"):
            GmailSender(settings, http).send(to="a@b.com", subject="Hi", body="Hello")


def test_outbox_sender_writes_an_eml_file_and_returns_local_id(settings, tmp_path):
    settings.outbox_dir = str(tmp_path / "outbox")
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as http:
        sender = OutboxSender(settings, http)
        result = sender.send(to="priya@acme.com", subject="Quick question", body="Hi Priya")

    assert result.provider == "outbox"
    assert result.provider_message_id.startswith("outbox-")
    files = list((tmp_path / "outbox").glob("*.eml"))
    assert len(files) == 1
    parsed = email.message_from_bytes(files[0].read_bytes(), policy=policy.default)
    assert parsed["To"] == "priya@acme.com"
    assert parsed["Subject"] == "Quick question"
    assert "Hi Priya" in parsed.get_content()


def test_gmail_sender_lists_unread_replies_and_marks_them_read(settings):
    settings.email_transport = "gmail"
    settings.gmail_sender = "growth@example.com"
    settings.gmail_client_id = "client-id"
    settings.gmail_client_secret = "client-secret"
    settings.gmail_refresh_token = "refresh-token"
    body_text = "Yes, interested. Can we book a call tomorrow?"
    encoded = base64.urlsafe_b64encode(body_text.encode()).decode().rstrip("=")
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "access-123"})
        if request.method == "GET" and request.url.path.endswith("/users/me/messages"):
            assert "is%3Aunread" in str(request.url) or "is:unread" in str(request.url)
            return httpx.Response(200, json={"messages": [{"id": "m1", "threadId": "t1"}]})
        if request.method == "GET" and request.url.path.endswith("/users/me/messages/m1"):
            return httpx.Response(
                200,
                json={
                    "id": "m1",
                    "threadId": "t1",
                    "snippet": "Yes, interested.",
                    "payload": {
                        "mimeType": "multipart/alternative",
                        "headers": [
                            {"name": "From", "value": "Prospect <prospect@acme.com>"},
                            {"name": "Subject", "value": "Re: Acme and security reviews"},
                        ],
                        "parts": [
                            {
                                "mimeType": "text/plain",
                                "body": {"data": encoded},
                            }
                        ],
                    },
                },
            )
        if request.method == "POST" and request.url.path.endswith("/users/me/messages/m1/modify"):
            assert json.loads(request.content) == {"removeLabelIds": ["UNREAD"]}
            return httpx.Response(200, json={"id": "m1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        sender = GmailSender(settings, http)
        messages = sender.list_unread()
        sender.mark_read("m1")

    assert messages == [
        {
            "id": "m1",
            "thread_id": "t1",
            "from_email": "prospect@acme.com",
            "subject": "Re: Acme and security reviews",
            "body": body_text,
        }
    ]
    assert any(path.endswith("/users/me/messages/m1/modify") for path in paths)
