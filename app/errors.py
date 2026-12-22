from __future__ import annotations


class AppError(Exception):
    """Base class for expected application errors."""


class NotFoundError(AppError):
    pass


class ConflictError(AppError):
    pass


class ValidationError(AppError):
    pass


class SourceError(AppError):
    pass


class SendError(AppError):
    pass


class SendFailedError(AppError):
    def __init__(self, message: str, draft_id: str):
        super().__init__(message)
        self.draft_id = draft_id


class HubSpotError(AppError):
    pass
