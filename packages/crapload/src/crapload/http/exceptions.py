"""HTTP exception hierarchy for Crapload ASGI applications."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


class HTTPException(Exception):
    """Base HTTP exception converted into a structured JSON error response."""

    def __init__(
        self,
        status_code: int,
        detail: str = "Error",
        *,
        code: str = "error",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.detail = detail
        self.code = code
        self.details = details
        self.headers = dict(headers) if headers else None
        super().__init__(detail)

    def to_dict(self) -> dict[str, Any]:
        """Return the canonical JSON error envelope."""
        return {
            "error": self.detail,
            "code": self.code,
            "details": self.details,
        }


class BadRequestError(HTTPException):
    """400 Bad Request."""

    def __init__(
        self,
        detail: str = "Bad request",
        *,
        code: str = "bad_request",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(400, detail, code=code, details=details, headers=headers)


class UnauthorizedError(HTTPException):
    """401 Unauthorized."""

    def __init__(
        self,
        detail: str = "Authentication required",
        *,
        code: str = "unauthorized",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(401, detail, code=code, details=details, headers=headers)


class ForbiddenError(HTTPException):
    """403 Forbidden."""

    def __init__(
        self,
        detail: str = "Permission denied",
        *,
        code: str = "forbidden",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(403, detail, code=code, details=details, headers=headers)


class NotFoundError(HTTPException):
    """404 Not Found."""

    def __init__(
        self,
        detail: str = "Not found",
        *,
        code: str = "not_found",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(404, detail, code=code, details=details, headers=headers)


class MethodNotAllowedError(HTTPException):
    """405 Method Not Allowed."""

    def __init__(
        self,
        detail: str = "Method not allowed",
        *,
        allowed_methods: Sequence[str] | None = None,
        code: str = "method_not_allowed",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        merged_headers = dict(headers) if headers else {}
        self.allowed_methods = (
            sorted({m.upper() for m in allowed_methods}) if allowed_methods else []
        )
        if self.allowed_methods:
            merged_headers.setdefault("Allow", ", ".join(self.allowed_methods))
        super().__init__(
            405,
            detail,
            code=code,
            details=details,
            headers=merged_headers or None,
        )


class ConflictError(HTTPException):
    """409 Conflict."""

    def __init__(
        self,
        detail: str = "Conflict",
        *,
        code: str = "conflict",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(409, detail, code=code, details=details, headers=headers)


class ValidationFailedError(HTTPException):
    """422 Unprocessable Entity."""

    def __init__(
        self,
        detail: str = "Validation failed",
        *,
        code: str = "validation_error",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(422, detail, code=code, details=details, headers=headers)


class TooManyRequestsError(HTTPException):
    """429 Too Many Requests."""

    def __init__(
        self,
        detail: str = "Too many requests",
        *,
        retry_after: int | None = None,
        code: str = "rate_limited",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        merged_headers = dict(headers) if headers else {}
        if retry_after is not None:
            merged_headers.setdefault("Retry-After", str(retry_after))
        self.retry_after = retry_after
        super().__init__(
            429,
            detail,
            code=code,
            details=details,
            headers=merged_headers or None,
        )


class ServiceUnavailableError(HTTPException):
    """503 Service Unavailable."""

    def __init__(
        self,
        detail: str = "Service unavailable",
        *,
        code: str = "service_unavailable",
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(503, detail, code=code, details=details, headers=headers)


__all__ = [
    "BadRequestError",
    "ConflictError",
    "ForbiddenError",
    "HTTPException",
    "MethodNotAllowedError",
    "NotFoundError",
    "ServiceUnavailableError",
    "TooManyRequestsError",
    "UnauthorizedError",
    "ValidationFailedError",
]
