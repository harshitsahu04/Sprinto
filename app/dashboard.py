from __future__ import annotations

from datetime import timezone
from html import escape
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import FIXED_RECIPIENT
from app.errors import AppError, SendFailedError
from app.models import ConversationReply, Draft, Lead, Message

router = APIRouter(include_in_schema=False)

MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)

SOURCE_LABELS = {
    "techcrunch": "TechCrunch",
    "inc42": "Inc42",
    "google_news": "Google News",
    "tavily": "Tavily",
}

STYLE = """
:root { --bg:#f4f6fb; --panel:#ffffff; --ink:#0f172a; --muted:#64748b; --line:#e2e8f0;
        --accent:#2563eb; --accent-dark:#1d4ed8; --ok:#15803d; --ok-bg:#dcfce7;
        --bad:#b91c1c; --bad-bg:#fee2e2; }
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
       margin: 0; background: var(--bg); color: var(--ink); line-height: 1.5; }
main { max-width: 980px; margin: 0 auto; padding: 32px 20px 64px; }
header.top { margin-bottom: 24px; }
h1 { margin: 0; font-size: 26px; letter-spacing: -0.02em; }
.sub { color: var(--muted); margin: 6px 0 0; font-size: 14px; }
h2 { margin: 0; font-size: 17px; letter-spacing: -0.01em; }
h3.section { margin: 32px 0 12px; font-size: 13px; font-weight: 700; text-transform: uppercase;
             letter-spacing: 0.06em; color: var(--muted); }
.kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 8px; }
.kpi { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px; }
.kpi .label { font-size: 12px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
.kpi .value { font-size: 26px; font-weight: 700; margin-top: 4px; letter-spacing: -0.02em; }
.kpi .hint { font-size: 12px; color: var(--muted); margin-top: 2px; }
.notice { background: var(--ok-bg); border: 1px solid #86efac; color: #166534; padding: 10px 14px;
          border-radius: 10px; margin-bottom: 16px; font-size: 14px; }
.error { background: var(--bad-bg); border: 1px solid #fca5a5; color: #991b1b; padding: 10px 14px;
         border-radius: 10px; margin-bottom: 16px; font-size: 14px; }
.card { background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
        padding: 20px; margin-bottom: 14px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04); }
.card-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.meta { color: var(--muted); font-size: 13px; margin: 4px 0 0; }
.badges { display: flex; gap: 6px; flex-wrap: wrap; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 600;
         background: #eef2ff; color: #3730a3; white-space: nowrap; }
.badge.ok { background: var(--ok-bg); color: var(--ok); }
.badge.bad { background: var(--bad-bg); color: var(--bad); }
.badge.muted { background: #f1f5f9; color: #475569; }
.facts { display: flex; gap: 24px; flex-wrap: wrap; margin: 14px 0 0; }
.facts div { min-width: 0; }
.facts dt { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
.facts dd { margin: 2px 0 0; font-size: 14px; overflow-wrap: anywhere; }
details { margin-top: 14px; }
summary { cursor: pointer; font-size: 13px; font-weight: 600; color: var(--accent-dark); }
.evidence-text { background: #f8fafc; border: 1px solid var(--line); border-radius: 10px;
                 padding: 10px 12px; font-size: 13px; color: #334155; margin: 8px 0 0;
                 max-height: 140px; overflow: auto; white-space: pre-wrap; }
label { display: block; font-weight: 600; font-size: 12px; margin: 14px 0 5px; color: #334155; }
input[type=text], textarea { width: 100%; padding: 9px 11px; border: 1px solid #cbd5e1; border-radius: 8px;
        font: inherit; font-size: 14px; color: var(--ink); background: #fff; }
input[type=text]:focus, textarea:focus { outline: 2px solid #bfdbfe; border-color: var(--accent); }
textarea { min-height: 190px; resize: vertical; line-height: 1.55; }
.actions { display: flex; gap: 10px; align-items: center; margin-top: 14px; flex-wrap: wrap; }
button { padding: 9px 16px; border-radius: 8px; border: 0; font: inherit; font-size: 14px;
         font-weight: 600; cursor: pointer; }
button:hover { filter: brightness(0.96); }
.approve, .retry { background: var(--accent); color: #fff; }
.approve:hover, .retry:hover { background: var(--accent-dark); filter: none; }
.reject-btn { background: #fff; color: var(--bad); border: 1px solid #fca5a5; }
.reject-form .row { display: flex; gap: 10px; align-items: center; margin-top: 8px; flex-wrap: wrap; }
.reject-form input[type=text] { flex: 1; min-width: 200px; }
.empty { color: var(--muted); padding: 28px; text-align: center; background: var(--panel);
         border: 1px dashed #cbd5e1; border-radius: 14px; font-size: 14px; }
.thread { display: grid; gap: 8px; margin-top: 12px; }
.bubble { border-radius: 10px; padding: 10px 12px; font-size: 13px; white-space: pre-wrap;
          overflow-wrap: anywhere; }
.bubble .who { display: block; font-size: 11px; font-weight: 700; text-transform: uppercase;
               letter-spacing: 0.05em; margin-bottom: 4px; }
.bubble.inbound { background: #f8fafc; border: 1px solid var(--line); }
.bubble.inbound .who { color: var(--muted); }
.bubble.outbound { background: #eff6ff; border: 1px solid #bfdbfe; }
.bubble.outbound .who { color: var(--accent-dark); }
.table-wrap { overflow-x: auto; margin-top: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted);
     padding: 10px 14px; border-bottom: 1px solid var(--line); }
td { padding: 10px 14px; border-bottom: 1px solid #f1f5f9; vertical-align: top; }
tr:last-child td { border-bottom: 0; }
td.num, th.num { text-align: right; white-space: nowrap; }
.cost-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; }
.cost-total { text-align: right; }
.cost-total .value { font-size: 26px; font-weight: 700; letter-spacing: -0.02em; }
.cost-table .note { display: block; color: var(--muted); font-size: 12px; margin-top: 2px; }
.footnote { color: var(--muted); font-size: 12px; margin: 12px 0 0; }
@media (max-width: 720px) { .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
                           main { padding: 20px 14px 48px; } }
"""


