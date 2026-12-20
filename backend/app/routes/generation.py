"""Stateless deterministic code generation and ZIP packaging endpoints."""

from __future__ import annotations

import io
import ntpath
import re
import zipfile
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.codegen import (
    DEFAULT_PACKAGE_NAME,
    DEFAULT_TIMEOUT_SECONDS,
    GenerationInputError,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    generate_package,
)

router = APIRouter(prefix="/api/generation", tags=["generation"])


class GenerateRequest(BaseModel):
    document: dict[str, Any]
    selected_operation_ids: list[str] = Field(min_length=1)
    filename: str = "openapi.yaml"
    project_name: str = "API Integration"
    include_readme: bool = True
    include_env_example: bool = True
    package_name: str = DEFAULT_PACKAGE_NAME
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_SECONDS, ge=MIN_TIMEOUT_SECONDS, le=MAX_TIMEOUT_SECONDS)
    requirement: str = Field(default="", max_length=4000)
    source_url: str | None = Field(default=None, max_length=2048)


class ArchiveRequest(BaseModel):
    files: dict[str, str]
    archive_name: str = "integration"


@router.post("")
def generate(request: GenerateRequest) -> dict[str, Any]:
    try:
        result = generate_package(
            request.document,
            request.selected_operation_ids,
            request.filename,
            request.project_name,
            include_readme=request.include_readme,
            include_env_example=request.include_env_example,
            package_name=request.package_name,
            timeout_seconds=request.timeout_seconds,
            requirement=request.requirement,
            source_url=request.source_url,
        )
    except GenerationInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result


@router.post("/archive")
def create_archive(request: ArchiveRequest) -> StreamingResponse:
    if not request.files:
        raise HTTPException(status_code=422, detail="There are no generated files to package.")
    if len(request.files) > 2000 or sum(len(content.encode("utf-8")) for content in request.files.values()) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Generated package exceeds the archive size limit.")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for filename, content in request.files.items():
            normalized = filename.replace("\\", "/")
            if (not normalized or normalized.startswith("/") or ntpath.splitdrive(normalized)[0]
                    or "\x00" in normalized or any(part in {".", ".."} for part in normalized.split("/"))):
                raise HTTPException(status_code=422, detail="A generated file has an unsafe archive path.")
            archive.writestr(normalized, content)
    stream.seek(0)
    archive_name = re.sub(r"[^A-Za-z0-9_-]+", "-", request.archive_name).strip("-") or "integration"
    return StreamingResponse(stream, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{archive_name}.zip"'})
