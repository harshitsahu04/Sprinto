from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import FIXED_RECIPIENT, Settings
from app.domain import ReplyContent
from app.errors import NotFoundError, SendError, ValidationError
from app.models import ConversationReply, Lead, Message

OUT_OF_OFFICE_RE = re.compile(
    r"\b(out of office|auto[- ]?reply|on vacation|on leave|will be back|away from the office)\b",
    re.IGNORECASE,
)
NOT_INTERESTED_RE = re.compile(
    r"\b(not interested|no thanks|no thank you|unsubscribe|remove me|take me off|"
    r"stop (emailing|contacting|messaging|sending)|not a fit|do not contact|don'?t contact)\b",
    re.IGNORECASE,
)
SCHEDULING_RE = re.compile(
    r"\b(schedule|scheduling|book|booking|calendar|meeting|call|demo|available|availability|"
    r"tomorrow|today|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"next week|this week|morning|afternoon|evening|time slot|works for me|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm))\b",
    re.IGNORECASE,
)
INTERESTED_RE = re.compile(
    r"\b(interested|yes|sure|sounds good|tell me more|happy to|let'?s|ok(?:ay)?|great|keen)\b",
    re.IGNORECASE,
)


class ReplyAgent:
    """Deterministic reply agent that moves positive replies toward a booked call."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def classify(self, text: str) -> str:
        value = text or ""
        if OUT_OF_OFFICE_RE.search(value):
            return "out_of_office"
        if NOT_INTERESTED_RE.search(value):
            return "not_interested"
        if SCHEDULING_RE.search(value):
            return "scheduling"
        if INTERESTED_RE.search(value):
            return "interested"
        return "general"

    def _subject(self, inbound_subject: str) -> str:
        base = (inbound_subject or "").strip()
        subject = base if base.lower().startswith("re:") else f"Re: {base}".strip()
        if len(subject) > 250:
            subject = subject[:249].rstrip() + "…"
        return subject

    def compose(
        self,
        *,
        inbound_subject: str,
        inbound_body: str,
        lead: Lead | None = None,
        turn: int = 1,
    ) -> ReplyContent:
        intent = self.classify(inbound_body)
        subject = self._subject(inbound_subject)
        if intent == "out_of_office":
            return ReplyContent(subject=subject, body="", intent=intent, should_send=False)

        first_name = ""
        if lead is not None and lead.contact_name:
            first_name = lead.contact_name.strip().split()[0]
        greeting = f"Hi {first_name}," if first_name else "Hi there,"
        company = (lead.company_name if lead is not None else "") or "your team"
        signature = f"Best,\n{self.settings.sender_name}\n{self.settings.sender_company}"
        booking = self.settings.calendar_booking_url
        follow_up = "Thanks for following up on this. " if turn > 1 else ""

        if intent == "not_interested":
            body = (
                f"{greeting}\n\n"
                f"Thanks for letting me know. I will close the loop and will not follow up again.\n\n"
                f"If security reviews or audits become a priority for {company} later, "
                f"feel free to reply here.\n\n"
                f"{signature}"
            )
            return ReplyContent(subject=subject, body=body, intent=intent, should_send=True)

        if intent == "scheduling":
            body = (
                f"{greeting}\n\n"
                f"{follow_up}Thanks for getting back to me about {company}. "
                f"Let's get a 15-minute call on the calendar.\n\n"
                f"You can pick a time that works for you here: {booking}\n\n"
                f"If you prefer, reply with two or three times that suit you and I will send the invite.\n\n"
                f"{signature}"
            )
            return ReplyContent(subject=subject, body=body, intent=intent, should_send=True)

        if intent == "interested":
            body = (
                f"{greeting}\n\n"
                f"{follow_up}Glad to hear this is relevant for {company}. "
                f"The next step is a short 15-minute call to see whether Sprinto fits your "
                f"security review needs.\n\n"
                f"Book a time here: {booking}\n\n"
                f"Or reply with a few times that work for you and I will send the invite.\n\n"
                f"{signature}"
            )
            return ReplyContent(subject=subject, body=body, intent=intent, should_send=True)

        body = (
            f"{greeting}\n\n"
            f"{follow_up}Thanks for your reply. To keep this moving, let's use a short 15-minute call "
            f"to understand how {company} handles security reviews and audits.\n\n"
            f"You can book a time here: {booking}\n\n"
            f"If it is easier, reply with two or three times that suit you and I will send the invite.\n\n"
            f"{signature}"
        )
        return ReplyContent(subject=subject, body=body, intent=intent, should_send=True)


def _resolve_message(session: Session, message_id: str | None) -> Message:
    if message_id:
        message = session.get(Message, message_id)
        if message is None:
            raise NotFoundError("Message not found")
        return message
    message = session.scalar(select(Message).order_by(Message.sent_at.desc()))
    if message is None:
        raise NotFoundError("No sent message to attach this reply to.")
    return message


def _existing_outbound(session: Session, inbound: ConversationReply) -> ConversationReply | None:
    return session.scalar(
        select(ConversationReply).where(ConversationReply.in_reply_to_id == inbound.id)
    )


def handle_inbound_reply(
    session: Session,
    *,
    settings: Settings,
    sender: Any,
    agent: ReplyAgent,
    from_email: str,
    subject: str = "",
    body: str = "",
    message_id: str | None = None,
    provider: str = "webhook",
    provider_message_id: str = "",
    activity: Any = None,
) -> tuple[ConversationReply, ConversationReply | None]:
    """Store one prospect reply and send an autonomous response to the fixed inbox."""
    if provider_message_id:
        existing = session.scalar(
            select(ConversationReply).where(
                ConversationReply.direction == "inbound",
                ConversationReply.provider == provider,
                ConversationReply.provider_message_id == provider_message_id,
            )
        )
        if existing is not None:
            return existing, _existing_outbound(session, existing)

    message = _resolve_message(session, message_id)
    lead = session.get(Lead, message.lead_id)
    previous = (
        session.scalar(
            select(func.count())
            .select_from(ConversationReply)
            .where(
                ConversationReply.message_id == message.id,
                ConversationReply.direction == "inbound",
            )
        )
        or 0
    )
    content = agent.compose(
        inbound_subject=subject,
        inbound_body=body,
        lead=lead,
        turn=previous + 1,
    )
    inbound = ConversationReply(
        message_id=message.id,
        lead_id=message.lead_id,
        direction="inbound",
        from_email=(from_email or "").strip().lower(),
        to_email=FIXED_RECIPIENT,
        subject=subject or "",
        body=body or "",
        intent=content.intent,
        provider=provider,
        provider_message_id=provider_message_id or "",
    )
    session.add(inbound)
    session.commit()
    if activity is not None:
        activity.add(
            "reply",
            f"Reply from {inbound.from_email} ({content.intent.replace('_', ' ')})",
        )

    # Loop protection: stop auto-replying after the configured number of turns.
    if not content.should_send or previous >= settings.reply_max_turns:
        return inbound, None

    try:
        result = sender.send(
            to=FIXED_RECIPIENT,
            subject=content.subject,
            body=content.body,
        )
    except Exception as exc:
        if activity is not None:
            activity.add("error", f"Auto-reply send failed: {str(exc)[:140]}")
        raise SendError(f"Auto-reply send failed: {exc}") from exc

    outbound = ConversationReply(
        message_id=message.id,
        lead_id=message.lead_id,
        in_reply_to_id=inbound.id,
        direction="outbound",
        from_email=result.sender,
        to_email=FIXED_RECIPIENT,
        subject=content.subject,
        body=content.body,
        intent=content.intent,
        provider=result.provider,
        provider_message_id=result.provider_message_id,
    )
    session.add(outbound)
    session.commit()
    if activity is not None:
        activity.add("send", f"Auto-reply sent to {FIXED_RECIPIENT}")
    return inbound, outbound


def poll_gmail_replies(
    session: Session,
    *,
    settings: Settings,
    sender: Any,
    agent: ReplyAgent,
    activity: Any = None,
) -> list[tuple[ConversationReply, ConversationReply | None]]:
    """Read unread Gmail messages and answer real prospect replies."""
    if not hasattr(sender, "list_unread"):
        raise ValidationError(
            "Inbox polling needs EMAIL_TRANSPORT=gmail with Gmail OAuth configured."
        )
    results: list[tuple[ConversationReply, ConversationReply | None]] = []
    for item in sender.list_unread():
        gmail_id = str(item.get("id") or "")
        provider_message_id = f"gmail:{gmail_id}"
        from_email = str(item.get("from_email") or "").strip().lower()
        if not gmail_id or not from_email:
            continue
        if from_email == (settings.gmail_sender or "").strip().lower():
            sender.mark_read(gmail_id)
            continue
        existing = session.scalar(
            select(ConversationReply).where(
                ConversationReply.direction == "inbound",
                ConversationReply.provider == "gmail",
                ConversationReply.provider_message_id == provider_message_id,
            )
        )
        if existing is not None:
            sender.mark_read(gmail_id)
            continue

        message = None
        thread_id = str(item.get("thread_id") or "")
        if thread_id:
            message = session.scalar(
                select(Message)
                .where(Message.thread_id == thread_id)
                .order_by(Message.sent_at.desc())
            )
        if message is None:
            message = session.scalar(select(Message).order_by(Message.sent_at.desc()))
        if message is None:
            sender.mark_read(gmail_id)
            continue

        try:
            pair = handle_inbound_reply(
                session,
                settings=settings,
                sender=sender,
                agent=agent,
                from_email=from_email,
                subject=str(item.get("subject") or ""),
                body=str(item.get("body") or ""),
                message_id=message.id,
                provider="gmail",
                provider_message_id=provider_message_id,
                activity=activity,
            )
        except SendError:
            raise
        except Exception:
            sender.mark_read(gmail_id)
            continue
        results.append(pair)
        sender.mark_read(gmail_id)
    return results
