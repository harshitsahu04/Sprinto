from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base


class Database:
    def __init__(self, url: str):
        self.url = url
        parsed = make_url(url)
        if parsed.get_backend_name() == "sqlite" and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False} if parsed.get_backend_name() == "sqlite" else {}
        self.engine = create_engine(url, connect_args=connect_args, future=True)
        self._session_factory = sessionmaker(
            bind=self.engine, autoflush=False, expire_on_commit=False, class_=Session
        )

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)
        self._ensure_columns()

    def _ensure_columns(self) -> None:
        """Add new nullable/defaulted columns to existing SQLite databases."""
        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        if "messages" not in tables:
            return
        columns = {column["name"] for column in inspector.get_columns("messages")}
        if "thread_id" not in columns:
            with self.engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE messages ADD COLUMN thread_id VARCHAR(255) DEFAULT ''")
                )

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            yield session
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()
