"""Bounded agent workflow execution engine with step, timeout, budget, and schema guardrails."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.llm import LLMProvider
from apps.api.core.exceptions import AppError, LLMStructuredOutputError, NotFoundError
from apps.api.core.logging import get_logger
from apps.api.repositories.workflow_repo import WorkflowRepository

logger = get_logger(__name__)

DEFAULT_MAX_STEPS = 6
HARD_MAX_STEPS = 10
DEFAULT_STEP_TIMEOUT_SECONDS = 30.0
DEFAULT_TOKEN_BUDGET = 16_000
MAX_REPAIR_RETRIES = 1


class WorkflowHaltedError(AppError):
    """Raised when a workflow run halts cleanly due to a guardrail or step failure."""

    error_code = "WORKFLOW_EXECUTION_ERROR"
    status_code = 500
    message = "Workflow execution halted."

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message=message, error_code=error_code)


@dataclass(frozen=True)
class StepOutcome:
    """Result returned by a single bounded workflow step callable."""

    output_data: dict[str, Any]
    tokens_used: int = 0
    estimated_cost_usd: Decimal = Decimal("0")


@dataclass(frozen=True)
class ValidatedLLMResult[ModelT: BaseModel]:
    """Validated Pydantic model and accumulated LLM telemetry (including any repair retry)."""

    model: ModelT
    tokens_used: int
    latency_ms: int
    estimated_cost_usd: Decimal
    repair_attempts: int = 0


async def call_llm_json_with_repair[ModelT: BaseModel](
    llm_provider: LLMProvider,
    *,
    prompt: str,
    response_schema: type[ModelT],
    system_prompt: str | None = None,
    temperature: float = 0.0,
    max_output_tokens: int | None = None,
    max_repair_retries: int = MAX_REPAIR_RETRIES,
) -> ValidatedLLMResult[ModelT]:
    """Call LLMProvider.generate_json and validate with Pydantic v2, with at most 1 repair retry."""
    allowed_retries = min(MAX_REPAIR_RETRIES, max(0, max_repair_retries))
    total_tokens = 0
    total_latency_ms = 0
    total_cost = Decimal("0")
    last_error: Exception | None = None

    current_prompt = prompt
    for attempt in range(allowed_retries + 1):
        try:
            result = await llm_provider.generate_json(
                prompt=current_prompt,
                response_schema=response_schema,
                system_prompt=system_prompt,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
            )
            total_tokens += max(0, result.tokens_used)
            total_latency_ms += max(0, result.latency_ms)
            total_cost += Decimal(str(result.estimated_cost_usd))

            payload = result.parsed_json if result.parsed_json is not None else {}
            validated = response_schema.model_validate(payload)
            return ValidatedLLMResult(
                model=validated,
                tokens_used=total_tokens,
                latency_ms=total_latency_ms,
                estimated_cost_usd=total_cost,
                repair_attempts=attempt,
            )
        except (LLMStructuredOutputError, ValidationError) as exc:
            last_error = exc
            if attempt >= allowed_retries:
                break
            logger.warning(
                "workflow_llm_schema_repair_retry",
                extra={
                    "event": "workflow_llm_schema_repair_retry",
                    "attempt": attempt + 1,
                    "schema": response_schema.__name__,
                },
            )
            current_prompt = (
                f"{prompt}\n\n"
                "Your previous output failed JSON schema validation. "
                "Return ONLY a single valid JSON object matching the required schema."
            )

    raise LLMStructuredOutputError(
        f"Structured output failed validation for {response_schema.__name__} "
        f"after {allowed_retries} repair retry."
    ) from last_error


class BoundedWorkflowRunner:
    """Executes workflow steps with max_steps, per-step timeout, token budget, and telemetry."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        run_id: UUID,
        max_steps: int = DEFAULT_MAX_STEPS,
        step_timeout_seconds: float = DEFAULT_STEP_TIMEOUT_SECONDS,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1.")
        if step_timeout_seconds <= 0:
            raise ValueError("step_timeout_seconds must be positive.")
        if token_budget < 1:
            raise ValueError("token_budget must be positive.")

        self._session = session
        self._repo = WorkflowRepository(session)
        self._tenant_id = tenant_id
        self._run_id = run_id
        self._max_steps = min(HARD_MAX_STEPS, max_steps)
        self._step_timeout_seconds = step_timeout_seconds
        self._token_budget = token_budget

    @property
    def repo(self) -> WorkflowRepository:
        """Return the tenant-scoped WorkflowRepository used by this runner."""
        return self._repo

    async def start(self) -> None:
        """Transition the tenant-scoped run to PROCESSING."""
        run = await self._repo.mark_run_processing(self._tenant_id, self._run_id)
        if run is None:
            raise NotFoundError("Workflow run was not found for this tenant.")

    async def run_step(
        self,
        step_name: str,
        fn: Callable[[], Awaitable[StepOutcome]],
        *,
        input_data: dict[str, Any] | None = None,
        output_schema: type[BaseModel] | None = None,
    ) -> StepOutcome:
        """Execute one bounded step with step-cap, timeout, token-budget, and schema checks."""
        run = await self._repo.get_run(self._tenant_id, self._run_id)
        if run is None:
            raise NotFoundError("Workflow run was not found for this tenant.")

        effective_max_steps = min(self._max_steps, run.max_steps, HARD_MAX_STEPS)
        if run.current_step >= effective_max_steps:
            message = f"Workflow exceeded max_steps limit ({effective_max_steps})."
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="MAX_STEPS_EXCEEDED",
                error_message=message,
                current_step=run.current_step,
            )
            logger.warning(
                "workflow_halted_max_steps",
                extra={
                    "event": "workflow_halted_max_steps",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "current_step": run.current_step,
                    "max_steps": effective_max_steps,
                    "error_code": "MAX_STEPS_EXCEEDED",
                },
            )
            raise WorkflowHaltedError("MAX_STEPS_EXCEEDED", message)

        if run.total_tokens >= self._token_budget:
            message = f"Workflow exceeded token budget ({self._token_budget} tokens)."
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="BUDGET_EXCEEDED",
                error_message=message,
                current_step=run.current_step,
            )
            logger.warning(
                "workflow_halted_budget_exceeded",
                extra={
                    "event": "workflow_halted_budget_exceeded",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "total_tokens": run.total_tokens,
                    "token_budget": self._token_budget,
                    "error_code": "BUDGET_EXCEEDED",
                },
            )
            raise WorkflowHaltedError("BUDGET_EXCEEDED", message)

        step_index = run.current_step
        step = await self._repo.create_step(
            self._tenant_id,
            self._run_id,
            step_index=step_index,
            step_name=step_name,
            status="PROCESSING",
            input_data=input_data,
        )

        started = time.perf_counter()
        try:
            outcome = await asyncio.wait_for(fn(), timeout=self._step_timeout_seconds)
            if output_schema is not None:
                validated_output = output_schema.model_validate(outcome.output_data)
                outcome = StepOutcome(
                    output_data=validated_output.model_dump(mode="json"),
                    tokens_used=outcome.tokens_used,
                    estimated_cost_usd=outcome.estimated_cost_usd,
                )
        except TimeoutError as exc:
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            message = (
                f"Step '{step_name}' timed out after {self._step_timeout_seconds:.1f}s."
            )
            await self._repo.fail_step(
                self._tenant_id,
                step.id,
                error_message=message,
                duration_ms=duration_ms,
            )
            await self._repo.increment_run_telemetry(
                self._tenant_id,
                self._run_id,
                latency_ms=duration_ms,
                current_step=step_index + 1,
            )
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="STEP_TIMEOUT",
                error_message=message,
                current_step=step_index + 1,
            )
            logger.warning(
                "workflow_step_timeout",
                extra={
                    "event": "workflow_step_timeout",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "step_index": step_index,
                    "step_name": step_name,
                    "duration_ms": duration_ms,
                    "error_code": "STEP_TIMEOUT",
                },
            )
            raise WorkflowHaltedError("STEP_TIMEOUT", message) from exc
        except (LLMStructuredOutputError, ValidationError) as exc:
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            message = f"Step '{step_name}' failed structured schema validation."
            await self._repo.fail_step(
                self._tenant_id,
                step.id,
                error_message=message,
                duration_ms=duration_ms,
            )
            await self._repo.increment_run_telemetry(
                self._tenant_id,
                self._run_id,
                latency_ms=duration_ms,
                current_step=step_index + 1,
            )
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="SCHEMA_VALIDATION_FAILED",
                error_message=message,
                current_step=step_index + 1,
            )
            logger.warning(
                "workflow_step_schema_failed",
                extra={
                    "event": "workflow_step_schema_failed",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "step_index": step_index,
                    "step_name": step_name,
                    "duration_ms": duration_ms,
                    "error_code": "SCHEMA_VALIDATION_FAILED",
                },
            )
            raise WorkflowHaltedError("SCHEMA_VALIDATION_FAILED", message) from exc
        except WorkflowHaltedError:
            raise
        except Exception as exc:
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            message = f"Step '{step_name}' failed during execution: {type(exc).__name__}."
            await self._repo.fail_step(
                self._tenant_id,
                step.id,
                error_message=message,
                duration_ms=duration_ms,
            )
            await self._repo.increment_run_telemetry(
                self._tenant_id,
                self._run_id,
                latency_ms=duration_ms,
                current_step=step_index + 1,
            )
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="WORKFLOW_EXECUTION_ERROR",
                error_message=message,
                current_step=step_index + 1,
            )
            logger.error(
                "workflow_step_failed",
                extra={
                    "event": "workflow_step_failed",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "step_index": step_index,
                    "step_name": step_name,
                    "duration_ms": duration_ms,
                    "error_code": "WORKFLOW_EXECUTION_ERROR",
                },
            )
            raise WorkflowHaltedError("WORKFLOW_EXECUTION_ERROR", message) from exc

        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        await self._repo.complete_step(
            self._tenant_id,
            step.id,
            output_data=outcome.output_data,
            tokens_used=outcome.tokens_used,
            duration_ms=duration_ms,
            estimated_cost_usd=outcome.estimated_cost_usd,
        )
        updated_run = await self._repo.increment_run_telemetry(
            self._tenant_id,
            self._run_id,
            tokens_used=outcome.tokens_used,
            latency_ms=duration_ms,
            estimated_cost_usd=outcome.estimated_cost_usd,
            current_step=step_index + 1,
        )

        logger.info(
            "workflow_step_completed",
            extra={
                "event": "workflow_step_completed",
                "tenant_id": str(self._tenant_id),
                "run_id": str(self._run_id),
                "step_index": step_index,
                "step_name": step_name,
                "tokens_used": outcome.tokens_used,
                "duration_ms": duration_ms,
                "estimated_cost_usd": float(outcome.estimated_cost_usd),
            },
        )

        if updated_run is not None and updated_run.total_tokens > self._token_budget:
            message = (
                f"Workflow exceeded token budget ({updated_run.total_tokens} > "
                f"{self._token_budget} tokens)."
            )
            await self._repo.mark_run_failed(
                self._tenant_id,
                self._run_id,
                error_code="BUDGET_EXCEEDED",
                error_message=message,
                current_step=step_index + 1,
            )
            logger.warning(
                "workflow_halted_budget_exceeded",
                extra={
                    "event": "workflow_halted_budget_exceeded",
                    "tenant_id": str(self._tenant_id),
                    "run_id": str(self._run_id),
                    "total_tokens": updated_run.total_tokens,
                    "token_budget": self._token_budget,
                    "error_code": "BUDGET_EXCEEDED",
                },
            )
            raise WorkflowHaltedError("BUDGET_EXCEEDED", message)

        return outcome

    async def complete(self, *, output_payload: dict[str, Any]) -> None:
        """Mark the tenant-scoped workflow run as COMPLETED with its validated output."""
        run = await self._repo.mark_run_completed(
            self._tenant_id,
            self._run_id,
            output_payload=output_payload,
        )
        if run is None:
            raise NotFoundError("Workflow run was not found for this tenant.")
