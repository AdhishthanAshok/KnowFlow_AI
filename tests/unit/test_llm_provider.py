"""Unit tests for MockLLMProvider, GeminiLLMProvider, and get_llm_provider factory."""

from __future__ import annotations

import logging
import math

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from apps.api.adapters.llm import (
    GeminiLLMProvider,
    LLMProvider,
    LLMResult,
    MockLLMProvider,
    get_llm_provider,
)
from apps.api.core.config import Settings
from apps.api.core.exceptions import (
    LLMStructuredOutputError,
    LLMTimeoutError,
    LLMUpstreamError,
    LLMValidationError,
)


class _SampleReport(BaseModel):
    status: str
    score: int


async def test_mock_llm_provider_deterministic_output_and_telemetry() -> None:
    provider = MockLLMProvider(canned_text="Deterministic answer.")
    assert isinstance(provider, LLMProvider)
    assert provider.provider_name == "mock"
    assert provider.model_name == "mock-llm"

    res1 = await provider.generate_text(prompt="What is our retention policy?")
    res2 = await provider.generate_text(prompt="What is our retention policy?")

    assert isinstance(res1, LLMResult)
    assert res1.text == "Deterministic answer."
    assert res1.text == res2.text
    assert res1.parsed_json is None
    assert res1.tokens_used > 0
    assert res1.latency_ms >= 0
    assert res1.estimated_cost_usd == 0.0
    assert res1.provider == "mock"
    assert res1.model == "mock-llm"


async def test_mock_llm_provider_structured_json_and_validation() -> None:
    provider = MockLLMProvider(canned_json={"status": "PASS", "score": 95})
    result = await provider.generate_json(
        prompt="Evaluate policy",
        response_schema=_SampleReport,
    )
    assert result.parsed_json == {"status": "PASS", "score": 95}
    assert result.estimated_cost_usd == 0.0

    bad_provider = MockLLMProvider(canned_text="not-json")
    with pytest.raises(LLMStructuredOutputError):
        await bad_provider.generate_json(prompt="Evaluate policy", response_schema=_SampleReport)

    # Default MockLLMProvider without canned responses synthesizes schema-compatible JSON
    from apps.api.schemas.workflows import ClaimsList, ComplianceReport

    default_provider = MockLLMProvider()
    claims_res = await default_provider.generate_json(
        prompt="Extract claims",
        response_schema=ClaimsList,
    )
    assert claims_res.parsed_json is not None
    assert ClaimsList.model_validate(claims_res.parsed_json).claims

    report_res = await default_provider.generate_json(
        prompt="Evaluate compliance",
        response_schema=ComplianceReport,
    )
    assert report_res.parsed_json is not None
    assert ComplianceReport.model_validate(report_res.parsed_json).status == "PASS"


@pytest.mark.parametrize("bad_prompt", ["", "   ", "\t\n"])
async def test_llm_providers_reject_blank_prompts(bad_prompt: str) -> None:
    mock_provider = MockLLMProvider()
    with pytest.raises(LLMValidationError):
        await mock_provider.generate_text(prompt=bad_prompt)

    gemini_provider = GeminiLLMProvider(api_key="test-key-not-real")
    with pytest.raises(LLMValidationError):
        await gemini_provider.generate_text(prompt=bad_prompt)


async def test_gemini_llm_provider_success_telemetry_and_no_secret_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"status": "PASS", "score": 100}'}],
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 120,
                    "candidatesTokenCount": 30,
                    "totalTokenCount": 150,
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiLLMProvider(
            api_key="super-secret-gemini-key",
            model="gemini-2.5-flash",
            input_cost_per_million_tokens_usd=0.30,
            output_cost_per_million_tokens_usd=2.50,
            http_client=client,
        )
        with caplog.at_level(logging.INFO):
            result = await provider.generate_json(
                prompt="sensitive tenant prompt payload",
                system_prompt="sensitive system prompt",
                response_schema=_SampleReport,
            )

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.headers["x-goog-api-key"] == "super-secret-gemini-key"
    assert req.url.path.endswith("/v1beta/models/gemini-2.5-flash:generateContent")

    assert result.provider == "gemini"
    assert result.model == "gemini-2.5-flash"
    assert result.parsed_json == {"status": "PASS", "score": 100}
    assert result.input_tokens == 120
    assert result.output_tokens == 30
    assert result.tokens_used == 150
    assert result.latency_ms >= 0

    expected_cost = round((120 / 1_000_000) * 0.30 + (30 / 1_000_000) * 2.50, 8)
    assert math.isclose(result.estimated_cost_usd, expected_cost)

    log_blob = " ".join(record.getMessage() for record in caplog.records)
    assert "super-secret-gemini-key" not in log_blob
    assert "sensitive tenant prompt payload" not in log_blob
    assert "sensitive system prompt" not in log_blob


