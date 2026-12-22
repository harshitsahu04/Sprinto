from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# Hard-coded recipient for every outbound email (drafts and autonomous replies).
FIXED_RECIPIENT = "info@dayoneconsulting.in"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Sprinto Outbound Backend"
    app_env: str = "development"
    database_url: str = "sqlite:///./data/app.db"

    # Lead sources
    tavily_api_key: str = ""
    # Estimated API list prices (USD per credit) used by the cost metric.
    tavily_credit_usd: float = 0.008
    apollo_credit_usd: float = 0.02
    tavily_api_url: str = "https://api.tavily.com/search"
    techcrunch_rss_url: str = "https://techcrunch.com/feed/"
    inc42_rss_url: str = "https://inc42.com/feed/"
    google_news_rss_url: str = "https://news.google.com/rss/search"
    google_news_window: str = "when:30d"
    default_query: str = 'SaaS startup raises "Series A" OR "Series B" OR "Series C" funding'
    http_timeout_seconds: float = 15.0
    max_article_chars: int = 12000
    user_agent: str = "SprintoLeadResearch/1.0 (outbound research; contact: growth@sprinto.example)"

    # Apollo lead generation (finds a decision-maker and work email)
    apollo_api_key: str = ""
    apollo_base_url: str = "https://api.apollo.io/api/v1"
    apollo_titles: str = "CTO,CISO,Head of Security,VP of Engineering,Head of Compliance,CEO,Founder"
    apollo_search_limit: int = 5

    # Lead qualification thresholds
    qualify_threshold: int = 70
    review_threshold: int = 40

    # Email delivery: "outbox" writes .eml files locally; "gmail" uses the Gmail API.
    email_transport: Literal["outbox", "gmail"] = "outbox"
    outbox_dir: str = "./data/outbox"
    gmail_sender: str = ""
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""

    # HubSpot CRM
    hubspot_token: str = ""
    hubspot_api_version: str = "2026-09"
    hubspot_base_url: str = "https://api.hubapi.com"
    hubspot_owner_id: str = ""

    # Autonomous reply handling
    calendar_booking_url: str = "https://calendly.com/harshitsahu-github/30min"
    reply_max_turns: int = 6
    # Gmail inbox polling interval in seconds. 0 disables the background poller.
    gmail_reply_poll_seconds: float = 0.0
    gmail_reply_query: str = "is:unread -label:SENT"

    # Email signature
    sender_name: str = "Growth Team"
    sender_company: str = "Sprinto"


@lru_cache
def get_settings() -> Settings:
    return Settings()
