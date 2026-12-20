"""Fixture-based mock testing endpoint (zero network, zero generated-code execution)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.mock_testing import run_mock_test

router = APIRouter(prefix="/api/mock-tests", tags=["mock-tests"])


class MockTestRequest(BaseModel):
    source_specification: dict[str, Any]
    operation_id: str = Field(min_length=1)
    method: str = Field(min_length=1)
    path: str = Field(min_length=1)
    scenario: str = Field(default="schema_200")
    params: dict[str, str] | None = None
    custom_json: str | None = None
    package_name: str = Field(default="integration")


@router.post("/run")
def execute_mock_test(request: MockTestRequest) -> dict[str, Any]:
    try:
        return run_mock_test(
            source_specification=request.source_specification,
            operation_id=request.operation_id,
            method=request.method,
            path=request.path,
            scenario=request.scenario,
            params=request.params,
            custom_json=request.custom_json,
            package_name=request.package_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