async def test_gemini_llm_provider_retries_429_and_503_with_exponential_backoff() -> None:
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        _ = request
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"error": {"message": "Rate limited"}})
        if attempts == 2:
            return httpx.Response(503, json={"error": {"message": "Backend unavailable"}})
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Recovered response"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 5,
                    "totalTokenCount": 15,
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiLLMProvider(
            api_key="test-key",
            max_retries=3,
            base_backoff_seconds=0.5,
            max_backoff_seconds=4.0,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        result = await provider.generate_text(prompt="Hello")

    assert attempts == 3
    assert recorded_delays == [0.5, 1.0]
    assert result.text == "Recovered response"
    assert result.tokens_used == 15
    assert result.estimated_cost_usd > 0.0


async def test_gemini_llm_provider_timeout_retries_and_raises_llm_timeout_error() -> None:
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
        provider = GeminiLLMProvider(
            api_key="test-key",
            max_retries=2,
            base_backoff_seconds=0.25,
            max_backoff_seconds=2.0,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        with pytest.raises(LLMTimeoutError):
            await provider.generate_text(prompt="Hello")

    assert attempts == 3
    assert recorded_delays == [0.25, 0.5]


async def test_gemini_llm_provider_fails_after_max_429_retries() -> None:
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        _ = request
        attempts += 1
        return httpx.Response(429, json={"error": {"message": "Rate limited"}})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiLLMProvider(
            api_key="test-key",
            max_retries=2,
            base_backoff_seconds=0.5,
            http_client=client,
            sleep_fn=fake_sleep,
        )
        with pytest.raises(LLMUpstreamError):
            await provider.generate_text(prompt="Hello")

    assert attempts == 3
    assert recorded_delays == [0.5, 1.0]


def test_get_llm_provider_factory() -> None:
    mock_settings = Settings(LLM_PROVIDER="mock", GEMINI_API_KEY=SecretStr(""))
    mock_provider = get_llm_provider(mock_settings)
    assert isinstance(mock_provider, MockLLMProvider)

    # When GEMINI_API_KEY is set in mock mode, prefer GeminiLLMProvider
    mock_with_key_settings = Settings(
        LLM_PROVIDER="mock",
        GEMINI_API_KEY=SecretStr("fake-gemini-key"),
        GEMINI_MODEL="gemini-2.5-flash",
    )
    routed_provider = get_llm_provider(mock_with_key_settings)
    assert isinstance(routed_provider, GeminiLLMProvider)
    assert routed_provider.model_name == "gemini-2.5-flash"

    # Offline override keeps MockLLMProvider even when GEMINI_API_KEY is present
    forced_mock_provider = get_llm_provider(mock_with_key_settings, prefer_gemini=False)
    assert isinstance(forced_mock_provider, MockLLMProvider)

    gemini_settings = Settings(
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY=SecretStr("fake-gemini-key"),
        GEMINI_MODEL="gemini-2.5-flash",
    )
    gemini_provider = get_llm_provider(gemini_settings)
    assert isinstance(gemini_provider, GeminiLLMProvider)
    assert gemini_provider.model_name == "gemini-2.5-flash"

    missing_key_settings = Settings(LLM_PROVIDER="gemini", GEMINI_API_KEY=SecretStr(""))
    with pytest.raises(LLMValidationError):
        get_llm_provider(missing_key_settings)
