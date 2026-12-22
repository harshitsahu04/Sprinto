from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Lead

SHORTLIST_NOTE = "Shortlisted to meet the minimum ICP shortlist"


def shortlist_leads(session: Session, *, limit: int = 3) -> list[Lead]:
    """Keep at least ``limit`` leads as qualified when enough leads exist.

    Qualified leads come first. If fewer than ``limit`` are qualified, the
    highest-scoring remaining leads are promoted and the reason is recorded.
    """
    target = max(3, limit)
    leads = list(
        session.scalars(select(Lead).order_by(Lead.fit_score.desc(), Lead.created_at.desc())).all()
    )
    if not leads:
        return []

    qualified = [lead for lead in leads if lead.status == "qualified"]
    if len(qualified) < target:
        for lead in leads:
            if len(qualified) >= target:
                break
            if lead.status == "qualified":
                continue
            lead.status = "qualified"
            note = f"{SHORTLIST_NOTE} ({target})"
            lead.qualification_reason = (
                f"{lead.qualification_reason}; {note}" if lead.qualification_reason else note
            )
            qualified.append(lead)
        session.commit()

    qualified.sort(key=lambda lead: (-lead.fit_score, lead.created_at), reverse=False)
    return qualified[:target] if len(qualified) > target else qualified
