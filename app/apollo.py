from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import NotFoundError, SourceError, ValidationError
from app.models import Lead
from app.qualifier import canonicalize_domain
from app.scraper import EMAIL_RE


@dataclass(frozen=True)
class ApolloContact:
    person_id: str | None
    name: str | None
    title: str | None
    email: str | None


def _clean_email(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    if not email or not EMAIL_RE.fullmatch(email):
        return None
    local, _, domain = email.partition("@")
    # Apollo returns placeholder addresses when an email is not unlocked.
    if local.startswith("email_not_unlocked") or domain == "domain.com":
        return None
    return email


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


class ApolloClient:
    """Apollo.io lead generation client.

    Finds a likely decision-maker at a company with the free People API
    search, then enriches that one person to get their work email.
    """

    def __init__(self, settings: Settings, http: httpx.Client, usage=None, activity=None):
        self.settings = settings
        self.http = http
        self.base_url = settings.apollo_base_url.rstrip("/")
        self.usage = usage
        self.activity = activity

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.apollo_api_key:
            raise SourceError("APOLLO_API_KEY is not set")
        url = self.base_url + path
        headers = {
            "x-api-key": self.settings.apollo_api_key,
            "Content-Type": "application/json",
        }
        try:
            response = self.http.post(url, headers=headers, json=body)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SourceError(f"apollo source failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise SourceError("apollo source returned an unexpected response")
        if self.usage is not None:
            if path.endswith("/people/match"):
                # Apollo charges for people enrichment only when data is found.
                credits = 1.0 if isinstance(payload.get("person"), dict) else 0.0
                self.usage.record("apollo", "people_match", credits=credits)
            elif path.endswith("/mixed_people/api_search"):
                self.usage.record("apollo", "people_search")
            else:
                self.usage.record("apollo", "request")
        return payload

    def _titles(self) -> list[str]:
        return [item.strip() for item in self.settings.apollo_titles.split(",") if item.strip()]

    def find_contact(self, *, domain: str, company_name: str = "") -> ApolloContact | None:
        domain = canonicalize_domain(domain) or ""
        if not domain:
            raise ValidationError("Lead needs a company domain before Apollo enrichment.")

        body: dict[str, Any] = {
            "q_organization_domains_list": [domain],
            "per_page": self.settings.apollo_search_limit,
        }
        titles = self._titles()
        if titles:
            body["person_titles"] = titles
        payload = self._post("/mixed_people/api_search", body)
        people = payload.get("people")
        if not isinstance(people, list):
            if self.activity is not None:
                self.activity.add("apollo", f"Apollo found no contacts at {domain}")
            return None
        candidates = [person for person in people if isinstance(person, dict)]
        if not candidates:
            if self.activity is not None:
                self.activity.add("apollo", f"Apollo found no contacts at {domain}")
            return None

        # Prefer a person Apollo says has an email on file.
        chosen = next((person for person in candidates if person.get("has_email")), candidates[0])
        person_id = _clean_text(chosen.get("id"))
        matched: dict[str, Any] = {}
        if person_id:
            match_payload = self._post(
                "/people/match",
                {
                    "id": person_id,
                    "domain": domain,
                    "reveal_personal_emails": False,
                },
            )
            person = match_payload.get("person")
            if isinstance(person, dict):
                matched = person

        name = (
            _clean_text(matched.get("name"))
            or " ".join(
                part
                for part in (
                    _clean_text(matched.get("first_name")) or _clean_text(chosen.get("first_name")),
                    _clean_text(matched.get("last_name")),
                )
                if part
            )
            or None
        )
        title = _clean_text(matched.get("title")) or _clean_text(chosen.get("title"))
        email = _clean_email(matched.get("email")) or _clean_email(chosen.get("email"))
        if self.activity is not None:
            who = " - ".join(part for part in (name, title) if part) or "a contact"
            self.activity.add("apollo", f"Apollo matched {who} at {domain}")
        return ApolloContact(person_id=person_id, name=name, title=title, email=email)


def enrich_lead_with_apollo(session: Session, apollo: Any, lead_id: str) -> Lead:
    """Fill missing contact details on a lead from Apollo.

    Existing human-entered values are kept. If all contact fields are already
    filled, Apollo is not called.
    """
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise NotFoundError("Lead not found")
    if lead.contact_name and lead.contact_title and lead.contact_email:
        return lead

    domain = lead.domain or canonicalize_domain(lead.website_url)
    if not domain:
        raise ValidationError("Lead needs a company domain before Apollo enrichment.")

    contact = apollo.find_contact(domain=domain, company_name=lead.company_name or "")
    if contact is None:
        raise NotFoundError("Apollo found no contact for this company.")

    if not lead.contact_name and contact.name:
        lead.contact_name = contact.name
    if not lead.contact_title and contact.title:
        lead.contact_title = contact.title
    if not lead.contact_email and contact.email:
        lead.contact_email = contact.email
    session.commit()
    return lead
