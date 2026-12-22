from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.scraper import EMAIL_RE

SourceName = Literal["tavily", "google_news", "inc42", "techcrunch"]
DraftStatus = Literal["pending_approval", "sending", "send_failed", "sent", "rejected"]
LeadStatus = Literal["new", "qualified", "needs_review", "dropped"]


class LeadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    company_name: str
    domain: str | None
    website_url: str | None
    source: str
    source_title: str
    source_url: str
    source_published_at: datetime | None
    evidence: str
    funding_stage: str | None
    funding_amount: str | None
    contact_name: str | None
    contact_title: str | None
    contact_email: str | None
    fit_score: int
    status: str
    qualification_reason: str
    created_at: datetime
    updated_at: datetime


class DraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    lead_id: str
    status: str
    subject: str
    body: str
    original_subject: str
    original_body: str
    recipient_email: str | None
    review_reason: str | None
    reviewed_at: datetime | None
    sent_at: datetime | None
    send_error: str | None
    send_attempts: int
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    draft_id: str
    lead_id: str
    to_email: str
    subject: str
    body: str
    sent_at: datetime
    sender: str
    provider: str
    provider_message_id: str
    crm_status: str
    crm_error: str | None
    hubspot_company_id: str | None
    hubspot_contact_id: str | None
    hubspot_email_id: str | None
    created_at: datetime
    updated_at: datetime


class DiscoverRequest(BaseModel):
    query: str | None = Field(default=None, min_length=1, max_length=300)
    sources: list[SourceName] | None = None
    limit_per_source: int = Field(default=10, ge=1, le=20)
    fetch_articles: bool = True


class DiscoverErrorOut(BaseModel):
    source: str
    message: str


class DiscoverResponse(BaseModel):
    fetched: int
    created: int
    duplicates: int
    qualified: int
    needs_review: int
    dropped: int
    errors: list[DiscoverErrorOut]
    leads: list[LeadOut]


class LeadPatch(BaseModel):
    contact_name: str | None = Field(default=None, max_length=255)
    contact_title: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=320)

    @field_validator("contact_name", "contact_title")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("contact_email")
    @classmethod
    def clean_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if not EMAIL_RE.fullmatch(cleaned):
            raise ValueError("contact_email must be a valid email address")
        return cleaned


class ApproveRequest(BaseModel):
    subject: str | None = Field(default=None, max_length=1000)
    body: str | None = Field(default=None, max_length=30000)


class RejectRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


class ApproveResponse(BaseModel):
    draft: DraftOut
    message: MessageOut


class ShortlistRequest(BaseModel):
    limit: int = Field(default=3, ge=3, le=20)
    draft: bool = True


class ShortlistSkipped(BaseModel):
    lead_id: str
    reason: str


class ShortlistResponse(BaseModel):
    leads: list[LeadOut]
    drafts: list[DraftOut]
    skipped: list[ShortlistSkipped]


class DemoRunRequest(BaseModel):
    query: str | None = Field(default=None, min_length=1, max_length=300)
    sources: list[SourceName] | None = None
    limit_per_source: int = Field(default=10, ge=1, le=20)
    fetch_articles: bool = True
    shortlist_limit: int = Field(default=3, ge=3, le=20)
    draft: bool = True


class DemoRunResponse(BaseModel):
    fetched: int
    created: int
    duplicates: int
    qualified: int
    needs_review: int
    dropped: int
    errors: list[DiscoverErrorOut]
    leads: list[LeadOut]
    drafts: list[DraftOut]
    skipped: list[ShortlistSkipped]
    dashboard_url: str


class ReplyIn(BaseModel):
    message_id: str | None = Field(default=None, max_length=64)
    from_email: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=500)
    body: str = Field(min_length=1, max_length=30000)
    provider_message_id: str | None = Field(default=None, max_length=255)

    @field_validator("from_email")
    @classmethod
    def clean_from_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not EMAIL_RE.fullmatch(cleaned):
            raise ValueError("from_email must be a valid email address")
        return cleaned


class ReplyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    message_id: str
    lead_id: str | None
    in_reply_to_id: str | None
    direction: str
    from_email: str
    to_email: str
    subject: str
    body: str
    intent: str
    provider: str
    provider_message_id: str
    created_at: datetime


class ReplyPairOut(BaseModel):
    inbound: ReplyOut
    outbound: ReplyOut | None


class PollRepliesResponse(BaseModel):
    processed: int
    replies: list[ReplyPairOut]


class CostOperationOut(BaseModel):
    operation: str
    calls: int


class CostProviderOut(BaseModel):
    provider: str
    label: str
    note: str
    calls: int
    credits: float
    cost_usd: float
    operations: list[CostOperationOut]


class CostSummaryOut(BaseModel):
    currency: str = "USD"
    total_usd: float
    total_calls: int
    providers: list[CostProviderOut]
    pricing: dict[str, float]


class LiveEventOut(BaseModel):
    id: int
    at: str
    kind: str
    message: str


class LiveStatsOut(BaseModel):
    pending: int
    sent: int
    replies: int
    total_usd: float
    total_calls: int


class LiveOut(BaseModel):
    stats: LiveStatsOut
    costs: CostSummaryOut
    events: list[LiveEventOut]
