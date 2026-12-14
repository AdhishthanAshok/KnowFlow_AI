"""Pydantic v2 schemas for bounded agent workflows, steps, and compliance reports."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AnyHttpUrl, BaseModel, BeforeValidator, ConfigDict, Field, field_validator

WorkflowType = Literal["policy_triage", "knowledge_to_action"]
WorkflowRunStatus = Literal[
    "PENDING",
    "PROCESSING",
    "AWAITING_APPROVAL",
    "COMPLETED",
    "FAILED",
    "REJECTED",
]
WorkflowStepStatus = Literal["PENDING", "PROCESSING", "COMPLETED", "FAILED", "SKIPPED"]
ComplianceStatus = Literal["PASS", "NEEDS_REVIEW", "VIOLATION"]
FindingSeverity = Literal["low", "medium", "high", "critical"]


def _normalize_severity(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    return value


NormalizedSeverity = Annotated[FindingSeverity, BeforeValidator(_normalize_severity)]


class RunWorkflowPayload(BaseModel):
    """ARQ worker job payload for executing or resuming a tenant-scoped workflow run."""

    model_config = ConfigDict(frozen=True)

    tenant_id: UUID
    run_id: UUID
    workflow_type: WorkflowType
    resume_from_approval: bool = False


class PolicyTriageInput(BaseModel):
    """Input payload for the policy_triage compliance evaluation workflow."""

    model_config = ConfigDict(frozen=True)

    subject: str = Field(min_length=1, max_length=255)
    submission_text: str = Field(min_length=1, max_length=50_000)
    policy_category: str | None = Field(default=None, max_length=120)

    @field_validator("subject", "submission_text")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("policy_category")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class KnowledgeToActionInput(BaseModel):
    """Input payload for the knowledge_to_action approval-gated workflow."""

    model_config = ConfigDict(frozen=True)

    goal: str = Field(min_length=1, max_length=4000)
    target_webhook_url: AnyHttpUrl
    urgency: Literal["low", "medium", "high"] = "medium"

    @field_validator("goal")
    @classmethod
    def _strip_goal(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("goal must not be blank.")
        return cleaned


class ClaimsList(BaseModel):
    """Structured output of policy_triage step 1 (extract_claims)."""

    model_config = ConfigDict(frozen=True)

    claims: list[str] = Field(min_length=1, max_length=20)

    @field_validator("claims")
    @classmethod
    def _validate_claims(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("claims must contain at least one non-empty item.")
        return cleaned


class RetrievedPolicyEvidence(BaseModel):
    """Tenant-scoped policy chunk reference recorded by retrieve_policies."""

    model_config = ConfigDict(frozen=True)

    document_id: UUID
    document_title: str
    chunk_id: UUID
    chunk_index: int = Field(ge=0)
    snippet: str
    score: float = Field(ge=0.0)


class RetrievedPoliciesOutput(BaseModel):
    """Structured output of policy_triage step 2 (retrieve_policies)."""

    model_config = ConfigDict(frozen=True)

    queries_executed: list[str] = Field(default_factory=list)
    chunks: list[RetrievedPolicyEvidence] = Field(default_factory=list)


class ComplianceFinding(BaseModel):
    """Single policy compliance finding grounded in a tenant-owned chunk."""

    model_config = ConfigDict(frozen=True)

    document_id: UUID
    chunk_id: UUID
    severity: NormalizedSeverity
    rationale: str = Field(min_length=1, max_length=2000)
    claim: str | None = Field(default=None, max_length=1000)

    @field_validator("rationale")
    @classmethod
    def _strip_rationale(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("rationale must not be blank.")
        return cleaned


class ComplianceReport(BaseModel):
    """Validated final output of the policy_triage workflow."""

    model_config = ConfigDict(frozen=True)

    status: ComplianceStatus
    summary: str = Field(default="", max_length=4000)
    findings: list[ComplianceFinding] = Field(default_factory=list)


class StepTelemetry(BaseModel):
    """Per-step execution telemetry recorded to workflow_steps and workflow_runs."""

    model_config = ConfigDict(frozen=True)

    tokens_used: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))


class WorkflowStepResponse(BaseModel):
    """API/service representation of a persisted WorkflowStep."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    step_index: int = Field(ge=0)
    step_name: str
    status: WorkflowStepStatus
    input_data: dict[str, Any]
    output_data: dict[str, Any] | None = None
    tokens_used: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    estimated_cost_usd: Decimal
    error_message: str | None = None
    created_at: datetime


class WorkflowRunResponse(BaseModel):
    """API/service representation of a persisted WorkflowRun with optional steps."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    triggered_by: UUID
    workflow_type: WorkflowType
    idempotency_key: str
    status: WorkflowRunStatus
    max_steps: int = Field(ge=1, le=10)
    current_step: int = Field(ge=0)
    input_payload: dict[str, Any]
    output_payload: dict[str, Any] | None = None
    pending_action_payload: dict[str, Any] | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    total_tokens: int = Field(ge=0)
    total_latency_ms: int = Field(ge=0)
    estimated_cost_usd: Decimal
    created_at: datetime
    updated_at: datetime
    steps: list[WorkflowStepResponse] = Field(default_factory=list)


class CreateWorkflowRunRequest(BaseModel):
    """Request payload for POST /api/v1/workflows/runs."""

    model_config = ConfigDict(frozen=True)

    workflow_type: WorkflowType
    idempotency_key: str = Field(min_length=1, max_length=128)
    input_payload: dict[str, Any]
    max_steps: int = Field(default=6, ge=1, le=10)


class CreateWorkflowRunResponse(BaseModel):
    """Response payload for POST /api/v1/workflows/runs."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    status: WorkflowRunStatus


class WorkflowRunListResponse(BaseModel):
    """Paginated list of tenant-scoped workflow runs."""

    model_config = ConfigDict(frozen=True)

    items: list[WorkflowRunResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class ApproveWorkflowRunRequest(BaseModel):
    """Optional request body for POST /api/v1/workflows/runs/{run_id}/approve."""

    model_config = ConfigDict(frozen=True)

    note: str | None = Field(default=None, max_length=1000)


class RejectWorkflowRunRequest(BaseModel):
    """Optional request body for POST /api/v1/workflows/runs/{run_id}/reject."""

    model_config = ConfigDict(frozen=True)

    reason: str | None = Field(default=None, max_length=1000)


class WorkflowActionResponse(BaseModel):
    """Response payload for approve/reject workflow actions."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    status: WorkflowRunStatus
