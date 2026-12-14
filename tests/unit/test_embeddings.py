"""Unit tests for LocalEmbeddingProvider, GeminiEmbeddingProvider, and factory."""

from __future__ import annotations

import logging
import math

import httpx
import pytest

from apps.api.adapters.embeddings import (
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbeddingProvider,
    LocalEmbeddingProvider,
    get_embedding_provider,
)
from apps.api.core.config import Settings
from apps.api.core.exceptions import (
    EmbeddingDimensionMismatchError,
    EmbeddingTimeoutError,
    EmbeddingUpstreamError,
    EmbeddingValidationError,
)


class FakeLocalEncoder:
    """Deterministic fake SentenceTransformer encoder for unit tests."""

    def __init__(self, dimension: int = 384) -> None:
        self._dimension = dimension
        self.calls: list[list[str]] = []

    def encode(
        self,
        sentences: list[str],
        *,
        normalize_embeddings: bool = True,
    ) -> list[list[float]]:
        _ = normalize_embeddings
        self.calls.append(sentences)
        return [
            [float(idx + 1) if pos == 0 else 0.5 for pos in range(self._dimension)]
            for idx, _ in enumerate(sentences)
        ]


async def test_local_embedding_provider_dimension_batch_and_telemetry() -> None:
    provider = LocalEmbeddingProvider(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        dimension=384,
    )
    assert isinstance(provider, EmbeddingProvider)
    assert provider.dimension == 384

    texts = ["KnowFlow multi-tenant isolation", "Policy compliance triage"]
    batch_result = await provider.embed_texts(texts)
    single_result = await provider.embed_query(texts[0])

    assert isinstance(batch_result, EmbeddingResult)
    assert batch_result.provider == "local"
    assert batch_result.model == "sentence-transformers/all-MiniLM-L6-v2"
    assert batch_result.dimension == 384
    assert len(batch_result.vectors) == 2
    assert all(len(vec) == 384 for vec in batch_result.vectors)

    for vec in batch_result.vectors:
        norm = math.sqrt(sum(x * x for x in vec))
        assert math.isclose(norm, 1.0, rel_tol=1e-5)

    assert batch_result.vectors[0] == single_result.vectors[0]
    assert batch_result.vectors[0] != batch_result.vectors[1]
    assert batch_result.tokens_used > 0
    assert batch_result.latency_ms >= 0
    assert batch_result.estimated_cost_usd == 0.0


async def test_local_embedding_provider_with_custom_encoder_and_mismatch() -> None:
    fake_encoder = FakeLocalEncoder(dimension=384)
    provider = LocalEmbeddingProvider(dimension=384, encoder=fake_encoder)

    result = await provider.embed_texts(["alpha", "beta"])
    assert len(result.vectors) == 2
    assert fake_encoder.calls == [["alpha", "beta"]]
    assert math.isclose(math.sqrt(sum(x * x for x in result.vectors[0])), 1.0, rel_tol=1e-5)

    bad_provider = LocalEmbeddingProvider(dimension=384, encoder=FakeLocalEncoder(dimension=128))
    with pytest.raises(EmbeddingDimensionMismatchError):
        await bad_provider.embed_texts(["alpha"])


@pytest.mark.parametrize(
    "bad_inputs",
    [
        [],
        [""],
        ["   "],
        ["valid text", "  \t\n  "],
    ],
)
async def test_embedding_providers_reject_empty_or_blank_inputs(bad_inputs: list[str]) -> None:
    local_provider = LocalEmbeddingProvider()
    with pytest.raises(EmbeddingValidationError):
        await local_provider.embed_texts(bad_inputs)

    gemini_provider = GeminiEmbeddingProvider(api_key="test-key-not-real")
    with pytest.raises(EmbeddingValidationError):
        await gemini_provider.embed_texts(bad_inputs)


async def test_gemini_embedding_provider_success_and_telemetry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": [3.0, 4.0, 0.0, 0.0]},
                    {"values": [0.0, 0.0, 5.0, 12.0]},
                ],
                "usageMetadata": {"totalTokenCount": 42},
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiEmbeddingProvider(
            api_key="secret-gemini-test-key",
            model="text-embedding-004",
            dimension=4,
            cost_per_million_tokens_usd=0.15,
            http_client=client,
        )
        with caplog.at_level(logging.INFO):
            result = await provider.embed_texts(["sensitive tenant text", "second chunk"])

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.headers["x-goog-api-key"] == "secret-gemini-test-key"
    assert req.url.path.endswith("/v1beta/models/text-embedding-004:batchEmbedContents")

    assert result.provider == "gemini"
    assert result.model == "text-embedding-004"
    assert result.dimension == 4
    assert result.tokens_used == 42
    assert result.latency_ms >= 0
    assert math.isclose(result.estimated_cost_usd, round((42 / 1_000_000) * 0.15, 8))
    assert math.isclose(result.vectors[0][0], 0.6, rel_tol=1e-6)
    assert math.isclose(result.vectors[0][1], 0.8, rel_tol=1e-6)

    log_blob = " ".join(record.getMessage() for record in caplog.records)
    assert "secret-gemini-test-key" not in log_blob
    assert "sensitive tenant text" not in log_blob


