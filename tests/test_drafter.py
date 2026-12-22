from __future__ import annotations

from datetime import datetime, timezone

from app.drafter import DraftingAgent
from app.models import Lead


def make_lead(**overrides) -> Lead:
    values = dict(
        dedupe_key="acme.com",
        company_name="Acme",
        domain="acme.com",
        source="techcrunch",
        source_title="Acme raises $20M Series A to automate compliance",
        source_url="https://techcrunch.com/2026/12/10/acme-series-a/",
        source_published_at=datetime(2026, 12, 10),
        evidence="Acme is a B2B SaaS platform for security and compliance teams.",
        funding_stage="Series A",
        funding_amount="$20M",
        fit_score=90,
        status="qualified",
        contact_name="Priya Sharma",
        contact_title="Head of Security",
        contact_email="priya@acme.com",
    )
    values.update(overrides)
    return Lead(**values)


def test_draft_is_personalized_with_contact_company_stage_and_amount(settings):
    lead = make_lead()

    draft = DraftingAgent(settings).draft(lead)

    assert "Priya" in draft.body
    assert "Acme" in draft.body
    assert "Series A" in draft.body
    assert "$20M" in draft.body
    assert "SOC 2" in draft.body
    assert "Acme" in draft.subject
    assert len(draft.subject) <= 120
    assert draft.body.rstrip().endswith("Sprinto")
    assert "Asha" in draft.body
    assert draft.body.startswith("Hi Priya,")


def test_draft_handles_missing_contact_name_and_stage(settings):
    lead = make_lead(contact_name=None, funding_stage=None, funding_amount=None)

    draft = DraftingAgent(settings).draft(lead)

    assert draft.body.startswith("Hi there,")
    assert "Acme" in draft.body
    assert "raised new funding" in draft.body
    assert "Acme" in draft.subject


def test_draft_uses_only_known_facts_and_has_a_clear_call_to_action(settings):
    lead = make_lead(evidence="Acme is a B2B SaaS platform.", funding_stage="Series B", funding_amount=None)
    draft = DraftingAgent(settings).draft(lead)

    assert "raised Series B funding" in draft.body
    assert "15-minute" in draft.body
    # No invented customer names, metrics, or case studies.
    assert "500+" not in draft.body
    assert "case study" not in draft.body.lower()
    assert "guarantee" not in draft.body.lower()
