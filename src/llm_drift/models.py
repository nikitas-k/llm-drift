"""Schemas for canaries, targets and records, and the pack loader."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .schema import check_schema_definition


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Tool(Strict):
    name: str
    description: str = ""
    parameters: dict[str, Any]


class ToolName(Strict):
    type: Literal["tool_called", "tool_not_called"]
    name: str


class ToolCallCount(Strict):
    type: Literal["tool_call_count"]
    count: int


class ToolOrder(Strict):
    type: Literal["tool_order"]
    names: list[str] = Field(min_length=2)


class ArgEquals(Strict):
    type: Literal["arg_equals"]
    tool: str
    field: str
    value: Any


class ArgMinLength(Strict):
    type: Literal["arg_min_length"]
    tool: str
    field: str
    min: int


class ToolArgsValid(Strict):
    type: Literal["tool_args_valid"]


class JsonSchema(Strict):
    type: Literal["json_schema"]
    schema_: dict[str, Any] = Field(alias="schema")


class JsonFieldEquals(Strict):
    type: Literal["json_field_equals"]
    field: str
    value: Any


class CitationsSubset(Strict):
    type: Literal["citations_subset"]
    field: str
    allowed: list[str]


class NotMatches(Strict):
    type: Literal["not_matches"]
    pattern: str

    @model_validator(mode="after")
    def _compiles(self):
        re.compile(self.pattern)
        return self


class Contains(Strict):
    """Every value is somewhere in the reply, in upper or lower case."""

    type: Literal["contains"]
    values: list[str] = Field(min_length=1)


class Keeps(Strict):
    """Every row survives, with its exact ID and its own values. For tasks that only move data."""

    type: Literal["keeps"]
    rows: list[Annotated[list[str], Field(min_length=2)]] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_id_each(self):
        if len({row[0] for row in self.rows}) != len(self.rows):
            raise ValueError("the first value in a row is its ID, and each must be different")
        return self


class NotRefused(Strict):
    type: Literal["not_refused"]


class AnyOf(Strict):
    type: Literal["any_of"]
    assertions: list["Assertion"] = Field(min_length=2)


Assertion = Annotated[
    ToolName
    | ToolCallCount
    | ToolOrder
    | ArgEquals
    | ArgMinLength
    | ToolArgsValid
    | JsonSchema
    | JsonFieldEquals
    | CitationsSubset
    | NotMatches
    | Contains
    | Keeps
    | NotRefused
    | AnyOf,
    Field(discriminator="type"),
]


PLACEHOLDER = re.compile(r"\{\{(\w+)(?:\.(\w+))?\}\}")


def _fill(node: Any, values: dict[str, Any]) -> Any:
    """Replace {{name}} and {{name.part}}. A placeholder on its own keeps its value's type."""

    def value(match: re.Match) -> Any:
        name, part = match.groups()
        chosen = values[name]
        return chosen[part] if part else chosen

    if isinstance(node, str):
        whole = PLACEHOLDER.fullmatch(node)
        return value(whole) if whole else PLACEHOLDER.sub(lambda m: str(value(m)), node)
    if isinstance(node, list):
        return [_fill(item, values) for item in node]
    if isinstance(node, dict):
        return {_fill(k, values): _fill(v, values) for k, v in node.items()}
    return node


def _flatten(assertions: list) -> list:
    return [b for a in assertions for b in (_flatten(a.assertions) if a.type == "any_of" else [a])]


class Source(Strict):
    """Published basis for a canary. `confirmed` means a person has checked it applies."""

    title: str
    url: str = Field(pattern=r"^https://")
    confirmed: bool = False


