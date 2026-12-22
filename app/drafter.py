from __future__ import annotations

from app.config import Settings
from app.domain import DraftContent
from app.models import Lead


class DraftingAgent:
    """Evidence-based drafting agent for short, personalized first-touch emails.

    It only uses facts that were scraped into the lead. It never invents a
    customer, metric, case study, or email address.
    """

    def __init__(self, settings: Settings):
        self.settings = settings

    def draft(self, lead: Lead) -> DraftContent:
        company = (lead.company_name or "your team").strip()
        first_name = (lead.contact_name or "").strip().split(" ")[0] if lead.contact_name else ""
        greeting = f"Hi {first_name}," if first_name else "Hi there,"

        stage = (lead.funding_stage or "").strip()
        amount = (lead.funding_amount or "").strip()
        if stage:
            if amount:
                funding_sentence = f"I saw the news that {company} raised {amount} in {stage} funding."
            else:
                funding_sentence = f"I saw the news that {company} raised {stage} funding."
        else:
            funding_sentence = f"I saw the news that {company} raised new funding."

        subject = (
            f"{company}'s {stage} and security reviews"
            if stage
            else f"{company} and security reviews"
        )
        if len(subject) > 78:
            subject = subject[:77].rstrip() + "…"

        body = (
            f"{greeting}\n\n"
            f"{funding_sentence} Congratulations on the next stage of growth.\n\n"
            f"As {company} brings on more enterprise customers, security questionnaires and "
            f"audit evidence collection can slow down deals. Sprinto helps software teams "
            f"automate SOC 2, ISO 27001 and GDPR readiness without adding headcount.\n\n"
            f"Worth a 15-minute call to see whether this is relevant for {company} right now?\n\n"
            f"Best,\n"
            f"{self.settings.sender_name}\n"
            f"{self.settings.sender_company}"
        )
        return DraftContent(subject=subject, body=body)