def _redirect(**params: str) -> RedirectResponse:
    url = "/dashboard"
    cleaned = {key: value for key, value in params.items() if value}
    if cleaned:
        url += "?" + urlencode(cleaned)
    return RedirectResponse(url=url, status_code=303)


def _when(value) -> str:
    if value is None:
        return ""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}, {value:%H:%M} UTC"


def _money(value: float) -> str:
    if not value:
        return "$0.00"
    return f"${value:.4f}"


def _credits(value: float) -> str:
    if not value:
        return "—"
    return f"{value:g}"


def _pending_draft_card(draft: Draft, lead: Lead) -> str:
    draft_id = escape(draft.id)
    contact = " · ".join(item for item in (lead.contact_name, lead.contact_title) if item)
    badges = [f"<span class='badge'>Fit {lead.fit_score}</span>"]
    if lead.funding_stage:
        badges.append(f"<span class='badge muted'>{escape(lead.funding_stage)}</span>")
    source_label = SOURCE_LABELS.get(lead.source, lead.source)
    badges.append(f"<span class='badge muted'>{escape(source_label)}</span>")

    facts = [
        "<div><dt>Send to</dt>"
        f"<dd>{escape(FIXED_RECIPIENT)}</dd></div>"
    ]
    if lead.contact_email:
        facts.append(
            "<div><dt>Prospect email</dt>"
            f"<dd>{escape(lead.contact_email)}</dd></div>"
        )
    if contact:
        facts.append(f"<div><dt>Contact</dt><dd>{escape(contact)}</dd></div>")

    evidence = ""
    if lead.evidence:
        snippet = lead.evidence[:400] + ("..." if len(lead.evidence) > 400 else "")
        evidence = (
            "<details><summary>Why this lead fits</summary>"
            f"<div class='evidence-text'>{escape(snippet)}</div></details>"
        )

    return (
        f"<article class='card' data-draft-id='{draft_id}'>"
        "<div class='card-head'>"
        f"<div><h2>{escape(lead.company_name)}</h2>"
        f"<p class='meta'>Draft ready for your review</p></div>"
        f"<div class='badges'>{''.join(badges)}</div>"
        "</div>"
        f"<dl class='facts'>{''.join(facts)}</dl>"
        f"{evidence}"
        f"<form method='post' action='/dashboard/drafts/{draft_id}/approve'>"
        f"<label for='subject-{draft_id}'>Subject</label>"
        f"<input type='text' id='subject-{draft_id}' name='subject' "
        f"value='{escape(draft.subject, quote=True)}' required>"
        f"<label for='body-{draft_id}'>Body</label>"
        f"<textarea id='body-{draft_id}' name='body' required>{escape(draft.body)}</textarea>"
        "<div class='actions'>"
        "<button class='approve' type='submit'>Approve and send</button>"
        "</div></form>"
        "<details class='reject-form'>"
        f"<summary>Reject this draft</summary>"
        f"<form method='post' action='/dashboard/drafts/{draft_id}/reject'>"
        "<div class='row'>"
        f"<input type='text' id='reason-{draft_id}' name='reason' "
        "placeholder='Reason (optional)'>"
        "<button class='reject-btn' type='submit'>Reject</button>"
        "</div></form></details>"
        "</article>"
    )


