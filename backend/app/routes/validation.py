"""Deterministic static validation and explicit proposed-fix endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.validation import apply_proposed_fix, validate_package

router = APIRouter(prefix="/api/validation", tags=["validation"])


class ValidateRequest(BaseModel):
    files: dict[str, str] = Field(min_length=1)


class ApplyFixRequest(BaseModel):
    files: dict[str, str] = Field(min_length=1)
    fix_id: str = Field(min_length=1)
    file: str = Field(min_length=1)


@router.post("")
def validate(request: ValidateRequest) -> dict[str, Any]:
    try:
        return validate_package(request.files)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/apply-fix")
def apply_fix(request: ApplyFixRequest) -> dict[str, Any]:
    try:
        return apply_proposed_fix(request.files, request.fix_id, request.file)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
