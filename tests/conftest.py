from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.domain import RawCandidate, SendResult
from app.hubspot import HubSpotRefs


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        outbox_dir=str(tmp_path / "outbox"),
        email_transport="outbox",
        tavily_api_key="test-tavily-key",
        hubspot_token="test-hubspot-token",
        apollo_api_key="test-apollo-key",
        sender_name="Asha",
        sender_company="Sprinto",
        app_env="test",
    )


@pytest.fixture
def db(settings):
    database = Database(settings.database_url)
    database.create_all()
    return database


@pytest.fixture
def session(db):
    with db.session() as db_session:
        yield db_session


class FakeSender:
    def __init__(self, *, fail_times: int = 0):
        self.calls: list[dict[str, str]] = []
        self.fail_times = fail_times

    def send(self, *, to: str, subject: str, body: str) -> SendResult:
        self.calls.append({"to": to, "subject": subject, "body": body})
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("mail server unavailable")
        return SendResult(
            provider="fake",
            provider_message_id=f"fake-{len(self.calls)}",
            sender="growth@example.com",
        )


class FakeHubSpot:
    def __init__(self, *, fail_times: int = 0):
        self.calls: list[dict[str, Any]] = []
        self.fail_times = fail_times

    def record_sent_message(self, *, message, lead) -> HubSpotRefs:
        self.calls.append({"message_id": message.id, "to": message.to_email, "lead": lead.id})
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("hubspot unavailable")
        return HubSpotRefs(
            company_id="company-1",
            contact_id="contact-1",
            email_id=f"email-{len(self.calls)}",
        )


@pytest.fixture
def fake_sender():
    return FakeSender()


@pytest.fixture
def fake_hubspot():
    return FakeHubSpot()


@pytest.fixture
def sample_lead(session):
    from app.models import Lead

    lead = Lead(
        dedupe_key="acme.com",
        company_name="Acme",
        domain="acme.com",
        website_url="https://acme.com",
        source="techcrunch",
        source_title="Acme raises $20M Series A to automate compliance",
        source_url="https://techcrunch.com/2026/12/10/acme-series-a/",
        source_published_at=datetime(2026, 12, 10, tzinfo=timezone.utc).replace(tzinfo=None),
        evidence=(
            "Acme is a B2B SaaS platform that helps software companies manage security "
            "questionnaires and compliance workflows. Acme raised $20M in Series A funding."
        ),
        funding_stage="Series A",
        funding_amount="$20M",
        fit_score=90,
        status="qualified",
        qualification_reason="Series A; B2B software; funding amount; recent funding",
    )
    session.add(lead)
    session.commit()
    return lead


class FakeSourceClient:
    def __init__(self, candidates: dict[str, list[RawCandidate]]):
        self.candidates = candidates
        self.fetched: list[tuple[str, str, int]] = []
        self.enriched: list[str] = []

    def fetch(self, source: str, query: str, limit: int) -> list[RawCandidate]:
        self.fetched.append((source, query, limit))
        result = self.candidates.get(source, [])
        if isinstance(result, Exception):
            raise result
        return list(result[:limit])

    def enrich(self, candidate: RawCandidate) -> RawCandidate:
        self.enriched.append(candidate.url)
        if candidate.url.endswith("fail"):
            return candidate
        candidate.article_text = candidate.article_text or (
            "Acme is a B2B SaaS platform for compliance teams. "
            "The company raised $20M in Series A funding."
        )
        candidate.links = [("https://www.acme.com/about", "About Acme")]
        return candidate


@pytest.fixture
def source_client():
    return FakeSourceClient(
        {
            "techcrunch": [
                RawCandidate(
                    source="techcrunch",
                    title="Acme raises $20M Series A to automate compliance",
                    url="https://techcrunch.com/2026/12/10/acme-series-a/",
                    snippet="Acme is a B2B SaaS platform for security questionnaires.",
                )
            ],
            "inc42": [],
            "google_news": [],
            "tavily": [],
        }
    )


@pytest.fixture
def client(settings, source_client, fake_sender, fake_hubspot):
    from app.main import create_app

    app = create_app(
        settings=settings,
        sender=fake_sender,
        hubspot=fake_hubspot,
        source_client=source_client,
    )
    with TestClient(app) as test_client:
        yield test_client
