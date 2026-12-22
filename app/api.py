from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.apollo import enrich_lead_with_apollo
from app.discovery import discover_leads
from app.domain import SOURCE_NAMES
from app.errors import AppError, NotFoundError, ValidationError
from app.models import ConversationReply, Draft, Lead, Message
from app.replies import handle_inbound_reply, poll_gmail_replies
from app.shortlist import shortlist_leads
from app.schemas import (
    ApproveRequest,
    ApproveResponse,
    CostSummaryOut,
    DiscoverErrorOut,
    DiscoverRequest,
    DemoRunRequest,
    DemoRunResponse,
    DiscoverResponse,
    DraftOut,
    LeadOut,
    LeadPatch,
    LiveEventOut,
    LiveOut,
    LiveStatsOut,
    MessageOut,
    PollRepliesResponse,
    RejectRequest,
    ReplyIn,
    ReplyOut,
    ReplyPairOut,
    ShortlistRequest,
    ShortlistResponse,
    ShortlistSkipped,
)

router = APIRouter()


def get_session(request: Request):
    with request.app.state.db.session() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/costs", response_model=CostSummaryOut)
def get_costs(request: Request) -> CostSummaryOut:
    """Estimated API usage and cost since the service started."""
    return CostSummaryOut.model_validate(request.app.state.usage.summary())


@router.get("/api/live", response_model=LiveOut)
def get_live(request: Request, session: SessionDep) -> LiveOut:
    """Live counts, costs and recent activity for the dashboard."""
    pending = (
        session.scalar(
            select(func.count()).select_from(Draft).where(Draft.status == "pending_approval")
        )
        or 0
    )
    sent = session.scalar(select(func.count()).select_from(Message)) or 0
    replies = (
        session.scalar(
            select(func.count())
            .select_from(ConversationReply)
            .where(ConversationReply.direction == "inbound")
        )
        or 0
    )
    costs = request.app.state.usage.summary()
    return LiveOut(
        stats=LiveStatsOut(
            pending=pending,
            sent=sent,
            replies=replies,
            total_usd=costs["total_usd"],
            total_calls=costs["total_calls"],
        ),
        costs=CostSummaryOut.model_validate(costs),
        events=[LiveEventOut.model_validate(event) for event in request.app.state.activity.recent(20)],
    )


def _shortlist_and_draft(
    request: Request, session: Session, *, limit: int, draft: bool
) -> tuple[list[Lead], list[Draft], list[ShortlistSkipped]]:
    leads = shortlist_leads(session, limit=limit)
    drafts: list[Draft] = []
    skipped: list[ShortlistSkipped] = []
    if draft:
        for lead in leads:
            try:
                drafts.append(request.app.state.workflow.create_draft(session, lead.id))
            except AppError as exc:
                skipped.append(ShortlistSkipped(lead_id=lead.id, reason=str(exc)))
    return leads, drafts, skipped


@router.post("/api/leads/shortlist", response_model=ShortlistResponse)
def shortlist(
    request: Request, payload: ShortlistRequest, session: SessionDep
) -> ShortlistResponse:
    leads, drafts, skipped = _shortlist_and_draft(
        request, session, limit=payload.limit, draft=payload.draft
    )
    return ShortlistResponse(
        leads=[LeadOut.model_validate(lead) for lead in leads],
        drafts=[DraftOut.model_validate(draft) for draft in drafts],
        skipped=skipped,
    )


