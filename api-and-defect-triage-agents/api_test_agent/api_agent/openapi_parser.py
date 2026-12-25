"""OpenAPI 3.x / Swagger 2.0 parser with local $ref resolution and example synthesis."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from api_agent.models import ParsedOpenAPISpec, ParsedOperation

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


class OpenAPIParseError(ValueError):
    """Raised when an OpenAPI specification cannot be loaded or parsed."""


def load_openapi_document(source: dict[str, Any] | str | Path) -> dict[str, Any]:
    """Load an OpenAPI JSON or YAML document from a dict, string, or file path."""
    if isinstance(source, dict):
        return deepcopy(source)
    if isinstance(source, Path):
        text = source.read_text(encoding="utf-8")
    elif isinstance(source, str):
        candidate = Path(source)
        # Only treat short single-line strings as potential file paths.
        if "\n" not in source and len(source) < 512 and candidate.is_file():
            text = candidate.read_text(encoding="utf-8")
        else:
            text = source
    else:
        raise OpenAPIParseError(f"Unsupported OpenAPI source type: {type(source).__name__}")

    stripped = text.strip()
    if not stripped:
        raise OpenAPIParseError("OpenAPI specification is empty.")

    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise OpenAPIParseError(f"Invalid OpenAPI JSON: {exc}") from exc
    else:
        try:
            doc = yaml.safe_load(stripped)
        except yaml.YAMLError as exc:
            raise OpenAPIParseError(f"Invalid OpenAPI YAML: {exc}") from exc

    if not isinstance(doc, dict):
        raise OpenAPIParseError("OpenAPI specification root must be a mapping/object.")
    return doc


def _resolve_pointer(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        return None
    current: Any = root
    for token in ref[2:].split("/"):
        decoded = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and decoded in current:
            current = current[decoded]
        elif isinstance(current, list) and decoded.isdigit():
            idx = int(decoded)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                return None
        else:
            return None
    return current


def resolve_refs(node: Any, root: dict[str, Any], *, _seen: frozenset[str] = frozenset()) -> Any:
    """Recursively resolve local JSON Pointer `$ref` entries with cycle protection."""
    if isinstance(node, dict):
        if "$ref" in node and isinstance(node["$ref"], str):
            ref = node["$ref"]
            if ref in _seen:
                return {}
            target = _resolve_pointer(root, ref)
            if isinstance(target, dict):
                merged = resolve_refs(deepcopy(target), root, _seen=_seen | {ref})
                # Preserve sibling overrides (OpenAPI 3.1 style).
                for key, value in node.items():
                    if key != "$ref":
                        merged[key] = resolve_refs(value, root, _seen=_seen | {ref})
                return merged
            return resolve_refs(deepcopy(target), root, _seen=_seen | {ref}) if target is not None else {}
        return {k: resolve_refs(v, root, _seen=_seen) for k, v in node.items()}
    if isinstance(node, list):
        return [resolve_refs(item, root, _seen=_seen) for item in node]
    return node


def parse_openapi_spec(source: dict[str, Any] | str | Path) -> ParsedOpenAPISpec:
    """Parse an OpenAPI 3.x or Swagger 2.0 specification into a normalized model."""
    doc = load_openapi_document(source)
    warnings: list[str] = []

    spec_version = str(doc.get("openapi") or doc.get("swagger") or "3.0.0")
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    title = str(info.get("title") or "Untitled API")
    version = str(info.get("version") or "0.0.0")

    # Servers (OpenAPI 3.x) or host/basePath (Swagger 2.0)
    servers: list[str] = []
    raw_servers = doc.get("servers")
    if isinstance(raw_servers, list):
        for entry in raw_servers:
            if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                servers.append(entry["url"])
    elif isinstance(doc.get("host"), str):
        schemes = doc.get("schemes") or ["https"]
        scheme = schemes[0] if isinstance(schemes, list) and schemes else "https"
        base_path = str(doc.get("basePath") or "").rstrip("/")
        servers.append(f"{scheme}://{doc['host']}{base_path}")

    # Security schemes
    security_schemes: dict[str, dict[str, Any]] = {}
    components = doc.get("components") if isinstance(doc.get("components"), dict) else {}
    if isinstance(components.get("securitySchemes"), dict):
        for name, scheme_def in components["securitySchemes"].items():
            if isinstance(scheme_def, dict):
                security_schemes[str(name)] = resolve_refs(scheme_def, doc)
    elif isinstance(doc.get("securityDefinitions"), dict):
        for name, scheme_def in doc["securityDefinitions"].items():
            if isinstance(scheme_def, dict):
                security_schemes[str(name)] = resolve_refs(scheme_def, doc)

    global_security: list[dict[str, list[str]]] = []
    if isinstance(doc.get("security"), list):
        for sec in doc["security"]:
            if isinstance(sec, dict):
                global_security.append(
                    {str(k): [str(s) for s in v] if isinstance(v, list) else [] for k, v in sec.items()}
                )

    paths = doc.get("paths")
    if not isinstance(paths, dict):
        warnings.append("OpenAPI document contains no 'paths' object.")
        paths = {}

    operations: list[ParsedOperation] = []
    for raw_path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        path_params = path_item.get("parameters") if isinstance(path_item.get("parameters"), list) else []
        resolved_path_params = [resolve_refs(p, doc) for p in path_params if isinstance(p, dict)]

        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue

            # Merge path-level and operation-level parameters (operation overrides by name+in).
            op_params = op.get("parameters") if isinstance(op.get("parameters"), list) else []
            resolved_op_params = [resolve_refs(p, doc) for p in op_params if isinstance(p, dict)]
            merged_params_map: dict[tuple[str, str], dict[str, Any]] = {}
            for param in resolved_path_params + resolved_op_params:
                key = (str(param.get("name", "")), str(param.get("in", "")))
                merged_params_map[key] = param
            merged_params = list(merged_params_map.values())

            # Request body (OpenAPI 3.x requestBody or Swagger 2.0 in=body parameter).
            req_schema: dict[str, Any] | None = None
            req_required = False
            req_example: Any = None
            req_content_type = "application/json"

            raw_body = op.get("requestBody")
            if isinstance(raw_body, dict):
                body = resolve_refs(raw_body, doc)
                req_required = bool(body.get("required", False))
                content = body.get("content") if isinstance(body.get("content"), dict) else {}
                preferred = content.get("application/json")
                if isinstance(preferred, dict):
                    req_content_type = "application/json"
                    media = preferred
                elif content:
                    req_content_type, media = next(iter(content.items()))
                else:
                    media = None
                if isinstance(media, dict):
                    if isinstance(media.get("schema"), dict):
                        req_schema = media["schema"]
                    if "example" in media:
                        req_example = media["example"]
                    elif isinstance(media.get("examples"), dict) and media["examples"]:
                        first_ex = next(iter(media["examples"].values()))
                        if isinstance(first_ex, dict) and "value" in first_ex:
                            req_example = first_ex["value"]
            else:
                for param in merged_params:
                    if param.get("in") == "body" and isinstance(param.get("schema"), dict):
                        req_schema = param["schema"]
                        req_required = bool(param.get("required", False))
                        break

            # Responses
            responses: dict[str, dict[str, Any]] = {}
            raw_responses = op.get("responses")
            if isinstance(raw_responses, dict):
                for status_str, resp_def in raw_responses.items():
                    if not isinstance(resp_def, dict):
                        continue
                    resolved_resp = resolve_refs(resp_def, doc)
                    resp_schema: dict[str, Any] | None = None
                    if isinstance(resolved_resp.get("content"), dict):
                        content = resolved_resp["content"]
                        json_media = content.get("application/json")
                        if not isinstance(json_media, dict):
                            for ctype, candidate in content.items():
                                if "json" in ctype.lower() and isinstance(candidate, dict):
                                    json_media = candidate
                                    break
                        if isinstance(json_media, dict) and isinstance(json_media.get("schema"), dict):
                            resp_schema = json_media["schema"]
                    elif isinstance(resolved_resp.get("schema"), dict):
                        resp_schema = resolved_resp["schema"]

                    responses[str(status_str)] = {
                        "description": str(resolved_resp.get("description") or ""),
                        "schema": resp_schema,
                        "headers": resolved_resp.get("headers") if isinstance(resolved_resp.get("headers"), dict) else {},
                    }

            # Security (operation-level overrides global; empty list means explicitly public)
            if "security" in op and isinstance(op["security"], list):
                op_security = [
                    {str(k): [str(s) for s in v] if isinstance(v, list) else [] for k, v in sec.items()}
                    for sec in op["security"]
                    if isinstance(sec, dict)
                ]
            else:
                op_security = list(global_security)

            operations.append(
                ParsedOperation(
                    operation_id=str(op["operationId"]) if op.get("operationId") else None,
                    method=method.upper(),
                    path=str(raw_path),
                    summary=str(op.get("summary") or ""),
                    description=str(op.get("description") or ""),
                    tags=[str(t) for t in op.get("tags", [])] if isinstance(op.get("tags"), list) else [],
                    parameters=merged_params,
                    request_body_schema=req_schema,
                    request_body_required=req_required,
                    request_body_example=req_example,
                    request_content_type=req_content_type,
                    responses=responses,
                    security=op_security,
                    deprecated=bool(op.get("deprecated", False)),
                )
            )

    return ParsedOpenAPISpec(
        title=title,
        version=version,
        spec_version=spec_version,
        servers=servers,
        security_schemes=security_schemes,
        global_security=global_security,
        operations=operations,
        warnings=warnings,
    )


def synthesize_example_from_schema(schema: dict[str, Any] | None, field_name: str = "") -> Any:
    """Build a valid synthetic value matching an OpenAPI / JSON Schema definition."""
    if not schema or not isinstance(schema, dict):
        return None
    if "example" in schema:
        return deepcopy(schema["example"])
    if "default" in schema:
        return deepcopy(schema["default"])
    if "const" in schema:
        return deepcopy(schema["const"])
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return deepcopy(schema["enum"][0])
    if isinstance(schema.get("allOf"), list) and schema["allOf"]:
        merged: dict[str, Any] = {}
        for sub in schema["allOf"]:
            val = synthesize_example_from_schema(sub, field_name)
            if isinstance(val, dict):
                merged.update(val)
        return merged or None
    for combiner in ("anyOf", "oneOf"):
        if isinstance(schema.get(combiner), list) and schema[combiner]:
            return synthesize_example_from_schema(schema[combiner][0], field_name)

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        non_null = [t for t in schema_type if t != "null"]
        schema_type = non_null[0] if non_null else "null"

    if schema_type == "object" or (schema_type is None and isinstance(schema.get("properties"), dict)):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = set(schema.get("required") or [])
        result: dict[str, Any] = {}
        for prop_name, prop_schema in props.items():
            if not isinstance(prop_schema, dict):
                continue
            if prop_schema.get("readOnly"):
                continue
            # Include all required properties and optional properties to maximize validity.
            if prop_name in required or len(result) < 8:
                result[prop_name] = synthesize_example_from_schema(prop_schema, prop_name)
        return result

    if schema_type == "array":
        items = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        min_items = int(schema.get("minItems", 1) or 0)
        count = max(min_items, 1)
        return [synthesize_example_from_schema(items, field_name) for _ in range(count)]

    if schema_type == "integer":
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None:
            val = int(minimum) + (1 if schema.get("exclusiveMinimum") is True else 0)
        else:
            val = 1
        if maximum is not None and val > int(maximum):
            val = int(maximum)
        return val

    if schema_type == "number":
        minimum = schema.get("minimum")
        val_f = float(minimum) + (0.5 if schema.get("exclusiveMinimum") is True else 0.0) if minimum is not None else 1.0
        return val_f

    if schema_type == "boolean":
        return True

    if schema_type == "null":
        return None

    # Default string synthesis honoring format and length constraints.
    fmt = str(schema.get("format") or "").lower()
    lower_name = field_name.lower()
    if fmt == "email" or "email" in lower_name:
        value = "qa.agent@example.com"
    elif fmt == "uuid":
        value = "00000000-0000-4000-8000-000000000001"
    elif fmt == "uri" or fmt == "url":
        value = "https://example.com"
    elif fmt == "date":
        value = "2026-01-15"
    elif fmt in {"date-time", "datetime"}:
        value = "2026-01-15T12:00:00Z"
    elif "name" in lower_name:
        value = "Test User"
    elif "sku" in lower_name:
        value = "SKU-100"
    else:
        value = f"sample_{field_name}" if field_name else "sample"

    min_len = schema.get("minLength")
    if isinstance(min_len, int) and len(value) < min_len:
        value = value + ("x" * (min_len - len(value)))
    max_len = schema.get("maxLength")
    if isinstance(max_len, int) and len(value) > max_len:
        value = value[:max_len]
    return value


def synthesize_invalid_payload(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Generate a deliberately invalid payload for negative / validation testing."""
    if not schema or not isinstance(schema, dict):
        return {}
    required = schema.get("required")
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    if isinstance(required, list) and required:
        # Omit the first required field to trigger 400/422 validation error.
        missing = required[0]
        payload: dict[str, Any] = {}
        for name, prop_schema in props.items():
            if name == missing or not isinstance(prop_schema, dict) or prop_schema.get("readOnly"):
                continue
            payload[name] = synthesize_example_from_schema(prop_schema, name)
        return payload
    if props:
        first_name, first_schema = next(iter(props.items()))
        if isinstance(first_schema, dict) and first_schema.get("type") in {"integer", "number"}:
            return {first_name: "not-a-number"}
        return {first_name: 12345 if isinstance(first_schema, dict) and first_schema.get("type") == "string" else None}
    return {"__invalid__": True}
