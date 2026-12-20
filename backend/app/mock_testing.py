"""Deterministic, zero-network OpenAPI fixture mock testing.

Never executes generated Python, evaluates user code, or makes live provider calls.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

SUPPORTED_SCENARIOS = {
    "schema_200",
    "custom_json",
    "error_401",
    "error_404",
    "error_500",
}

SIMULATION_NOTICE = (
    "Simulated fixture response — generated Python was NOT executed and no live provider call was made."
)


def _resolve_ref(spec: dict[str, Any], node: Any, seen: set[str] | None = None) -> Any:
    if not isinstance(node, dict) or "$ref" not in node:
        return node
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    visited = set() if seen is None else set(seen)
    if ref in visited:
        return {}
    visited.add(ref)
    current: Any = spec
    for part in ref[2:].split("/"):
        unescaped = part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and unescaped in current:
            current = current[unescaped]
        else:
            return {}
    return _resolve_ref(spec, current, visited)


def _sample_value(spec: dict[str, Any], raw_schema: Any, field_name: str = "value", depth: int = 0) -> Any:
    if depth > 6:
        return None
    schema = _resolve_ref(spec, raw_schema)
    if not isinstance(schema, dict):
        return f"sample_{field_name}"

    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return enum_vals[0]

    for combiner in ("allOf", "oneOf", "anyOf"):
        items = schema.get(combiner)
        if isinstance(items, list) and items:
            if combiner == "allOf":
                merged: dict[str, Any] = {}
                for sub in items:
                    val = _sample_value(spec, sub, field_name, depth + 1)
                    if isinstance(val, dict):
                        merged.update(val)
                if merged:
                    return merged
            else:
                return _sample_value(spec, items[0], field_name, depth + 1)

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = next((t for t in schema_type if t != "null"), "string")

    if schema_type == "object" or "properties" in schema:
        props = schema.get("properties")
        if not isinstance(props, dict) or not props:
            return {}
        return {
            key: _sample_value(spec, prop_schema, key, depth + 1)
            for key, prop_schema in props.items()
        }
    if schema_type == "array":
        items_schema = schema.get("items", {})
        return [_sample_value(spec, items_schema, f"{field_name}_item", depth + 1)]
    if schema_type == "integer":
        return 1
    if schema_type == "number":
        return 1.5
    if schema_type == "boolean":
        return True

    fmt = schema.get("format", "")
    if fmt == "date-time":
        return "2026-01-15T10:30:00Z"
    if fmt == "date":
        return "2026-01-15"
    if fmt == "uuid":
        return "00000000-0000-4000-8000-000000000001"
    if fmt == "email":
        return "sample@example.invalid"
    if fmt in {"uri", "url"}:
        return "https://example.invalid/resource/sample"
    if field_name.lower() in {"id", "userid", "eventid"}:
        return f"sample_{field_name.lower()}_01"
    if field_name.lower() == "status":
        return "ok"
    return f"sample_{field_name}"


def _extract_auth_header(spec: dict[str, Any], op: dict[str, Any]) -> dict[str, str]:
    components = spec.get("components")
    schemes = components.get("securitySchemes") if isinstance(components, dict) else None
    if not isinstance(schemes, dict) or not schemes:
        # Swagger 2.0 fallback
        schemes = spec.get("securityDefinitions") if isinstance(spec.get("securityDefinitions"), dict) else None
    if not isinstance(schemes, dict) or not schemes:
        return {}

    sec_reqs = op.get("security", spec.get("security"))
    if isinstance(sec_reqs, list) and len(sec_reqs) == 0:
        return {}

    selected_name = None
    if isinstance(sec_reqs, list):
        for req in sec_reqs:
            if isinstance(req, dict) and req:
                selected_name = next(iter(req.keys()))
                break
    if not selected_name:
        selected_name = next(iter(schemes.keys()), None)
    if not selected_name:
        return {}

    scheme = _resolve_ref(spec, schemes.get(selected_name, {}))
    if not isinstance(scheme, dict):
        return {}

    s_type = str(scheme.get("type", "")).lower()
    if s_type == "http":
        http_scheme = str(scheme.get("scheme", "bearer")).lower()
        return {"Authorization": f"{http_scheme.title()} [REDACTED]"}
    if s_type == "oauth2":
        return {"Authorization": "Bearer [REDACTED]"}
    if s_type == "apikey":
        loc = str(scheme.get("in", "header")).lower()
        name = str(scheme.get("name", "X-API-Key"))
        if loc == "header":
            return {name: "[REDACTED]"}
    return {}


def _extract_parameters(spec: dict[str, Any], path_item: dict[str, Any], op: dict[str, Any]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (path_item.get("parameters", []), op.get("parameters", [])):
        if not isinstance(source, list):
            continue
        for raw_param in source:
            param = _resolve_ref(spec, raw_param)
            if not isinstance(param, dict):
                continue
            name = param.get("name")
            loc = param.get("in")
            if isinstance(name, str) and isinstance(loc, str):
                merged[(name, loc)] = param
    return list(merged.values())


def _extract_response_schema(spec: dict[str, Any], op: dict[str, Any]) -> tuple[str | None, Any | None, Any | None]:
    responses = op.get("responses")
    if not isinstance(responses, dict):
        return None, None, None

    preferred_codes = [c for c in ("200", "201", "202", "203", "204") if c in responses]
    if not preferred_codes:
        preferred_codes = sorted(k for k in responses.keys() if str(k).startswith("2"))
    if not preferred_codes:
        return None, None, None

    code = preferred_codes[0]
    resp_obj = _resolve_ref(spec, responses[code])
    if not isinstance(resp_obj, dict):
        return str(code), None, None

    # OpenAPI 3.x content
    content = resp_obj.get("content")
    if isinstance(content, dict):
        json_media = content.get("application/json")
        if not isinstance(json_media, dict):
            json_media = next(
                (v for k, v in content.items() if "json" in str(k).lower() and isinstance(v, dict)),
                None,
            )
        if isinstance(json_media, dict):
            example = json_media.get("example")
            if example is None and isinstance(json_media.get("examples"), dict):
                first_ex = next(iter(json_media["examples"].values()), None)
                if isinstance(first_ex, dict):
                    example = first_ex.get("value")
            return str(code), json_media.get("schema"), example

    # Swagger 2.0 schema
    if "schema" in resp_obj:
        examples = resp_obj.get("examples")
        example = examples.get("application/json") if isinstance(examples, dict) else None
        return str(code), resp_obj.get("schema"), example

    return str(code), None, None


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _validate_value(
    spec: dict[str, Any],
    value: Any,
    raw_schema: Any,
    location: str = "$",
    depth: int = 0,
) -> list[dict[str, str]]:
    if depth > 5:
        return []
    schema = _resolve_ref(spec, raw_schema)
    if not isinstance(schema, dict):
        return []

    issues: list[dict[str, str]] = []
    expected = schema.get("type")
    if isinstance(expected, str):
        if not _matches_type(value, expected):
            issues.append({
                "severity": "error",
                "code": "schema_type_mismatch",
                "path": location,
                "message": f"Expected JSON {expected} at {location}, got {type(value).__name__}.",
            })
            return issues
    elif isinstance(expected, list):
        if not any(_matches_type(value, t) for t in expected if isinstance(t, str)):
            issues.append({
                "severity": "error",
                "code": "schema_type_mismatch",
                "path": location,
                "message": f"Value at {location} does not match allowed types ({', '.join(expected)}).",
            })
            return issues

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for req_key in required:
                if isinstance(req_key, str) and req_key not in value:
                    issues.append({
                        "severity": "error",
                        "code": "missing_required_field",
                        "path": f"{location}.{req_key}",
                        "message": f"Required property '{req_key}' is missing at {location}.",
                    })
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, prop_schema in props.items():
                if key in value:
                    issues.extend(_validate_value(spec, value[key], prop_schema, f"{location}.{key}", depth + 1))

    if isinstance(value, list) and "items" in schema and value:
        issues.extend(_validate_value(spec, value[0], schema["items"], f"{location}[0]", depth + 1))

    return issues


def _documented_server_url(spec: dict[str, Any]) -> str:
    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        url = servers[0].get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    host = spec.get("host")
    if isinstance(host, str) and host.strip():
        base_path = spec.get("basePath", "")
        return f"https://{host.strip()}{base_path}"
    return "Not documented"


def run_mock_test(
    source_specification: dict[str, Any],
    operation_id: str,
    method: str,
    path: str,
    scenario: str = "schema_200",
    params: dict[str, str] | None = None,
    custom_json: str | None = None,
    package_name: str = "integration",
) -> dict[str, Any]:
    """Build a deterministic simulated fixture request/response result for one operation."""
    started = time.perf_counter()

    if scenario not in SUPPORTED_SCENARIOS:
        raise ValueError(f"Unsupported mock test scenario: {scenario}")

    method_upper = method.strip().upper()
    if method_upper != "GET":
        raise ValueError("MVP mock testing supports read-only GET operations only.")

    paths = source_specification.get("paths")
    if not isinstance(paths, dict) or path not in paths:
        raise ValueError(f"Documented path '{path}' was not found in the uploaded specification.")
    path_item = _resolve_ref(source_specification, paths[path])
    if not isinstance(path_item, dict):
        raise ValueError(f"Path entry for '{path}' is invalid.")
    op = _resolve_ref(source_specification, path_item.get("get"))
    if not isinstance(op, dict):
        raise ValueError(f"GET operation for '{path}' was not found in the uploaded specification.")

    param_defs = _extract_parameters(source_specification, path_item, op)
    provided = params or {}
    resolved_path = path
    query_values: dict[str, str] = {}
    issues: list[dict[str, str]] = []
    missing_required_path: list[str] = []

    for p_def in param_defs:
        p_name = str(p_def.get("name", ""))
        p_in = str(p_def.get("in", "")).lower()
        p_required = bool(p_def.get("required", False))
        raw_val = provided.get(p_name)
        val = raw_val.strip() if isinstance(raw_val, str) else ""

        if not val:
            if p_in == "path":
                if raw_val is not None:
                    # User explicitly cleared a path parameter
                    missing_required_path.append(p_name)
                else:
                    sample = _sample_value(source_specification, p_def.get("schema"), p_name)
                    val = str(sample)
            elif p_required:
                issues.append({
                    "severity": "warning",
                    "code": "missing_required_query",
                    "path": f"query.{p_name}",
                    "message": f"Required query parameter '{p_name}' was not provided; omitted from preview.",
                })

        if p_in == "path" and val:
            resolved_path = re.sub(rf"\{{{re.escape(p_name)}\}}", quote(val, safe=""), resolved_path)
        elif p_in == "query" and val:
            query_values[p_name] = val

    if missing_required_path:
        duration_ms = max(1, round((time.perf_counter() - started) * 1000))
        missing_str = ", ".join(missing_required_path)
        return {
            "is_simulated": True,
            "executed_python": False,
            "live_network_call": False,
            "operation_id": operation_id,
            "method": method_upper,
            "path": path,
            "scenario": scenario,
            "status": "failed",
            "status_code": 400,
            "status_text": "Missing Required Path Parameter",
            "duration_ms": duration_ms,
            "summary": f"Simulated request blocked: missing required path parameter ({missing_str}).",
            "request": {
                "method": method_upper,
                "url": f"mock://local-fixture{resolved_path}",
                "documented_server": _documented_server_url(source_specification),
                "path": resolved_path,
                "query": query_values,
                "headers": _extract_auth_header(source_specification, op),
                "package_hint": f"{package_name}/operations/",
            },
            "response": {
                "status_code": 400,
                "status_text": "Bad Request (Simulated validation)",
                "headers": {"content-type": "application/json", "x-simulated-fixture": "true"},
                "body": {
                    "_notice": SIMULATION_NOTICE,
                    "error": "missing_path_parameter",
                    "missing": missing_required_path,
                    "detail": f"Provide a sample value for {missing_str} before sending this mock request.",
                },
            },
            "issues": [
                {
                    "severity": "error",
                    "code": "missing_path_parameter",
                    "path": f"path.{name}",
                    "message": f"Required path parameter '{name}' is empty.",
                }
                for name in missing_required_path
            ],
            "steps": [
                {"name": "Prepare simulated request", "status": "failed", "detail": f"Missing path parameter: {missing_str}"},
                {"name": "Apply local fixture", "status": "skipped", "detail": "Stopped before fixture evaluation"},
                {"name": "Check response structure", "status": "skipped", "detail": "No response body to inspect"},
            ],
        }

    query_suffix = f"?{urlencode(query_values)}" if query_values else ""
    req_headers = _extract_auth_header(source_specification, op)
    request_info = {
        "method": method_upper,
        "url": f"mock://local-fixture{resolved_path}{query_suffix}",
        "documented_server": _documented_server_url(source_specification),
        "path": resolved_path,
        "query": query_values,
        "headers": req_headers,
        "package_hint": f"{package_name}/operations/",
    }

    resp_code_str, resp_schema, resp_example = _extract_response_schema(source_specification, op)
    status = "passed"
    status_code = int(resp_code_str) if resp_code_str and resp_code_str.isdigit() else 200
    status_text = "OK" if status_code == 200 else f"HTTP {status_code}"
    summary = "Simulated fixture response matched documented structure."
    response_body: dict[str, Any]
    step_apply_detail = "Applied deterministic fixture payload"
    step_check_status = "passed"
    step_check_detail = "Checked response JSON against documented OpenAPI schema"

    if scenario == "error_401":
        status = "failed"
        status_code = 401
        status_text = "Unauthorized"
        summary = "Simulated 401 Unauthorized error response."
        response_body = {
            "_notice": SIMULATION_NOTICE,
            "error": "unauthorized",
            "message": "Simulated authentication failure. Configure credentials locally in your .env file when running your generated package.",
        }
        issues.append({
            "severity": "error",
            "code": "simulated_401",
            "path": "response.status",
            "message": "Simulated 401 Unauthorized response returned by fixture scenario.",
        })
        step_apply_detail = "Applied simulated 401 Unauthorized error fixture"
        step_check_status = "failed"
        step_check_detail = "Error scenario returns non-2xx status (401)"
    elif scenario == "error_404":
        status = "failed"
        status_code = 404
        status_text = "Not Found"
        summary = f"Simulated 404 Not Found response for {resolved_path}."
        response_body = {
            "_notice": SIMULATION_NOTICE,
            "error": "not_found",
            "path": resolved_path,
            "message": "Simulated missing-resource error response.",
        }
        issues.append({
            "severity": "error",
            "code": "simulated_404",
            "path": "response.status",
            "message": f"Simulated 404 Not Found for '{resolved_path}'.",
        })
        step_apply_detail = "Applied simulated 404 Not Found error fixture"
        step_check_status = "failed"
        step_check_detail = "Error scenario returns non-2xx status (404)"
    elif scenario == "error_500":
        status = "failed"
        status_code = 500
        status_text = "Internal Server Error"
        summary = "Simulated 500 Internal Server Error response."
        response_body = {
            "_notice": SIMULATION_NOTICE,
            "error": "internal_server_error",
            "message": "Simulated upstream provider outage response.",
        }
        issues.append({
            "severity": "error",
            "code": "simulated_500",
            "path": "response.status",
            "message": "Simulated 500 Internal Server Error returned by fixture scenario.",
        })
        step_apply_detail = "Applied simulated 500 Internal Server Error fixture"
        step_check_status = "failed"
        step_check_detail = "Error scenario returns non-2xx status (500)"
    elif scenario == "custom_json":
        raw_text = (custom_json or "").strip()
        if not raw_text:
            status = "failed"
            status_code = 400
            status_text = "Empty Fixture JSON"
            summary = "Custom JSON fixture is empty."
            response_body = {
                "_notice": SIMULATION_NOTICE,
                "error": "empty_fixture",
                "message": "Enter a valid JSON payload to test the custom fixture scenario.",
            }
            issues.append({
                "severity": "error",
                "code": "empty_fixture_json",
                "path": "custom_json",
                "message": "No custom JSON payload was provided.",
            })
            step_apply_detail = "Failed to load custom JSON fixture"
            step_check_status = "skipped"
            step_check_detail = "Skipped structure check because JSON was empty"
        else:
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                status = "failed"
                status_code = 400
                status_text = "Invalid Fixture JSON"
                summary = f"Custom fixture JSON failed to parse at line {exc.lineno}, column {exc.colno}."
                response_body = {
                    "_notice": SIMULATION_NOTICE,
                    "error": "invalid_json",
                    "message": exc.msg,
                    "line": exc.lineno,
                    "column": exc.colno,
                }
                issues.append({
                    "severity": "error",
                    "code": "invalid_fixture_json",
                    "path": f"line {exc.lineno}:{exc.colno}",
                    "message": f"Invalid JSON syntax: {exc.msg}.",
                })
                step_apply_detail = "Rejected malformed custom JSON fixture"
                step_check_status = "skipped"
                step_check_detail = "Skipped structure check due to JSON parse error"
            else:
                if resp_schema is not None:
                    schema_issues = _validate_value(source_specification, parsed, resp_schema)
                    issues.extend(schema_issues)
                    if schema_issues:
                        status = "warning"
                        summary = f"Custom JSON parsed, with {len(schema_issues)} schema mismatch note(s)."
                        step_check_status = "warning"
                        step_check_detail = f"Found {len(schema_issues)} schema mismatch(es)"
                    else:
                        status = "warning" if any(i["severity"] == "warning" for i in issues) else "passed"
                        summary = "Custom JSON fixture matched documented OpenAPI schema."
                else:
                    status = "warning"
                    issues.append({
                        "severity": "warning",
                        "code": "no_response_schema",
                        "path": "response",
                        "message": "No 2xx JSON schema is documented in this spec; only JSON syntax could be checked.",
                    })
                    summary = "Custom JSON parsed, but no response schema exists in the spec to validate against."
                    step_check_status = "warning"
                    step_check_detail = "Syntax OK; no documented schema available"
                step_apply_detail = "Loaded user-provided custom JSON fixture"
                response_body = {
                    "_notice": SIMULATION_NOTICE,
                    "data": parsed,
                }
    else:
        # schema_200
        if resp_example is not None:
            sample_payload = resp_example
            step_apply_detail = "Loaded documented OpenAPI response example"
        elif resp_schema is not None:
            sample_payload = _sample_value(source_specification, resp_schema, "response")
            step_apply_detail = "Generated deterministic sample payload from OpenAPI schema"
        else:
            sample_payload = None
            status = "warning"
            issues.append({
                "severity": "warning",
                "code": "no_response_schema",
                "path": "response",
                "message": "No 2xx application/json schema or example is documented for this operation.",
            })
            summary = "Simulated 200 fixture returned with warning: no JSON response schema documented."
            step_apply_detail = "No documented JSON schema found; used empty fixture envelope"
            step_check_status = "warning"
            step_check_detail = "Structure check unavailable without a documented schema"

        if status == "passed" and any(i["severity"] == "warning" for i in issues):
            status = "warning"
            summary = "Simulated fixture generated with parameter warning(s)."

        if isinstance(sample_payload, dict):
            response_body = {"_notice": SIMULATION_NOTICE, **sample_payload}
        else:
            response_body = {"_notice": SIMULATION_NOTICE, "data": sample_payload}

    duration_ms = max(1, round((time.perf_counter() - started) * 1000))
    return {
        "is_simulated": True,
        "executed_python": False,
        "live_network_call": False,
        "operation_id": operation_id,
        "method": method_upper,
        "path": path,
        "scenario": scenario,
        "status": status,
        "status_code": status_code,
        "status_text": status_text,
        "duration_ms": duration_ms,
        "summary": summary,
        "request": request_info,
        "response": {
            "status_code": status_code,
            "status_text": status_text,
            "headers": {
                "content-type": "application/json",
                "x-simulated-fixture": "true",
            },
            "body": response_body,
        },
        "issues": issues,
        "steps": [
            {
                "name": "Prepare simulated request",
                "status": "passed",
                "detail": f"{method_upper} {resolved_path}{query_suffix}",
            },
            {
                "name": "Apply local fixture",
                "status": "passed" if scenario in {"schema_200"} or status_code != 400 else "failed",
                "detail": step_apply_detail,
            },
            {
                "name": "Check response structure",
                "status": step_check_status,
                "detail": step_check_detail,
            },
        ],
    }
