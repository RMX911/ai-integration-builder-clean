"""Parse and normalize uploaded OpenAPI and Swagger specifications."""

from __future__ import annotations

import json
from typing import Any

import yaml

MAX_SPEC_BYTES = 2 * 1024 * 1024
HTTP_METHODS = ("get", "put", "post", "delete", "patch", "options", "head", "trace")
PAGINATION_PARAMETER_NAMES = {
    "after",
    "before",
    "cursor",
    "limit",
    "offset",
    "page",
    "page_size",
    "pagesize",
    "per_page",
    "perpage",
    "start_cursor",
}


class SpecInputError(ValueError):
    """An upload cannot be decoded, validated, or safely normalized."""


class ValidatorUnavailable(RuntimeError):
    """The declared OpenAPI validator dependency is missing from the environment."""


def _validate_openapi(document: dict[str, Any]) -> None:
    try:
        from openapi_spec_validator import validate
    except ImportError as exc:
        raise ValidatorUnavailable(
            "OpenAPI validation is unavailable. Install backend dependencies with "
            "python -m pip install -r backend/requirements.txt and retry."
        ) from exc
    validate(document)


def _json_pointer(parts: list[str | int]) -> str:
    escaped = [str(part).replace("~", "~0").replace("/", "~1") for part in parts]
    return "#/" + "/".join(escaped)


def _reject_external_refs(value: Any, path: str = "#", ancestors: frozenset[int] = frozenset()) -> None:
    if isinstance(value, dict):
        if id(value) in ancestors:
            raise SpecInputError(f"Recursive YAML aliases are not supported near {path}. Remove the alias cycle and retry.")
        ref = value.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#/"):
            raise SpecInputError(
                f"External reference '{ref}' at {path} is not supported. "
                "Bundle referenced files into one OpenAPI document and upload it again."
            )
        next_ancestors = ancestors | {id(value)}
        for key, child in value.items():
            _reject_external_refs(child, f"{path}/{key}", next_ancestors)
    elif isinstance(value, list):
        if id(value) in ancestors:
            raise SpecInputError(f"Recursive YAML aliases are not supported near {path}. Remove the alias cycle and retry.")
        next_ancestors = ancestors | {id(value)}
        for index, child in enumerate(value):
            _reject_external_refs(child, f"{path}/{index}", next_ancestors)


def decode_and_validate(filename: str, content: bytes) -> dict[str, Any]:
    """Decode JSON/YAML and validate it as OpenAPI or Swagger."""
    if len(content) > MAX_SPEC_BYTES:
        raise SpecInputError("The file is larger than the 2 MB upload limit. Export a smaller specification and retry.")
    if not content.strip():
        raise SpecInputError("The uploaded file is empty. Choose a non-empty OpenAPI JSON or YAML file.")

    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in {"json", "yaml", "yml"}:
        raise SpecInputError("Unsupported file type. Upload a .json, .yaml, or .yml specification.")

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SpecInputError("The file must use UTF-8 text encoding.") from exc

    try:
        document = json.loads(text) if extension == "json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        detail = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise SpecInputError(f"Could not parse the {extension.upper()} file: {detail}") from exc

    if not isinstance(document, dict):
        raise SpecInputError("The document root must be an object containing an OpenAPI or Swagger specification.")

    _reject_external_refs(document)
    try:
        _validate_openapi(document)
    except ValidatorUnavailable:
        raise
    except Exception as exc:
        detail = str(exc).strip().splitlines()[0]
        raise SpecInputError(
            f"This document is not a valid OpenAPI or Swagger specification: {detail}. "
            "Check the cited field and upload the corrected file."
        ) from exc
    return document


