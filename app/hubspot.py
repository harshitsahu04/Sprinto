from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timezone
from typing import Any

import httpx

from app.config import Settings
from app.errors import HubSpotError
from app.models import Lead, Message

CONTACT_TO_COMPANY_TYPE_ID = 279
EMAIL_TO_COMPANY_TYPE_ID = 186
EMAIL_TO_CONTACT_TYPE_ID = 198


@dataclass(frozen=True)
class HubSpotRefs:
    company_id: str
    contact_id: str
    email_id: str


class HubSpotClient:
    """Minimal HubSpot CRM client: company, contact, and logged email activity."""

    def __init__(self, settings: Settings, http: httpx.Client, usage=None):
        self.settings = settings
        self.http = http
        self.base_url = settings.hubspot_base_url.rstrip("/")
        self.version = settings.hubspot_api_version
        self.usage = usage

    def _object_path(self, object_type: str) -> str:
        return f"/crm/objects/{self.version}/{object_type}"

    def _request(self, method: str, path: str, json_body: dict[str, Any] | None = None) -> Any:
        if not self.settings.hubspot_token:
            raise HubSpotError("HUBSPOT_TOKEN is not set")
        url = self.base_url + path
        headers = {
            "Authorization": f"Bearer {self.settings.hubspot_token}",
            "Content-Type": "application/json",
        }
        try:
            response = self.http.request(method, url, headers=headers, json=json_body)
        except httpx.HTTPError as exc:
            raise HubSpotError(f"HubSpot {method} {path} request failed: {exc}") from exc
        if self.usage is not None:
            self.usage.record("hubspot", "crm_request")
        if response.status_code >= 400:
            detail = response.text[:500]
            try:
                payload = response.json()
                detail = str(payload.get("message") or payload.get("error") or detail)
            except ValueError:
                pass
            raise HubSpotError(
                f"HubSpot {method} {path} failed with {response.status_code}: {detail}"
            )
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise HubSpotError(f"HubSpot returned invalid JSON for {path}") from exc

    def _search(self, object_type: str, property_name: str, value: str) -> str | None:
        payload = self._request(
            "POST",
            self._object_path(object_type) + "/search",
            {
                "filterGroups": [
                    {
                        "filters": [
                            {
                                "propertyName": property_name,
                                "operator": "EQ",
                                "value": value,
                            }
                        ]
                    }
                ],
                "properties": [property_name],
                "limit": 1,
            },
        )
        results = payload.get("results", []) if isinstance(payload, dict) else []
        if results and isinstance(results[0], dict) and results[0].get("id") is not None:
            return str(results[0]["id"])
        return None

    def _upsert_company(self, lead: Lead) -> str:
        if lead.domain:
            existing_id = self._search("companies", "domain", lead.domain)
        else:
            existing_id = self._search("companies", "name", lead.company_name)

        properties: dict[str, Any] = {"name": lead.company_name}
        if lead.domain:
            properties["domain"] = lead.domain
        if lead.website_url:
            properties["website"] = lead.website_url
        if lead.evidence:
            properties["description"] = lead.evidence[:1000]

        if existing_id:
            self._request("PATCH", self._object_path("companies") + f"/{existing_id}", {"properties": properties})
            return existing_id

        created = self._request("POST", self._object_path("companies"), {"properties": properties})
        company_id = created.get("id") if isinstance(created, dict) else None
        if company_id is None:
            raise HubSpotError("HubSpot did not return a company id")
        return str(company_id)

    def _upsert_contact(self, lead: Lead, company_id: str) -> str:
        email = (lead.contact_email or "").strip().lower()
        if not email:
            raise HubSpotError("Cannot log a contact without an email address")

        name_parts = (lead.contact_name or "").strip().split()
        properties: dict[str, Any] = {"email": email}
        if name_parts:
            properties["firstname"] = name_parts[0]
            properties["lastname"] = " ".join(name_parts[1:])
        if lead.contact_title:
            properties["jobtitle"] = lead.contact_title
        properties["company"] = lead.company_name
        if lead.website_url:
            properties["website"] = lead.website_url

        existing_id = self._search("contacts", "email", email)
        if existing_id:
            self._request("PATCH", self._object_path("contacts") + f"/{existing_id}", {"properties": properties})
            self._request(
                "PUT",
                self._object_path("contacts")
                + f"/{existing_id}/associations/companies/{company_id}/{CONTACT_TO_COMPANY_TYPE_ID}",
            )
            return existing_id

        created = self._request(
            "POST",
            self._object_path("contacts"),
            {
                "properties": properties,
                "associations": [
                    {
                        "to": {"id": company_id},
                        "types": [
                            {
                                "associationCategory": "HUBSPOT_DEFINED",
                                "associationTypeId": CONTACT_TO_COMPANY_TYPE_ID,
                            }
                        ],
                    }
                ],
            },
        )
        contact_id = created.get("id") if isinstance(created, dict) else None
        if contact_id is None:
            raise HubSpotError("HubSpot did not return a contact id")
        return str(contact_id)

    @staticmethod
    def _timestamp(value) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def record_sent_message(self, *, message: Message, lead: Lead) -> HubSpotRefs:
        """Upsert the company and contact, then log the sent email on both records."""
        company_id = self._upsert_company(lead)
        contact_id = self._upsert_contact(lead, company_id)

        headers = {
            "from": {"email": message.sender},
            "to": [{"email": message.to_email}],
            "cc": [],
            "bcc": [],
        }
        properties: dict[str, Any] = {
            "hs_timestamp": self._timestamp(message.sent_at),
            "hs_email_direction": "EMAIL",
            "hs_email_status": "SENT",
            "hs_email_subject": message.subject,
            "hs_email_text": message.body,
            "hs_email_headers": json.dumps(headers, separators=(",", ":")),
        }
        if self.settings.hubspot_owner_id:
            properties["hubspot_owner_id"] = self.settings.hubspot_owner_id

        created = self._request(
            "POST",
            self._object_path("emails"),
            {
                "properties": properties,
                "associations": [
                    {
                        "to": {"id": company_id},
                        "types": [
                            {
                                "associationCategory": "HUBSPOT_DEFINED",
                                "associationTypeId": EMAIL_TO_COMPANY_TYPE_ID,
                            }
                        ],
                    },
                    {
                        "to": {"id": contact_id},
                        "types": [
                            {
                                "associationCategory": "HUBSPOT_DEFINED",
                                "associationTypeId": EMAIL_TO_CONTACT_TYPE_ID,
                            }
                        ],
                    },
                ],
            },
        )
        email_id = created.get("id") if isinstance(created, dict) else None
        if email_id is None:
            raise HubSpotError("HubSpot did not return an email id")

        return HubSpotRefs(
            company_id=company_id,
            contact_id=contact_id,
            email_id=str(email_id),
        )
