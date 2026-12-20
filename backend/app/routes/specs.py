"""OpenAPI upload, URL ingestion, and catalogue API."""

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.openapi_catalogue import SpecInputError, ValidatorUnavailable, build_catalogue, decode_and_validate
from app.url_ingestion import UrlIngestionError, fetch_openapi_from_url

router = APIRouter(prefix="/api/specs", tags=["specifications"])


class UrlSpecRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


@router.post("/upload")
async def upload_specification(request: Request, filename: str | None = Header(default=None, alias="X-File-Name")) -> dict:
    filename = filename or ""
    if not filename:
        raise HTTPException(status_code=400, detail="Choose an OpenAPI JSON or YAML file to upload.")
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="The file is larger than the 2 MB upload limit.")
    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="The file is larger than the 2 MB upload limit.")
        chunks.append(chunk)
    try:
        document = decode_and_validate(filename, b"".join(chunks))
        catalogue = build_catalogue(document, filename)
    except SpecInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValidatorUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    # Keep the exact validated source in the browser's local project store so later
    # deterministic generation can honor operation-level security and source pointers.
    return {**catalogue, "source_document": document}


@router.post("/from-url")
def ingest_specification_from_url(request: UrlSpecRequest) -> dict:
    """Fetch a single remote OpenAPI JSON/YAML document and pass it through the existing parser."""
    try:
        filename, content, final_url = fetch_openapi_from_url(request.url)
        document = decode_and_validate(filename, content)
        catalogue = build_catalogue(document, filename)
    except UrlIngestionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except SpecInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValidatorUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {**catalogue, "source_document": document, "source_url": final_url}
