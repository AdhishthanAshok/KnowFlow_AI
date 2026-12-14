"""Smoke/integration test verifying the $0 deterministic workflow eval suite passes."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from evals.run_workflow_eval import run_workflow_eval_on_session


@pytest.mark.asyncio
async def test_workflow_eval_suite_passes_on_isolated_db(db_session: AsyncSession) -> None:
    summary = await run_workflow_eval_on_session(db_session)

    assert summary.passed is True
    assert summary.kta_scenarios_passed == summary.kta_scenarios_total == 2
    assert summary.pre_approval_http_calls == 0
    assert summary.ssrf_blocked_passed == summary.ssrf_blocked_total == 5
    assert summary.policy_triage_passed == summary.policy_triage_total == 4
    assert summary.cross_tenant_leaks == 0
    assert summary.fabricated_citations == 0
    assert summary.guardrail_checks_passed == summary.guardrail_checks_total == 2
