"""Gemini-assisted custom requirement interpretation with strict catalogue validation.

Security and determinism boundaries:
- Uses Google's official `google-genai` SDK solely to interpret natural-language
  requirements into a strict structured JSON plan.
- Sends ONLY the user requirement text and sanitized OpenAPI operation metadata
  (never credentials, tokens, secrets, .env contents, or raw server URLs).
- Validates every returned operation ID and parameter against the actual parsed
  OpenAPI catalogue; rejects any invented operations or parameters.
- Never asks Gemini to generate executable Python code — deterministic codegen
  remains the sole producer of Python files.
- Always falls back cleanly to the deterministic requirement analyzer when the
  API key is missing, rate-limited, unreachable, timed out, or returns invalid JSON.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger("api_integration_builder.requirement_planner")

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TIMEOUT_MS = 15000
MAX_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = 0.6

SYSTEM_INSTRUCTION = (
    "You are an OpenAPI requirement interpreter for a read-only GET Python API integration builder. "
    "Given a user's integration requirement and a sanitized OpenAPI operation catalogue, return ONLY "
    "structured JSON matching the requested schema.\n"
    "Strict rules:\n"
    "- Only select `source_reference` values that appear verbatim in the provided catalogue.\n"
    "- Only list parameters (`name` and `location`) that appear verbatim on that exact operation.\n"
    "- Never invent endpoints, parameters, authentication schemes, or pagination behavior.\n"
    "- Put write/mutation/webhook/export/scheduling/OAuth-exchange/retry/async/non-Python requests "
    "into `unsupported_capabilities`.\n"
    "- Put missing filters (such as date-range filters not documented on matching operations) or "
    "ambiguous details into `missing_information`.\n"
    "- Do NOT write any Python code."
)


class MatchedParameterPlan(BaseModel):
    source_reference: str = Field(description="Exact JSON Pointer source_reference of the operation.")
    name: str = Field(description="Exact documented parameter name on that operation.")
    location: Literal["path", "query", "header"] = Field(description="Parameter location: path, query, or header.")
    reason: str = Field(default="", description="Brief reason this parameter relates to the requirement.")


class GeminiRequirementPlan(BaseModel):
    requested_capabilities: list[str] = Field(
        default_factory=list,
        description="High-level capabilities requested by the user.",
    )
    matched_operation_ids: list[str] = Field(
        default_factory=list,
        description="Exact OpenAPI JSON Pointer source_reference values from the supplied catalogue.",
    )
    required_parameters: list[MatchedParameterPlan] = Field(
        default_factory=list,
        description="Documented required parameters needed for the matched operations.",
    )
    filters: list[MatchedParameterPlan] = Field(
        default_factory=list,
        description="Documented optional filter parameters matching the user requirement.",
    )
    unsupported_capabilities: list[str] = Field(
        default_factory=list,
        description="Requested capabilities unsupported by the read-only GET MVP or specification.",
    )
    missing_information: list[str] = Field(
        default_factory=list,
        description="Missing or ambiguous documented filters, parameters, or requirements.",
    )
    confidence: Literal["high", "medium", "low"] = Field(
        default="medium",
        description="Confidence in the mapping against the provided OpenAPI catalogue.",
    )


def _sanitized_catalogue_payload(
    all_ops: list[tuple[str, str, dict[str, Any], str]],
    selected_refs: set[str],
) -> list[dict[str, Any]]:
    """Return strictly non-secret structural metadata for each documented operation."""
    items: list[dict[str, Any]] = []
    for path, method, op, source_ref in all_ops[:120]:
        params: list[dict[str, Any]] = []
        raw_params = op.get("parameters", [])
        if isinstance(raw_params, list):
            for p in raw_params:
                if not isinstance(p, dict) or p.get("in") not in {"path", "query", "header"}:
                    continue
                p_name = p.get("name")
                if not isinstance(p_name, str):
                    continue
                p_schema = p.get("schema") if isinstance(p.get("schema"), dict) else {}
                params.append({
                    "name": p_name,
                    "in": p["in"],
                    "required": bool(p.get("required", False)),
                    "type": p_schema.get("type") if isinstance(p_schema.get("type"), str) else None,
                })
        items.append({
            "source_reference": source_ref,
            "method": method.upper(),
            "path": path,
            "operation_id": op.get("operationId"),
            "summary": op.get("summary"),
            "tags": op.get("tags") if isinstance(op.get("tags"), list) else [],
            "selected_in_configure": source_ref in selected_refs,
            "has_x_pagination": isinstance(op.get("x-pagination"), dict),
            "parameters": params,
        })
    return items


def _is_transient_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int) and code in {429, 500, 502, 503, 504}:
        return True
    text = str(exc).lower()
    return any(tok in text for tok in ("429", "resource_exhausted", "rate limit", "temporarily unavailable", "503", "deadline", "timed out", "timeout"))


def _safe_error_label(exc: Exception) -> str:
    """Produce a concise, secret-free error description."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429 or "429" in str(exc) or "resource_exhausted" in str(exc).lower():
        return "Gemini API rate limit reached (429)."
    if code in {401, 403}:
        return "Gemini API authentication failed (check GEMINI_API_KEY in backend/.env)."
    if code == 404:
        return "Configured GEMINI_MODEL was not found or is unsupported."
    if "timeout" in str(exc).lower() or "timed out" in str(exc).lower() or "deadline" in str(exc).lower():
        return "Gemini API request timed out."
    return f"Gemini API unavailable ({type(exc).__name__})."


