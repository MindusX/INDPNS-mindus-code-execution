"""Erreurs HTTP typées : chaque erreur porte un code machine stable, utilisable par Mindus Forge."""
from __future__ import annotations

from typing import Any, List, Optional


class ApiError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, details: Optional[List[Any]] = None, code: Optional[str] = None, headers: Optional[dict] = None):
        super().__init__(message)
        self.message = message
        self.details = details or []
        if code:
            self.code = code
        self.headers = headers or {}

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


class BadRequest(ApiError):
    status, code = 400, "invalid_request"


class Unauthorized(ApiError):
    status, code = 401, "unauthorized"


class Forbidden(ApiError):
    status, code = 403, "forbidden"


class NotFound(ApiError):
    status, code = 404, "not_found"


class Conflict(ApiError):
    status, code = 409, "conflict"


class PayloadTooLarge(ApiError):
    status, code = 413, "payload_too_large"


class BlockedBySecurity(ApiError):
    status, code = 422, "blocked_by_security"


class Unsupported(ApiError):
    status, code = 422, "unsupported_operation"


class RateLimited(ApiError):
    status, code = 429, "rate_limited"


class QuotaExceeded(ApiError):
    status, code = 429, "quota_exceeded"


class BudgetExceeded(ApiError):
    status, code = 429, "budget_exceeded"


class Busy(ApiError):
    status, code = 503, "busy"


class InfrastructureUnavailable(ApiError):
    status, code = 503, "infrastructure_unavailable"


class Misconfigured(ApiError):
    status, code = 503, "service_misconfigured"