def _resolve_ref(document: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    if not isinstance(value, dict) or not isinstance(value.get("$ref"), str):
        return value, None
    ref = value["$ref"]
    if not ref.startswith("#/"):
        return value, ref
    target: Any = document
    try:
        for token in ref[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            target = target[token] if isinstance(target, dict) else target[int(token)]
    except (KeyError, IndexError, TypeError, ValueError):
        return value, ref
    if not isinstance(target, dict):
        return value, ref
    return {**target, **{k: v for k, v in value.items() if k != "$ref"}}, ref


def _resolve_schema(document: dict[str, Any], schema: Any, depth: int = 0, seen: frozenset[str] = frozenset()) -> Any:
    if isinstance(schema, list):
        return [_resolve_schema(document, item, depth, seen) for item in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str):
        if depth >= 5 or ref in seen:
            return {"$ref": ref, "resolution": "recursive or depth limit reached"}
        resolved, canonical_ref = _resolve_ref(document, schema)
        if resolved is schema:
            return {"$ref": ref, "resolution": "unresolved"}
        result = _resolve_schema(document, resolved, depth + 1, seen | {ref})
        if isinstance(result, dict):
            result["$ref"] = canonical_ref or ref
        return result
    return {key: _resolve_schema(document, item, depth + 1, seen) if isinstance(item, (dict, list)) else item
            for key, item in schema.items()}


def _schema_content(document: dict[str, Any], content: Any, pointer: list[str | int]) -> list[dict[str, Any]]:
    if not isinstance(content, dict):
        return []
    result = []
    for media_type, media in content.items():
        media = media if isinstance(media, dict) else {}
        schema = media.get("schema")
        result.append({
            "media_type": media_type,
            "schema": _resolve_schema(document, schema) if schema is not None else None,
            "source_reference": _json_pointer(pointer + [media_type, "schema"]) if schema is not None else None,
        })
    return result


def _swagger_content(document: dict[str, Any], schema: Any, media_types: Any, pointer: list[str | int]) -> list[dict[str, Any]]:
    if schema is None:
        return []
    types = media_types if isinstance(media_types, list) else []
    return [{
        "media_type": media_type,
        "schema": _resolve_schema(document, schema),
        "source_reference": _json_pointer(pointer + ["schema"]),
    } for media_type in types] or [{
        "media_type": None,
        "schema": _resolve_schema(document, schema),
        "source_reference": _json_pointer(pointer + ["schema"]),
    }]


def _parameters(document: dict[str, Any], inherited: Any, operation: Any, path_pointer: list[str | int], operation_pointer: list[str | int]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    entries = []
    if isinstance(inherited, list):
        entries.extend((value, path_pointer + ["parameters", index]) for index, value in enumerate(inherited))
    if isinstance(operation, dict) and isinstance(operation.get("parameters"), list):
        entries.extend((value, operation_pointer + ["parameters", index])
                       for index, value in enumerate(operation["parameters"]))
    for raw, pointer in entries:
        parameter, ref = _resolve_ref(document, raw)
        if not isinstance(parameter, dict) or parameter.get("in") not in {"path", "query", "header"}:
            continue
        name = parameter.get("name")
        if not isinstance(name, str):
            continue
        schema = parameter.get("schema")
        if schema is None and isinstance(parameter.get("content"), dict):
            schema = next((media.get("schema") for media in parameter["content"].values()
                           if isinstance(media, dict) and "schema" in media), None)
        key = (parameter["in"], name)
        merged[key] = {
            "name": name,
            "in": parameter["in"],
            "required": bool(parameter.get("required", False)),
            "description": parameter.get("description"),
            "schema": _resolve_schema(document, schema) if schema is not None else None,
            "source_reference": _json_pointer(pointer),
            "definition_reference": ref,
            "documented": True,
        }
    return list(merged.values())


def _pagination(operation: dict[str, Any], parameters: list[dict[str, Any]], responses: list[dict[str, Any]], pointer: list[str | int]) -> dict[str, Any]:
    explicit_parameters = [parameter for parameter in parameters
                           if parameter["name"].casefold().replace("-", "_") in PAGINATION_PARAMETER_NAMES]
    extensions = {key: value for key, value in operation.items() if key.lower() == "x-pagination" or key.lower().startswith("x-pagination-")}
    response_hints = []
    for response in responses:
        for header in response.get("headers", []):
            description = str(header.get("description") or "")
            name = str(header.get("name") or "")
            if any(term in (name + " " + description).casefold() for term in ("next page", "next-page", "pagination", "next cursor")):
                response_hints.append(header)
    documented = bool(explicit_parameters or extensions or response_hints)
    return {
        "documented": documented,
        "status": "documented" if documented else "not_documented",
        "parameters": explicit_parameters,
        "response_headers": response_hints,
        "extensions": extensions,
        "source_reference": _json_pointer(pointer) if documented else None,
    }


def build_catalogue(document: dict[str, Any], filename: str) -> dict[str, Any]:
    """Create a stable UI catalogue without inferring missing API details."""
    info = document.get("info") if isinstance(document.get("info"), dict) else {}
    is_swagger2 = str(document.get("swagger", "")).startswith("2.")
    servers: list[dict[str, Any]] = []
    if isinstance(document.get("servers"), list):
        servers = [{
            "url": server.get("url"),
            "description": server.get("description"),
            "variables": server.get("variables", {}),
            "source_reference": _json_pointer(["servers", index]),
            "documented": True,
        } for index, server in enumerate(document["servers"]) if isinstance(server, dict)]
    elif is_swagger2 and document.get("host"):
        host = str(document["host"])
        base_path = str(document.get("basePath", ""))
        schemes = document.get("schemes") if isinstance(document.get("schemes"), list) else []
        urls = [f"{scheme}://{host}{base_path}" for scheme in schemes]
        servers = [{
            "url": url if urls else f"{host}{base_path}",
            "description": None,
            "variables": {},
            "source_reference": _json_pointer(["host"]),
            "documented": True,
            "protocol_documented": bool(urls),
        } for url in (urls or [None])]

    security_schemes = document.get("components", {}).get("securitySchemes", {})
    if is_swagger2:
        security_schemes = document.get("securityDefinitions", {})
    auth_schemes = []
    if isinstance(security_schemes, dict):
        for name, scheme in security_schemes.items():
            if not isinstance(scheme, dict):
                continue
            flows = scheme.get("flows") if isinstance(scheme.get("flows"), dict) else {}
            if is_swagger2 and scheme.get("type") == "oauth2":
                flow_name = scheme.get("flow")
                flows = {flow_name: {"scopes": scheme.get("scopes", {})}} if flow_name else {}
            scopes = []
            for flow_name, flow in flows.items():
                if isinstance(flow, dict) and isinstance(flow.get("scopes"), dict):
                    scopes.extend({"name": scope, "description": description, "flow": flow_name}
                                  for scope, description in flow["scopes"].items())
            pointer = (["securityDefinitions", name] if is_swagger2
                       else ["components", "securitySchemes", name])
            auth_schemes.append({
                "name": name,
                "type": scheme.get("type"),
                "description": scheme.get("description"),
                "in": scheme.get("in"),
                "parameter_name": scheme.get("name"),
                "scheme": scheme.get("scheme"),
                "bearer_format": scheme.get("bearerFormat"),
                "open_id_connect_url": scheme.get("openIdConnectUrl"),
                "scopes": scopes,
                "scopes_status": "documented" if scopes else "not_documented",
                "source_reference": _json_pointer(pointer),
            })

    tag_by_name: dict[str, dict[str, Any]] = {}
    if isinstance(document.get("tags"), list):
        for index, tag in enumerate(document["tags"]):
            if isinstance(tag, dict) and isinstance(tag.get("name"), str):
                tag_by_name[tag["name"]] = {
                    "name": tag["name"],
                    "description": tag.get("description"),
                    "source_reference": _json_pointer(["tags", index]),
                    "documented": True,
                }

    operations: list[dict[str, Any]] = []
    paths = document.get("paths") if isinstance(document.get("paths"), dict) else {}
    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        path_pointer = ["paths", path]
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue
            operation_pointer = path_pointer + [method]
            source_reference = _json_pointer(operation_pointer)
            tags = operation.get("tags") if isinstance(operation.get("tags"), list) else []
            for tag in tags:
                if isinstance(tag, str) and tag not in tag_by_name:
                    tag_by_name[tag] = {
                        "name": tag,
                        "description": None,
                        "source_reference": source_reference + "/tags",
                        "documented": True,
                    }

            parameters = _parameters(document, path_item.get("parameters"), operation, path_pointer, operation_pointer)
            request_body = None
            if isinstance(operation.get("requestBody"), dict):
                body, body_ref = _resolve_ref(document, operation["requestBody"])
                content = body.get("content") if isinstance(body, dict) else None
                request_body = {
                    "description": body.get("description"),
                    "required": bool(body.get("required", False)),
                    "content": _schema_content(document, content, operation_pointer + ["requestBody", "content"]),
                    "source_reference": _json_pointer(operation_pointer + ["requestBody"]),
                    "definition_reference": body_ref,
                }
            elif is_swagger2:
                body_param = next((parameter for parameter in operation.get("parameters", [])
                                   if isinstance(parameter, dict) and parameter.get("in") == "body"), None)
                if body_param:
                    consumes = operation.get("consumes", document.get("consumes", []))
                    request_body = {
                        "description": body_param.get("description"),
                        "required": bool(body_param.get("required", False)),
                        "content": _swagger_content(document, body_param.get("schema"), consumes,
                                                    operation_pointer + ["parameters", operation["parameters"].index(body_param)]),
                        "source_reference": _json_pointer(operation_pointer + ["parameters", operation["parameters"].index(body_param)]),
                        "definition_reference": None,
                    }

            raw_responses = operation.get("responses") if isinstance(operation.get("responses"), dict) else {}
            responses = []
            for status_code, raw_response in raw_responses.items():
                response, response_ref = _resolve_ref(document, raw_response)
                if not isinstance(response, dict):
                    continue
                response_pointer = operation_pointer + ["responses", status_code]
                if is_swagger2:
                    content = _swagger_content(document, response.get("schema"),
                                               operation.get("produces", document.get("produces", [])), response_pointer)
                else:
                    content = _schema_content(document, response.get("content"), response_pointer + ["content"])
                raw_headers = response.get("headers") if isinstance(response.get("headers"), dict) else {}
                response_headers = []
                for header_name, header in raw_headers.items():
                    header = header if isinstance(header, dict) else {}
                    response_headers.append({
                        "name": header_name,
                        "description": header.get("description"),
                        "schema": _resolve_schema(document, header.get("schema")) if header.get("schema") is not None else None,
                        "source_reference": _json_pointer(response_pointer + ["headers", header_name]),
                    })
                responses.append({
                    "status_code": str(status_code),
                    "description": response.get("description"),
                    "content": content,
                    "headers": response_headers,
                    "source_reference": _json_pointer(response_pointer),
                    "definition_reference": response_ref,
                })

            operation_id = operation.get("operationId")
            operations.append({
                "id": source_reference,
                "method": method.upper(),
                "path": path,
                "operation_id": operation_id,
                "summary": operation.get("summary"),
                "description": operation.get("description"),
                "tags": [tag for tag in tags if isinstance(tag, str)],
                "deprecated": bool(operation.get("deprecated", False)),
                "parameters": parameters,
                "request_body": request_body,
                "responses": responses,
                "pagination": _pagination(operation, parameters, responses, operation_pointer),
                "source_reference": source_reference,
                "documented": True,
            })

    return {
        "filename": filename,
        "specification_version": document.get("openapi") or document.get("swagger"),
        "api": {
            "title": info.get("title"),
            "description": info.get("description"),
            "version": info.get("version"),
            "documented": {"title": "title" in info, "description": "description" in info, "version": "version" in info},
        },
        "servers": servers,
        "servers_status": "documented" if servers else "not_documented",
        "auth_schemes": auth_schemes,
        "auth_status": "documented" if auth_schemes else "not_documented",
        "tags": list(tag_by_name.values()),
        "operations": operations,
        "operation_count": len(operations),
    }