@router.post("/api/demo/run", response_model=DemoRunResponse)
def run_demo(
    request: Request, payload: DemoRunRequest, session: SessionDep
) -> DemoRunResponse:
    """Run the whole flow once: discover, shortlist, and draft for dashboard review."""
    settings = request.app.state.settings
    source_names = list(payload.sources) if payload.sources else list(SOURCE_NAMES)
    query = payload.query or settings.default_query
    result = discover_leads(
        session,
        request.app.state.source_client,
        query=query,
        source_names=source_names,
        limit_per_source=payload.limit_per_source,
        fetch_articles=payload.fetch_articles,
        qualify_threshold=settings.qualify_threshold,
        review_threshold=settings.review_threshold,
        activity=request.app.state.activity,
    )
    leads, drafts, skipped = _shortlist_and_draft(
        request, session, limit=payload.shortlist_limit, draft=payload.draft
    )
    if not leads:
        raise ValidationError("No leads were found. Check the source settings and try again.")
    return DemoRunResponse(
        fetched=result.fetched,
        created=result.created,
        duplicates=result.duplicates,
        qualified=result.qualified,
        needs_review=result.needs_review,
        dropped=result.dropped,
        errors=[DiscoverErrorOut(source=e.source, message=e.message) for e in result.errors],
        leads=[LeadOut.model_validate(lead) for lead in leads],
        drafts=[DraftOut.model_validate(draft) for draft in drafts],
        skipped=skipped,
        dashboard_url="/dashboard",
    )


@router.post("/api/leads/discover", response_model=DiscoverResponse)
def discover(request: Request, payload: DiscoverRequest, session: SessionDep) -> DiscoverResponse:
    settings = request.app.state.settings
    source_names = list(payload.sources) if payload.sources else list(SOURCE_NAMES)
    query = payload.query or settings.default_query
    result = discover_leads(
        session,
        request.app.state.source_client,
        query=query,
        source_names=source_names,
        limit_per_source=payload.limit_per_source,
        fetch_articles=payload.fetch_articles,
        qualify_threshold=settings.qualify_threshold,
        review_threshold=settings.review_threshold,
        activity=request.app.state.activity,
    )
    return DiscoverResponse(
        fetched=result.fetched,
        created=result.created,
        duplicates=result.duplicates,
        qualified=result.qualified,
        needs_review=result.needs_review,
        dropped=result.dropped,
        errors=[DiscoverErrorOut(source=e.source, message=e.message) for e in result.errors],
        leads=[LeadOut.model_validate(lead) for lead in result.leads],
    )