def _failed_card(draft: Draft, lead: Lead) -> str:
    draft_id = escape(draft.id)
    return (
        "<article class='card'>"
        f"<h2>{escape(lead.company_name)}</h2>"
        f"<p class='meta'>{escape(draft.recipient_email or '')} · "
        f"{escape(draft.send_error or 'Send failed')}</p>"
        f"<form method='post' action='/dashboard/drafts/{draft_id}/retry-send'>"
        "<div class='actions'>"
        "<button class='retry' type='submit'>Retry send</button>"
        "</div></form></article>"
    )


def _reply_card(reply: ConversationReply, lead: Lead | None, outbound: ConversationReply | None) -> str:
    title = lead.company_name if lead is not None else reply.from_email
    intent = reply.intent.replace("_", " ").capitalize()
    inbound_text = reply.body[:300] + ("..." if len(reply.body) > 300 else "")
    parts = [
        "<article class='card'>",
        "<div class='card-head'>"
        f"<h2>{escape(title)}</h2>"
        f"<span class='badge'>{escape(intent)}</span>"
        "</div>",
        f"<p class='meta'>{escape(reply.from_email)} → {escape(FIXED_RECIPIENT)} · "
        f"{escape(reply.subject or '(no subject)')} · {escape(_when(reply.created_at))}</p>",
        "<div class='thread'>",
        "<div class='bubble inbound'><span class='who'>Reply from prospect</span>"
        f"{escape(inbound_text)}</div>",
    ]
    if outbound is not None:
        outbound_text = outbound.body[:300] + ("..." if len(outbound.body) > 300 else "")
        parts.append(
            "<div class='bubble outbound'><span class='who'>Agent auto-response</span>"
            f"{escape(outbound_text)}</div>"
        )
    else:
        parts.append("<p class='meta'>No auto-reply was sent for this message.</p>")
    parts.append("</div></article>")
    return "".join(parts)


def _sent_section(rows: list[tuple[Message, Lead]]) -> str:
    status_labels = {
        "synced": ("ok", "Logged in HubSpot"),
        "failed": ("bad", "CRM sync failed"),
        "pending": ("muted", "CRM sync pending"),
    }
    body_rows = []
    for message, lead in rows:
        css, label = status_labels.get(message.crm_status, ("muted", message.crm_status))
        body_rows.append(
            "<tr>"
            f"<td><strong>{escape(lead.company_name)}</strong></td>"
            f"<td>{escape(message.subject)}</td>"
            f"<td>{escape(_when(message.sent_at))}</td>"
            f"<td><span class='badge {css}'>{escape(label)}</span></td>"
            "</tr>"
        )
    return (
        "<h3 class='section'>Recently sent</h3>"
        "<section class='card'>"
        "<div class='table-wrap'><table>"
        "<thead><tr><th>Company</th><th>Subject</th><th>Sent</th><th>HubSpot</th></tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div></section>"
    )


def _costs_section(usage: dict[str, Any]) -> str:
    pricing = usage.get("pricing", {})
    rows = []
    for item in usage.get("providers", []):
        rows.append(
            "<tr>"
            f"<td><strong>{escape(item['label'])}</strong>"
            f"<span class='note'>{escape(item['note'])}</span></td>"
            f"<td class='num'>{item['calls']}</td>"
            f"<td class='num'>{escape(_credits(item['credits']))}</td>"
            f"<td class='num'>{escape(_money(item['cost_usd']))}</td>"
            "</tr>"
        )
    tavily = pricing.get("tavily_credit_usd", 0)
    apollo = pricing.get("apollo_credit_usd", 0)
    return (
        "<h3 class='section'>API costs</h3>"
        "<section class='card' id='costs'>"
        "<div class='cost-head'>"
        "<div><h2>Estimated API spend</h2>"
        "<p class='meta'>Calls made since the app started.</p></div>"
        f"<div class='cost-total'><div class='value'>{escape(_money(usage['total_usd']))}</div>"
        "<div class='meta'>estimated total</div></div>"
        "</div>"
        "<div class='table-wrap'><table class='cost-table'>"
        "<thead><tr><th>API</th><th class='num'>Calls</th>"
        "<th class='num'>Credits</th><th class='num'>Est. cost</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
        "<p class='footnote'>Estimates at list prices: Tavily $"
        f"{tavily:g} per credit, Apollo ${apollo:g} per credit. "
        "HubSpot, Gmail and public web pages charge no per-call fee. "
        "Check your provider bills for exact amounts.</p>"
        "</section>"
    )


