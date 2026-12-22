from __future__ import annotations

import json

import httpx
import pytest

from app.apollo import ApolloClient, ApolloContact, enrich_lead_with_apollo
from app.errors import SourceError
from app.scraper import EMAIL_RE


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_find_contact_searches_people_then_enriches_the_best_match(settings):
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(
            {
                "url": str(request.url),
                "key": request.headers.get("x-api-key"),
                "body": body,
            }
        )
        if request.url.path.endswith("/mixed_people/api_search"):
            return httpx.Response(
                200,
                json={
                    "people": [
                        {
                            "id": "p-no-email",
                            "first_name": "Sam",
                            "title": "CTO",
                            "has_email": False,
                        },
                        {
                            "id": "p-1",
                            "first_name": "Priya",
                            "last_name_obfuscated": "Sh***a",
                            "title": "Head of Security",
                            "has_email": True,
                        },
                    ]
                },
            )
        if request.url.path.endswith("/people/match"):
            return httpx.Response(
                200,
                json={
                    "person": {
                        "id": "p-1",
                        "first_name": "Priya",
                        "last_name": "Sharma",
                        "name": "Priya Sharma",
                        "title": "Head of Security",
                        "email": "Priya@Acme.com",
                        "email_status": "verified",
                    }
                },
            )
        return httpx.Response(404)

    with make_client(handler) as http:
        contact = ApolloClient(settings, http).find_contact(domain="https://www.acme.com/about")

    assert len(captured) == 2
    search, match = captured
    assert search["url"] == "https://api.apollo.io/api/v1/mixed_people/api_search"
    assert search["key"] == "test-apollo-key"
    assert search["body"]["q_organization_domains_list"] == ["acme.com"]
    assert "CTO" in search["body"]["person_titles"]
    assert search["body"]["per_page"] == 5

    assert match["url"] == "https://api.apollo.io/api/v1/people/match"
    assert match["key"] == "test-apollo-key"
    assert match["body"]["id"] == "p-1"
    assert match["body"]["domain"] == "acme.com"
    assert match["body"]["reveal_personal_emails"] is False

    assert contact == ApolloContact(
        person_id="p-1",
        name="Priya Sharma",
        title="Head of Security",
        email="priya@acme.com",
    )


def test_find_contact_returns_none_when_apollo_has_no_people(settings):
    with make_client(lambda request: httpx.Response(200, json={"people": []})) as http:
        assert ApolloClient(settings, http).find_contact(domain="acme.com") is None


def test_find_contact_ignores_placeholder_email(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/mixed_people/api_search"):
            return httpx.Response(
                200,
                json={
                    "people": [
                        {"id": "p-1", "first_name": "Priya", "title": "CTO", "has_email": True}
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "person": {
                    "id": "p-1",
                    "first_name": "Priya",
                    "last_name": "Sharma",
                    "email": "email_not_unlocked@domain.com",
                }
            },
        )

    with make_client(handler) as http:
        contact = ApolloClient(settings, http).find_contact(domain="acme.com")

    assert contact is not None
    assert contact.name == "Priya Sharma"
    assert contact.title == "CTO"
    assert contact.email is None


def test_find_contact_requires_api_key(settings):
    settings.apollo_api_key = ""
    with make_client(lambda request: httpx.Response(200, json={})) as http:
        with pytest.raises(SourceError, match="APOLLO_API_KEY"):
            ApolloClient(settings, http).find_contact(domain="acme.com")


def test_find_contact_reports_apollo_errors(settings):
    with make_client(
        lambda request: httpx.Response(401, json={"error": "invalid api key"})
    ) as http:
        with pytest.raises(SourceError, match="apollo"):
            ApolloClient(settings, http).find_contact(domain="acme.com")


class FakeApollo:
    def __init__(self, contact: ApolloContact | None):
        self.contact = contact
        self.domains: list[str] = []

    def find_contact(self, *, domain: str, company_name: str = ""):
        self.domains.append(domain)
        return self.contact


def test_enrich_endpoint_fills_contact_and_unblocks_drafting(settings, fake_sender, fake_hubspot):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.conftest import FakeSourceClient
    from app.domain import RawCandidate

    sources = FakeSourceClient(
        {
            "techcrunch": [
                RawCandidate(
                    source="techcrunch",
                    title="Acme raises $20M Series A to automate compliance",
                    url="https://techcrunch.com/2026/12/10/acme-series-a/",
                )
            ]
        }
    )
    apollo = FakeApollo(
        ApolloContact(
            person_id="p-1",
            name="Priya Sharma",
            title="Head of Security",
            email="priya@acme.com",
        )
    )
    app = create_app(
        settings=settings,
        sender=fake_sender,
        hubspot=fake_hubspot,
        source_client=sources,
        apollo=apollo,
    )
    with TestClient(app) as client:
        lead_id = client.post(
            "/api/leads/discover",
            json={"sources": ["techcrunch"], "limit_per_source": 5, "fetch_articles": True},
        ).json()["leads"][0]["id"]

        response = client.post(f"/api/leads/{lead_id}/enrich-apollo")
        assert response.status_code == 200, response.text
        lead = response.json()
        assert lead["contact_name"] == "Priya Sharma"
        assert lead["contact_title"] == "Head of Security"
        assert lead["contact_email"] == "priya@acme.com"
        assert apollo.domains == ["acme.com"]
        assert EMAIL_RE.fullmatch(lead["contact_email"])

        draft = client.post(f"/api/leads/{lead_id}/draft")
        assert draft.status_code == 201, draft.text


def test_enrich_endpoint_keeps_existing_contact_and_skips_apollo(client, sample_lead):
    client.patch(
        f"/api/leads/{sample_lead.id}",
        json={
            "contact_name": "Human Found",
            "contact_title": "CTO",
            "contact_email": "human@acme.com",
        },
    )
    # The default Apollo client has no key, so a call would fail with 502.
    response = client.post(f"/api/leads/{sample_lead.id}/enrich-apollo")
    assert response.status_code == 200, response.text
    lead = response.json()
    assert lead["contact_name"] == "Human Found"
    assert lead["contact_email"] == "human@acme.com"


def test_enrich_endpoint_returns_404_when_apollo_finds_nothing(settings, fake_sender, fake_hubspot):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.models import Lead

    app = create_app(settings=settings, sender=fake_sender, hubspot=fake_hubspot, apollo=FakeApollo(None))
    with app.state.db.session() as session:
        session.add(
            Lead(
                dedupe_key="nodomain.example",
                company_name="NoDomain",
                source="techcrunch",
                source_title="NoDomain raises $10M Series A",
                source_url="https://techcrunch.com/nodomain",
                fit_score=80,
                status="qualified",
            )
        )
        session.commit()
        lead_id = session.query(Lead).one().id
    with TestClient(app) as client:
        response = client.post(f"/api/leads/{lead_id}/enrich-apollo")
        assert response.status_code == 422
        assert "domain" in response.json()["detail"].lower()
        assert client.post("/api/leads/missing/enrich-apollo").status_code == 404