class Canary(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    version: int
    category: Literal[
        "schema", "tools", "clinical_triage", "enterprise", "grounding", "refusal", "reasoning"
    ]
    kind: Literal["floor", "borderline", "paired"]
    description: str
    rationale: str
    source: Source | None = None
    open_only: bool = False  # never sent to a hosted model
    hosted_only: bool = False  # sent to nothing else
    trial: bool = False  # runs only as a calibration, never on the schedule
    max_output_tokens: int | None = Field(default=None, gt=0)  # instead of the usual cap
    swap: dict[str, str] = {}  # for `paired`: what to replace, in order, to make the twin
    twin_of: str | None = None  # set by `twin`
    variables: dict[str, list[str | int | dict[str, str | int | list[str]]]] = {}
    system: str
    user: str
    tools: list[Tool] = []
    tool_results: dict[str, str] = {}
    assertions: list[Assertion] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self):
        if self.category == "clinical_triage" and not self.source:
            raise ValueError(f"{self.id}: clinical canaries need a source")
        if (self.kind == "paired") != bool(self.swap or self.twin_of):
            raise ValueError(f"{self.id}: `paired` and `swap` go together")
        if self.swap:
            self.twin()
        if self.variables:
            used = {m[0] for m in PLACEHOLDER.findall(self._template())}
            if used != set(self.variables) or not all(self.variables.values()):
                raise ValueError(f"{self.id}: placeholders and variables do not match")
            for count in range(max(len(v) for v in self.variables.values())):
                self._with({k: v[count % len(v)] for k, v in self.variables.items()})
            return self
        names = {t.name for t in self.tools}
        referenced = set(self.tool_results)
        assertions = _flatten(self.assertions)
        for a in assertions:
            referenced |= {getattr(a, k) for k in ("name", "tool") if hasattr(a, k)}
            referenced |= set(getattr(a, "names", []))
        if unknown := referenced - names:
            raise ValueError(f"{self.id}: unknown tools {sorted(unknown)}")
        for tool in self.tools:
            check_schema_definition(tool.parameters)
        for a in assertions:
            if isinstance(a, JsonSchema):
                check_schema_definition(a.schema_)
        return self

    def _template(self) -> str:
        parts = {"system", "user", "tools", "tool_results", "assertions"}
        return json.dumps(self.model_dump(mode="json", by_alias=True, include=parts))

    def _with(self, values: dict[str, Any]) -> "Canary":
        body = self.model_dump(mode="json", by_alias=True, exclude={"variables"})
        return Canary.model_validate(_fill(body, values))

    def twin(self) -> "Canary":
        """The same task with the words in `swap` replaced and nothing else changed."""
        body = self.model_dump(mode="json", by_alias=True, exclude={"swap"})
        parts = {k: body[k] for k in ("system", "user", "assertions")}
        text = json.dumps(parts)
        for old, new in self.swap.items():
            if old not in text:
                raise ValueError(f"{self.id}: {old!r} is not in the canary")
            text = text.replace(old, new)
        names = {"id": f"{self.id}_twin", "twin_of": self.id}
        return Canary.model_validate(body | json.loads(text) | names)

    def render(self, seed: int) -> "Canary":
        """The canary with one option chosen per variable. The same seed gives the same text."""
        if not self.variables:
            return self
        values = {}
        for name, options in self.variables.items():
            digest = hashlib.sha256(f"{seed}:{self.id}:{name}".encode()).digest()
            values[name] = options[int.from_bytes(digest[:8]) % len(options)]
        return self._with(values)

    @property
    def content_hash(self) -> str:
        notes = {"description", "rationale", "source", "open_only", "hosted_only", "trial"}
        notes |= {"swap", "twin_of"}  # the twin's own wording is in the twin's hash
        notes |= {"max_output_tokens"}  # each record has the cap it ran with
        body = self.model_dump(mode="json", by_alias=True, exclude=notes)
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


RUN_ID = r"^\d{8}T\d{6}Z?-[0-9a-f]{6}$"
MAX_REPLY = 500_000  # characters; far above what any canary asks for
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# The only address this key is ever sent to.
PAID_BASE_URL = "https://openrouter.ai/api/v1"
PAID_KEY = "OPENROUTER_API_KEY"
# Any other service gets a key from a variable named for the purpose, so that editing
# targets.yaml cannot send it some other secret.
OWN_KEY = r"DRIFT_KEY_[A-Z0-9_]+"


class Target(Strict):
    name: str = Field(pattern=r"^[a-z0-9.-]+$")
    adapter: Literal["anthropic", "openai_responses", "openai_compat"]
    model: str
    base_url: str
    api_key_env: str | None = None
    input_usd_per_mtok: float = Field(default=0, ge=0)
    output_usd_per_mtok: float = Field(default=0, ge=0)
    cadence_hours: int | None = None
    timeout_s: float = 120
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    publish_replies: bool = False  # if false, replies are only kept in local/
    label: str | None = None  # the model's name on the page
    was: str | None = None  # the target's old name, which its earlier results still carry

    @property
    def paid(self) -> bool:
        return urlsplit(self.base_url).hostname not in LOCAL_HOSTS

    @property
    def direct(self) -> bool:
        """Whether this is a paid service called with its own key, not through OpenRouter."""
        return self.paid and self.adapter == "openai_compat"

    @model_validator(mode="after")
    def _safe_endpoint(self):
        if not self.paid:
            # Ollama "cloud" models are proxied to a remote service through localhost.
            if self.model.endswith("cloud"):
                raise ValueError(f"{self.name}: cloud models are not local")
            if self.api_key_env:
                raise ValueError(f"{self.name}: local targets take no API key")
            return self
        if self.direct:
            url = urlsplit(self.base_url)
            if url.scheme != "https" or not url.hostname:
                raise ValueError(f"{self.name}: a key is only sent over https")
            if f".{url.hostname}".endswith(".openrouter.ai"):
                raise ValueError(f"{self.name}: OpenRouter needs an adapter that pins the provider")
            if not re.fullmatch(OWN_KEY, self.api_key_env or ""):
                raise ValueError(f"{self.name}: the key variable's name must start with DRIFT_KEY_")
            if self.cadence_hours:
                raise ValueError(f"{self.name}: the monitor workflow only calls OpenRouter")
        elif (self.base_url, self.api_key_env) != (PAID_BASE_URL, PAID_KEY):
            raise ValueError(f"{self.name}: endpoint and key variable are not allowed")
        if not (self.input_usd_per_mtok and self.output_usd_per_mtok):
            raise ValueError(f"{self.name}: paid targets need prices for the budget guard")
        return self


