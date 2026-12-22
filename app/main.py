from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.activity import ActivityTracker
from app.api import router
from app.apollo import ApolloClient
from app.config import Settings, get_settings
from app.dashboard import router as dashboard_router
from app.db import Database
from app.drafter import DraftingAgent
from app.errors import (
    ConflictError,
    HubSpotError,
    NotFoundError,
    SendError,
    SendFailedError,
    SourceError,
    ValidationError,
)
from app.replies import ReplyAgent, poll_gmail_replies
from app.hubspot import HubSpotClient
from app.senders import build_sender
from app.sources import SourceClient
from app.usage import UsageTracker
from app.workflow import Workflow


def create_app(
    *,
    settings: Settings | None = None,
    db: Database | None = None,
    sender=None,
    hubspot=None,
    source_client=None,
    apollo=None,
    http_client: httpx.Client | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    owns_db = db is None
    database = db or Database(settings.database_url)
    database.create_all()

    needs_http = http_client is None and (
        sender is None or hubspot is None or source_client is None or apollo is None
    )
    owned_http = needs_http
    http = http_client
    if needs_http:
        http = httpx.Client(
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent},
        )

    usage = UsageTracker(settings)
    activity = ActivityTracker()
    resolved_source_client = source_client or SourceClient(
        settings, http, usage=usage, activity=activity
    )
    resolved_sender = sender or build_sender(settings, http, usage=usage)
    resolved_hubspot = hubspot or HubSpotClient(settings, http, usage=usage)
    resolved_apollo = apollo or ApolloClient(settings, http, usage=usage, activity=activity)
    drafting_agent = DraftingAgent(settings)
    reply_agent = ReplyAgent(settings)
    workflow = Workflow(
        settings=settings,
        drafting_agent=drafting_agent,
        sender=resolved_sender,
        hubspot=resolved_hubspot,
        activity=activity,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        poll_task = None
        if (
            settings.email_transport == "gmail"
            and settings.gmail_reply_poll_seconds > 0
            and hasattr(resolved_sender, "list_unread")
        ):
            poll_task = asyncio.create_task(
                _reply_poll_loop(database, resolved_sender, reply_agent, settings, activity)
            )
        try:
            yield
        finally:
            if poll_task is not None:
                poll_task.cancel()
                try:
                    await poll_task
                except (asyncio.CancelledError, Exception):
                    pass
            if owned_http and http is not None:
                http.close()
            if owns_db:
                database.dispose()

    app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = database
    app.state.http = http
    app.state.source_client = resolved_source_client
    app.state.sender = resolved_sender
    app.state.hubspot = resolved_hubspot
    app.state.apollo = resolved_apollo
    app.state.reply_agent = reply_agent
    app.state.workflow = workflow
    app.state.usage = usage
    app.state.activity = activity

    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ConflictError)
    async def conflict_handler(request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ValidationError)
    async def validation_handler(request: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(SourceError)
    async def source_handler(request: Request, exc: SourceError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(HubSpotError)
    async def hubspot_handler(request: Request, exc: HubSpotError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(SendError)
    async def send_error_handler(request: Request, exc: SendError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(SendFailedError)
    async def send_failed_handler(request: Request, exc: SendFailedError) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content={"detail": {"message": str(exc), "draft_id": exc.draft_id}},
        )

    @app.get("/")
    def root() -> dict[str, str]:
        return {
            "name": settings.app_name,
            "docs": "/docs",
            "health": "/health",
            "dashboard": "/dashboard",
        }

    app.include_router(router)
    app.include_router(dashboard_router)
    return app


async def _reply_poll_loop(
    database: Database, sender, agent: ReplyAgent, settings: Settings, activity=None
) -> None:
    while True:
        try:
            def run_poll() -> None:
                with database.session() as session:
                    poll_gmail_replies(
                        session, settings=settings, sender=sender, agent=agent, activity=activity
                    )

            await asyncio.to_thread(run_poll)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(settings.gmail_reply_poll_seconds)


app = create_app()
