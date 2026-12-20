"""Deterministic Python package generation from validated OpenAPI documents."""

from __future__ import annotations

import hashlib
import keyword
import re
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from app.requirement_planner import plan_requirement


class GenerationInputError(ValueError):
    """The requested generation cannot be produced from the supplied document."""


def _identifier(value: str, fallback: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_]", "_", value).strip("_").lower() or fallback
    if value[0].isdigit():
        value = f"operation_{value}"
    if keyword.iskeyword(value):
        value += "_"
    return value


def _operation_id(operation: dict[str, Any], path: str, method: str) -> str:
    value = operation.get("operationId")
    if isinstance(value, str) and value.strip():
        return _identifier(value, "api_operation")
    return _identifier(f"{method}_{path}", "api_operation")


def _safe_env_prefix(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "API_AUTH"


def _default_server_url(server: Any, source_url: str | None = None) -> tuple[str, bool, str | None]:
    if not isinstance(server, dict) or not isinstance(server.get("url"), str):
        return "", False, None
    value = server["url"].strip()
    if not value:
        return "", False, None
    variables = server.get("variables", {})
    if isinstance(variables, dict):
        for name, definition in variables.items():
            if isinstance(definition, dict) and "default" in definition:
                value = value.replace("{" + str(name) + "}", str(definition["default"]))
    parsed = urlsplit(value)
    relative_warning: str | None = None
    if not parsed.scheme and not parsed.netloc:
        if isinstance(source_url, str) and source_url.strip():
            base_parsed = urlsplit(source_url.strip())
            if base_parsed.scheme in {"http", "https"} and base_parsed.netloc:
                resolved = urljoin(source_url.strip(), value)
                parsed = urlsplit(resolved)
        if not parsed.scheme and not parsed.netloc:
            relative_warning = (
                f"Documented server URL '{value}' is relative and no specification source URL is available; "
                "set API_BASE_URL to the full base URL in your environment."
            )
            return value, False, relative_warning
    stripped = bool(parsed.username or parsed.password or parsed.query or parsed.fragment)
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    safe = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    return safe, stripped, relative_warning


def _security_schemes(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if str(document.get("swagger", "")).startswith("2."):
        return document.get("securityDefinitions", {}) if isinstance(document.get("securityDefinitions"), dict) else {}
    return document.get("components", {}).get("securitySchemes", {}) if isinstance(document.get("components"), dict) else {}


def _security_for(operation: dict[str, Any], document: dict[str, Any]) -> list[list[str]]:
    value = operation.get("security", document.get("security", []))
    if not isinstance(value, list):
        return []
    return [list(item.keys()) for item in value if isinstance(item, dict)]


def _auth_metadata(document: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    metadata: list[dict[str, str]] = []
    warnings: list[str] = []
    for name, scheme in _security_schemes(document).items():
        if not isinstance(scheme, dict):
            continue
        scheme_type = scheme.get("type")
        prefix = _safe_env_prefix(name)
        entry: dict[str, str] | None = None
        if scheme_type == "apiKey" and scheme.get("in") in {"header", "query"} and isinstance(scheme.get("name"), str):
            entry = {"name": name, "kind": "api_key", "location": scheme["in"], "parameter": scheme["name"], "env": f"{prefix}_API_KEY"}
        elif scheme_type == "http" and str(scheme.get("scheme") or "").casefold() == "bearer":
            entry = {"name": name, "kind": "bearer", "env": f"{prefix}_TOKEN"}
        elif scheme_type == "basic" or (scheme_type == "http" and str(scheme.get("scheme") or "").casefold() == "basic"):
            entry = {"name": name, "kind": "basic", "username_env": f"{prefix}_USERNAME", "password_env": f"{prefix}_PASSWORD"}
        elif scheme_type in {"oauth2", "openIdConnect"}:
            entry = {"name": name, "kind": "oauth_bearer", "env": f"{prefix}_ACCESS_TOKEN"}
            flows = scheme.get("flows", {})
            if isinstance(flows, dict):
                scopes = sorted({scope for flow in flows.values() if isinstance(flow, dict) and isinstance(flow.get("scopes"), dict) for scope in flow["scopes"]})
                if scopes:
                    entry["scopes"] = ", ".join(scopes)
            warnings.append(f"{name}: OAuth token exchange is not implemented; configure a token obtained separately.")
        else:
            warnings.append(f"{name}: documented authentication type '{scheme_type}' is not supported by the generated client.")
        if entry:
            metadata.append(entry)
    return metadata, warnings


def _python_param_name(name: str) -> str:
    return _identifier(name, "parameter")


def _resolve_local_ref(document: dict[str, Any] | None, node: Any, seen: set[str] | None = None) -> Any:
    if not document or not isinstance(node, dict) or not isinstance(node.get("$ref"), str):
        return node
    ref = node["$ref"]
    if not ref.startswith("#/"):
        return node
    visited = set() if seen is None else set(seen)
    if ref in visited:
        return {}
    visited.add(ref)
    target: Any = document
    for token in ref[2:].split("/"):
        unescaped = token.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and unescaped in target:
            target = target[unescaped]
        else:
            return {}
    return _resolve_local_ref(document, target, visited)


def _python_param_type(schema: Any, *, is_path: bool = False) -> tuple[str, str | None]:
    """Map an OpenAPI parameter schema to a Python annotation and optional runtime primitive check kind."""
    if not isinstance(schema, dict):
        return ("str" if is_path else "Any"), None
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        non_null = [t for t in raw_type if isinstance(t, str) and t != "null"]
        raw_type = non_null[0] if len(non_null) == 1 else None
    if raw_type == "integer":
        return "int", "int"
    if raw_type == "number":
        return "int | float", "number"
    if raw_type == "boolean":
        return "bool", "bool"
    if raw_type == "string":
        return "str", None
    if raw_type == "array":
        return "list[Any]", None
    if raw_type == "object":
        return "dict[str, Any]", None
    return ("str" if is_path else "Any"), None


def _operation_source(
    path: str,
    method: str,
    operation: dict[str, Any],
    security: list[list[str]],
    function_name: str | None = None,
    document: dict[str, Any] | None = None,
) -> tuple[str, str, list[str]]:
    function_name = function_name or _operation_id(operation, path, method)
    params = operation.get("parameters", [])
    params = [p for p in params if isinstance(p, dict) and p.get("in") in {"path", "query", "header"} and isinstance(p.get("name"), str)]
    path_params = [p for p in params if p["in"] == "path"]
    optional_params = [p for p in params if p["in"] in {"query", "header"}]
    used_names: set[str] = set()

    def unique_name(name: str) -> str:
        base = _python_param_name(name)
        candidate, suffix = base, 2
        while candidate in used_names or candidate in {"client", "body", "params", "headers"}:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used_names.add(candidate)
        return candidate

    names = {id(p): unique_name(p["name"]) for p in params}
    param_types: dict[int, tuple[str, str | None]] = {}
    for p in params:
        schema = _resolve_local_ref(document, p.get("schema"))
        param_types[id(p)] = _python_param_type(schema, is_path=(p["in"] == "path"))

    required_signature = [f"{names[id(p)]}: {param_types[id(p)][0]}" for p in path_params]
    required_keyword_signature = [f"{names[id(p)]}: {param_types[id(p)][0]}" for p in optional_params if p.get("required")]
    optional_signature: list[str] = []
    for p in optional_params:
        if not p.get("required"):
            ann = param_types[id(p)][0]
            opt_ann = "Any" if ann == "Any" else f"{ann} | None"
            optional_signature.append(f"{names[id(p)]}: {opt_ann} = None")

    has_body = isinstance(operation.get("requestBody"), dict) or any(isinstance(p, dict) and p.get("in") == "body" for p in operation.get("parameters", []))
    body_required = isinstance(operation.get("requestBody"), dict) and bool(operation["requestBody"].get("required"))
    if has_body:
        (required_keyword_signature if body_required else optional_signature).append("body: Any" if body_required else "body: Any = None")
    signature_text = ", ".join(required_signature)
    keyword_signature = required_keyword_signature + optional_signature
    if keyword_signature:
        signature_text += (", " if signature_text else "") + "*, " + ", ".join(keyword_signature)

    validation_lines: list[str] = []
    for p in path_params + optional_params:
        p_name = names[id(p)]
        _, check_kind = param_types[id(p)]
        is_opt = p["in"] != "path" and not p.get("required")
        prefix = f"if {p_name} is not None and " if is_opt else "if "
        if check_kind == "int":
            validation_lines.append(f"    {prefix}(isinstance({p_name}, bool) or not isinstance({p_name}, int)):")
            validation_lines.append(f"        raise TypeError({p['name']!r} + ' must be an integer (int).')")
        elif check_kind == "number":
            validation_lines.append(f"    {prefix}(isinstance({p_name}, bool) or not isinstance({p_name}, (int, float))):")
            validation_lines.append(f"        raise TypeError({p['name']!r} + ' must be a number (int or float).')")
        elif check_kind == "bool":
            validation_lines.append(f"    {prefix}not isinstance({p_name}, bool):")
            validation_lines.append(f"        raise TypeError({p['name']!r} + ' must be a boolean (bool).')")

    path_expression = repr(path)
    for parameter in path_params:
        original = parameter["name"]
        expression = "{" + original + "}"
        path_expression = f"{path_expression}.replace({expression!r}, quote(str({names[id(parameter)]}), safe=''))"
    query_values = [f"{p['name']!r}: {names[id(p)]}" for p in optional_params if p["in"] == "query"]
    header_values = [f"{p['name']!r}: {names[id(p)]}" for p in optional_params if p["in"] == "header"]
    body_arg = ", json=body" if has_body else ""
    security_json = repr(security)
    source_ref = operation.get("_source_reference", "")

    response_kind = "unknown"
    media_types: list[str] = []
    accept_header: str | None = None
    op_warnings: list[str] = []
    documented_errors: dict[int, str] = {}
    responses = operation.get("responses", {})
    if isinstance(responses, dict):
        success = next((value for status, value in responses.items() if str(status).startswith("2") and isinstance(value, dict)), None)
        content = success.get("content", {}) if isinstance(success, dict) else {}
        media_types = list(content) if isinstance(content, dict) else []
        json_media = next((m for m in media_types if "json" in m.lower()), None)
        non_json_media = [m for m in media_types if "json" not in m.lower()]
        if json_media:
            response_kind = "json"
            accept_header = json_media
            if non_json_media:
                op_warnings.append(
                    f"{method.upper()} {path}: documented response format(s) {', '.join(non_json_media)} "
                    f"are not parsed; generated client requests and parses JSON ({json_media}) only."
                )
        elif any(media.startswith("text/") for media in media_types):
            response_kind = "text"
            accept_header = next(media for media in media_types if media.startswith("text/"))
        elif media_types:
            response_kind = "bytes"
            if any("xml" in m.lower() for m in media_types):
                op_warnings.append(
                    f"{method.upper()} {path}: XML-only response ({', '.join(media_types)}) is returned as raw bytes; "
                    "XML parsing is not implemented in this MVP."
                )
        elif success is not None:
            response_kind = "empty"

        for status_key, resp_obj in responses.items():
            if not isinstance(resp_obj, dict):
                continue
            status_str = str(status_key)
            if status_str.isdigit() and int(status_str) >= 400:
                desc = resp_obj.get("description")
                if isinstance(desc, str) and desc.strip():
                    documented_errors[int(status_str)] = desc.strip()

    accept_arg = f", accept={accept_header!r}" if accept_header else ""
    errors_arg = f", documented_errors={documented_errors!r}" if documented_errors else ""
    validation_block = ("\n".join(validation_lines) + "\n") if validation_lines else ""
    format_note = ""
    if accept_header and any("json" not in m.lower() for m in media_types):
        format_note = f"\n    Note: Requests {accept_header}; other documented formats ({', '.join(m for m in media_types if 'json' not in m.lower())}) are not parsed."

    code = f'''"""Generated operation wrapper; source values are retained below."""

OPERATION_SUMMARY = {operation.get("summary")!r}
OPERATION_SOURCE = {source_ref!r}
OPERATION_ID = {operation.get("operationId")!r}
OPERATION_PATH = {path!r}
OPERATION_RESPONSE_MEDIA_TYPES = {media_types!r}
OPERATION_DOCUMENTED_ERRORS = {documented_errors!r}

from typing import Any
from urllib.parse import quote

from ..client import APIClient


def {function_name}(client: APIClient{", " + signature_text if signature_text else ""}) -> Any:
    """Call this operation.{format_note}"""
{validation_block}    path = {path_expression}
    query = {{{", ".join(query_values)}}}
    headers = {{{", ".join(header_values)}}}
    return client.request({method.upper()!r}, path, params=query, headers=headers{body_arg}, security={security_json}, response_kind={response_kind!r}{accept_arg}{errors_arg})
'''
    return function_name, code, op_warnings


DEFAULT_PACKAGE_NAME = "integration"
DEFAULT_TIMEOUT_SECONDS = 30
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
_PACKAGE_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _validate_package_name(package_name: str | None) -> str:
    if package_name is None:
        return DEFAULT_PACKAGE_NAME
    if not isinstance(package_name, str):
        raise GenerationInputError("Package name must be a valid Python module name.")
    candidate = package_name.strip()
    if (
        not candidate
        or len(candidate) > 64
        or not _PACKAGE_NAME_RE.fullmatch(candidate)
        or keyword.iskeyword(candidate)
        or (candidate.startswith("__") and candidate.endswith("__"))
    ):
        raise GenerationInputError(
            "Package name must be 1–64 characters, start with a lowercase letter or underscore, "
            "use only lowercase letters, numbers, and underscores, and not be a Python keyword."
        )
    return candidate


def _validate_timeout_seconds(timeout_seconds: int | None) -> int:
    if timeout_seconds is None:
        return DEFAULT_TIMEOUT_SECONDS
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
        raise GenerationInputError("Request timeout must be a whole number of seconds between 5 and 120.")
    if timeout_seconds < MIN_TIMEOUT_SECONDS or timeout_seconds > MAX_TIMEOUT_SECONDS:
        raise GenerationInputError("Request timeout must be between 5 and 120 seconds.")
    return timeout_seconds


def _config_source(
    servers: list[Any],
    auth: list[dict[str, str]],
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    source_url: str | None = None,
) -> tuple[str, bool, str | None]:
    server_url, server_url_stripped, relative_warning = _default_server_url(
        servers[0] if servers else None,
        source_url=source_url,
    )
    auth_lines: list[str] = []
    for item in auth:
        if item["kind"] in {"bearer", "oauth_bearer"}:
            auth_lines.append(f"    {item['name']!r}: {{'kind': 'bearer', 'token': os.getenv({item['env']!r})}},")
        elif item["kind"] == "basic":
            auth_lines.append(f"    {item['name']!r}: {{'kind': 'basic', 'username': os.getenv({item['username_env']!r}), 'password': os.getenv({item['password_env']!r})}},")
        else:
            auth_lines.append(f"    {item['name']!r}: {{'kind': 'api_key', 'location': {item['location']!r}, 'parameter': {item['parameter']!r}, 'value': os.getenv({item['env']!r})}},")
    source = f'''"""Environment based configuration. Never put credentials in source files."""

import os

BASE_URL = os.getenv("API_BASE_URL", {server_url!r})
TIMEOUT_SECONDS = float(os.getenv("API_TIMEOUT_SECONDS", "{timeout_seconds}"))
AUTH_CONFIG = {{
{chr(10).join(auth_lines)}
}}
'''
    return source, server_url_stripped, relative_warning


_STOPWORDS = {
    "a", "an", "and", "api", "app", "are", "as", "at", "be", "by", "call", "can", "client",
    "code", "data", "do", "for", "from", "generate", "get", "have", "i", "in", "integration",
    "into", "is", "it", "list", "me", "my", "need", "of", "on", "only", "or", "our", "please",
    "python", "read", "retrieve", "return", "should", "so", "that", "the", "this", "to", "use",
    "using", "want", "we", "when", "with", "would",
}

_DATE_TERMS = {"date", "dates", "range", "since", "until", "before", "after", "between", "weekly", "daily", "monthly"}
_PAGINATION_TERMS = {"page", "pages", "paginate", "pagination", "cursor", "offset", "limit", "all"}
_WRITE_TERMS = {"create", "update", "delete", "remove", "write", "submit", "post", "put", "patch", "sync back", "modify", "webhook", "webhooks"}
_UNSUPPORTED_FEATURE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(retr(?:y|ies)|backoff|rate[\s-]?limit)\b", re.I), "Automatic retries, backoff, and rate-limit handling are not generated in this MVP."),
    (re.compile(r"\b(async|asyncio|httpx\.asyncclient|await)\b", re.I), "Async client generation is not supported; the generated package uses synchronous httpx.Client."),
    (re.compile(r"\b(oauth\s*(?:exchange|flow|refresh)|pkce|token\s*refresh)\b", re.I), "Automated OAuth token exchange/refresh is not implemented; supply tokens via environment variables."),
    (re.compile(r"\b(pydantic|dataclass(?:es)?|typed\s*models?|response\s*models?)\b", re.I), "Generated Pydantic/typed response models are not included in this MVP."),
    (re.compile(r"\b(typescript|javascript|node|golang|go\s+client|java|rust)\b", re.I), "Only Python package output is supported in this MVP."),
    (re.compile(r"\b(postgres|mysql|sqlite|database|csv|excel|s3|cron|schedule(?:d)?|email|slack)\b", re.I), "External storage, export, notification, and scheduling workflows are outside the generated API client scope."),
]


def _tokenize_requirement(text: str) -> set[str]:
    tokens = {tok for tok in re.findall(r"[a-z0-9_]+", text.lower()) if len(tok) >= 2 and tok not in _STOPWORDS}
    # Light singular/plural normalization so "user" matches "users"
    expanded = set(tokens)
    for tok in tokens:
        if len(tok) > 3 and tok.endswith("s"):
            expanded.add(tok[:-1])
        elif len(tok) > 2:
            expanded.add(tok + "s")
    return expanded


def _operation_tokens(path: str, method: str, operation: dict[str, Any]) -> set[str]:
    parts: list[str] = [
        path,
        method,
        str(operation.get("operationId") or ""),
        str(operation.get("summary") or ""),
        str(operation.get("description") or ""),
    ]
    tags = operation.get("tags")
    if isinstance(tags, list):
        parts.extend(str(t) for t in tags)
    # Split camelCase operationIds into words too
    raw = re.sub(r"([a-z])([A-Z])", r"\1 \2", " ".join(parts))
    return _tokenize_requirement(raw)


def _analyze_requirement(
    requirement: str,
    all_ops: list[tuple[str, str, dict[str, Any], str]],
    selected_ops: list[tuple[str, str, dict[str, Any], list[list[str]]]],
    selected_function_map: dict[str, tuple[str, str]],
    has_explicit_pagination: bool,
) -> dict[str, Any] | None:
    cleaned = requirement.strip()
    if not cleaned:
        return None

    req_tokens = _tokenize_requirement(cleaned)
    raw_words = {tok for tok in re.findall(r"[a-z0-9_]+", cleaned.lower())}
    selected_refs = {op["_source_reference"] for _, _, op, _ in selected_ops}

    matched_selected: list[dict[str, Any]] = []
    matched_unselected: list[dict[str, Any]] = []
    matched_non_get: list[dict[str, Any]] = []
    matched_params: list[dict[str, str]] = []
    unfulfilled: list[str] = []

    for path, method, op, source_ref in all_ops:
        op_tokens = _operation_tokens(path, method, op)
        overlap = sorted(req_tokens & op_tokens)
        if not overlap:
            continue
        entry = {
            "source_reference": source_ref,
            "method": method.upper(),
            "path": path,
            "operation_id": op.get("operationId"),
            "summary": op.get("summary"),
            "matched_terms": overlap[:6],
        }
        if method != "get":
            matched_non_get.append(entry)
        elif source_ref in selected_refs:
            fn_name, module = selected_function_map[source_ref]
            entry["function_name"] = fn_name
            entry["module"] = module
            matched_selected.append(entry)
        else:
            matched_unselected.append(entry)

    # Check parameter matches across selected operations
    documented_date_param = False
    documented_paging_param = False
    for path, _, op, _ in selected_ops:
        for param in op.get("parameters", []):
            if not isinstance(param, dict) or not isinstance(param.get("name"), str):
                continue
            p_name = param["name"]
            p_norm = p_name.lower().replace("-", "_")
            if any(term in p_norm for term in ("date", "since", "until", "from", "to", "start", "end", "min_", "max_")):
                documented_date_param = True
            if p_norm in {"after", "before", "cursor", "limit", "offset", "page", "page_size", "pagesize", "per_page", "perpage", "start_cursor"}:
                documented_paging_param = True
            if p_norm in req_tokens or (req_tokens & _tokenize_requirement(str(param.get("description") or ""))):
                matched_params.append({
                    "operation": path,
                    "name": p_name,
                    "in": str(param.get("in", "")),
                    "required": "true" if param.get("required") else "false",
                })

    if raw_words & _DATE_TERMS and not documented_date_param:
        unfulfilled.append(
            "Date-range filtering was requested, but none of the selected GET operations document date/time filter parameters."
        )
    if (raw_words & _PAGINATION_TERMS) and not has_explicit_pagination and not documented_paging_param:
        unfulfilled.append(
            "Pagination was requested, but the selected operations do not document pagination parameters or explicit x-pagination metadata."
        )
    elif (raw_words & _PAGINATION_TERMS) and not has_explicit_pagination:
        unfulfilled.append(
            "Pagination-like parameters exist, but no explicit x-pagination mapping is documented, so automatic pagination traversal was not generated."
        )

    if matched_non_get:
        names = ", ".join(f"{item['method']} {item['path']}" for item in matched_non_get[:4])
        unfulfilled.append(
            f"Matching non-GET operation(s) ({names}) are read-excluded in this MVP (GET operations only)."
        )
    elif (raw_words & _WRITE_TERMS) or "sync back" in cleaned.lower():
        unfulfilled.append(
            "Write/mutation or webhook behavior was requested, which is unavailable in this read-only GET MVP."
        )

    if matched_unselected:
        names = ", ".join(f"{item['method']} {item['path']}" for item in matched_unselected[:4])
        unfulfilled.append(
            f"Matching documented GET operation(s) not currently selected in Configure: {names}."
        )

    for pattern, note in _UNSUPPORTED_FEATURE_PATTERNS:
        if pattern.search(cleaned):
            unfulfilled.append(note)

    if not matched_selected:
        if not unfulfilled:
            unfulfilled.append(
                "No selected GET operation matched the custom requirement wording; review operations in Configure."
            )
        status = "unfulfilled"
    elif unfulfilled:
        status = "partial"
    else:
        status = "fulfilled"

    return {
        "original_text": cleaned,
        "status": status,
        "matched_selected_operations": matched_selected,
        "matched_unselected_operations": matched_unselected,
        "matched_non_get_operations": matched_non_get,
        "matched_parameters": matched_params[:20],
        "unfulfilled_notes": unfulfilled,
        "helper_module": None,
    }


def _requirement_helper_source(
    pkg: str,
    analysis: dict[str, Any],
    selected_ops_by_ref: dict[str, tuple[str, str, dict[str, Any]]],
    document: dict[str, Any] | None = None,
) -> str:
    matched = analysis["matched_selected_operations"]
    imports = [f"from .operations.{item['module']} import {item['function_name']}" for item in matched]
    param_defs: list[str] = []
    call_blocks: list[str] = []
    for item in matched:
        ref = item["source_reference"]
        fn_name = item["function_name"]
        _, _, op = selected_ops_by_ref[ref]
        req_args: list[str] = []
        used: set[str] = set()
        for param in op.get("parameters", []):
            if not isinstance(param, dict) or not param.get("required") or param.get("in") not in {"path", "query", "header"}:
                continue
            p_name = _python_param_name(str(param["name"]))
            arg_name = f"{fn_name}_{p_name}"
            while arg_name in used:
                arg_name += "_2"
            used.add(arg_name)
            p_schema = _resolve_local_ref(document, param.get("schema"))
            py_type, _ = _python_param_type(p_schema, is_path=(param["in"] == "path"))
            param_defs.append(f"{arg_name}: {py_type}")
            if param["in"] == "path":
                req_args.append(arg_name)
            else:
                req_args.append(f"{p_name}={arg_name}")
        call_expr = f"{fn_name}(client{', ' + ', '.join(req_args) if req_args else ''})"
        call_blocks.append(f"        {fn_name!r}: {call_expr},")

    sig_extra = (", *, " + ", ".join(param_defs)) if param_defs else ""
    limitations = "\n".join(f"# - {note}" for note in analysis["unfulfilled_notes"]) or "# - None recorded."
    safe_req = analysis["original_text"].replace('"""', '\\"\\"\\"')
    return f'''"""Requirement-aligned read-only helper scaffold.

Derived deterministically from the uploaded OpenAPI specification and custom requirement:
{safe_req}

Recorded limitations (not invented or fabricated):
{limitations}
"""

from typing import Any

from .client import APIClient
{chr(10).join(imports)}


def run_requirement_workflow(client: APIClient{sig_extra}) -> dict[str, Any]:
    """Call the selected GET operations matched to the project requirement."""
    return {{
{chr(10).join(call_blocks)}
    }}
'''


def generate_package(
    document: dict[str, Any],
    selected_ids: list[str],
    filename: str,
    project_name: str,
    *,
    include_readme: bool = True,
    include_env_example: bool = True,
    package_name: str = DEFAULT_PACKAGE_NAME,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    requirement: str = "",
    source_url: str | None = None,
) -> dict[str, Any]:
    """Generate source files and metadata from an already validated OpenAPI document."""
    if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
        raise GenerationInputError("The stored OpenAPI document is unavailable. Upload the specification again before generating.")
    pkg = _validate_package_name(package_name)
    timeout = _validate_timeout_seconds(timeout_seconds)
    selected = set(selected_ids)
    if not selected:
        raise GenerationInputError("Select at least one operation before generating the Python package.")

    operations: list[tuple[str, str, dict[str, Any], list[list[str]]]] = []
    all_documented_ops: list[tuple[str, str, dict[str, Any], str]] = []
    skipped: list[str] = []
    for path, path_item in document["paths"].items():
        if not isinstance(path_item, dict):
            continue
        for method in ("get", "put", "post", "delete", "patch", "options", "head", "trace"):
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue
            source_ref = f"#/paths/{str(path).replace('~', '~0').replace('/', '~1')}/{method}"
            all_documented_ops.append((path, method, operation, source_ref))
            if source_ref not in selected:
                continue
            if method != "get":
                skipped.append(f"{method.upper()} {path}: write/non-GET operations are not generated in this MVP.")
                continue
            inherited = path_item.get("parameters", []) if isinstance(path_item.get("parameters"), list) else []
            own = operation.get("parameters", []) if isinstance(operation.get("parameters"), list) else []
            merged: dict[tuple[str, str], dict[str, Any]] = {}
            for item in inherited + own:
                if not isinstance(item, dict):
                    continue
                if isinstance(item.get("$ref"), str):
                    ref = item["$ref"]
                    if ref.startswith("#/components/parameters/"):
                        target: Any = document
                        try:
                            for token in ref[2:].split("/"):
                                target = target[token.replace("~1", "/").replace("~0", "~")]
                            item = target
                        except (KeyError, TypeError):
                            skipped.append(f"{source_ref}: unresolved parameter reference {ref}; operation source retained but parameter omitted.")
                            continue
                if item.get("in") in {"path", "query", "header"} and isinstance(item.get("name"), str):
                    merged[(item["in"], item["name"])] = item
            normalized = {**operation, "parameters": list(merged.values()), "_source_reference": source_ref}
            operations.append((path, method, normalized, _security_for(operation, document)))

    unknown = selected - {f"#/paths/{str(path).replace('~', '~0').replace('/', '~1')}/{method}" for path, item in document["paths"].items() if isinstance(item, dict) for method, op in item.items() if method in {"get", "put", "post", "delete", "patch", "options", "head", "trace"} and isinstance(op, dict)}
    if unknown:
        raise GenerationInputError("Some selected operations no longer match the stored OpenAPI specification. Re-upload the original specification.")
    if not operations and not skipped:
        raise GenerationInputError("No selected GET operations are available for package generation.")
    if not operations:
        raise GenerationInputError("The selection contains no GET operations. Select a GET operation to generate a read-only package.")

    auth, auth_warnings = _auth_metadata(document)
    files: dict[str, str] = {}
    operation_exports: list[str] = []
    operation_functions: list[tuple[str, str, dict[str, Any]]] = []
    selected_function_map: dict[str, tuple[str, str]] = {}
    selected_ops_by_ref: dict[str, tuple[str, str, dict[str, Any]]] = {}
    used_function_names: set[str] = set()
    for path, method, operation, security in operations:
        function_name = _operation_id(operation, path, method)
        base_name = function_name
        suffix = 2
        while function_name in used_function_names:
            function_name = f"{base_name}_{suffix}"
            suffix += 1
        used_function_names.add(function_name)
        function_name, source, op_warnings = _operation_source(path, method, operation, security, function_name, document=document)
        skipped.extend(op_warnings)
        source_hash = hashlib.sha256(operation["_source_reference"].encode()).hexdigest()[:8]
        module = f"{function_name}_{source_hash}"
        files[f"{pkg}/operations/{module}.py"] = source
        operation_exports.append(f"from .{module} import {function_name}")
        operation_functions.append((function_name, path, operation))
        selected_function_map[operation["_source_reference"]] = (function_name, module)
        selected_ops_by_ref[operation["_source_reference"]] = (path, method, operation)
    files[f"{pkg}/operations/__init__.py"] = '"""Selected API operations."""\n\n' + "\n".join(operation_exports) + "\n"
    files[f"{pkg}/__init__.py"] = '"""Generated OpenAPI integration package."""\n\nfrom .client import APIClient\n\n__all__ = ["APIClient"]\n'
    config_source, server_url_stripped, relative_server_warning = _config_source(document.get("servers", []), auth, timeout, source_url=source_url)
    if relative_server_warning:
        skipped.append(relative_server_warning)
    files[f"{pkg}/config.py"] = config_source
    files[f"{pkg}/auth.py"] = '''"""Authentication configuration helpers; OAuth exchanges are intentionally not implemented."""

from .config import AUTH_CONFIG


def configured_auth() -> dict:
    """Return only documented schemes with credentials present in the environment."""
    result = {}
    for name, value in AUTH_CONFIG.items():
        kind = value.get("kind")
        ready = ((kind == "api_key" and value.get("value"))
                 or (kind == "bearer" and value.get("token"))
                 or (kind == "basic" and value.get("username") and value.get("password")))
        if ready:
            result[name] = value
    return result
'''
    files[f"{pkg}/exceptions.py"] = '''"""Errors raised by the generated API client."""


class IntegrationAPIError(RuntimeError):
    """An HTTP request failed or returned an invalid response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_text: str | None = None,
        method: str | None = None,
        path: str | None = None,
        documented_description: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_text = response_text
        self.method = method
        self.path = path
        self.documented_description = documented_description


class MissingCredentialsError(IntegrationAPIError):
    """A documented security scheme has no matching environment credentials."""
'''
    files[f"{pkg}/client.py"] = '''"""Reusable HTTP client for the documented API."""

import logging
from typing import Any

import httpx

from .auth import configured_auth
from .config import BASE_URL, TIMEOUT_SECONDS
from .exceptions import IntegrationAPIError, MissingCredentialsError

logger = logging.getLogger("__LOGGER_NAME__")'''.replace("__LOGGER_NAME__", f"generated_{pkg}") + '''


class APIClient:
    def __init__(self, base_url: str = BASE_URL, timeout: float = TIMEOUT_SECONDS) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout)
        self._timeout = timeout
        self._auth = configured_auth()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "APIClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any],
        headers: dict[str, Any],
        json: Any = None,
        security: list[list[str]] | None = None,
        response_kind: str = "unknown",
        accept: str | None = None,
        documented_errors: dict[int, str] | None = None,
    ) -> Any:
        request_headers = {key: value for key, value in headers.items() if value is not None}
        if accept and not any(key.lower() == "accept" for key in request_headers):
            request_headers["Accept"] = accept
        request_params = {key: value for key, value in params.items() if value is not None}
        basic_auth = None
        alternatives = security or []
        if alternatives:
            configured = None
            for alternative in alternatives:
                if all(name in self._auth for name in alternative):
                    configured = alternative
                    break
            if configured is None:
                raise MissingCredentialsError("Configure environment credentials for one documented authentication option.")
            for name in configured:
                scheme = self._auth[name]
                if scheme["kind"] == "bearer":
                    request_headers["Authorization"] = f"Bearer {scheme['token']}"
                elif scheme["kind"] == "basic":
                    basic_auth = (scheme["username"], scheme["password"])
                elif scheme["location"] == "header":
                    request_headers[scheme["parameter"]] = scheme["value"]
                else:
                    request_params[scheme["parameter"]] = scheme["value"]
        logger.info("Requesting %s %s", method, path)
        try:
            response = self._client.request(method, path, params=request_params, headers=request_headers, json=json, auth=basic_auth)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.error("API request timed out on %s %s after %ss", method, path, self._timeout)
            raise IntegrationAPIError(
                f"Request timed out after {self._timeout}s on {method} {path}.",
                method=method,
                path=path,
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if getattr(exc, "response", None) is not None else getattr(exc, "status_code", None)
            raw_text = ""
            if getattr(exc, "response", None) is not None:
                try:
                    raw_text = (exc.response.text or "").strip()
                except Exception:
                    raw_text = ""
            snippet = raw_text[:300] if raw_text else None
            doc_desc = documented_errors.get(status_code) if (documented_errors and isinstance(status_code, int)) else None
            parts = [f"HTTP {status_code} on {method} {path}" if status_code is not None else f"HTTP error on {method} {path}"]
            if doc_desc:
                parts.append(doc_desc)
            if snippet:
                parts.append(snippet)
            logger.error("API request failed: HTTP %s on %s %s", status_code, method, path)
            raise IntegrationAPIError(
                ": ".join(parts),
                status_code=status_code,
                response_text=snippet,
                method=method,
                path=path,
                documented_description=doc_desc,
            ) from exc
        except httpx.HTTPError as exc:
            logger.error("API request failed: %s on %s %s", exc.__class__.__name__, method, path)
            raise IntegrationAPIError(
                f"API request failed ({exc.__class__.__name__}) on {method} {path}.",
                method=method,
                path=path,
            ) from exc
        if response_kind == "empty" or response.status_code == 204:
            return None
        if response_kind == "text":
            return response.text
        if response_kind == "bytes":
            return response.content
        if response_kind == "json":
            content_type = ""
            if getattr(response, "headers", None) is not None:
                content_type = str(response.headers.get("content-type", "") or "").split(";", 1)[0].strip().lower()
            if content_type and "json" not in content_type:
                raise IntegrationAPIError(
                    f"Expected JSON response on {method} {path}, but received Content-Type '{content_type}'.",
                    status_code=response.status_code,
                    method=method,
                    path=path,
                )
            try:
                return response.json()
            except ValueError as exc:
                raise IntegrationAPIError(
                    f"The API response on {method} {path} was not valid JSON.",
                    status_code=response.status_code,
                    method=method,
                    path=path,
                ) from exc
        return response.content
'''
    files["requirements.txt"] = "httpx>=0.27,<1.0\n"
    server_url, _, _ = _default_server_url(document.get("servers", [None])[0] if document.get("servers") else None, source_url=source_url)
    env_lines = ["API_BASE_URL=" + server_url, f"API_TIMEOUT_SECONDS={timeout}"]
    for item in auth:
        if item.get("env"):
            env_lines.append(f"{item['env']}=")
        if item.get("username_env"):
            env_lines.extend([f"{item['username_env']}=", f"{item['password_env']}="])
    if include_env_example:
        files[".env.example"] = "\n".join(env_lines) + "\n"
    has_explicit_pagination = any(isinstance(operation.get("x-pagination"), dict) for _, _, operation, _ in operations)
    if has_explicit_pagination:
        files[f"{pkg}/pagination.py"] = '''"""Generic pagination helper. The caller supplies only documented field names."""

from collections.abc import Callable, Iterator
from typing import Any


def iter_documented_pages(fetch_page: Callable[[Any], tuple[Any, Any]], initial_cursor: Any = None) -> Iterator[Any]:
    """Yield pages using the cursor extraction defined by the caller/specification."""
    cursor = initial_cursor
    while True:
        page, next_cursor = fetch_page(cursor)
        yield page
        if next_cursor is None:
            return
        cursor = next_cursor
'''
    source_digest = hashlib.sha256(repr(document).encode("utf-8")).hexdigest()
    spec_name = document.get("info", {}).get("title", "API") if isinstance(document.get("info"), dict) else "API"
    op_lines = "\n".join(f"- `{method.upper()} {path}` — {operation.get('summary') or 'summary not documented'} (source `{operation['_source_reference']}`; operationId `{operation.get('operationId') or 'not documented'}`)" for path, method, operation, _ in operations)
    pagination_names = {"after", "before", "cursor", "limit", "offset", "page", "page_size", "pagesize", "per_page", "perpage", "start_cursor"}
    if server_url_stripped:
        skipped.append("Credentials, query parameters, and fragments were removed from the documented server URL; provide required non-secret URL configuration through API_BASE_URL.")
    pagination_hints = any(
        any(str(parameter.get("name", "")).casefold().replace("-", "_") in pagination_names
            for parameter in operation.get("parameters", []) if isinstance(parameter, dict))
        or any(any(term in (str(header) + " " + str(value.get("description", ""))).casefold()
                       for term in ("next", "cursor", "pagination"))
               for response in (operation.get("responses", {}) or {}).values() if isinstance(response, dict)
               for header, value in (response.get("headers", {}) or {}).items() if isinstance(value, dict))
        for _, _, operation, _ in operations
    )
    if not has_explicit_pagination and pagination_hints:
        skipped.append("Pagination-like parameters are documented, but no explicit x-pagination mapping defines traversal; no automatic pagination behavior was generated.")
    requirement_analysis = plan_requirement(
        requirement,
        all_documented_ops,
        operations,
        selected_function_map,
        has_explicit_pagination,
        fallback_analyzer=_analyze_requirement,
    )
    if requirement_analysis is not None:
        if requirement_analysis["matched_selected_operations"]:
            helper_path = f"{pkg}/requirement_helpers.py"
            files[helper_path] = _requirement_helper_source(pkg, requirement_analysis, selected_ops_by_ref, document)
            requirement_analysis["helper_module"] = helper_path
        for note in requirement_analysis["unfulfilled_notes"]:
            skipped.append(f"Requirement note: {note}")
    warning_lines = "\n".join(f"- {warning}" for warning in skipped + auth_warnings) or "- None."
    auth_line_items = []
    for item in auth:
        scopes_note = f" Documented scopes: {item['scopes']}." if item.get("scopes") else ""
        auth_line_items.append(f"- `{item['name']}` ({item['kind']}): configure `{item.get('env') or item.get('username_env')}` in your environment.{scopes_note}")
    auth_lines = "\n".join(auth_line_items) or "- No security schemes documented in the specification."
    usage_imports = ", ".join(function_name for function_name, _, _ in operation_functions)
    sample_function, sample_path, sample_operation = operation_functions[0]
    sample_args: list[str] = []
    for parameter in sample_operation.get("parameters", []):
        if not isinstance(parameter, dict) or not parameter.get("required") or parameter.get("in") not in {"path", "query", "header"}:
            continue
        param_name = _python_param_name(str(parameter["name"]))
        p_schema = _resolve_local_ref(document, parameter.get("schema"))
        _, check_kind = _python_param_type(p_schema, is_path=(parameter["in"] == "path"))
        if check_kind == "int":
            value = "1"
        elif check_kind == "number":
            value = "1.0"
        elif check_kind == "bool":
            value = "True"
        elif isinstance(p_schema, dict) and p_schema.get("type") == "array":
            value = "[]"
        elif isinstance(p_schema, dict) and p_schema.get("type") == "object":
            value = "{}"
        else:
            value = '"<documented-value>"'
        sample_args.append(value if parameter["in"] == "path" else f"{param_name}={value}")
    if isinstance(sample_operation.get("requestBody"), dict) and sample_operation["requestBody"].get("required"):
        sample_args.append("body={}")
    usage_call = f"{sample_function}(client{', ' if sample_args else ''}{', '.join(sample_args)})"
    if include_readme:
        files["README.md"] = f'''# {project_name}

Generated deterministic Python integration for **{spec_name}**.

This package was generated from `{filename}` (SHA-256 `{source_digest}`). It does not make provider calls during generation and generation does not verify provider connectivity.

## Install

Use Python 3.10 or newer, create a virtual environment, then install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and export its values in your shell. The package reads environment variables directly; it does not load `.env` files automatically.

## Configuration and authentication

Set `API_BASE_URL` to a server documented by the specification and `API_TIMEOUT_SECONDS` to a positive timeout. Never commit credentials.

{auth_lines}

OAuth token exchange is not implemented. For OAuth schemes, supply an access token separately through the documented placeholder variable. Unsupported schemes are listed below.

## Usage

```python
from {pkg} import APIClient
from {pkg}.operations import {usage_imports}

with APIClient() as client:
    result = {usage_call}
```

The example call above sends a request only when you run it locally. Only selected GET operations are generated. Required path parameters are positional; documented query/header parameters are keyword-only. Supply a JSON request body only if one is documented.

## Included operations

{op_lines}
{
    (
        chr(10) + "## Custom requirement analysis" + chr(10) + chr(10)
        + f"Original requirement: {requirement_analysis['original_text']}" + chr(10) + chr(10)
        + (
            f"Interpreter: Gemini (`{requirement_analysis['interpreter_model']}`)"
            if requirement_analysis.get("interpreter") == "gemini"
            else "Interpreter: deterministic fallback"
        )
        + (
            f" (confidence: {requirement_analysis['confidence']})"
            if requirement_analysis.get("confidence")
            else ""
        )
        + chr(10) + chr(10)
        + f"Status: **{requirement_analysis['status']}**"
        + (f" — helper module: `{requirement_analysis['helper_module']}` (`run_requirement_workflow`)." if requirement_analysis.get("helper_module") else " — no matching selected GET operation helper generated.")
        + chr(10) + chr(10)
        + (
            "Matched selected operations: "
            + ", ".join(f"`{m['method']} {m['path']}` (`{m['function_name']}`)" for m in requirement_analysis["matched_selected_operations"])
            if requirement_analysis["matched_selected_operations"]
            else "Matched selected operations: None."
        )
        + (
            chr(10) + chr(10) + "Explicit limitations:" + chr(10)
            + chr(10).join(f"- {note}" for note in requirement_analysis["unfulfilled_notes"])
            if requirement_analysis["unfulfilled_notes"]
            else ""
        )
        + chr(10)
    )
    if requirement_analysis is not None
    else ""
}
## Pagination

Pagination helpers are included only when the specification provides an explicit `x-pagination` object. Ambiguous pagination hints are not turned into guessed request behavior.

## Unsupported or ambiguous details

{warning_lines}

Operation modules retain their OpenAPI JSON Pointer source references. Review this generated package before use. No generated code was executed and no live API connectivity was tested.
'''
    return {
        "files": files,
        "operation_ids": [operation["_source_reference"] for _, _, operation, _ in operations],
        "documented_operation_ids": [operation.get("operationId") for _, _, operation, _ in operations],
        "source_references": [operation["_source_reference"] for _, _, operation, _ in operations],
        "warnings": skipped + auth_warnings,
        "source_digest": source_digest,
        "options": {
            "include_readme": include_readme,
            "include_env_example": include_env_example,
            "package_name": pkg,
            "timeout_seconds": timeout,
        },
        "requirement_analysis": requirement_analysis,
    }