async def test_gemini_embedding_provider_retries_on_429_and_503_with_backoff() -> None:
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        _ = request
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})
        if attempts == 2:
            return httpx.Response(503, json={"error": {"message": "Service unavailable"}})
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [1.0, 0.0, 0.0, 0.0]}]},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiEmbeddingProvider(
            api_key="test-key",
            dimension=4,
            max_retries=3,
            base_backoff_seconds=0.5,
            max_backoff_seconds=4.0,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        result = await provider.embed_query("retry query")

    assert attempts == 3
    assert recorded_delays == [0.5, 1.0]
    assert result.tokens_used > 0
    assert result.estimated_cost_usd > 0.0
    assert len(result.vectors) == 1


async def test_gemini_embedding_provider_retries_timeout_and_fails_after_max() -> None:
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("Timed out", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiEmbeddingProvider(
            api_key="test-key",
            dimension=4,
            max_retries=2,
            base_backoff_seconds=0.25,
            max_backoff_seconds=2.0,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        with pytest.raises(EmbeddingTimeoutError):
            await provider.embed_texts(["hello"])

    assert attempts == 3
    assert recorded_delays == [0.25, 0.5]


async def test_gemini_embedding_provider_fails_after_max_429_retries() -> None:
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        _ = request
        attempts += 1
        return httpx.Response(429, json={"error": {"message": "Rate limit"}})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiEmbeddingProvider(
            api_key="test-key",
            dimension=4,
            max_retries=2,
            base_backoff_seconds=0.5,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        with pytest.raises(EmbeddingUpstreamError):
            await provider.embed_texts(["hello"])

    assert attempts == 3
    assert recorded_delays == [0.5, 1.0]


async def test_gemini_embedding_provider_does_not_retry_client_400_and_checks_dimension() -> None:
    attempts = 0

    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        _ = request
        attempts += 1
        return httpx.Response(400, json={"error": {"message": "Bad request"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler)) as client:
        provider = GeminiEmbeddingProvider(
            api_key="test-key",
            dimension=4,
            max_retries=3,
            http_client=client,
        )
        with pytest.raises(EmbeddingUpstreamError):
            await provider.embed_texts(["hello"])
    assert attempts == 1

    def wrong_dim_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [1.0, 2.0]}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(wrong_dim_handler)) as client:
        provider = GeminiEmbeddingProvider(
            api_key="test-key",
            dimension=4,
            http_client=client,
        )
        with pytest.raises(EmbeddingDimensionMismatchError):
            await provider.embed_texts(["hello"])


def test_get_embedding_provider_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local")
    monkeypatch.setenv("EMBEDDING_DIMENSION", "384")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    local_settings = Settings()
    local_provider = get_embedding_provider(local_settings)
    assert isinstance(local_provider, LocalEmbeddingProvider)
    assert local_provider.dimension == 384

    # When GEMINI_API_KEY is set in local mode, prefer GeminiEmbeddingProvider with matching 384 dim
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-key")
    local_with_key_settings = Settings()
    routed_provider = get_embedding_provider(local_with_key_settings)
    assert isinstance(routed_provider, GeminiEmbeddingProvider)
    assert routed_provider.dimension == 384

    # Offline override keeps LocalEmbeddingProvider even when GEMINI_API_KEY is present
    forced_local_provider = get_embedding_provider(local_with_key_settings, prefer_gemini=False)
    assert isinstance(forced_local_provider, LocalEmbeddingProvider)
    assert forced_local_provider.dimension == 384

    monkeypatch.setenv("EMBEDDING_PROVIDER", "gemini")
    gemini_settings = Settings()
    gemini_provider = get_embedding_provider(gemini_settings)
    assert isinstance(gemini_provider, GeminiEmbeddingProvider)
    assert gemini_provider.dimension == 384

    monkeypatch.setenv("GEMINI_API_KEY", "")
    missing_key_settings = Settings()
    with pytest.raises(EmbeddingValidationError):
        get_embedding_provider(missing_key_settings)
