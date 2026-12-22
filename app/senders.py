from __future__ import annotations

import base64
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx

from app.config import Settings
from app.domain import SendResult
from app.errors import SendError

from app.scraper import EMAIL_RE

GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GMAIL_MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"


class EmailSender(Protocol):
    def send(self, *, to: str, subject: str, body: str) -> SendResult: ...


def build_mime(*, sender: str, to: str, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return message


class OutboxSender:
    """Local transport for development and tests. Writes real .eml files to disk."""

    def __init__(self, settings: Settings, http: httpx.Client | None = None):
        self.settings = settings
        self.http = http

    def send(self, *, to: str, subject: str, body: str) -> SendResult:
        sender = self.settings.gmail_sender or "growth@outbox.local"
        message_id = f"outbox-{uuid4()}"
        message = build_mime(sender=sender, to=to, subject=subject, body=body)
        outbox = Path(self.settings.outbox_dir)
        outbox.mkdir(parents=True, exist_ok=True)
        (outbox / f"{message_id}.eml").write_bytes(message.as_bytes())
        return SendResult(provider="outbox", provider_message_id=message_id, sender=sender)


class GmailSender:
    """Sends one-to-one mail through the Gmail API with an OAuth refresh token."""

    def __init__(self, settings: Settings, http: httpx.Client, usage=None):
        self.settings = settings
        self.http = http
        self.usage = usage

    def _access_token(self) -> str:
        required = {
            "GMAIL_CLIENT_ID": self.settings.gmail_client_id,
            "GMAIL_CLIENT_SECRET": self.settings.gmail_client_secret,
            "GMAIL_REFRESH_TOKEN": self.settings.gmail_refresh_token,
            "GMAIL_SENDER": self.settings.gmail_sender,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise SendError("Gmail OAuth is not configured. Missing: " + ", ".join(missing))
        try:
            response = self.http.post(
                GMAIL_TOKEN_URL,
                data={
                    "client_id": self.settings.gmail_client_id,
                    "client_secret": self.settings.gmail_client_secret,
                    "refresh_token": self.settings.gmail_refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.HTTPError as exc:
            raise SendError(f"Gmail OAuth token refresh failed: {exc}") from exc
        if response.status_code >= 400:
            raise SendError(
                f"Gmail OAuth token refresh failed with {response.status_code}: {response.text[:300]}"
            )
        try:
            token = response.json().get("access_token")
        except ValueError:
            token = None
        if not token:
            raise SendError("Gmail OAuth response did not include an access token")
        return str(token)

    def send(self, *, to: str, subject: str, body: str) -> SendResult:
        access_token = self._access_token()
        message = build_mime(
            sender=self.settings.gmail_sender, to=to, subject=subject, body=body
        )
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        try:
            response = self.http.post(
                GMAIL_SEND_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": raw},
            )
        except httpx.HTTPError as exc:
            raise SendError(f"Gmail send failed: {exc}") from exc
        if self.usage is not None:
            self.usage.record("gmail", "send_message")
        if response.status_code >= 400:
            raise SendError(f"Gmail send failed with {response.status_code}: {response.text[:300]}")
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        message_id = payload.get("id") if isinstance(payload, dict) else None
        if not message_id:
            raise SendError("Gmail send response did not include a message id")
        thread_id = payload.get("threadId") if isinstance(payload, dict) else None
        return SendResult(
            provider="gmail",
            provider_message_id=str(message_id),
            sender=self.settings.gmail_sender,
            thread_id=str(thread_id or ""),
        )

    def _get(self, url: str, *, params: dict | None = None) -> dict:
        access_token = self._access_token()
        try:
            response = self.http.get(
                url, headers={"Authorization": f"Bearer {access_token}"}, params=params
            )
        except httpx.HTTPError as exc:
            raise SendError(f"Gmail read failed: {exc}") from exc
        if self.usage is not None:
            self.usage.record("gmail", "read_message")
        if response.status_code >= 400:
            raise SendError(f"Gmail read failed with {response.status_code}: {response.text[:300]}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise SendError("Gmail read returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise SendError("Gmail read returned an unexpected response")
        return payload

    @staticmethod
    def _header(headers: list, name: str) -> str:
        for header in headers or []:
            if str(header.get("name", "")).lower() == name.lower():
                return str(header.get("value") or "")
        return ""

    @staticmethod
    def _body_text(payload: dict) -> str:
        def walk(part: dict) -> str:
            mime = str(part.get("mimeType") or "")
            body = part.get("body") or {}
            data = body.get("data")
            if data and mime == "text/plain":
                padded = data + "=" * (-len(data) % 4)
                try:
                    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
                except ValueError:
                    return ""
            for child in part.get("parts") or []:
                if isinstance(child, dict):
                    text = walk(child)
                    if text:
                        return text
            if data and not part.get("parts"):
                padded = data + "=" * (-len(data) % 4)
                try:
                    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
                except ValueError:
                    return ""
            return ""

        return walk(payload or {}).strip()

    def list_unread(self) -> list[dict[str, str]]:
        """Read unread inbound messages so the agent can answer them."""
        listing = self._get(
            GMAIL_MESSAGES_URL,
            params={"q": self.settings.gmail_reply_query, "maxResults": 20},
        )
        entries = listing.get("messages") or []
        results: list[dict[str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            detail = self._get(
                f"{GMAIL_MESSAGES_URL}/{entry['id']}",
                params={"format": "full"},
            )
            payload = detail.get("payload") or {}
            headers = payload.get("headers") or []
            sender_header = self._header(headers, "From")
            match = EMAIL_RE.search(sender_header)
            from_email = match.group(1).lower() if match else sender_header.strip().lower()
            results.append(
                {
                    "id": str(entry["id"]),
                    "thread_id": str(detail.get("threadId") or entry.get("threadId") or ""),
                    "from_email": from_email,
                    "subject": self._header(headers, "Subject"),
                    "body": self._body_text(payload) or str(detail.get("snippet") or ""),
                }
            )
        return results

    def mark_read(self, message_id: str) -> None:
        access_token = self._access_token()
        try:
            response = self.http.post(
                f"{GMAIL_MESSAGES_URL}/{message_id}/modify",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"removeLabelIds": ["UNREAD"]},
            )
        except httpx.HTTPError as exc:
            raise SendError(f"Gmail mark-read failed: {exc}") from exc
        if self.usage is not None:
            self.usage.record("gmail", "mark_read")
        if response.status_code >= 400:
            raise SendError(
                f"Gmail mark-read failed with {response.status_code}: {response.text[:300]}"
            )


def build_sender(settings: Settings, http: httpx.Client, usage=None) -> EmailSender:
    if settings.email_transport == "gmail":
        return GmailSender(settings, http, usage=usage)
    return OutboxSender(settings, http)
