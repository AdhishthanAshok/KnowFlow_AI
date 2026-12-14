"""Configurable embedding provider adapters (local sentence-transformers and Gemini API)."""

from __future__ import annotations

import asyncio
import hashlib
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import (
    EmbeddingDimensionMismatchError,
    EmbeddingTimeoutError,
    EmbeddingUpstreamError,
    EmbeddingValidationError,
)
from apps.api.core.logging import get_logger

logger = get_logger(__name__)

_GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_DEFAULT_GEMINI_COST_PER_MILLION_TOKENS_USD = 0.15


class EmbeddingResult(BaseModel):
    """Structured output returned by all EmbeddingProvider implementations."""

    model_config = ConfigDict(frozen=True)

    vectors: list[list[float]]
    dimension: int = Field(gt=0)
    tokens_used: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0)
    model: str
    provider: str


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol for text embedding providers."""

    @property
    def dimension(self) -> int:
        """Return the configured output vector dimension."""
        ...

    @property
    def model_name(self) -> str:
        """Return the configured embedding model identifier."""
        ...

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        """Generate normalized embedding vectors and telemetry for a batch of texts."""
        ...

    async def embed_query(self, text: str) -> EmbeddingResult:
        """Generate a normalized embedding vector and telemetry for a single query."""
        ...


@runtime_checkable
class LocalEncoderProtocol(Protocol):
    """Minimal protocol matching sentence_transformers.SentenceTransformer.encode."""

    def encode(
        self,
        sentences: list[str],
        *,
        normalize_embeddings: bool = True,
    ) -> Any:
        """Encode input sentences into dense vectors."""
        ...


def _validate_texts(texts: Sequence[str]) -> list[str]:
    """Validate that input texts are non-empty and contain no blank-only entries."""
    if len(texts) == 0:
        raise EmbeddingValidationError("Embedding input texts list cannot be empty.")

    validated: list[str] = []
    for item in texts:
        if not isinstance(item, str) or not item.strip():
            raise EmbeddingValidationError(
                "Embedding input text entries must be non-empty strings."
            )
        validated.append(item)
    return validated


def _estimate_tokens(texts: Sequence[str]) -> int:
    """Estimate token count deterministically without calling an external tokenizer."""
    return sum(max(1, (len(text) + 3) // 4) for text in texts)


def _l2_normalize(vector: Sequence[float]) -> list[float]:
    """Return an L2-normalized float list (preserving zero vectors safely)."""
    floats = [float(x) for x in vector]
    norm = math.sqrt(sum(x * x for x in floats))
    if norm == 0.0:
        return floats
    return [x / norm for x in floats]


def _validate_and_normalize_vectors(
    raw_vectors: Sequence[Sequence[float]],
    *,
    expected_count: int,
    expected_dimension: int,
) -> list[list[float]]:
    """Verify batch size and vector dimensions, then L2-normalize every vector."""
    if len(raw_vectors) != expected_count:
        raise EmbeddingUpstreamError(
            f"Expected {expected_count} embedding vectors, got {len(raw_vectors)}."
        )

    normalized: list[list[float]] = []
    for vector in raw_vectors:
        if len(vector) != expected_dimension:
            raise EmbeddingDimensionMismatchError(
                f"Expected embedding dimension {expected_dimension}, got {len(vector)}."
            )
        normalized.append(_l2_normalize(vector))
    return normalized


def _deterministic_hash_vector(text: str, dimension: int) -> list[float]:
    """Generate a deterministic, unit-norm pseudo-embedding for offline fallback/tests."""
    values: list[float] = []
    counter = 0
    while len(values) < dimension:
        digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
        for idx in range(0, len(digest), 4):
            if len(values) >= dimension:
                break
            chunk = int.from_bytes(digest[idx : idx + 4], "big", signed=False)
            values.append((chunk / 2_147_483_647.5) - 1.0)
        counter += 1
    return _l2_normalize(values)


class LocalEmbeddingProvider:
    """$0 local embedding provider backed by sentence-transformers or deterministic fallback."""

    def __init__(
        self,
        *,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        dimension: int = 384,
        encoder: LocalEncoderProtocol | None = None,
        deterministic_fallback: bool = True,
    ) -> None:
        if dimension <= 0:
            raise EmbeddingValidationError("Embedding dimension must be positive.")
        if not model_name.strip():
            raise EmbeddingValidationError("Local embedding model name cannot be empty.")

        self._model_name = model_name
        self._dimension = dimension
        self._encoder = encoder
        self._deterministic_fallback = deterministic_fallback
        self._fallback_warned = False

    @property
    def dimension(self) -> int:
        """Return configured vector dimension."""
        return self._dimension

    @property
    def model_name(self) -> str:
        """Return configured local model identifier."""
        return self._model_name

    def _resolve_encoder(self) -> LocalEncoderProtocol | None:
        if self._encoder is not None:
            return self._encoder

        try:
            from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]
        except ImportError as exc:
            if not self._deterministic_fallback:
                raise EmbeddingUpstreamError(
                    "sentence-transformers is not installed and deterministic fallback is disabled."
                ) from exc
            if not self._fallback_warned:
                logger.warning(
                    "local_embedding_fallback_active",
                    extra={
                        "event": "local_embedding_fallback_active",
                        "provider": "local",
                        "model": self._model_name,
                    },
                )
                self._fallback_warned = True
            return None

        self._encoder = SentenceTransformer(self._model_name)
        return self._encoder

    def _encode_sync(self, texts: list[str]) -> list[list[float]]:
        encoder = self._resolve_encoder()
        if encoder is None:
            return [_deterministic_hash_vector(text, self._dimension) for text in texts]

        raw = encoder.encode(texts, normalize_embeddings=True)
        return [[float(val) for val in row] for row in raw]

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        """Embed a batch of texts locally at $0 cost."""
        validated = _validate_texts(texts)
        started = time.perf_counter()
        raw_vectors = await asyncio.to_thread(self._encode_sync, validated)
        vectors = _validate_and_normalize_vectors(
            raw_vectors,
            expected_count=len(validated),
            expected_dimension=self._dimension,
        )
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        tokens_used = _estimate_tokens(validated)

        logger.info(
            "embedding_request_completed",
            extra={
                "event": "embedding_request_completed",
                "provider": "local",
                "model": self._model_name,
                "batch_size": len(validated),
                "tokens_used": tokens_used,
                "latency_ms": latency_ms,
            },
        )
        return EmbeddingResult(
            vectors=vectors,
            dimension=self._dimension,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            estimated_cost_usd=0.0,
            model=self._model_name,
            provider="local",
        )

    async def embed_query(self, text: str) -> EmbeddingResult:
        """Embed a single query string locally."""
        return await self.embed_texts([text])


class GeminiEmbeddingProvider:
    """Gemini Embeddings REST API provider with bounded exponential backoff retries."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "text-embedding-004",
        dimension: int = 384,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0,
        cost_per_million_tokens_usd: float = _DEFAULT_GEMINI_COST_PER_MILLION_TOKENS_USD,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise EmbeddingValidationError("GEMINI_API_KEY must be configured for Gemini provider.")
        if dimension <= 0:
            raise EmbeddingValidationError("Embedding dimension must be positive.")
        if not model.strip():
            raise EmbeddingValidationError("Gemini embedding model name cannot be empty.")
        if timeout_seconds <= 0:
            raise EmbeddingValidationError("Embedding request timeout must be positive.")
        if max_retries < 0:
            raise EmbeddingValidationError("max_retries cannot be negative.")

        self._api_key = api_key.strip()
        self._model = model.strip()
        self._dimension = dimension
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._base_backoff_seconds = base_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._cost_per_million_tokens_usd = cost_per_million_tokens_usd
        self._http_client = http_client
        self._sleep_fn = sleep_fn

    @property
    def dimension(self) -> int:
        """Return configured vector dimension."""
        return self._dimension

    @property
    def model_name(self) -> str:
        """Return configured Gemini embedding model identifier."""
        return self._model

    def _endpoint_url(self) -> str:
        model_path = self._model if self._model.startswith("models/") else f"models/{self._model}"
        return f"{_GEMINI_API_BASE_URL}/{model_path}:batchEmbedContents"

    def _build_payload(self, texts: list[str]) -> dict[str, Any]:
        model_path = self._model if self._model.startswith("models/") else f"models/{self._model}"
        return {
            "requests": [
                {
                    "model": model_path,
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": self._dimension,
                }
                for text in texts
            ]
        }

    def _backoff_delay(self, attempt: int) -> float:
        return float(min(self._max_backoff_seconds, self._base_backoff_seconds * (2**attempt)))

    def _estimate_cost(self, tokens_used: int) -> float:
        return round((tokens_used / 1_000_000) * self._cost_per_million_tokens_usd, 8)

    async def _post_batch(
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
        batch_size: int,
    ) -> dict[str, Any]:
        total_attempts = self._max_retries + 1
        last_timeout: httpx.TimeoutException | None = None

        for attempt in range(total_attempts):
            try:
                response = await self._post_batch(client, payload)
            except httpx.TimeoutException as exc:
                last_timeout = exc
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "embedding_retry_scheduled",
                        extra={
                            "event": "embedding_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "batch_size": batch_size,
                            "attempt": attempt + 1,
                            "reason": "timeout",
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise EmbeddingTimeoutError("Gemini embedding request timed out.") from exc
            except httpx.TransportError as exc:
                last_timeout = None
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "embedding_retry_scheduled",
                        extra={
                            "event": "embedding_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "batch_size": batch_size,
                            "attempt": attempt + 1,
                            "reason": "transport_error",
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise EmbeddingUpstreamError(
                    "Gemini embedding request failed due to transport error."
                ) from exc

            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise EmbeddingUpstreamError(
                        "Gemini embedding response contained invalid JSON."
                    ) from exc
                if not isinstance(data, dict):
                    raise EmbeddingUpstreamError(
                        "Gemini embedding response must be a JSON object."
                    )
                return data

            if response.status_code in _RETRYABLE_STATUS_CODES:
                last_timeout = None
                if attempt < self._max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "embedding_retry_scheduled",
                        extra={
                            "event": "embedding_retry_scheduled",
                            "provider": "gemini",
                            "model": self._model,
                            "batch_size": batch_size,
                            "attempt": attempt + 1,
                            "status_code": response.status_code,
                            "delay_seconds": delay,
                        },
                    )
                    await self._sleep_fn(delay)
                    continue
                raise EmbeddingUpstreamError(
                    f"Gemini embedding request failed after retries with status "
                    f"{response.status_code}."
                )

            raise EmbeddingUpstreamError(
                f"Gemini embedding request rejected with status {response.status_code}."
            )

        if last_timeout is not None:
            raise EmbeddingTimeoutError("Gemini embedding request timed out.") from last_timeout
        raise EmbeddingUpstreamError("Gemini embedding request failed.")

    def _parse_response(
        self,
        data: dict[str, Any],
        validated_texts: list[str],
    ) -> tuple[list[list[float]], int]:
        raw_embeddings = data.get("embeddings")
        if not isinstance(raw_embeddings, list):
            raise EmbeddingUpstreamError("Gemini embedding response missing 'embeddings' list.")

        raw_vectors: list[list[float]] = []
        for item in raw_embeddings:
            if not isinstance(item, dict) or not isinstance(item.get("values"), list):
                raise EmbeddingUpstreamError(
                    "Gemini embedding item missing 'values' vector."
                )
            raw_vectors.append([float(val) for val in item["values"]])

        vectors = _validate_and_normalize_vectors(
            raw_vectors,
            expected_count=len(validated_texts),
            expected_dimension=self._dimension,
        )

        usage_meta = data.get("usageMetadata")
        if isinstance(usage_meta, dict) and isinstance(usage_meta.get("totalTokenCount"), int):
            tokens_used = max(0, int(usage_meta["totalTokenCount"]))
        else:
            tokens_used = _estimate_tokens(validated_texts)

        return vectors, tokens_used

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        """Embed a batch of texts via Gemini REST API with bounded retries and telemetry."""
        validated = _validate_texts(texts)
        payload = self._build_payload(validated)
        started = time.perf_counter()

        if self._http_client is not None:
            data = await self._execute_with_retries(self._http_client, payload, len(validated))
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                data = await self._execute_with_retries(client, payload, len(validated))

        vectors, tokens_used = self._parse_response(data, validated)
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        estimated_cost_usd = self._estimate_cost(tokens_used)

        logger.info(
            "embedding_request_completed",
            extra={
                "event": "embedding_request_completed",
                "provider": "gemini",
                "model": self._model,
                "batch_size": len(validated),
                "tokens_used": tokens_used,
                "latency_ms": latency_ms,
                "estimated_cost_usd": estimated_cost_usd,
            },
        )
        return EmbeddingResult(
            vectors=vectors,
            dimension=self._dimension,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            estimated_cost_usd=estimated_cost_usd,
            model=self._model,
            provider="gemini",
        )

    async def embed_query(self, text: str) -> EmbeddingResult:
        """Embed a single query string via Gemini REST API."""
        return await self.embed_texts([text])


def get_embedding_provider(
    settings: Settings | None = None,
    *,
    prefer_gemini: bool = True,
) -> EmbeddingProvider:
    """Instantiate the configured EmbeddingProvider from application settings.

    When ``EMBEDDING_PROVIDER == 'local'`` and a non-empty ``GEMINI_API_KEY`` is
    configured, routes to ``GeminiEmbeddingProvider`` (using ``EMBEDDING_DIMENSION``
    so vectors match ``document_chunks``) unless ``prefer_gemini=False`` is passed
    for offline unit tests.
    """
    cfg = settings or get_settings()
    gemini_key = cfg.GEMINI_API_KEY.get_secret_value().strip()
    if cfg.EMBEDDING_PROVIDER == "gemini" or (
        prefer_gemini and cfg.EMBEDDING_PROVIDER == "local" and bool(gemini_key)
    ):
        return GeminiEmbeddingProvider(
            api_key=gemini_key,
            model=cfg.GEMINI_EMBEDDING_MODEL,
            dimension=cfg.EMBEDDING_DIMENSION,
            timeout_seconds=float(cfg.LLM_REQUEST_TIMEOUT_SECONDS),
        )
    if cfg.EMBEDDING_PROVIDER == "local":
        return LocalEmbeddingProvider(
            model_name=cfg.LOCAL_EMBEDDING_MODEL,
            dimension=cfg.EMBEDDING_DIMENSION,
            deterministic_fallback=(cfg.APP_ENV != "production"),
        )
    raise EmbeddingValidationError(
        f"Unsupported EMBEDDING_PROVIDER configuration: {cfg.EMBEDDING_PROVIDER}"
    )