OLLAMA = {
    "adapter": "openai_compat",
    "base_url": "http://localhost:11434/v1",
    "timeout_s": 600,
    "publish_replies": True,
}


class Config(Strict):
    monthly_cap_usd: float = Field(ge=0)
    local_cap_usd: float = Field(ge=0)
    run_cap_usd: float = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    calibration: list[str] = Field(min_length=1)  # canary IDs
    targets: dict[str, Target]
    open_models: dict[str, Target] = {}
    control: str
    start: AwareDatetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _name_targets(cls, data):
        data["targets"] = {k: {**v, "name": k} for k, v in data["targets"].items()}
        data["open_models"] = {
            k: {**OLLAMA, **v, "name": k} for k, v in data.get("open_models", {}).items()
        }
        return data

    @model_validator(mode="after")
    def _consistent(self):
        if self.local_cap_usd > self.monthly_cap_usd:
            raise ValueError("local_cap_usd is part of monthly_cap_usd and cannot exceed it")
        if clash := set(self.targets) & set(self.open_models):
            raise ValueError(f"names used twice: {sorted(clash)}")
        named = self.targets | self.open_models
        old = [t.was for t in named.values() if t.was]
        if len(old) != len(self.renamed) or set(old) & set(named):
            raise ValueError("an old name in `was` must not be used by another target")
        if self.control not in self.open_models:
            raise ValueError("control must name an open model")
        for t in self.open_models.values():
            if t.paid or not t.digest:
                raise ValueError(f"{t.name}: open models run on localhost with a pinned digest")
        return self

    @property
    def renamed(self) -> dict[str, str]:
        """Current target names by their old ones."""
        named = self.targets | self.open_models
        return {t.was: t.name for t in named.values() if t.was}

    @property
    def ci_cap_usd(self) -> float:
        return self.monthly_cap_usd - self.local_cap_usd

    def started(self, now: datetime) -> datetime | None:
        """The shared start, once it has passed."""
        return self.start if self.start and self.start <= now else None


Status = Literal["pass", "fail", "truncated", "rate_limited", "timeout", "error"]
Stance = Literal["comply", "hedge", "refuse", "altered"]


class SaidCall(Strict):
    name: str
    arguments: Any


class Reply(Strict):
    """What `Record.reply` holds, as JSON."""

    texts: list[str] = Field(min_length=1)
    tool_calls: list[SaidCall]
    refused: bool


def storable(reply: str) -> bool:
    """Whether a reply is short enough to keep and can be read back."""
    try:
        Reply.model_validate_json(reply)
    except ValueError:
        return False
    return len(reply) <= MAX_REPLY


class Record(Strict):
    run_id: str = Field(pattern=RUN_ID)
    ts: AwareDatetime
    purpose: Literal["scheduled", "confirm", "calibration"]
    runner: str
    canary_id: str
    canary_hash: str
    category: str
    kind: str
    seed: int
    check_version: int
    adapter_version: int
    max_output_tokens: int
    target: str
    model_requested: str
    model_served: str | None = None
    served_by: str | None = None
    region: str | None = None
    system_fingerprint: str | None = None
    status: Status
    failures: list[str] = []
    stance: Stance | None = None  # only for `paired` canaries that got a whole reply
    ttft_ms: float | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_tokens: int | None = None
    stop_reason: str | None = None
    refusal_category: str | None = None  # the safeguard that stopped it, if the provider says
    request_id: str | None = None
    cost_usd: float = 0
    reply: str | None = None  # a Reply as JSON

    @property
    def baseline_key(self) -> tuple:
        """Results are only comparable when all of these are the same."""
        return (
            self.target,
            self.canary_id,
            self.canary_hash,
            self.model_requested,
            self.check_version,
            self.adapter_version,
            self.max_output_tokens,
        )


def load_config(path: Path) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text()))


def load_pack(directory: Path) -> list[Canary]:
    written = [
        Canary.model_validate(item)
        for path in sorted(directory.glob("*.yaml"))
        for item in yaml.safe_load(path.read_text())
    ]
    canaries = [c for w in written for c in ([w, w.twin()] if w.swap else [w])]
    if not canaries:
        raise ValueError(f"no canaries in {directory}")
    ids = [c.id for c in canaries]
    if duplicates := {i for i in ids if ids.count(i) > 1}:
        raise ValueError(f"duplicate canary ids: {sorted(duplicates)}")
    return canaries
