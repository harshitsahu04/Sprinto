from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import FIXED_RECIPIENT, Settings
from app.drafter import DraftingAgent
from app.errors import (
    ConflictError,
    HubSpotError,
    NotFoundError as WorkflowNotFound,
    SendFailedError,
    ValidationError,
)
from app.models import Draft, Lead, Message, utcnow


class Workflow:
    """Human-gated outreach workflow: draft -> approve/edit or reject -> send -> CRM."""

    def __init__(
        self,
        *,
        settings: Settings,
        drafting_agent: DraftingAgent,
        sender: Any,
        hubspot: Any,
        activity: Any = None,
    ):
        self.settings = settings
        self.drafting_agent = drafting_agent
        self.sender = sender
        self.hubspot = hubspot
        self.activity = activity

    def _log(self, kind: str, message: str) -> None:
        if self.activity is not None:
            self.activity.add(kind, message)

    def create_draft(self, session: Session, lead_id: str) -> Draft:
        lead = session.get(Lead, lead_id)
        if lead is None:
            raise WorkflowNotFound("Lead not found")
        if lead.status == "dropped":
            raise ValidationError("Lead was dropped during qualification and cannot be drafted.")

        pending = session.scalar(
            select(Draft).where(Draft.lead_id == lead.id, Draft.status == "pending_approval")
        )
        if pending is not None:
            return pending

        in_flight = session.scalar(
            select(Draft).where(
                Draft.lead_id == lead.id,
                Draft.status.in_(["sending", "send_failed", "sent"]),
            )
        )
        if in_flight is not None:
            raise ConflictError("Lead already has a sent or in-flight message.")

        content = self.drafting_agent.draft(lead)
        draft = Draft(
            lead_id=lead.id,
            status="pending_approval",
            subject=content.subject,
            body=content.body,
            original_subject=content.subject,
            original_body=content.body,
        )
        session.add(draft)
        session.commit()
        self._log("draft", f"Draft created for {lead.company_name}")
        return draft

    def approve(
        self,
        session: Session,
        draft_id: str,
        *,
        subject: str | None = None,
        body: str | None = None,
    ) -> tuple[Draft, Message]:
        draft = session.get(Draft, draft_id)
        if draft is None:
            raise WorkflowNotFound("Draft not found")
        if draft.status != "pending_approval":
            raise ConflictError(
                f"Draft must be pending_approval to approve (current: {draft.status})."
            )
        lead = session.get(Lead, draft.lead_id)
        if lead is None:
            raise WorkflowNotFound("Lead not found")

        final_subject = subject.strip() if subject is not None else draft.subject
        final_body = body.strip() if body is not None else draft.body
        if not final_subject:
            raise ValidationError("Subject cannot be empty.")
        if not final_body:
            raise ValidationError("Body cannot be empty.")
        if len(final_subject) > 250:
            raise ValidationError("Subject cannot be longer than 250 characters.")
        if len(final_body) > 20000:
            raise ValidationError("Body cannot be longer than 20000 characters.")

        # Every outbound email goes to the hard-coded review inbox.
        draft.subject = final_subject
        draft.body = final_body
        draft.recipient_email = FIXED_RECIPIENT
        draft.reviewed_at = utcnow()
        draft.status = "sending"
        draft.send_error = None
        draft.send_attempts = (draft.send_attempts or 0) + 1
        session.commit()
        return self._deliver(session, draft, lead)

    def retry_send(self, session: Session, draft_id: str) -> tuple[Draft, Message]:
        draft = session.get(Draft, draft_id)
        if draft is None:
            raise WorkflowNotFound("Draft not found")
        if draft.status != "send_failed":
            raise ConflictError(
                f"Draft must be send_failed to retry sending (current: {draft.status})."
            )
        lead = session.get(Lead, draft.lead_id)
        if lead is None:
            raise WorkflowNotFound("Lead not found")
        if not draft.recipient_email:
            raise ValidationError("Draft has no approved recipient email.")

        draft.status = "sending"
        draft.send_error = None
        draft.send_attempts = (draft.send_attempts or 0) + 1
        session.commit()
        return self._deliver(session, draft, lead)

    def reject(self, session: Session, draft_id: str, *, reason: str | None = None) -> Draft:
        draft = session.get(Draft, draft_id)
        if draft is None:
            raise WorkflowNotFound("Draft not found")
        if draft.status != "pending_approval":
            raise ConflictError(
                f"Draft must be pending_approval to reject (current: {draft.status})."
            )
        draft.status = "rejected"
        draft.review_reason = (reason or "").strip() or None
        draft.reviewed_at = utcnow()
        session.commit()
        lead = session.get(Lead, draft.lead_id)
        company = lead.company_name if lead is not None else "lead"
        self._log("draft", f"Draft rejected for {company}")
        return draft

    def _deliver(self, session: Session, draft: Draft, lead: Lead) -> tuple[Draft, Message]:
        try:
            result = self.sender.send(
                to=draft.recipient_email,
                subject=draft.subject,
                body=draft.body,
            )
        except Exception as exc:
            draft.status = "send_failed"
            draft.send_error = (str(exc) or exc.__class__.__name__)[:1000]
            session.commit()
            self._log("error", f"Send failed for {lead.company_name}: {draft.send_error[:140]}")
            raise SendFailedError(draft.send_error, draft.id) from exc

        sent_at = utcnow()
        draft.status = "sent"
        draft.sent_at = sent_at
        draft.send_error = None
        message = Message(
            draft_id=draft.id,
            lead_id=lead.id,
            to_email=draft.recipient_email,
            subject=draft.subject,
            body=draft.body,
            sent_at=sent_at,
            sender=result.sender,
            provider=result.provider,
            provider_message_id=result.provider_message_id,
            thread_id=getattr(result, "thread_id", "") or "",
            crm_status="pending",
        )
        session.add(message)
        session.commit()
        self._log("send", f"Email sent for {lead.company_name} to {draft.recipient_email}")

        message = self.sync_crm(session, message.id, raise_errors=False)
        return draft, message

    def sync_crm(self, session: Session, message_id: str, *, raise_errors: bool = True) -> Message:
        """Log an already-sent message to HubSpot. Never sends the email again."""
        message = session.get(Message, message_id)
        if message is None:
            raise WorkflowNotFound("Message not found")
        if message.crm_status == "synced":
            return message
        lead = session.get(Lead, message.lead_id)
        if lead is None:
            raise WorkflowNotFound("Lead not found")
        try:
            refs = self.hubspot.record_sent_message(message=message, lead=lead)
        except Exception as exc:
            message.crm_status = "failed"
            message.crm_error = (str(exc) or exc.__class__.__name__)[:1000]
            session.commit()
            self._log("error", f"HubSpot sync failed for {lead.company_name}: {message.crm_error[:140]}")
            if raise_errors:
                raise HubSpotError(str(exc) or exc.__class__.__name__) from exc
            return message

        message.crm_status = "synced"
        message.crm_error = None
        message.hubspot_company_id = refs.company_id
        message.hubspot_contact_id = refs.contact_id
        message.hubspot_email_id = refs.email_id
        session.commit()
        self._log("crm", f"{lead.company_name} logged in HubSpot")
        return message
