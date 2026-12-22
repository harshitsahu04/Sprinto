from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import Draft, Message
from app.workflow import (
    ConflictError,
    DraftingAgent,
    ValidationError,
    Workflow,
    WorkflowNotFound,
)
from tests.conftest import FakeHubSpot, FakeSender


def make_workflow(settings, sender=None, hubspot=None) -> Workflow:
    return Workflow(
        settings=settings,
        drafting_agent=DraftingAgent(settings),
        sender=sender or FakeSender(),
        hubspot=hubspot or FakeHubSpot(),
    )


def test_create_draft_works_without_contact_email_because_recipient_is_fixed(session, settings, sample_lead):
    sample_lead.contact_email = None
    session.commit()
    draft = make_workflow(settings).create_draft(session, sample_lead.id)
    assert draft.status == "pending_approval"
    assert draft.original_body


def test_create_draft_rejects_dropped_lead(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    sample_lead.status = "dropped"
    session.commit()
    with pytest.raises(ValidationError, match="dropped"):
        make_workflow(settings).create_draft(session, sample_lead.id)


def test_create_draft_is_idempotent_while_pending_and_generates_personalized_copy(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    sample_lead.contact_name = "Priya Sharma"
    session.commit()
    workflow = make_workflow(settings)

    first = workflow.create_draft(session, sample_lead.id)
    second = workflow.create_draft(session, sample_lead.id)

    assert first.id == second.id
    assert first.status == "pending_approval"
    assert first.original_subject == first.subject
    assert first.original_body == first.body
    assert "Priya" in first.body
    assert "Acme" in first.body
    assert "Series A" in first.body
    assert len(session.scalars(select(Draft)).all()) == 1


def test_create_draft_finds_unknown_lead(session, settings):
    with pytest.raises(WorkflowNotFound):
        make_workflow(settings).create_draft(session, "missing")


def test_approve_with_edits_sends_once_records_message_and_syncs_hubspot(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    hubspot = FakeHubSpot()
    workflow = make_workflow(settings, sender=sender, hubspot=hubspot)
    draft = workflow.create_draft(session, sample_lead.id)
    original_body = draft.body

    approved, message = workflow.approve(
        session,
        draft.id,
        subject="Edited subject",
        body="Hi Priya,\n\nA shorter, human-edited note.\n\nAsha",
    )

    assert approved.status == "sent"
    assert approved.subject == "Edited subject"
    assert approved.body == "Hi Priya,\n\nA shorter, human-edited note.\n\nAsha"
    assert approved.original_body == original_body
    assert approved.reviewed_at is not None
    assert approved.sent_at is not None
    assert approved.recipient_email == "info@dayoneconsulting.in"
    assert sender.calls == [
        {
            "to": "info@dayoneconsulting.in",
            "subject": "Edited subject",
            "body": "Hi Priya,\n\nA shorter, human-edited note.\n\nAsha",
        }
    ]
    assert message.draft_id == draft.id
    assert message.lead_id == sample_lead.id
    assert message.to_email == "info@dayoneconsulting.in"
    assert message.subject == "Edited subject"
    assert message.body.startswith("Hi Priya,")
    assert message.provider == "fake"
    assert message.provider_message_id == "fake-1"
    assert message.sender == "growth@example.com"
    assert message.crm_status == "synced"
    assert message.hubspot_email_id == "email-1"
    assert len(hubspot.calls) == 1
    assert session.scalars(select(Message)).all() == [message]


def test_approve_uses_draft_copy_when_no_edits_are_given(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    workflow = make_workflow(settings, sender=sender)
    draft = workflow.create_draft(session, sample_lead.id)

    approved, _ = workflow.approve(session, draft.id)

    assert approved.status == "sent"
    assert sender.calls[0]["subject"] == draft.original_subject
    assert sender.calls[0]["body"] == draft.original_body


def test_reject_never_sends_and_blocks_later_approval(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    hubspot = FakeHubSpot()
    workflow = make_workflow(settings, sender=sender, hubspot=hubspot)
    draft = workflow.create_draft(session, sample_lead.id)

    rejected = workflow.reject(session, draft.id, reason="Not a fit for this offer")

    assert rejected.status == "rejected"
    assert rejected.review_reason == "Not a fit for this offer"
    assert rejected.reviewed_at is not None
    assert sender.calls == []
    assert hubspot.calls == []
    assert session.scalars(select(Message)).all() == []

    with pytest.raises(ConflictError, match="pending_approval"):
        workflow.approve(session, draft.id)


def test_cannot_approve_or_reject_a_sent_draft_twice(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    workflow = make_workflow(settings, sender=sender)
    draft = workflow.create_draft(session, sample_lead.id)
    workflow.approve(session, draft.id)

    with pytest.raises(ConflictError):
        workflow.approve(session, draft.id)
    with pytest.raises(ConflictError):
        workflow.reject(session, draft.id)
    assert len(sender.calls) == 1


def test_rejected_lead_can_get_a_fresh_draft_but_sent_lead_cannot(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    workflow = make_workflow(settings)
    first = workflow.create_draft(session, sample_lead.id)
    workflow.reject(session, first.id, reason="try again")

    second = workflow.create_draft(session, sample_lead.id)
    assert second.id != first.id
    assert second.status == "pending_approval"

    workflow.approve(session, second.id)
    with pytest.raises(ConflictError, match="already"):
        workflow.create_draft(session, sample_lead.id)


def test_send_failure_is_recorded_and_can_be_retried_without_new_approval(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender(fail_times=1)
    workflow = make_workflow(settings, sender=sender)
    draft = workflow.create_draft(session, sample_lead.id)

    with pytest.raises(Exception) as exc_info:
        workflow.approve(session, draft.id, body="Approved body")
    assert "mail server unavailable" in str(exc_info.value)

    session.expire_all()
    failed = session.get(Draft, draft.id)
    assert failed.status == "send_failed"
    assert "mail server unavailable" in failed.send_error
    assert failed.send_attempts == 1
    assert session.scalars(select(Message)).all() == []

    with pytest.raises(ConflictError):
        workflow.approve(session, failed.id)

    retried_draft, message = workflow.retry_send(session, failed.id)
    assert retried_draft.status == "sent"
    assert retried_draft.send_attempts == 2
    assert retried_draft.send_error is None
    assert [call["body"] for call in sender.calls] == ["Approved body", "Approved body"]
    assert message.crm_status == "synced"
    assert len(session.scalars(select(Message)).all()) == 1


def test_hubspot_failure_does_not_resend_or_hide_the_sent_message(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    hubspot = FakeHubSpot(fail_times=1)
    workflow = make_workflow(settings, sender=sender, hubspot=hubspot)
    draft = workflow.create_draft(session, sample_lead.id)

    approved, message = workflow.approve(session, draft.id)

    assert approved.status == "sent"
    assert message.crm_status == "failed"
    assert "hubspot unavailable" in message.crm_error
    assert len(sender.calls) == 1
    assert len(hubspot.calls) == 1
    assert session.get(Message, message.id).crm_status == "failed"

    with pytest.raises(ConflictError):
        workflow.retry_send(session, approved.id)

    synced = workflow.sync_crm(session, message.id)
    assert synced.crm_status == "synced"
    assert synced.crm_error is None
    assert synced.hubspot_company_id == "company-1"
    assert synced.hubspot_contact_id == "contact-1"
    assert synced.hubspot_email_id == "email-2"
    assert len(sender.calls) == 1
    assert len(hubspot.calls) == 2

    # Syncing an already synced message is a no-op.
    workflow.sync_crm(session, message.id)
    assert len(hubspot.calls) == 2


def test_sync_crm_failure_is_recorded_and_raised_for_manual_retry(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    sender = FakeSender()
    hubspot = FakeHubSpot()
    workflow = make_workflow(settings, sender=sender, hubspot=hubspot)
    draft = workflow.create_draft(session, sample_lead.id)
    _, message = workflow.approve(session, draft.id)
    assert message.crm_status == "synced"

    # A later manual sync can fail too. The failure is stored and raised.
    message.crm_status = "failed"
    session.commit()
    hubspot.fail_times = 1
    with pytest.raises(Exception, match="hubspot unavailable"):
        workflow.sync_crm(session, message.id)
    assert session.get(Message, message.id).crm_status == "failed"


def test_approve_rejects_blank_copy(session, settings, sample_lead):
    sample_lead.contact_email = "priya@acme.com"
    session.commit()
    workflow = make_workflow(settings)
    draft = workflow.create_draft(session, sample_lead.id)

    with pytest.raises(ValidationError):
        workflow.approve(session, draft.id, body="   ")
    assert session.get(Draft, draft.id).status == "pending_approval"
