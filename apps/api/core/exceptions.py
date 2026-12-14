"""Domain exception hierarchy and consistent FastAPI JSON error handlers."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.api.core.logging import get_log_context, get_logger, redact_string

logger = get_logger(__name__)


class AppError(Exception):
    """Base domain exception mapped to a structured JSON error response."""

    error_code: str = "APP_ERROR"
    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    message: str = "An application error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.__class__.message
        self.error_code = error_code or self.__class__.error_code
        self.status_code = status_code or self.__class__.status_code
        self.details = details
        super().__init__(self.message)


class BadRequestError(AppError):
    """Raised when the client sends a malformed or invalid request."""

    error_code = "BAD_REQUEST"
    status_code = status.HTTP_400_BAD_REQUEST
    message = "Invalid request."


class UnauthorizedError(AppError):
    """Raised when authentication is missing, expired, or invalid."""

    error_code = "UNAUTHORIZED"
    status_code = status.HTTP_401_UNAUTHORIZED
    message = "Authentication required."


class ForbiddenError(AppError):
    """Raised when an authenticated principal lacks required permissions."""

    error_code = "FORBIDDEN"
    status_code = status.HTTP_403_FORBIDDEN
    message = "You do not have permission to perform this action."


class NotFoundError(AppError):
    """Raised when a requested tenant-scoped resource does not exist."""

    error_code = "NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    message = "Requested resource was not found."


class ConflictError(AppError):
    """Raised on conflicting state transitions or duplicate resource creation."""

    error_code = "CONFLICT"
    status_code = status.HTTP_409_CONFLICT
    message = "Resource conflict."


class PayloadTooLargeError(AppError):
    """Raised when an uploaded file or payload exceeds configured limits."""

    error_code = "PAYLOAD_TOO_LARGE"
    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    message = "Payload exceeds maximum allowed size."


class UnprocessableEntityError(AppError):
    """Raised when semantic validation fails."""

    error_code = "VALIDATION_ERROR"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    message = "Validation failed."


class ServiceUnavailableError(AppError):
    """Raised when a required downstream dependency is unavailable."""

    error_code = "SERVICE_UNAVAILABLE"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    message = "Service temporarily unavailable."


class StorageError(AppError):
    """Raised when an object storage operation fails."""

    error_code = "STORAGE_ERROR"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    message = "Object storage operation failed."


class StorageKeyError(StorageError):
    """Raised when a storage key fails tenant-scoping or path-safety validation."""

    error_code = "INVALID_STORAGE_KEY"
    status_code = status.HTTP_400_BAD_REQUEST
    message = "Invalid or unauthorized storage key."


class StorageNotFoundError(StorageError):
    """Raised when a requested object does not exist in storage."""

    error_code = "STORAGE_OBJECT_NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    message = "Stored object was not found."


class EmbeddingError(AppError):
    """Base exception for embedding generation failures."""

    error_code = "EMBEDDING_ERROR"
    status_code = status.HTTP_502_BAD_GATEWAY
    message = "Embedding generation failed."


class EmbeddingValidationError(EmbeddingError):
    """Raised when embedding inputs or provider configuration are invalid."""

    error_code = "INVALID_EMBEDDING_INPUT"
    status_code = status.HTTP_400_BAD_REQUEST
    message = "Invalid embedding input."


class EmbeddingDimensionMismatchError(EmbeddingError):
    """Raised when returned embedding vectors do not match the configured dimension."""

    error_code = "EMBEDDING_DIMENSION_MISMATCH"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    message = "Embedding vector dimension does not match configured dimension."


class EmbeddingTimeoutError(EmbeddingError):
    """Raised when an embedding provider request times out."""

    error_code = "EMBEDDING_TIMEOUT"
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    message = "Embedding request timed out."


class EmbeddingUpstreamError(EmbeddingError):
    """Raised when an upstream embedding provider returns an error."""

    error_code = "EMBEDDING_UPSTREAM_ERROR"
    status_code = status.HTTP_502_BAD_GATEWAY
    message = "Upstream embedding provider failed."


class LLMError(AppError):
    """Base exception for LLM generation failures."""

    error_code = "LLM_ERROR"
    status_code = status.HTTP_502_BAD_GATEWAY
    message = "LLM generation failed."


class LLMValidationError(LLMError):
    """Raised when LLM inputs or provider configuration are invalid."""

    error_code = "INVALID_LLM_INPUT"
    status_code = status.HTTP_400_BAD_REQUEST
    message = "Invalid LLM input."


class LLMTimeoutError(LLMError):
    """Raised when an LLM provider request times out."""

    error_code = "LLM_TIMEOUT"
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    message = "LLM request timed out."


class LLMUpstreamError(LLMError):
    """Raised when an upstream LLM provider returns an error."""

    error_code = "LLM_UPSTREAM_ERROR"
    status_code = status.HTTP_502_BAD_GATEWAY
    message = "Upstream LLM provider failed."


class LLMStructuredOutputError(LLMError):
    """Raised when an LLM fails to return valid structured JSON output."""

    error_code = "LLM_STRUCTURED_OUTPUT_ERROR"
    status_code = status.HTTP_502_BAD_GATEWAY
    message = "LLM returned invalid structured output."


class SSRFValidationError(BadRequestError):
    """Raised when an outbound webhook URL fails SSRF safety validation."""

    error_code = "SSRF_VALIDATION_ERROR"
    status_code = status.HTTP_400_BAD_REQUEST
    message = "Target URL failed SSRF safety validation."


def _resolve_request_id(request: Request) -> str | None:
    state_request_id: str | None = getattr(request.state, "request_id", None)
    if state_request_id:
        return state_request_id
    return get_log_context().get("request_id")


def _error_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    request_id: str | None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error_code": error_code,
            "message": redact_string(message),
            "request_id": request_id,
        },
    )


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle domain AppError instances with structured JSON output."""
    assert isinstance(exc, AppError)
    request_id = _resolve_request_id(request)
    logger.warning(
        "domain_error",
        extra={
            "event": "domain_error",
            "error_code": exc.error_code,
            "status_code": exc.status_code,
            "request_id": request_id,
        },
    )
    return _error_response(
        status_code=exc.status_code,
        error_code=exc.error_code,
        message=exc.message,
        request_id=request_id,
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Normalize Starlette/FastAPI HTTPException into the standard error schema."""
    assert isinstance(exc, StarletteHTTPException)
    request_id = _resolve_request_id(request)
    return _error_response(
        status_code=exc.status_code,
        error_code=f"HTTP_{exc.status_code}",
        message=str(exc.detail),
        request_id=request_id,
    )


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Normalize Pydantic/FastAPI request validation errors without leaking secrets."""
    assert isinstance(exc, RequestValidationError)
    request_id = _resolve_request_id(request)
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        error_code="VALIDATION_ERROR",
        message="Request validation failed.",
        request_id=request_id,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all handler preventing internal stack traces or secrets from leaking."""
    request_id = _resolve_request_id(request)
    logger.error(
        "unhandled_exception",
        exc_info=exc,
        extra={
            "event": "unhandled_exception",
            "request_id": request_id,
        },
    )
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_code="INTERNAL_SERVER_ERROR",
        message="An unexpected error occurred.",
        request_id=request_id,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register all domain and framework exception handlers on the FastAPI app."""
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