def _default_gemini_call(prompt: str, model_name: str, api_key: str, timeout_ms: int) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=timeout_ms),
    )
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=GeminiRequirementPlan,
        ),
    )
    return response.text or ""


def _validate_and_convert_plan(
    plan: GeminiRequirementPlan,
    requirement: str,
    all_ops: list[tuple[str, str, dict[str, Any], str]],
    selected_ops: list[tuple[str, str, dict[str, Any], list[list[str]]]],
    selected_function_map: dict[str, tuple[str, str]],
    model_name: str,
) -> dict[str, Any]:
    all_ops_by_ref = {ref: (path, method, op) for path, method, op, ref in all_ops}
    selected_refs = {op["_source_reference"] for _, _, op, _ in selected_ops}

    matched_selected: list[dict[str, Any]] = []
    matched_unselected: list[dict[str, Any]] = []
    matched_non_get: list[dict[str, Any]] = []
    rejected_ops: list[str] = []
    seen_refs: set[str] = set()

    for ref in plan.matched_operation_ids:
        if ref in seen_refs:
            continue
        seen_refs.add(ref)
        if ref not in all_ops_by_ref:
            rejected_ops.append(ref)
            continue
        path, method, op = all_ops_by_ref[ref]
        entry: dict[str, Any] = {
            "source_reference": ref,
            "method": method.upper(),
            "path": path,
            "operation_id": op.get("operationId"),
            "summary": op.get("summary"),
            "matched_terms": [],
        }
        if method != "get":
            matched_non_get.append(entry)
        elif ref in selected_refs:
            fn_name, module = selected_function_map[ref]
            entry["function_name"] = fn_name
            entry["module"] = module
            matched_selected.append(entry)
        else:
            matched_unselected.append(entry)

    # Validate every returned parameter verbatim against the real operation definition
    matched_parameters: list[dict[str, str]] = []
    valid_filters: list[dict[str, str]] = []
    rejected_params: list[str] = []

    def _op_param_index(ref: str) -> dict[tuple[str, str], dict[str, Any]]:
        if ref not in all_ops_by_ref:
            return {}
        _, _, op_obj = all_ops_by_ref[ref]
        idx: dict[tuple[str, str], dict[str, Any]] = {}
        for p in op_obj.get("parameters", []):
            if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("in"), str):
                idx[(p["name"], p["in"])] = p
        return idx

    seen_param_keys: set[tuple[str, str, str]] = set()
    for param in plan.required_parameters:
        key = (param.source_reference, param.name, param.location)
        if key in seen_param_keys:
            continue
        seen_param_keys.add(key)
        p_idx = _op_param_index(param.source_reference)
        real = p_idx.get((param.name, param.location))
        if real is None:
            rejected_params.append(f"{param.source_reference}:{param.location}:{param.name}")
            continue
        path, _, _ = all_ops_by_ref[param.source_reference]
        matched_parameters.append({
            "operation": path,
            "name": param.name,
            "in": param.location,
            "required": "true" if real.get("required") else "false",
        })

    for flt in plan.filters:
        p_idx = _op_param_index(flt.source_reference)
        real = p_idx.get((flt.name, flt.location))
        if real is None:
            rejected_params.append(f"{flt.source_reference}:{flt.location}:{flt.name}")
            continue
        path, _, _ = all_ops_by_ref[flt.source_reference]
        valid_filters.append({
            "operation": path,
            "name": flt.name,
            "in": flt.location,
            "reason": flt.reason,
        })

    unfulfilled_notes: list[str] = []
    unfulfilled_notes.extend(note.strip() for note in plan.unsupported_capabilities if note and note.strip())
    unfulfilled_notes.extend(note.strip() for note in plan.missing_information if note and note.strip())
    if matched_non_get:
        names = ", ".join(f"{item['method']} {item['path']}" for item in matched_non_get[:4])
        unfulfilled_notes.append(f"Matching non-GET operation(s) ({names}) are excluded in this read-only GET MVP.")
    if matched_unselected:
        names = ", ".join(f"{item['method']} {item['path']}" for item in matched_unselected[:4])
        unfulfilled_notes.append(f"Matching documented GET operation(s) not currently selected in Configure: {names}.")
    if rejected_ops:
        unfulfilled_notes.append(
            f"Ignored {len(rejected_ops)} AI-suggested operation reference(s) not present in the OpenAPI catalogue."
        )
    if rejected_params:
        unfulfilled_notes.append(
            f"Ignored {len(rejected_params)} AI-suggested parameter(s) not documented on their operation."
        )

    if not matched_selected:
        if not unfulfilled_notes:
            unfulfilled_notes.append(
                "No selected GET operation matched the custom requirement wording; review operations in Configure."
            )
        status = "unfulfilled"
    elif unfulfilled_notes:
        status = "partial"
    else:
        status = "fulfilled"

    return {
        "original_text": requirement.strip(),
        "status": status,
        "interpreter": "gemini",
        "interpreter_model": model_name,
        "fallback_reason": None,
        "confidence": plan.confidence,
        "requested_capabilities": [c.strip() for c in plan.requested_capabilities if c and c.strip()],
        "filters": valid_filters,
        "missing_information": [m.strip() for m in plan.missing_information if m and m.strip()],
        "rejected_invalid_operations": rejected_ops,
        "rejected_invalid_parameters": rejected_params,
        "matched_selected_operations": matched_selected,
        "matched_unselected_operations": matched_unselected,
        "matched_non_get_operations": matched_non_get,
        "matched_parameters": matched_parameters[:20],
        "unfulfilled_notes": unfulfilled_notes,
        "helper_module": None,
    }