def _render(
    session: Session,
    *,
    usage: dict[str, Any] | None = None,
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
    sent_count = session.scalar(select(func.count()).select_from(Message)) or 0
    inbound_count = (
        session.scalar(
            select(func.count())
            .select_from(ConversationReply)
            .where(ConversationReply.direction == "inbound")
        )
        or 0
    )
    recent_sent = list(
        session.execute(
            select(Message, Lead)
            .join(Lead, Message.lead_id == Lead.id)
            .order_by(Message.sent_at.desc())
            .limit(6)
        ).all()
    )
    inbound_rows = session.execute(
        select(ConversationReply, Lead)
        .outerjoin(Lead, ConversationReply.lead_id == Lead.id)
        .where(ConversationReply.direction == "inbound")
        .order_by(ConversationReply.created_at.desc())
        .limit(5)
    ).all()
    threads: list[tuple[ConversationReply, Lead | None, ConversationReply | None]] = []
    for reply, lead in inbound_rows:
        outbound = session.scalar(
            select(ConversationReply)
            .where(ConversationReply.in_reply_to_id == reply.id)
            .order_by(ConversationReply.created_at.asc())
            .limit(1)
        )
        threads.append((reply, lead, outbound))

    usage = usage or {
        "total_usd": 0.0,
        "total_calls": 0,
        "providers": [],
        "pricing": {},
    }

    parts: list[str] = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>Draft review · Sprinto</title>",
        f"<style>{STYLE}</style></head><body><main>",
        "<header class='top'>",
        "<h1>Draft review</h1>",
        "<p class='sub'>Edit a draft, then approve it to send. Reject it to stop it. "
        f"Every email goes to {escape(FIXED_RECIPIENT)}.</p>",
        "</header>",
    ]
    if notice:
        parts.append(f"<div class='notice'>{escape(notice)}</div>")
    if error:
        parts.append(f"<div class='error'>{escape(error)}</div>")

    pending_hint = "drafts need your approval" if pending else "nothing waiting"
    parts.append(
        "<section class='kpis'>"
        "<div class='kpi'>"
        "<div class='label'>Waiting for review</div>"
        f"<div class='value'>{len(pending)}</div>"
        f"<div class='hint'>{escape(pending_hint)}</div>"
        "</div>"
        "<div class='kpi'>"
        "<div class='label'>Sent</div>"
        f"<div class='value'>{sent_count}</div>"
        "<div class='hint'>approved emails sent</div>"
        "</div>"
        "<div class='kpi'>"
        "<div class='label'>Prospect replies</div>"
        f"<div class='value'>{inbound_count}</div>"
        "<div class='hint'>answered by the agent</div>"
        "</div>"
        "<div class='kpi'>"
        "<div class='label'>API spend</div>"
        f"<div class='value'>{escape(_money(usage['total_usd']))}</div>"
        "<div class='hint'>estimated so far</div>"
        "</div>"
        "</section>"
    )

    if pending:
        parts.append("<h3 class='section'>Waiting for review</h3>")
        for draft, lead in pending:
            parts.append(_pending_draft_card(draft, lead))
    elif not failed:
        parts.append(
            "<h3 class='section'>Waiting for review</h3>"
            "<div class='empty'>No drafts are waiting for review.</div>"
        )
    else:
        parts.append(
            "<h3 class='section'>Waiting for review</h3>"
            "<div class='empty'>No drafts are waiting for review.</div>"
        )

    if failed:
        parts.append("<h3 class='section'>Sending failed</h3>")
        for draft, lead in failed:
            parts.append(_failed_card(draft, lead))

    if recent_sent:
        parts.append(_sent_section(recent_sent))

    if threads:
        parts.append("<h3 class='section'>Replies</h3>")
        for reply, lead, outbound in threads:
            parts.append(_reply_card(reply, lead, outbound))

    parts.append(_costs_section(usage))
    parts.append("</main></body></html>")
    return HTMLResponse("\n".join(parts))


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, notice: str | None = None, error: str | None = None):
    usage = request.app.state.usage.summary()
    with request.app.state.db.session() as session:
        return _render(session, usage=usage, notice=notice, error=error)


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