@router.get("/api/leads", response_model=list[LeadOut])
def list_leads(
    session: SessionDep,
    lead_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[Lead]:
    statement = select(Lead)
    if lead_status:
        statement = statement.where(Lead.status == lead_status)
    statement = statement.order_by(Lead.created_at.desc(), Lead.fit_score.desc()).offset(offset).limit(limit)
    return list(session.scalars(statement).all())


@router.get("/api/leads/{lead_id}", response_model=LeadOut)
def get_lead(lead_id: str, session: SessionDep) -> Lead:
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise NotFoundError("Lead not found")
    return lead


@router.patch("/api/leads/{lead_id}", response_model=LeadOut)
def update_lead(lead_id: str, payload: LeadPatch, session: SessionDep) -> Lead:
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise NotFoundError("Lead not found")
    for field in payload.model_fields_set:
        setattr(lead, field, getattr(payload, field))
    session.commit()
    return lead


@router.post("/api/leads/{lead_id}/enrich-apollo", response_model=LeadOut)
def enrich_lead_apollo(lead_id: str, request: Request, session: SessionDep) -> Lead:
    return enrich_lead_with_apollo(session, request.app.state.apollo, lead_id)


@router.post(
    "/api/leads/{lead_id}/draft",
    response_model=DraftOut,
    status_code=status.HTTP_201_CREATED,
)
def create_draft(lead_id: str, request: Request, session: SessionDep) -> Draft:
    return request.app.state.workflow.create_draft(session, lead_id)


@router.get("/api/drafts", response_model=list[DraftOut])
def list_drafts(
    session: SessionDep,
    draft_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[Draft]:
    statement = select(Draft)
    if draft_status:
        statement = statement.where(Draft.status == draft_status)
    statement = statement.order_by(Draft.created_at.desc()).offset(offset).limit(limit)
    return list(session.scalars(statement).all())


@router.get("/api/drafts/{draft_id}", response_model=DraftOut)
def get_draft(draft_id: str, session: SessionDep) -> Draft:
    draft = session.get(Draft, draft_id)
    if draft is None:
        raise NotFoundError("Draft not found")
    return draft


@router.post("/api/drafts/{draft_id}/approve", response_model=ApproveResponse)
def approve_draft(
    draft_id: str, payload: ApproveRequest, request: Request, session: SessionDep
) -> ApproveResponse:
    draft, message = request.app.state.workflow.approve(
        session,
        draft_id,
        subject=payload.subject,
        body=payload.body,
    )
    return ApproveResponse(draft=DraftOut.model_validate(draft), message=MessageOut.model_validate(message))


@router.post("/api/drafts/{draft_id}/reject", response_model=DraftOut)
def reject_draft(
    draft_id: str, payload: RejectRequest, request: Request, session: SessionDep
) -> Draft:
    return request.app.state.workflow.reject(session, draft_id, reason=payload.reason)


@router.post("/api/drafts/{draft_id}/retry-send", response_model=ApproveResponse)
def retry_send(draft_id: str, request: Request, session: SessionDep) -> ApproveResponse:
    draft, message = request.app.state.workflow.retry_send(session, draft_id)
    return ApproveResponse(draft=DraftOut.model_validate(draft), message=MessageOut.model_validate(message))


@router.get("/api/messages", response_model=list[MessageOut])
def list_messages(
    session: SessionDep,
    crm_status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[Message]:
    statement = select(Message)
    if crm_status:
        statement = statement.where(Message.crm_status == crm_status)
    statement = statement.order_by(Message.sent_at.desc()).offset(offset).limit(limit)
    return list(session.scalars(statement).all())


@router.get("/api/messages/{message_id}", response_model=MessageOut)
def get_message(message_id: str, session: SessionDep) -> Message:
    message = session.get(Message, message_id)
    if message is None:
        raise NotFoundError("Message not found")
    return message


@router.post("/api/messages/{message_id}/sync-crm", response_model=MessageOut)
def sync_message(message_id: str, request: Request, session: SessionDep) -> Message:
    return request.app.state.workflow.sync_crm(session, message_id, raise_errors=True)


@router.post("/api/replies", response_model=ReplyPairOut)
def receive_reply(payload: ReplyIn, request: Request, session: SessionDep) -> ReplyPairOut:
    inbound, outbound = handle_inbound_reply(
        session,
        settings=request.app.state.settings,
        sender=request.app.state.sender,
        agent=request.app.state.reply_agent,
        from_email=payload.from_email,
        subject=payload.subject,
        body=payload.body,
        message_id=payload.message_id,
        provider="webhook",
        provider_message_id=payload.provider_message_id or "",
        activity=request.app.state.activity,
    )
    return ReplyPairOut(
        inbound=ReplyOut.model_validate(inbound),
        outbound=ReplyOut.model_validate(outbound) if outbound is not None else None,
    )


@router.post("/api/replies/poll", response_model=PollRepliesResponse)
def poll_replies(request: Request, session: SessionDep) -> PollRepliesResponse:
    pairs = poll_gmail_replies(
        session,
        settings=request.app.state.settings,
        sender=request.app.state.sender,
        agent=request.app.state.reply_agent,
        activity=request.app.state.activity,
    )
    return PollRepliesResponse(
        processed=len(pairs),
        replies=[
            ReplyPairOut(
                inbound=ReplyOut.model_validate(inbound),
                outbound=ReplyOut.model_validate(outbound) if outbound is not None else None,
            )
            for inbound, outbound in pairs
        ],
    )


@router.get("/api/replies", response_model=list[ReplyOut])
def list_replies(
    session: SessionDep,
    message_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ConversationReply]:
    statement = select(ConversationReply)
    if message_id:
        statement = statement.where(ConversationReply.message_id == message_id)
    statement = statement.order_by(ConversationReply.created_at.asc()).limit(limit)
    return list(session.scalars(statement).all())


@router.get("/api/messages/{message_id}/replies", response_model=list[ReplyOut])
def list_message_replies(message_id: str, session: SessionDep) -> list[ConversationReply]:
    message = session.get(Message, message_id)
    if message is None:
        raise NotFoundError("Message not found")
    statement = (
        select(ConversationReply)
        .where(ConversationReply.message_id == message_id)
        .order_by(ConversationReply.created_at.asc())
    )
    return list(session.scalars(statement).all())
