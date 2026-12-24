"""A strict subset of JSON Schema. Unsupported keywords are rejected, never ignored."""

from typing import Any

KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "description",
}
TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def _types(schema: dict) -> list[str]:
    declared = schema.get("type", [])
    return [declared] if isinstance(declared, str) else declared


def check_schema_definition(schema: dict) -> None:
    if unknown := set(schema) - KEYWORDS:
        raise ValueError(f"unsupported schema keywords: {sorted(unknown)}")
    if bad := set(_types(schema)) - set(TYPES):
        raise ValueError(f"unsupported schema types: {sorted(bad)}")
    if not isinstance(schema.get("additionalProperties", True), bool):
        raise ValueError("additionalProperties must be true or false")
    for child in schema.get("properties", {}).values():
        check_schema_definition(child)
    if "items" in schema:
        check_schema_definition(schema["items"])


def _is(value: Any, name: str) -> bool:
    if isinstance(value, bool) and name in ("integer", "number"):
        return False
    return isinstance(value, TYPES[name])


def schema_errors(value: Any, schema: dict, path: str = "$") -> list[str]:
    allowed = _types(schema)
    if allowed and not any(_is(value, t) for t in allowed):
        return [f"{path}: expected {'|'.join(allowed)}"]
    errors = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: not in enum")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        errors += [f"{path}.{k}: missing" for k in schema.get("required", []) if k not in value]
        for key, item in value.items():
            if key in properties:
                errors += schema_errors(item, properties[key], f"{path}.{key}")
            elif not schema.get("additionalProperties", True):
                errors.append(f"{path}.{key}: not allowed")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors += schema_errors(item, schema["items"], f"{path}[{i}]")
    return errors