def plan_requirement(
    requirement: str,
    all_ops: list[tuple[str, str, dict[str, Any], str]],
    selected_ops: list[tuple[str, str, dict[str, Any], list[list[str]]]],
    selected_function_map: dict[str, tuple[str, str]],
    has_explicit_pagination: bool,
    fallback_analyzer: Callable[..., dict[str, Any] | None],
    *,
    llm_caller: Callable[[str, str, str, int], str] | None = None,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> dict[str, Any] | None:
    """Interpret a custom requirement using Gemini with strict validation and deterministic fallback."""
    cleaned = (requirement or "").strip()
    if not cleaned:
        return None

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model_name = (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    def _fallback(reason: str) -> dict[str, Any] | None:
        base = fallback_analyzer(cleaned, all_ops, selected_ops, selected_function_map, has_explicit_pagination)
        if base is None:
            return None
        return {
            **base,
            "interpreter": "deterministic_fallback",
            "interpreter_model": None,
            "fallback_reason": reason,
            "confidence": None,
            "requested_capabilities": [],
            "filters": [],
            "missing_information": [],
            "rejected_invalid_operations": [],
            "rejected_invalid_parameters": [],
        }

    if not api_key and llm_caller is None:
        return _fallback("GEMINI_API_KEY is not configured; used deterministic matching.")

    selected_refs = {op["_source_reference"] for _, _, op, _ in selected_ops}
    sanitized_ops = _sanitized_catalogue_payload(all_ops, selected_refs)
    prompt = json.dumps(
        {
            "user_requirement": cleaned,
            "mvp_constraints": {
                "read_only_get_only": True,
                "language": "python",
                "explicit_x_pagination_present": has_explicit_pagination,
            },
            "openapi_operations": sanitized_ops,
        },
        ensure_ascii=False,
    )

    caller = llm_caller or _default_gemini_call
    raw_text = ""
    last_error: Exception | None = None

    for attempt in range(MAX_ATTEMPTS):
        try:
            raw_text = caller(prompt, model_name, api_key, timeout_ms)
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            label = _safe_error_label(exc)
            logger.warning("Gemini requirement interpretation failed (attempt %d/%d): %s", attempt + 1, MAX_ATTEMPTS, label)
            if attempt + 1 < MAX_ATTEMPTS and _is_transient_error(exc):
                time.sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
                continue
            break

    if last_error is not None:
        return _fallback(_safe_error_label(last_error))

    try:
        parsed_json = json.loads(raw_text)
        plan = GeminiRequirementPlan.model_validate(parsed_json)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        logger.warning("Gemini response failed strict schema validation: %s", type(exc).__name__)
        return _fallback("Gemini returned invalid or non-conforming JSON; used deterministic matching.")

    return _validate_and_convert_plan(
        plan,
        cleaned,
        all_ops,
        selected_ops,
        selected_function_map,
        model_name,
    )
