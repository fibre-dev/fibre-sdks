"""Errors. Every error the API answers with has a stable ``code``, a ``request_id`` to quote to support, and a
``docs_url`` that points at the code's entry in the docs. The subclasses group them by what you would do about them."""

from __future__ import annotations

from typing import Any


class FibreError(Exception):
    """An error from Fibre, or from talking to it."""

    status: int
    """The HTTP status of the answer, or 0 when no answer came."""
    code: str
    """A stable name for the error, safe to match on."""
    request_id: str | None
    docs_url: str | None
    body: dict[str, Any]
    """The whole error answer, including fields some errors add (``details``, ``limit``, …)."""

    def __init__(self, message: str, *, status: int = 0, code: str | None = None, body: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body or {}
        self.code = code or self.body.get("code") or "unknown"
        self.request_id = self.body.get("request_id")
        self.docs_url = self.body.get("docs_url")


class ValidationError(FibreError):
    """The request was malformed or failed validation (400). ``body["details"]`` says which fields."""


class AuthenticationError(FibreError):
    """No API key, or one that is not valid (401)."""


class PaymentRequiredError(FibreError):
    """The account's plan or balance does not allow this (402)."""


class PermissionDeniedError(FibreError):
    """The key may not do this (403)."""


class NotFoundError(FibreError):
    """No such sandbox, command, file or snapshot (404)."""


class ConflictError(FibreError):
    """The request conflicts with the current state (409), e.g. a need the chosen runtime cannot meet."""


class RateLimitError(FibreError):
    """Too many requests, or a limit of the plan reached (429). ``retry_after`` is in seconds when the API says."""

    retry_after: float | None

    def __init__(self, message: str, **kw: Any):
        super().__init__(message, **kw)
        ms = self.body.get("retry_after_ms")
        self.retry_after = ms / 1000 if isinstance(ms, (int, float)) else None


class ServerError(FibreError):
    """The platform could not do it right now (5xx), e.g. no capacity to start a sandbox. Retrying later may work."""


class FibreConnectionError(FibreError):
    """The API could not be reached."""


class FibreTimeoutError(FibreError):
    """A request, or a command run with a timeout, took longer than allowed."""


_BY_STATUS: dict[int, type[FibreError]] = {
    400: ValidationError,
    401: AuthenticationError,
    402: PaymentRequiredError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    429: RateLimitError,
}


def error_from_answer(status: int, body: dict[str, Any]) -> FibreError:
    """The error for an API answer with an error status."""
    kind = _BY_STATUS.get(status) or (ServerError if status >= 500 else FibreError)
    # some errors carry the cause behind a general `error` in `message`
    detail = body.get("message") if isinstance(body.get("message"), str) and body.get("message") != body.get("error") else None
    text = body.get("error") or f"request failed with status {status}"
    return kind(f"{text}: {detail}" if detail else text, status=status, body=body)
