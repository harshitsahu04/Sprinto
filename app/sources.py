from __future__ import annotations

from typing import Any

import httpx

from app.config import Settings
from app.domain import SOURCE_NAMES, RawCandidate
from app.qualifier import is_funding_story
from app.scraper import fetch_article, parse_date, parse_feed
from app.errors import SourceError

SOURCE_TITLES = {
    "tavily": "Tavily search",
    "google_news": "Google News",
    "techcrunch": "TechCrunch",
    "inc42": "Inc42",
}


class SourceClient:
    """Fetches funding news from Tavily, Google News RSS, Inc42 and TechCrunch."""

    def __init__(self, settings: Settings, http: httpx.Client, usage=None, activity=None):
        self.settings = settings
        self.http = http
        self.usage = usage
        self.activity = activity

    def fetch(self, source: str, query: str, limit: int) -> list[RawCandidate]:
        if source not in SOURCE_NAMES:
            raise SourceError(f"Unsupported source: {source}")
        if source == "tavily":
            candidates = self._fetch_tavily(query, limit)
        elif source == "google_news":
            candidates = self._fetch_rss(
                source=source,
                url=self.settings.google_news_rss_url,
                params={
                    "q": f"{query} {self.settings.google_news_window}".strip(),
                    "hl": "en-US",
                    "gl": "US",
                    "ceid": "US:en",
                },
            )
        elif source == "techcrunch":
            candidates = self._fetch_rss(source=source, url=self.settings.techcrunch_rss_url)
        elif source == "inc42":
            candidates = self._fetch_rss(source=source, url=self.settings.inc42_rss_url)
        else:  # pragma: no cover - guarded above
            raise SourceError(f"Unsupported source: {source}")

        # Judge the headline, not the excerpt. A product-launch story can mention
        # another company's funding round in its summary.
        funding = [c for c in candidates if is_funding_story(c.title)]
        if self.activity is not None:
            label = SOURCE_TITLES.get(source, source)
            self.activity.add("source", f"{label} returned {len(funding)} funding stories")
        return funding[:limit]

    def _fetch_rss(
        self, *, source: str, url: str, params: dict[str, str] | None = None
    ) -> list[RawCandidate]:
        try:
            response = self.http.get(url, params=params)
            if self.usage is not None:
                self.usage.record("web", "rss_feed")
            response.raise_for_status()
            return parse_feed(response.text, source=source)
        except (httpx.HTTPError, ValueError) as exc:
            raise SourceError(f"{source} source failed: {exc}") from exc

    def _fetch_tavily(self, query: str, limit: int) -> list[RawCandidate]:
        if not self.settings.tavily_api_key:
            raise SourceError("TAVILY_API_KEY is not set")
        try:
            response = self.http.post(
                self.settings.tavily_api_url,
                headers={"Authorization": f"Bearer {self.settings.tavily_api_key}"},
                json={
                    "query": query,
                    "topic": "news",
                    "search_depth": "basic",
                    "max_results": limit,
                    "time_range": "month",
                },
            )
            response.raise_for_status()
            payload: Any = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SourceError(f"tavily source failed: {exc}") from exc
        if self.usage is not None:
            self.usage.record("tavily", "search_basic", credits=1.0)

        results = payload.get("results", []) if isinstance(payload, dict) else []
        candidates: list[RawCandidate] = []
        for result in results:
            if not isinstance(result, dict):
                continue
            title = str(result.get("title") or "").strip()
            url = str(result.get("url") or "").strip()
            if not title or not url:
                continue
            candidates.append(
                RawCandidate(
                    source="tavily",
                    title=title,
                    url=url,
                    snippet=str(result.get("content") or "").strip(),
                    published_at=parse_date(result.get("published_date")),
                )
            )
        return candidates

    def enrich(self, candidate: RawCandidate) -> RawCandidate:
        """Best-effort article fetch. A failed fetch keeps the feed snippet."""
        try:
            article = fetch_article(
                self.http, candidate.url, max_chars=self.settings.max_article_chars
            )
        except (httpx.HTTPError, ValueError):
            return candidate
        if self.usage is not None:
            self.usage.record("web", "article_fetch")
        candidate.article_text = article.text or candidate.article_text
        candidate.final_url = article.final_url
        candidate.links = article.links
        return candidate
