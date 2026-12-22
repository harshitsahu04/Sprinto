from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain import SOURCE_NAMES
from app.models import Lead
from app.qualifier import assess_candidate


@dataclass
class DiscoverError:
    source: str
    message: str


@dataclass
class DiscoverResult:
    fetched: int = 0
    created: int = 0
    duplicates: int = 0
    qualified: int = 0
    needs_review: int = 0
    dropped: int = 0
    errors: list[DiscoverError] = field(default_factory=list)
    leads: list[Lead] = field(default_factory=list)


def discover_leads(
    session: Session,
    source_client: Any,
    *,
    query: str,
    source_names: list[str],
    limit_per_source: int,
    fetch_articles: bool,
    now: datetime | None = None,
    qualify_threshold: int = 70,
    review_threshold: int = 40,
    activity: Any = None,
) -> DiscoverResult:
    for name in source_names:
        if name not in SOURCE_NAMES:
            raise ValueError(f"Unsupported source: {name}")

    result = DiscoverResult()
    for source in source_names:
        try:
            candidates = source_client.fetch(source, query, limit_per_source)
        except Exception as exc:  # A broken source must not stop the other sources.
            message = str(exc) or exc.__class__.__name__
            result.errors.append(DiscoverError(source=source, message=message))
            if activity is not None:
                activity.add("error", f"Source {source} failed: {message[:160]}")
            continue

        for candidate in candidates:
            result.fetched += 1
            try:
                if fetch_articles:
                    candidate = source_client.enrich(candidate)
                qualification = assess_candidate(
                    candidate,
                    now=now,
                    qualify_threshold=qualify_threshold,
                    review_threshold=review_threshold,
                )
            except Exception as exc:
                result.errors.append(DiscoverError(source=source, message=str(exc) or exc.__class__.__name__))
                continue

            exists = session.scalar(select(Lead.id).where(Lead.dedupe_key == qualification.dedupe_key))
            if exists is not None:
                result.duplicates += 1
                continue

            lead = Lead(
                dedupe_key=qualification.dedupe_key,
                company_name=qualification.company_name,
                domain=qualification.domain,
                website_url=qualification.website_url,
                source=qualification.source,
                source_title=qualification.source_title,
                source_url=qualification.source_url,
                source_published_at=qualification.published_at,
                evidence=qualification.description,
                funding_stage=qualification.funding_stage,
                funding_amount=qualification.funding_amount,
                fit_score=qualification.fit_score,
                status=qualification.status,
                qualification_reason=qualification.reason,
            )
            session.add(lead)
            session.flush()
            result.leads.append(lead)
            result.created += 1
            if qualification.status == "qualified":
                result.qualified += 1
            elif qualification.status == "needs_review":
                result.needs_review += 1
            else:
                result.dropped += 1
            if activity is not None:
                status_label = qualification.status.replace("_", " ")
                activity.add(
                    "lead",
                    f"New lead: {qualification.company_name} "
                    f"({status_label}, fit {qualification.fit_score})",
                )

    session.commit()
    return result
