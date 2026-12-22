from __future__ import annotations

import threading
from typing import Any

from app.config import Settings

PROVIDER_ORDER = ("tavily", "apollo", "hubspot", "gmail", "web")

PROVIDERS: dict[str, dict[str, str]] = {
    "tavily": {
        "label": "Tavily search",
        "note": "1 credit per basic search.",
    },
    "apollo": {
        "label": "Apollo lead data",
        "note": "People search is free. Email match uses 1 credit.",
    },
    "hubspot": {
        "label": "HubSpot CRM",
        "note": "Included in your HubSpot plan. No per-call charge.",
    },
    "gmail": {
        "label": "Gmail",
        "note": "Included in your Google Workspace plan. No per-call charge.",
    },
    "web": {
        "label": "News feeds and articles",
        "note": "Free public sources. No API charge.",
    },
}

# Providers that charge a metered credit. Other providers are free per call.
CREDIT_RATES = ("tavily", "apollo")


class UsageTracker:
    """Thread-safe, in-memory count of external API calls and estimated cost."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, Any]] = {}

    def _rate(self, provider: str) -> float:
        if provider == "tavily":
            return float(self.settings.tavily_credit_usd)
        if provider == "apollo":
            return float(self.settings.apollo_credit_usd)
        return 0.0

    def record(self, provider: str, operation: str, *, credits: float = 0.0) -> None:
        """Record one external call. Credits are estimated billable units."""
        credits = float(credits or 0.0)
        cost = credits * self._rate(provider) if credits > 0 else 0.0
        with self._lock:
            row = self._rows.get(provider)
            if row is None:
                row = {"calls": 0, "credits": 0.0, "cost_usd": 0.0, "operations": {}}
                self._rows[provider] = row
            row["calls"] += 1
            row["credits"] += credits
            row["cost_usd"] += cost
            row["operations"][operation] = row["operations"].get(operation, 0) + 1

    def summary(self) -> dict[str, Any]:
        with self._lock:
            snapshot = {
                provider: {
                    "calls": row["calls"],
                    "credits": row["credits"],
                    "cost_usd": row["cost_usd"],
                    "operations": dict(row["operations"]),
                }
                for provider, row in self._rows.items()
            }

        empty = {"calls": 0, "credits": 0.0, "cost_usd": 0.0, "operations": {}}
        providers: list[dict[str, Any]] = []
        total_cost = 0.0
        total_calls = 0
        ordered = PROVIDER_ORDER + tuple(p for p in snapshot if p not in PROVIDER_ORDER)
        for provider in ordered:
            row = snapshot.get(provider, empty)
            info = PROVIDERS.get(provider, {"label": provider.title(), "note": ""})
            total_cost += row["cost_usd"]
            total_calls += row["calls"]
            providers.append(
                {
                    "provider": provider,
                    "label": info["label"],
                    "note": info["note"],
                    "calls": row["calls"],
                    "credits": round(row["credits"], 4),
                    "cost_usd": round(row["cost_usd"], 6),
                    "operations": [
                        {"operation": name, "calls": calls}
                        for name, calls in sorted(row["operations"].items())
                    ],
                }
            )
        return {
            "currency": "USD",
            "total_usd": round(total_cost, 6),
            "total_calls": total_calls,
            "providers": providers,
            "pricing": {
                "tavily_credit_usd": float(self.settings.tavily_credit_usd),
                "apollo_credit_usd": float(self.settings.apollo_credit_usd),
            },
        }
