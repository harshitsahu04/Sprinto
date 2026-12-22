from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.domain import RawCandidate

STRONG_FUNDING_VERB_RE = re.compile(
    r"\b(raises?|raised|raising|bags?|bagged|lands?|landed|nabs?|nabbed|closes?|closed|"
    r"pockets?|pocketed|snags?|snagged|scores?|scored)\b",
    re.IGNORECASE,
)
WEAK_FUNDING_VERB_RE = re.compile(
    r"\b(secures?|secured|gets?|got|mops?\s+up|rakes?\s+in|announces?|unveils?|receives?|attracts?)\b",
    re.IGNORECASE,
)
FUNDING_CONTEXT_RE = re.compile(
    r"\b(series\s+[a-f]|pre[-\s]?seed|seed|funding|funds?|funded|round|capital|investment|cheque|check)\b",
    re.IGNORECASE,
)
STAGE_RE = re.compile(r"\b(series\s+[a-f])\b", re.IGNORECASE)
SEED_RE = re.compile(r"\bseed\b", re.IGNORECASE)
PRESEED_RE = re.compile(r"\bpre[-\s]?seed\b", re.IGNORECASE)
AMOUNT_RE = re.compile(
    r"(?:US\$|USD\s*|\$|€|£|₹|Rs\.?\s*)\s?\d[\d,.]*(?:\s*(?:[KMB]\b|million\b|billion\b|crore\b|lakh\b|mn\b|bn\b))?",
    re.IGNORECASE,
)
COMPANY_RE = re.compile(
    r"^(.+?)\s+(?:raises?|raised|secures?|secured|closes?|closed|bags?|bagged|lands?|landed|"
    r"nabs?|nabbed|gets?|got|scores?|scored|pockets?|pocketed|snags?|snagged)\b",
    re.IGNORECASE,
)
DOMAIN_RE = re.compile(
    r"(?:https?://)?(?:www\.)?([a-z0-9][a-z0-9-]{0,62}\.(?:com|io|ai|co|app|dev|tech|org|net|health|fintech|saas))\b",
    re.IGNORECASE,
)
HOST_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")

SOFTWARE_TERMS = (
    "saas",
    "b2b",
    "software",
    "platform",
    "api",
    "cloud",
    "enterprise",
    "developer tools",
    "devtools",
    "cybersecurity",
    "security software",
    "fintech",
    "hr tech",
    "health tech",
    "data platform",
    "automation",
    "workflow",
    "infrastructure",
)
COMPLIANCE_TERMS = (
    "compliance",
    "soc 2",
    "soc2",
    "iso 27001",
    "security",
    "enterprise",
    "audit",
    "gdpr",
    "hipaa",
    "governance",
    "risk",
)
NEWS_AND_SOCIAL_HOSTS = {
    "techcrunch.com",
    "inc42.com",
    "google.com",
    "news.google.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "crunchbase.com",
    "pitchbook.com",
    "businesswire.com",
    "prnewswire.com",
    "globenewswire.com",
    "medium.com",
    "forbes.com",
    "bloomberg.com",
    "reuters.com",
    "economictimes.indiatimes.com",
    "yourstory.com",
    "livemint.com",
    "moneycontrol.com",
    "wikipedia.org",
    "github.com",
}


@dataclass
class Qualification:
    company_name: str
    domain: str | None
    website_url: str | None
    funding_stage: str | None
    funding_amount: str | None
    description: str
    fit_score: int
    status: str
    reason: str
    dedupe_key: str
    source_url: str
    source_title: str
    source: str
    published_at: datetime | None


def is_funding_story(text: str) -> bool:
    """True only when the text names a funding event, not just the word "funding"."""
    value = text or ""
    has_context = bool(FUNDING_CONTEXT_RE.search(value))
    has_amount = bool(AMOUNT_RE.search(value))
    if STRONG_FUNDING_VERB_RE.search(value) and (has_context or has_amount):
        return True
    # "Secures $59M" can be a legal settlement. These verbs need funding context.
    return bool(WEAK_FUNDING_VERB_RE.search(value) and has_context)


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")


def extract_company_name(title: str) -> str | None:
    if not title:
        return None
    cleaned = re.sub(r"^\s*(exclusive|breaking)\s*:\s*", "", title.strip(), flags=re.IGNORECASE)
    cleaned = re.split(r"\s+\|\s+|\s+[-–—]\s+", cleaned, maxsplit=1)[0].strip()
    match = COMPANY_RE.match(cleaned)
    if not match:
        return None
    name = match.group(1).strip(" ,:-–—|")
    # Drop common headline descriptors and possessives: "Egypt’s Trella",
    # "UK defence AI startup Arondite", "House Of Brands Kharesiya".
    name = re.sub(r"^(?:[A-Z][A-Za-z]+[’']s)\s+", "", name).strip()
    prefixes = (
        r"(?:house of brands|saas|b2b|b2c|d2c|uk|us|india(?:'s)?|indian|global|fintech|"
        r"healthtech|edtech|consumer|retail|defence|defense|ai|startup|company|platform|"
        r"brand|brands)\s+"
    )
    for _ in range(4):
        stripped = re.sub(r"^" + prefixes, "", name, flags=re.IGNORECASE).strip()
        if stripped == name:
            break
        name = stripped
    name = re.sub(
        r"^(?:[A-Za-z0-9&.’'\-]+\s+){1,4}(?:startup|company|brand|brands)\s+",
        "",
        name,
        flags=re.IGNORECASE,
    ).strip()
    name = re.sub(r"^this\s+", "", name, flags=re.IGNORECASE).strip()
    if not name or len(name.split()) > 6:
        return None
    return name


