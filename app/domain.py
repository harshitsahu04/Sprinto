from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


SOURCE_NAMES = ("tavily", "google_news", "inc42", "techcrunch")


@dataclass
class RawCandidate:
    source: str
    title: str
    url: str
    snippet: str = ""
    published_at: datetime | None = None
    article_text: str = ""
    final_url: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class FetchedArticle:
    final_url: str
    text: str
    links: list[tuple[str, str]]


@dataclass
class DraftContent:
    subject: str
    body: str


@dataclass
class SendResult:
    provider: str
    provider_message_id: str
    sender: str
    thread_id: str = ""


@dataclass
class ReplyContent:
    subject: str
    body: str
    intent: str
    should_send: bool = True
