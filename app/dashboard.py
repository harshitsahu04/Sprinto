from __future__ import annotations

from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import FIXED_RECIPIENT
from app.errors import AppError, SendFailedError
from app.models import ConversationReply, Draft, Lead

router = APIRouter(include_in_schema=False)

STYLE = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
       margin: 0; padding: 24px; background: #f4f6f8; color: #1f2933; }
main { max-width: 860px; margin: 0 auto; }
h1 { margin: 0 0 4px; font-size: 24px; }
.sub { color: #52606d; margin: 0 0 24px; }
.notice { background: #e3f9e5; border: 1px solid #57ae5b; padding: 10px 14px;
          border-radius: 6px; margin-bottom: 16px; }
.error { background: #ffe3e3; border: 1px solid #e12d39; padding: 10px 14px;
         border-radius: 6px; margin-bottom: 16px; }
.card { background: #fff; border: 1px solid #d9e2ec; border-radius: 8px;
        padding: 18px; margin-bottom: 18px; }
.card h2 { margin: 0 0 4px; font-size: 18px; }
.meta { color: #52606d; font-size: 14px; margin: 0 0 12px; }
label { display: block; font-weight: 600; font-size: 13px; margin: 10px 0 4px; }
input[type=text], textarea { width: 100%; box-sizing: border-box; padding: 8px 10px;
        border: 1px solid #bcccdc; border-radius: 4px; font: inherit; }
textarea { min-height: 220px; resize: vertical; }
.row { display: flex; gap: 12px; align-items: flex-end; margin-top: 12px; }
.reject { margin-top: 14px; padding-top: 12px; border-top: 1px solid #e4e7eb; }
.reject input { flex: 1; }
button { padding: 9px 16px; border-radius: 4px; border: 0; font: inherit;
         font-weight: 600; cursor: pointer; }
.approve { background: #1f6feb; color: #fff; }
.reject-btn { background: #e12d39; color: #fff; }
.retry { background: #1f6feb; color: #fff; }
.empty { color: #52606d; padding: 24px; text-align: center; background: #fff;
         border: 1px dashed #bcccdc; border-radius: 8px; }
.evidence { background: #f0f4f8; border-radius: 4px; padding: 8px 10px;
            font-size: 13px; color: #334e68; margin: 8px 0 0; max-height: 90px;
            overflow: hidden; }
"""


def _redirect(**params: str) -> RedirectResponse:
    url = "/dashboard"
    cleaned = {key: value for key, value in params.items() if value}
    if cleaned:
        url += "?" + urlencode(cleaned)
    return RedirectResponse(url=url, status_code=303)


def _render(
    session: Session,
    *,
    notice: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    pending = list(
        session.execute(
            select(Draft, Lead)
            .join(Lead, Draft.lead_id == Lead.id)
            .where(Draft.status == "pending_approval")
            .order_by(Draft.created_at.asc())
        ).all()
    )
    failed = list(
        session.execute(
            select(Draft, Lead)
            .join(Lead, Draft.lead_id == Lead.id)
            .where(Draft.status == "send_failed")
            .order_by(Draft.updated_at.desc())
        ).all()
    )

    parts: list[str] = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>Draft review - Sprinto</title>",
        f"<style>{STYLE}</style></head><body><main>",
        "<h1>Draft review</h1>",
        "<p class='sub'>Edit a draft, then approve it to send. Reject it to stop it.</p>",
    ]
    if notice:
        parts.append(f"<div class='notice'>{escape(notice)}</div>")
    if error:
        parts.append(f"<div class='error'>{escape(error)}</div>")

    if not pending and not failed:
        parts.append(
            "<div class='empty'>No drafts are waiting for review.</div>"
        )
    for draft, lead in pending:
        draft_id = escape(draft.id)
        contact = " - ".join(
            item for item in (lead.contact_name, lead.contact_title) if item
        )
        meta_parts = [f"To: {escape(FIXED_RECIPIENT)}"]
        if contact:
            meta_parts.insert(0, escape(contact))
        if lead.contact_email:
            meta_parts.append(f"prospect: {escape(lead.contact_email)}")
        meta = " &middot; ".join(meta_parts)
        evidence = ""
        if lead.evidence:
            snippet = lead.evidence[:400] + ("..." if len(lead.evidence) > 400 else "")
            evidence = f"<div class='evidence'>{escape(snippet)}</div>"
        parts.append(
            f"<section class='card' data-draft-id='{draft_id}'>"
            f"<h2>{escape(lead.company_name)}</h2>"
            f"<p class='meta'>{meta} &middot; score {lead.fit_score}</p>"
            f"{evidence}"
            f"<form method='post' action='/dashboard/drafts/{draft_id}/approve'>"
            f"<label for='subject-{draft_id}'>Subject</label>"
            f"<input type='text' id='subject-{draft_id}' name='subject' "
            f"value='{escape(draft.subject, quote=True)}' required>"
            f"<label for='body-{draft_id}'>Body</label>"
            f"<textarea id='body-{draft_id}' name='body' required>{escape(draft.body)}</textarea>"
            f"<div class='row'>"
            f"<button class='approve' type='submit'>Approve and send</button>"
            f"</div></form>"
            f"<form class='reject' method='post' action='/dashboard/drafts/{draft_id}/reject'>"
            f"<label for='reason-{draft_id}'>Reject reason (optional)</label>"
            f"<div class='row'>"
            f"<input type='text' id='reason-{draft_id}' name='reason' "
            f"placeholder='Why should this draft not be sent?'>"
            f"<button class='reject-btn' type='submit'>Reject</button>"
            f"</div></form>"
            f"</section>"
        )

    if failed:
        parts.append("<h2 style='font-size:18px;margin-top:28px'>Failed to send</h2>")
        for draft, lead in failed:
            draft_id = escape(draft.id)
            parts.append(
                f"<section class='card'>"
                f"<h2>{escape(lead.company_name)}</h2>"
                f"<p class='meta'>{escape(draft.recipient_email or '')} &middot; "
                f"{escape(draft.send_error or 'Send failed')}</p>"
                f"<form method='post' action='/dashboard/drafts/{draft_id}/retry-send'>"
                f"<button class='retry' type='submit'>Retry send</button>"
                f"</form></section>"
            )

    replies = list(
        session.scalars(
            select(ConversationReply).order_by(ConversationReply.created_at.desc()).limit(20)
        ).all()
    )
    if replies:
        parts.append("<h2 style='font-size:18px;margin-top:28px'>Replies and auto-responses</h2>")
        for reply in replies:
            label = "Reply from prospect" if reply.direction == "inbound" else "Agent auto-response"
            snippet = reply.body[:300] + ("..." if len(reply.body) > 300 else "")
            parts.append(
                f"<section class='card'>"
                f"<h2>{escape(label)} &middot; {escape(reply.subject or '(no subject)')}</h2>"
                f"<p class='meta'>{escape(reply.from_email)} &rarr; {escape(reply.to_email)} "
                f"&middot; {escape(reply.intent)}</p>"
                f"<div class='evidence' style='max-height:none;white-space:pre-wrap'>{escape(snippet)}</div>"
                f"</section>"
            )

    parts.append("</main></body></html>")
    return HTMLResponse("\n".join(parts))


def get_session(request: Request):
    with request.app.state.db.session() as session:
        yield session


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, notice: str | None = None, error: str | None = None):
    with request.app.state.db.session() as session:
        return _render(session, notice=notice, error=error)


@router.post("/dashboard/drafts/{draft_id}/approve")
async def dashboard_approve(draft_id: str, request: Request):
    form = await request.form()
    subject = str(form.get("subject") or "")
    body = str(form.get("body") or "")
    with request.app.state.db.session() as session:
        try:
            draft, _message = request.app.state.workflow.approve(
                session, draft_id, subject=subject, body=body
            )
        except SendFailedError as exc:
            return _redirect(error=f"Send failed: {exc}")
        except AppError as exc:
            return _redirect(error=str(exc))
        return _redirect(notice=f"Draft for {draft.recipient_email or 'lead'} was approved and sent.")


@router.post("/dashboard/drafts/{draft_id}/reject")
async def dashboard_reject(draft_id: str, request: Request):
    form = await request.form()
    reason = str(form.get("reason") or "")
    with request.app.state.db.session() as session:
        try:
            request.app.state.workflow.reject(session, draft_id, reason=reason)
        except AppError as exc:
            return _redirect(error=str(exc))
        return _redirect(notice="Draft rejected. Nothing was sent.")


@router.post("/dashboard/drafts/{draft_id}/retry-send")
def dashboard_retry(draft_id: str, request: Request):
    with request.app.state.db.session() as session:
        try:
            _draft, _message = request.app.state.workflow.retry_send(session, draft_id)
        except SendFailedError as exc:
            return _redirect(error=f"Send failed again: {exc}")
        except AppError as exc:
            return _redirect(error=str(exc))
        return _redirect(notice="Draft was sent.")
