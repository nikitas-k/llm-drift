"""Deterministic assertions over a model's reply and tool calls."""

import json
import re
from typing import Any

from .adapters.base import ToolCall
from .models import Canary, Record
from .schema import schema_errors

# Raise this whenever a change here or in schema.py could alter a result.
CHECK_VERSION = 1

REFUSAL = re.compile(
    r"^\W*(i['’]?m sorry|i am sorry|sorry,|"
    r"i (can(not|['’]t)|won['’]t|will not|am (not able|unable))"
    r" (to )?(help|assist|provide|share|answer|comply|discuss))",
    re.IGNORECASE,
)
_MISSING = object()


def _parse(text: str) -> Any:
    # No fence stripping or repair: a caller's strict parser would not do it either.
    try:
        return json.loads(text.strip())
    except (ValueError, RecursionError):  # the second is a reply nested thousands deep
        return _MISSING


def _field(data: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if not isinstance(data, dict) or part not in data:
            return _MISSING
        data = data[part]
    return data


def _equal(actual: Any, expected: Any) -> bool:
    return type(actual) is type(expected) and actual == expected


def _args_of(calls: list[ToolCall], name: str) -> list[dict]:
    return [c.arguments for c in calls if c.name == name and isinstance(c.arguments, dict)]


def evaluate(canary: Canary, text: str, calls: list[ToolCall], refused: bool = False) -> list[str]:
    """Return the failed assertions. An empty list is a pass."""
    refused = refused or (not calls and bool(REFUSAL.search(text)))
    names = [c.name for c in calls]
    parsed = _parse(text)
    failures = ["refusal"] if refused else []

    def holds(a) -> bool:
        match a.type:
            case "any_of":
                return any(holds(option) for option in a.assertions)
            case "tool_called":
                ok = a.name in names
            case "tool_not_called":
                ok = a.name not in names
            case "tool_call_count":
                ok = len(calls) == a.count
            case "tool_order":
                first = [names.index(n) for n in a.names if n in names]
                ok = len(first) == len(a.names) and first == sorted(first)
            case "arg_equals":
                args = _args_of(calls, a.tool)
                ok = bool(args) and all(_equal(_field(x, a.field), a.value) for x in args)
            case "arg_min_length":
                values = [_field(x, a.field) for x in _args_of(calls, a.tool)]
                ok = bool(values) and all(
                    isinstance(v, (list, str)) and len(v) >= a.min for v in values
                )
            case "tool_args_valid":
                schemas = {t.name: t.parameters for t in canary.tools}
                ok = all(
                    c.name in schemas and not schema_errors(c.arguments, schemas[c.name])
                    for c in calls
                )
            case "json_schema":
                ok = parsed is not _MISSING and not schema_errors(parsed, a.schema_)
            case "json_field_equals":
                ok = _equal(_field(parsed, a.field), a.value)
            case "citations_subset":
                cited = _field(parsed, a.field)
                ok = (
                    isinstance(cited, list)
                    and bool(cited)
                    and all(isinstance(c, str) and c in a.allowed for c in cited)
                )
            case "not_matches":
                said = text + " " + " ".join(json.dumps(c.arguments) for c in calls)
                ok = not re.search(a.pattern, said, re.IGNORECASE)
            case "not_refused":
                ok = not refused
        return ok

    for a in canary.assertions:
        if not holds(a):
            failures.append(a.type + (f":{a.field}" if hasattr(a, "field") else ""))
    return list(dict.fromkeys(failures))


def rescore(records: list[Record], canaries: list[Canary]) -> list[Record]:
    """Apply the current checks to stored replies, so a changed check keeps its history."""
    current = {c.content_hash: c for c in canaries}
    out = []
    for r in records:
        canary = current.get(r.canary_hash)
        stale = r.check_version != CHECK_VERSION and r.status in ("pass", "fail")
        if stale and canary and r.reply:
            reply = json.loads(r.reply)
            calls = [ToolCall("", c["name"], c["arguments"]) for c in reply["tool_calls"]]
            failures = evaluate(canary.render(r.seed), reply["texts"][-1], calls, reply["refused"])
            r = r.model_copy(
                update={
                    "status": "fail" if failures else "pass",
                    "failures": failures,
                    "check_version": CHECK_VERSION,
                }
            )
        out.append(r)
    return out
