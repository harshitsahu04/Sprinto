from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from app.domain import FetchedArticle, RawCandidate

EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![\w-]|\.\w)")
BOILERPLATE_RE = re.compile(
    r"(we use cookies|accept (all )?cookies|cookie settings|all rights reserved|"
    r"subscribe to (our|the) newsletter|sign up for (our|the) newsletter|"
    r"follow us on|share this article|related articles|advertisement)",
    re.IGNORECASE,
)
BOILERPLATE_ATTR_RE = re.compile(
    r"(cookie|consent|newsletter|subscribe|promo|share|social|related|advert|sidebar|paywall|popup|modal)",
    re.IGNORECASE,
)
IGNORED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}
KEEP_TAGS = ("h1", "h2", "h3", "p", "li", "blockquote")


def _collapse(value: str) -> str:
    return " ".join(value.split())


def clean_html(html: str, max_chars: int = 12000) -> str:
    """Turn article HTML into a small, readable block of evidence text."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "form", "nav", "header", "footer", "aside"]):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if tag.attrs is None or tag.name in {"html", "body", "article", "main"}:
            continue
        if tag.find(["article", "main"]) is not None:
            continue
        # A page layout wrapper may mention "sidebar" or "share" in its class
        # while containing the whole story. Keep substantial content containers.
        if len(tag.find_all("p")) >= 2:
            continue
        attrs = " ".join(tag.get("class", [])) + " " + str(tag.get("id") or "")
        if BOILERPLATE_ATTR_RE.search(attrs):
            tag.decompose()

    container = soup.find("article") or soup.find("main") or soup.body or soup
    seen: set[str] = set()
    parts: list[str] = []
    for tag in container.find_all(KEEP_TAGS):
        text = _collapse(tag.get_text(" ", strip=True))
        if not text:
            continue
        words = len(text.split())
        if tag.name in {"h1", "h2", "h3"}:
            if words < 3:
                continue
        elif words < 8:
            continue
        if BOILERPLATE_RE.search(text):
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        parts.append(text)

    cleaned = "\n".join(parts)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max(0, max_chars - 1)].rstrip() + "…"
    return cleaned


def parse_date(value: str | None) -> datetime | None:
    """Parse RSS/ISO dates and return a naive UTC datetime."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    parsed: datetime | None = None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is None:
        try:
            iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            parsed = datetime.fromisoformat(iso)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _local(tag: ET.Element) -> str:
    return tag.tag.rsplit("}", 1)[-1].lower()


def _child(item: ET.Element, names: tuple[str, ...]) -> ET.Element | None:
    for child in list(item):
        if _local(child) in names:
            return child
    return None


def _html_to_text(value: str) -> str:
    if not value:
        return ""
    return _collapse(BeautifulSoup(value, "html.parser").get_text(" ", strip=True))


def parse_feed(xml_text: str, source: str, max_items: int | None = None) -> list[RawCandidate]:
    """Parse an RSS 2.0 or Atom feed into raw candidates."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed feed XML: {exc}") from exc

    items = [node for node in root.iter() if _local(node) == "item"]
    if not items:
        items = [node for node in root.iter() if _local(node) == "entry"]

    candidates: list[RawCandidate] = []
    for item in items:
        title_node = _child(item, ("title",))
        title = _collapse("".join(title_node.itertext())) if title_node is not None else ""
        link_node = _child(item, ("link",))
        link = ""
        if link_node is not None:
            link = _collapse("".join(link_node.itertext()))
            if not link:
                link = str(link_node.attrib.get("href") or "")
        description_node = _child(item, ("description", "encoded", "summary", "content"))
        snippet = _html_to_text("".join(description_node.itertext())) if description_node is not None else ""
        date_node = _child(item, ("pubdate", "published", "updated"))
        published_at = parse_date("".join(date_node.itertext()) if date_node is not None else None)
        if not title or not link:
            continue
        candidates.append(
            RawCandidate(
                source=source,
                title=title,
                url=link.strip(),
                snippet=snippet,
                published_at=published_at,
            )
        )
        if max_items is not None and len(candidates) >= max_items:
            break
    return candidates


def _extract_links(html: str, base_url: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find("article") or soup.find("main") or soup.body or soup
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for anchor in container.find_all("a", href=True):
        href = urljoin(base_url, str(anchor["href"]).strip())
        parsed = urlparse(href)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        text = _collapse(anchor.get_text(" ", strip=True))
        if not text:
            continue
        key = href.split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        links.append((href, text))
    return links


def fetch_article(client: httpx.Client, url: str, max_chars: int = 12000) -> FetchedArticle:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Article URL must start with http:// or https://")
    response = client.get(url)
    response.raise_for_status()
    final_url = str(response.url)
    html = response.text
    return FetchedArticle(
        final_url=final_url,
        text=clean_html(html, max_chars=max_chars),
        links=_extract_links(html, final_url),
    )


def extract_emails(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in EMAIL_RE.findall(text or ""):
        address = match.lower().strip(".")
        local, _, domain = address.partition("@")
        if not domain or domain in IGNORED_EMAIL_DOMAINS:
            continue
        if local.startswith("noreply") or local.startswith("no-reply"):
            continue
        if address not in seen:
            seen.add(address)
            found.append(address)
    return found
