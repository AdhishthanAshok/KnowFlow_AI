"""Configurable LLM provider adapters (Gemini API and deterministic Mock)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import types
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol, Union, get_args, get_origin, runtime_checkable
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import PydanticUndefined

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import (
    LLMStructuredOutputError,
    LLMTimeoutError,
    LLMUpstreamError,
    LLMValidationError,
)
from apps.api.core.logging import get_logger

logger = get_logger(__name__)

_GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_DEFAULT_GEMINI_INPUT_COST_PER_MILLION_USD = 0.30
_DEFAULT_GEMINI_OUTPUT_COST_PER_MILLION_USD = 2.50


class LLMResult(BaseModel):
    """Structured output and telemetry returned by all LLMProvider implementations."""

    model_config = ConfigDict(frozen=True)

    text: str
    parsed_json: dict[str, Any] | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    tokens_used: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0)
    model: str
    provider: str


@runtime_checkable
class LLMProvider(Protocol):
    """Protocol for text and structured-JSON LLM providers."""

    @property
    def model_name(self) -> str:
        """Return the configured model identifier."""
        ...

    @property
    def provider_name(self) -> str:
        """Return the provider identifier (e.g., 'gemini', 'mock')."""
        ...

    async def generate_text(
        self,
        *,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Generate a text completion with token, latency, and cost telemetry."""
        ...

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Generate a structured JSON completion validated against response_schema."""
        ...


def _validate_prompt(prompt: str, temperature: float, max_output_tokens: int | None) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise LLMValidationError("LLM prompt must be a non-empty string.")
    if temperature < 0.0 or temperature > 2.0:
        raise LLMValidationError("LLM temperature must be between 0.0 and 2.0.")
    if max_output_tokens is not None and max_output_tokens <= 0:
        raise LLMValidationError("max_output_tokens must be a positive integer.")
    return prompt


def _estimate_tokens(text: str) -> int:
    """Estimate token count deterministically without calling an external tokenizer."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _parse_and_validate_json(
    raw_text: str,
    response_schema: type[BaseModel] | dict[str, Any] | None,
) -> dict[str, Any]:
    """Parse JSON object from model text and validate against Pydantic schema if provided."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            cleaned = "\n".join(lines[1:-1]).strip()

    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise LLMStructuredOutputError("LLM output is not valid JSON.") from exc

    if not isinstance(parsed, dict):
        raise LLMStructuredOutputError("LLM structured output must be a JSON object.")

    if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
        try:
            validated = response_schema.model_validate(parsed)
        except ValidationError as exc:
            raise LLMStructuredOutputError(
                "LLM JSON output failed Pydantic schema validation."
            ) from exc
        return validated.model_dump(mode="json")

    return parsed


def _default_value_for_annotation(
    annotation: Any,
    *,
    metadata: Sequence[Any] = (),
) -> Any:
    """Synthesize a minimal schema-compatible value for MockLLMProvider JSON fallback."""
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin in (types.UnionType, Union):
        non_none = [arg for arg in args if arg is not type(None)]
        if non_none:
            return _default_value_for_annotation(non_none[0], metadata=metadata)
        return None

    if origin is Literal and args:
        return args[0]

    if origin in (list, Sequence):
        min_len = 0
        for item in metadata:
            item_min = getattr(item, "min_length", None)
            if isinstance(item_min, int) and item_min > min_len:
                min_len = item_min
        if min_len == 0:
            return []
        inner = args[0] if args else str
        return [_default_value_for_annotation(inner) for _ in range(min_len)]

    if origin is dict:
        return {}

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _build_default_mock_json(annotation)

    if annotation is bool:
        return False
    if annotation is int:
        return 1
    if annotation is float:
        return 1.0
    if annotation is UUID:
        return "00000000-0000-0000-0000-000000000000"
    return "mock-value"


def _build_default_mock_json(schema: type[BaseModel]) -> dict[str, Any]:
    """Build a minimal dict that satisfies a Pydantic v2 BaseModel schema."""
    payload: dict[str, Any] = {}
    for field_name, field_info in schema.model_fields.items():
        if field_info.default is not PydanticUndefined:
            payload[field_name] = field_info.default
            continue
        if field_info.default_factory is not None:
            payload[field_name] = field_info.default_factory()  # type: ignore[call-arg]
            continue
        payload[field_name] = _default_value_for_annotation(
            field_info.annotation,
            metadata=field_info.metadata,
        )
    return payload


class MockLLMProvider:
    """Deterministic $0 LLM provider for offline unit tests and CI evals."""

    def __init__(
        self,
        *,
        model_name: str = "mock-llm",
        canned_text: str | None = None,
        canned_json: dict[str, Any] | None = None,
        responses: Sequence[str] | None = None,
        response_fn: Callable[[str, str | None], str] | None = None,
    ) -> None:
        if not model_name.strip():
            raise LLMValidationError("Mock LLM model name cannot be empty.")
        self._model_name = model_name.strip()
        self._canned_text = canned_text
        self._canned_json = canned_json
        self._responses = list(responses) if responses is not None else None
        self._response_index = 0
        self._response_fn = response_fn

    @property
    def model_name(self) -> str:
        """Return configured mock model name."""
        return self._model_name

    @property
    def provider_name(self) -> str:
        """Return provider identifier."""
        return "mock"

    def _next_text(
        self,
        prompt: str,
        system_prompt: str | None,
        *,
        is_json: bool,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
    ) -> str:
        if self._response_fn is not None:
            return self._response_fn(prompt, system_prompt)
        if self._responses is not None and len(self._responses) > 0:
            item = self._responses[self._response_index % len(self._responses)]
            self._response_index += 1
            return item
        if is_json and self._canned_json is not None:
            return json.dumps(self._canned_json, sort_keys=True)
        if self._canned_text is not None:
            return self._canned_text

        digest = hashlib.sha256(f"{system_prompt or ''}|{prompt}".encode()).hexdigest()[:12]
        if is_json:
            if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
                return json.dumps(_build_default_mock_json(response_schema))
            return json.dumps({"status": "ok", "mock_digest": digest})
        return f"mock-response:{digest}"

    async def generate_text(
        self,
        *,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Return deterministic text completion at $0 cost."""
        _validate_prompt(prompt, temperature, max_output_tokens)
        started = time.perf_counter()
        text = self._next_text(prompt, system_prompt, is_json=False)
        input_tokens = _estimate_tokens(f"{system_prompt or ''}\n{prompt}".strip())
        output_tokens = _estimate_tokens(text)
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))

        logger.info(
            "llm_request_completed",
            extra={
                "event": "llm_request_completed",
                "provider": "mock",
                "model": self._model_name,
                "tokens_used": input_tokens + output_tokens,
                "latency_ms": latency_ms,
                "estimated_cost_usd": 0.0,
            },
        )
        return LLMResult(
            text=text,
            parsed_json=None,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tokens_used=input_tokens + output_tokens,
            latency_ms=latency_ms,
            estimated_cost_usd=0.0,
            model=self._model_name,
            provider="mock",
        )

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Return deterministic structured JSON completion validated against response_schema."""
        _validate_prompt(prompt, temperature, max_output_tokens)
        started = time.perf_counter()
        raw_text = self._next_text(
            prompt,
            system_prompt,
            is_json=True,
            response_schema=response_schema,
        )
        parsed = _parse_and_validate_json(raw_text, response_schema)
        input_tokens = _estimate_tokens(f"{system_prompt or ''}\n{prompt}".strip())
        output_tokens = _estimate_tokens(raw_text)
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))

        logger.info(
            "llm_request_completed",
            extra={
                "event": "llm_request_completed",
                "provider": "mock",
                "model": self._model_name,
                "tokens_used": input_tokens + output_tokens,
                "latency_ms": latency_ms,
                "estimated_cost_usd": 0.0,
            },
        )
        return LLMResult(
            text=raw_text,
            parsed_json=parsed,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tokens_used=input_tokens + output_tokens,
            latency_ms=latency_ms,
            estimated_cost_usd=0.0,
            model=self._model_name,
            provider="mock",
        )


class GeminiLLMProvider:
    """Gemini generateContent REST API provider with bounded exponential backoff retries."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-2.5-flash",
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0,
        input_cost_per_million_tokens_usd: float = _DEFAULT_GEMINI_INPUT_COST_PER_MILLION_USD,
        output_cost_per_million_tokens_usd: float = _DEFAULT_GEMINI_OUTPUT_COST_PER_MILLION_USD,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise LLMValidationError("GEMINI_API_KEY must be configured for Gemini LLM provider.")
        if not model.strip():
            raise LLMValidationError("Gemini model name cannot be empty.")
        if timeout_seconds <= 0:
            raise LLMValidationError("LLM request timeout must be positive.")
        if max_retries < 0:
            raise LLMValidationError("max_retries cannot be negative.")

        self._api_key = api_key.strip()
        self._model = model.strip()
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._base_backoff_seconds = base_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._input_cost_per_million = input_cost_per_million_tokens_usd
        self._output_cost_per_million = output_cost_per_million_tokens_usd
        self._http_client = http_client
        self._sleep_fn = sleep_fn

    @property
    def model_name(self) -> str:
        """Return configured Gemini model identifier."""
        return self._model

    @property
    def provider_name(self) -> str:
        """Return provider identifier."""
        return "gemini"

    def _endpoint_url(self) -> str:
        model_path = self._model if self._model.startswith("models/") else f"models/{self._model}"
        return f"{_GEMINI_API_BASE_URL}/{model_path}:generateContent"

    def _backoff_delay(self, attempt: int) -> float:
        return float(min(self._max_backoff_seconds, self._base_backoff_seconds * (2**attempt)))

    def _estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        cost = (input_tokens / 1_000_000) * self._input_cost_per_million + (
            output_tokens / 1_000_000
        ) * self._output_cost_per_million
        return round(cost, 8)

    @staticmethod
    def _build_payload(
        *,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_output_tokens: int | None,
        json_mode: bool,
        response_schema: type[BaseModel] | dict[str, Any] | None,
    ) -> dict[str, Any]:
        generation_config: dict[str, Any] = {"temperature": temperature}
        if max_output_tokens is not None:
            generation_config["maxOutputTokens"] = max_output_tokens
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
            if isinstance(response_schema, dict):
                generation_config["responseJsonSchema"] = response_schema

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        if system_prompt is not None and system_prompt.strip():
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        return payload

    async def _post_generate(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
    ) -> httpx.Response:
        return await client.post(
            self._endpoint_url(),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
            json=payload,
            timeout=self._timeout_seconds,
        )

    async def _execute_with_retries(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        total_attempts = self._max_retries + 1
        last_timeout: httpx.TimeoutException | None = None

        for attempt in range(total_attempts):
            try:
                response = await self._post_generate(client, payload)
            except httpx.TimeoutException as exc:
                last_timeout = exc
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "llm_retry_scheduled",
                        extra={
                            "event": "llm_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "attempt": attempt + 1,
                            "reason": "timeout",
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise LLMTimeoutError("Gemini LLM request timed out.") from exc
            except httpx.TransportError as exc:
                last_timeout = None
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "llm_retry_scheduled",
                        extra={
                            "event": "llm_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "attempt": attempt + 1,
                            "reason": "transport_error",
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise LLMUpstreamError(
                    "Gemini LLM request failed due to transport error."
                ) from exc

            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise LLMUpstreamError("Gemini LLM response contained invalid JSON.") from exc
                if not isinstance(data, dict):
                    raise LLMUpstreamError("Gemini LLM response must be a JSON object.")
                return data

            if response.status_code in _RETRYABLE_STATUS_CODES:
                last_timeout = None
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "llm_retry_scheduled",
                        extra={
                            "event": "llm_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "attempt": attempt + 1,
                            "status_code": response.status_code,
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise LLMUpstreamError(
                    f"Gemini LLM request failed after retries with status {response.status_code}."
                )

            raise LLMUpstreamError(
                f"Gemini LLM request rejected with status {response.status_code}."
            )

        if last_timeout is not None:
            raise LLMTimeoutError("Gemini LLM request timed out.") from last_timeout
        raise LLMUpstreamError("Gemini LLM request failed.")

    @staticmethod
    def _extract_text_and_usage(
        data: dict[str, Any],
        prompt: str,
        system_prompt: str | None,
    ) -> tuple[str, int, int, int]:
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or len(candidates) == 0:
            raise LLMUpstreamError("Gemini LLM response missing 'candidates'.")

        first = candidates[0]
        if not isinstance(first, dict):
            raise LLMUpstreamError("Gemini LLM candidate entry must be an object.")
        content = first.get("content")
        if not isinstance(content, dict) or not isinstance(content.get("parts"), list):
            raise LLMUpstreamError("Gemini LLM candidate missing 'content.parts'.")

        text_parts: list[str] = []
        for part in content["parts"]:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_parts.append(part["text"])
        if not text_parts:
            raise LLMUpstreamError("Gemini LLM candidate contained no text parts.")
        text = "".join(text_parts)

        usage = data.get("usageMetadata")
        if isinstance(usage, dict):
            raw_in = usage.get("promptTokenCount")
            raw_out = usage.get("candidatesTokenCount")
            raw_total = usage.get("totalTokenCount")
            input_tokens = (
                max(0, int(raw_in))
                if isinstance(raw_in, int)
                else _estimate_tokens(f"{system_prompt or ''}\n{prompt}".strip())
            )
            output_tokens = (
                max(0, int(raw_out)) if isinstance(raw_out, int) else _estimate_tokens(text)
            )
            tokens_used = (
                max(0, int(raw_total))
                if isinstance(raw_total, int)
                else input_tokens + output_tokens
            )
        else:
            input_tokens = _estimate_tokens(f"{system_prompt or ''}\n{prompt}".strip())
            output_tokens = _estimate_tokens(text)
            tokens_used = input_tokens + output_tokens

        return text, input_tokens, output_tokens, tokens_used

    async def _generate(
        self,
        *,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_output_tokens: int | None,
        json_mode: bool,
        response_schema: type[BaseModel] | dict[str, Any] | None,
    ) -> LLMResult:
        _validate_prompt(prompt, temperature, max_output_tokens)
        payload = self._build_payload(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            json_mode=json_mode,
            response_schema=response_schema,
        )
        started = time.perf_counter()

        if self._http_client is not None:
            data = await self._execute_with_retries(self._http_client, payload)
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                data = await self._execute_with_retries(client, payload)

        text, input_tokens, output_tokens, tokens_used = self._extract_text_and_usage(
            data, prompt, system_prompt
        )
        parsed_json = _parse_and_validate_json(text, response_schema) if json_mode else None
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        estimated_cost_usd = self._estimate_cost(input_tokens, output_tokens)

        logger.info(
            "llm_request_completed",
            extra={
                "event": "llm_request_completed",
                "provider": "gemini",
                "model": self._model,
                "tokens_used": tokens_used,
                "latency_ms": latency_ms,
                "estimated_cost_usd": estimated_cost_usd,
            },
        )
        return LLMResult(
            text=text,
            parsed_json=parsed_json,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            estimated_cost_usd=estimated_cost_usd,
            model=self._model,
            provider="gemini",
        )

    async def generate_text(
        self,
        *,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Generate a text completion via Gemini REST API with bounded retries."""
        return await self._generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            json_mode=False,
            response_schema=None,
        )

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Generate a structured JSON completion via Gemini REST API with bounded retries."""
        return await self._generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            json_mode=True,
            response_schema=response_schema,
        )


def get_llm_provider(
    settings: Settings | None = None,
    *,
    prefer_gemini: bool = True,
) -> LLMProvider:
    """Instantiate the configured LLMProvider from application settings.

    When ``LLM_PROVIDER == 'mock'`` and a non-empty ``GEMINI_API_KEY`` is
    configured, routes to ``GeminiLLMProvider`` unless ``prefer_gemini=False``
    is passed for offline unit tests.
    """
    cfg = settings or get_settings()
    gemini_key = cfg.GEMINI_API_KEY.get_secret_value().strip()
    if cfg.LLM_PROVIDER == "gemini" or (
        prefer_gemini and cfg.LLM_PROVIDER == "mock" and bool(gemini_key)
    ):
        return GeminiLLMProvider(
            api_key=gemini_key,
            model=cfg.GEMINI_MODEL,
            timeout_seconds=float(cfg.LLM_REQUEST_TIMEOUT_SECONDS),
        )
    if cfg.LLM_PROVIDER == "mock":
        return MockLLMProvider(model_name="mock-llm")
    raise LLMValidationError(f"Unsupported LLM_PROVIDER configuration: {cfg.LLM_PROVIDER}")
