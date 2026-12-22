from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from app.hubspot import HubSpotClient, HubSpotError, HubSpotRefs
from app.models import Lead, Message


def make_lead(**overrides) -> Lead:
    values = dict(
        id="lead-1",
        dedupe_key="acme.com",
        company_name="Acme",
        domain="acme.com",
        website_url="https://acme.com",
        source="techcrunch",
        source_title="Acme raises $20M Series A",
        source_url="https://techcrunch.com/acme",
        evidence="Acme is a B2B SaaS platform for compliance.",
        funding_stage="Series A",
        status="qualified",
        contact_name="Priya Sharma",
        contact_title="Head of Security",
        contact_email="priya@acme.com",
    )
    values.update(overrides)
    return Lead(**values)


def make_message(**overrides) -> Message:
    values = dict(
        id="message-1",
        draft_id="draft-1",
        lead_id="lead-1",
        to_email="priya@acme.com",
        subject="Acme's Series A and security reviews",
        body="Hi Priya, quick question.",
        sent_at=datetime(2026, 12, 22, 9, 30, 0),
        sender="growth@example.com",
        provider="gmail",
        provider_message_id="gmail-123",
        crm_status="pending",
    )
    values.update(overrides)
    return Message(**values)


def test_record_sent_message_creates_company_contact_and_email_when_missing(settings):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.endswith("/companies/search"):
            return httpx.Response(200, json={"results": []})
        if path.endswith("/contacts/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "POST" and path.endswith("/companies"):
            return httpx.Response(201, json={"id": "company-1"})
        if request.method == "POST" and path.endswith("/contacts"):
            return httpx.Response(201, json={"id": "contact-1"})
        if request.method == "POST" and path.endswith("/emails"):
            return httpx.Response(201, json={"id": "email-1"})
        raise AssertionError(f"Unexpected HubSpot request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = HubSpotClient(settings, http).record_sent_message(
            message=make_message(), lead=make_lead()
        )

    assert result == HubSpotRefs(company_id="company-1", contact_id="contact-1", email_id="email-1")
    version_prefix = f"/crm/objects/{settings.hubspot_api_version}"
    assert all(request.url.host == "api.hubapi.com" for request in requests)
    assert all(request.headers["authorization"] == "Bearer test-hubspot-token" for request in requests)

    company_create = next(r for r in requests if r.method == "POST" and r.url.path.endswith("/companies"))
    company_body = json.loads(company_create.content)
    assert company_body["properties"]["name"] == "Acme"
    assert company_body["properties"]["domain"] == "acme.com"

    contact_create = next(r for r in requests if r.method == "POST" and r.url.path.endswith("/contacts"))
    contact_body = json.loads(contact_create.content)
    assert contact_body["properties"]["email"] == "priya@acme.com"
    assert contact_body["properties"]["firstname"] == "Priya"
    assert contact_body["properties"]["lastname"] == "Sharma"
    assert contact_body["properties"]["jobtitle"] == "Head of Security"
    assert contact_body["associations"][0]["to"]["id"] == "company-1"
    assert contact_body["associations"][0]["types"][0]["associationTypeId"] == 279

    email_create = next(r for r in requests if r.method == "POST" and r.url.path.endswith("/emails"))
    email_body = json.loads(email_create.content)
    props = email_body["properties"]
    assert props["hs_timestamp"] == "2026-12-22T09:30:00Z"
    assert props["hs_email_direction"] == "EMAIL"
    assert props["hs_email_status"] == "SENT"
    assert props["hs_email_subject"] == "Acme's Series A and security reviews"
    assert props["hs_email_text"] == "Hi Priya, quick question."
    headers = json.loads(props["hs_email_headers"])
    assert headers["from"]["email"] == "growth@example.com"
    assert headers["to"][0]["email"] == "priya@acme.com"

    assoc = {a["to"]["id"]: a["types"][0]["associationTypeId"] for a in email_body["associations"]}
    assert assoc == {"company-1": 186, "contact-1": 198}
    assert all(version_prefix in request.url.path for request in requests)


def test_record_sent_message_updates_existing_company_and_contact_and_associates_them(settings):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.endswith("/companies/search"):
            return httpx.Response(200, json={"results": [{"id": "company-existing"}]})
        if path.endswith("/contacts/search"):
            return httpx.Response(200, json={"results": [{"id": "contact-existing"}]})
        if request.method == "PATCH" and path.endswith("/companies/company-existing"):
            return httpx.Response(200, json={"id": "company-existing"})
        if request.method == "PATCH" and path.endswith("/contacts/contact-existing"):
            return httpx.Response(200, json={"id": "contact-existing"})
        if request.method == "PUT" and "/contacts/contact-existing/associations/companies/company-existing/279" in path:
            return httpx.Response(204)
        if request.method == "POST" and path.endswith("/emails"):
            return httpx.Response(201, json={"id": "email-2"})
        raise AssertionError(f"Unexpected HubSpot request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = HubSpotClient(settings, http).record_sent_message(
            message=make_message(), lead=make_lead()
        )

    assert result == HubSpotRefs(
        company_id="company-existing", contact_id="contact-existing", email_id="email-2"
    )
    assert not any(request.method == "POST" and request.url.path.endswith("/contacts") for request in requests)
    assert not any(request.method == "POST" and request.url.path.endswith("/companies") for request in requests)
    search_bodies = [
        json.loads(r.content)
        for r in requests
        if r.url.path.endswith("/companies/search") or r.url.path.endswith("/contacts/search")
    ]
    assert search_bodies[0]["filterGroups"][0]["filters"][0] == {
        "propertyName": "domain",
        "operator": "EQ",
        "value": "acme.com",
    }
    assert search_bodies[1]["filterGroups"][0]["filters"][0] == {
        "propertyName": "email",
        "operator": "EQ",
        "value": "priya@acme.com",
    }


def test_record_sent_message_searches_company_by_name_when_domain_is_missing(settings):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.endswith("/companies/search"):
            return httpx.Response(200, json={"results": [{"id": "company-named"}]})
        if path.endswith("/contacts/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "PATCH" and path.endswith("/companies/company-named"):
            return httpx.Response(200, json={"id": "company-named"})
        if request.method == "POST" and path.endswith("/contacts"):
            return httpx.Response(201, json={"id": "contact-new"})
        if request.method == "POST" and path.endswith("/emails"):
            return httpx.Response(201, json={"id": "email-3"})
        raise AssertionError(f"Unexpected HubSpot request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = HubSpotClient(settings, http).record_sent_message(
            message=make_message(), lead=make_lead(domain=None, website_url=None)
        )

    assert result.company_id == "company-named"
    search = next(r for r in requests if r.url.path.endswith("/companies/search"))
    assert json.loads(search.content)["filterGroups"][0]["filters"][0]["propertyName"] == "name"
    contact_create = next(r for r in requests if r.method == "POST" and r.url.path.endswith("/contacts"))
    assert json.loads(contact_create.content)["associations"][0]["to"]["id"] == "company-named"


def test_record_sent_message_raises_hubspot_error_on_api_failure(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Invalid access token"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(HubSpotError, match="401"):
            HubSpotClient(settings, http).record_sent_message(
                message=make_message(), lead=make_lead()
            )


def test_record_sent_message_requires_token(settings):
    settings.hubspot_token = ""
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as http:
        with pytest.raises(HubSpotError, match="HUBSPOT_TOKEN"):
            HubSpotClient(settings, http).record_sent_message(
                message=make_message(), lead=make_lead()
            )
