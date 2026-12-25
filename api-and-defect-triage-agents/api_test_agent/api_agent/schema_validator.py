"""Zero-dependency OpenAPI 3.x / JSON Schema Draft-07 response validator."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SchemaValidationError:
    path: str
    message: str
    expected: Any = None
    actual: Any = None


def _matches_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def _check_format(value: str, fmt: str) -> bool:
    fmt = fmt.lower()
    if fmt == "email":
        return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value))
    if fmt == "uuid":
        try:
            UUID(value)
            return True
        except ValueError:
            return False
    if fmt in {"uri", "url"}:
        parsed = urlparse(value)
        return bool(parsed.scheme and parsed.netloc)
    if fmt == "date":
        try:
            date.fromisoformat(value)
            return True
        except ValueError:
            return False
    if fmt in {"date-time", "datetime"}:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return True
        except ValueError:
            return False
    return True


def validate_against_schema(
    instance: Any,
    schema: dict[str, Any] | None,
    *,
    path: str = "$",
) -> list[SchemaValidationError]:
    """Validate `instance` against an OpenAPI/JSON Schema dict.

    Returns an empty list when valid, or a list of `SchemaValidationError` items.
    """
    if not schema or not isinstance(schema, dict):
        return []

    errors: list[SchemaValidationError] = []

    if schema.get("nullable") is True and instance is None:
        return []

    # Combinators
    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            if isinstance(sub, dict):
                errors.extend(validate_against_schema(instance, sub, path=path))

    if (
        isinstance(schema.get("anyOf"), list)
        and schema["anyOf"]
        and not any(
            not validate_against_schema(instance, sub, path=path)
            for sub in schema["anyOf"]
            if isinstance(sub, dict)
        )
    ):
        errors.append(
            SchemaValidationError(
                path=path,
                message="Value did not match any schema in 'anyOf'.",
                expected="anyOf",
                actual=type(instance).__name__,
            )
        )

    if isinstance(schema.get("oneOf"), list) and schema["oneOf"]:
        matches = sum(
            1
            for sub in schema["oneOf"]
            if isinstance(sub, dict) and not validate_against_schema(instance, sub, path=path)
        )
        if matches != 1:
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Value matched {matches} schemas in 'oneOf', expected exactly 1.",
                    expected="oneOf(1)",
                    actual=matches,
                )
            )

    if isinstance(schema.get("not"), dict) and not validate_against_schema(
        instance, schema["not"], path=path
    ):
        errors.append(
            SchemaValidationError(
                path=path,
                message="Value matched disallowed 'not' schema.",
                expected="not",
                actual=instance,
            )
        )

    # Const / enum
    if "const" in schema and instance != schema["const"]:
        errors.append(
            SchemaValidationError(
                path=path,
                message=f"Expected constant value {schema['const']!r}.",
                expected=schema["const"],
                actual=instance,
            )
        )
    if isinstance(schema.get("enum"), list) and instance not in schema["enum"]:
        errors.append(
            SchemaValidationError(
                path=path,
                message=f"Value {instance!r} is not in allowed enum {schema['enum']!r}.",
                expected=schema["enum"],
                actual=instance,
            )
        )

    # Type check
    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_type(instance, expected_type):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Expected type '{expected_type}', got '{type(instance).__name__}'.",
                    expected=expected_type,
                    actual=type(instance).__name__,
                )
            )
            return errors
    elif isinstance(expected_type, list) and not any(
        _matches_type(instance, t) for t in expected_type
    ):
        errors.append(
            SchemaValidationError(
                path=path,
                message=f"Expected one of types {expected_type}, got '{type(instance).__name__}'.",
                expected=expected_type,
                actual=type(instance).__name__,
            )
        )
        return errors

    # Object checks
    if isinstance(instance, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for req_key in required:
                if req_key not in instance:
                    errors.append(
                        SchemaValidationError(
                            path=f"{path}.{req_key}",
                            message=f"Missing required property '{req_key}'.",
                            expected="present",
                            actual="missing",
                        )
                    )
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for key, prop_schema in props.items():
            if key in instance and isinstance(prop_schema, dict):
                errors.extend(validate_against_schema(instance[key], prop_schema, path=f"{path}.{key}"))

        additional = schema.get("additionalProperties", True)
        if additional is False:
            for key in instance:
                if key not in props:
                    errors.append(
                        SchemaValidationError(
                            path=f"{path}.{key}",
                            message=f"Unexpected additional property '{key}'.",
                            expected="not allowed",
                            actual=key,
                        )
                    )
        elif isinstance(additional, dict):
            for key, value in instance.items():
                if key not in props:
                    errors.extend(validate_against_schema(value, additional, path=f"{path}.{key}"))

        if "minProperties" in schema and len(instance) < int(schema["minProperties"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Object has {len(instance)} properties, minimum is {schema['minProperties']}.",
                    expected=f">={schema['minProperties']}",
                    actual=len(instance),
                )
            )
        if "maxProperties" in schema and len(instance) > int(schema["maxProperties"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Object has {len(instance)} properties, maximum is {schema['maxProperties']}.",
                    expected=f"<={schema['maxProperties']}",
                    actual=len(instance),
                )
            )

    # Array checks
    elif isinstance(instance, list):
        if "minItems" in schema and len(instance) < int(schema["minItems"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Array has {len(instance)} items, minimum is {schema['minItems']}.",
                    expected=f">={schema['minItems']}",
                    actual=len(instance),
                )
            )
        if "maxItems" in schema and len(instance) > int(schema["maxItems"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"Array has {len(instance)} items, maximum is {schema['maxItems']}.",
                    expected=f"<={schema['maxItems']}",
                    actual=len(instance),
                )
            )
        if isinstance(schema.get("items"), dict):
            for idx, item in enumerate(instance):
                errors.extend(validate_against_schema(item, schema["items"], path=f"{path}[{idx}]"))

    # String checks
    elif isinstance(instance, str):
        if "minLength" in schema and len(instance) < int(schema["minLength"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"String length {len(instance)} is less than minLength {schema['minLength']}.",
                    expected=f">={schema['minLength']}",
                    actual=len(instance),
                )
            )
        if "maxLength" in schema and len(instance) > int(schema["maxLength"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"String length {len(instance)} exceeds maxLength {schema['maxLength']}.",
                    expected=f"<={schema['maxLength']}",
                    actual=len(instance),
                )
            )
        if isinstance(schema.get("pattern"), str) and not re.search(schema["pattern"], instance):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"String {instance!r} does not match pattern {schema['pattern']!r}.",
                    expected=schema["pattern"],
                    actual=instance,
                )
            )
        if isinstance(schema.get("format"), str) and not _check_format(instance, schema["format"]):
            errors.append(
                SchemaValidationError(
                    path=path,
                    message=f"String {instance!r} does not match format '{schema['format']}'.",
                    expected=schema["format"],
                    actual=instance,
                )
            )

    # Numeric checks
    elif isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema:
            minimum = schema["minimum"]
            if schema.get("exclusiveMinimum") is True:
                if instance <= minimum:
                    errors.append(
                        SchemaValidationError(
                            path=path,
                            message=f"Value {instance} must be > {minimum}.",
                            expected=f">{minimum}",
                            actual=instance,
                        )
                    )
            elif instance < minimum:
                errors.append(
                    SchemaValidationError(
                        path=path,
                        message=f"Value {instance} is less than minimum {minimum}.",
                        expected=f">={minimum}",
                        actual=instance,
                    )
                )
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and not isinstance(
            schema.get("exclusiveMinimum"), bool
        ):
            ex_min = schema["exclusiveMinimum"]
            if instance <= ex_min:
                errors.append(
                    SchemaValidationError(
                        path=path,
                        message=f"Value {instance} must be > {ex_min}.",
                        expected=f">{ex_min}",
                        actual=instance,
                    )
                )
        if "maximum" in schema:
            maximum = schema["maximum"]
            if schema.get("exclusiveMaximum") is True:
                if instance >= maximum:
                    errors.append(
                        SchemaValidationError(
                            path=path,
                            message=f"Value {instance} must be < {maximum}.",
                            expected=f"<{maximum}",
                            actual=instance,
                        )
                    )
            elif instance > maximum:
                errors.append(
                    SchemaValidationError(
                        path=path,
                        message=f"Value {instance} exceeds maximum {maximum}.",
                        expected=f"<={maximum}",
                        actual=instance,
                    )
                )
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and not isinstance(
            schema.get("exclusiveMaximum"), bool
        ):
            ex_max = schema["exclusiveMaximum"]
            if instance >= ex_max:
                errors.append(
                    SchemaValidationError(
                        path=path,
                        message=f"Value {instance} must be < {ex_max}.",
                        expected=f"<{ex_max}",
                        actual=instance,
                    )
                )

    return errors