def extract_funding_stage(text: str) -> str | None:
    if PRESEED_RE.search(text or ""):
        return "Pre-seed"
    match = STAGE_RE.search(text or "")
    if match:
        return "Series " + match.group(1).upper().split()[-1]
    if SEED_RE.search(text or ""):
        return "Seed"
    return None


def extract_funding_amount(text: str) -> str | None:
    match = AMOUNT_RE.search(text or "")
    if not match:
        return None
    return " ".join(match.group(0).split())


def canonicalize_domain(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower().strip(".")
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    if not HOST_RE.match(host):
        return None
    return host


def _host_root(host: str) -> str:
    parts = host.lower().split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "gov", "ac"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _is_excluded_host(host: str, article_hosts: set[str]) -> bool:
    root = _host_root(host)
    if root in NEWS_AND_SOCIAL_HOSTS:
        return True
    return host in article_hosts


def extract_company_domain(
    *,
    article_url: str,
    final_url: str,
    text: str,
    links: list[tuple[str, str]],
    company_name: str,
) -> str | None:
    article_hosts = set()
    for url in (article_url, final_url):
        try:
            host = (urlparse(url).hostname or "").lower().removeprefix("www.")
        except ValueError:
            host = ""
        if host:
            article_hosts.add(host)

    company_compact = re.sub(r"[^a-z0-9]", "", (company_name or "").lower())
    tokens = [token for token in re.split(r"[^a-z0-9]+", (company_name or "").lower()) if len(token) >= 3]

    best: tuple[int, str] | None = None
    for href, anchor in links:
        try:
            host = canonicalize_domain(href)
        except ValueError:
            host = None
        if not host or _is_excluded_host(host, article_hosts):
            continue
        host_compact = host.replace("-", "").replace(".", "")
        anchor_l = (anchor or "").lower()
        score = 0
        if company_compact and (company_compact in host_compact or company_compact in re.sub(r"[^a-z0-9]", "", anchor_l)):
            score += 4
        if any(token in anchor_l for token in tokens):
            score += 2
        if score and (best is None or score > best[0]):
            best = (score, host)

    if best is not None:
        return best[1]

    text_best: tuple[int, str] | None = None
    for match in DOMAIN_RE.finditer(text or ""):
        host = canonicalize_domain(match.group(1))
        if not host or _is_excluded_host(host, article_hosts):
            continue
        host_compact = host.replace("-", "").replace(".", "")
        score = 3 if company_compact and company_compact in host_compact else 0
        if score and (text_best is None or score > text_best[0]):
            text_best = (score, host)
    return text_best[1] if text_best else None


def assess_candidate(
    candidate: RawCandidate,
    *,
    now: datetime | None = None,
    qualify_threshold: int = 70,
    review_threshold: int = 40,
) -> Qualification:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    evidence = (candidate.article_text or "").strip() or (candidate.snippet or "").strip()
    all_text = " ".join(part for part in (candidate.title, candidate.snippet, candidate.article_text) if part)

    company_name = extract_company_name(candidate.title) or "Unknown Company"
    stage = extract_funding_stage(candidate.title) or extract_funding_stage(all_text)
    amount = extract_funding_amount(candidate.title) or extract_funding_amount(all_text)
    domain = extract_company_domain(
        article_url=candidate.url,
        final_url=candidate.final_url or candidate.url,
        text=all_text,
        links=candidate.links,
        company_name=company_name,
    )

    lower = all_text.lower()
    score = 0
    reasons: list[str] = []

    if stage in {"Series A", "Series B", "Series C"}:
        score += 30
        reasons.append(stage)
    elif stage in {"Seed", "Pre-seed"}:
        score += 12
        reasons.append(stage)
    elif stage:
        score += 5
        reasons.append(stage)

    software_hits = [term for term in SOFTWARE_TERMS if term in lower]
    if software_hits:
        score += 20
        if len(software_hits) >= 2:
            score += 5
        reasons.append("B2B software")

    published = candidate.published_at
    if published is not None and published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    if published is None:
        score += 8
        reasons.append("funding date unknown")
    else:
        age_days = (now - published).days
        if age_days <= 548:
            score += 20
            reasons.append("recent funding")
        elif age_days <= 730:
            score += 10
            reasons.append("funding within two years")

    if amount:
        score += 10
        reasons.append("funding amount")
    if is_funding_story(candidate.title) or is_funding_story(candidate.snippet):
        score += 5
        reasons.append("funding signal")

    if any(term in lower for term in COMPLIANCE_TERMS):
        score += 10
        reasons.append("compliance/security signal")

    score = min(100, score)
    if score >= qualify_threshold:
        status = "qualified"
    elif score >= review_threshold:
        status = "needs_review"
    else:
        status = "dropped"

    dedupe_key = domain or f"name:{slugify(company_name) or 'unknown'}"
    return Qualification(
        company_name=company_name,
        domain=domain,
        website_url=f"https://{domain}" if domain else None,
        funding_stage=stage,
        funding_amount=amount,
        description=evidence,
        fit_score=score,
        status=status,
        reason="; ".join(reasons) or "No strong ICP signal",
        dedupe_key=dedupe_key,
        source_url=candidate.url,
        source_title=candidate.title,
        source=candidate.source,
        published_at=candidate.published_at,
    )
