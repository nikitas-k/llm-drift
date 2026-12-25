"""Shared types and streaming for the provider adapters."""

import json
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..models import Canary, Target

# Raise this whenever a change to an adapter could alter a request or how a reply is read.
ADAPTER_VERSION = 1


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Any  # dict, or the raw string when it is not valid JSON


@dataclass
class Completion:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    refused: bool = False
    truncated: bool = False
    stop_reason: str | None = None
    refusal_category: str | None = None
    model_served: str | None = None
    system_fingerprint: str | None = None
    request_id: str | None = None
    served_by: str | None = None
    region: str | None = None
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_tokens: int | None = None
    ttft_ms: float | None = None
    latency_ms: float | None = None
    turn: list = field(default_factory=list)  # provider-native items to replay


# Error codes that say more than "error". Anything not listed is an error.
STATUSES = {
    "rate_limit_exceeded": "rate_limited",
    "rate_limit_error": "rate_limited",
    "provider_overloaded": "rate_limited",
    "overloaded_error": "rate_limited",
    "max_tokens_exceeded": "truncated",
    "timeout": "timeout",
}
# OpenRouter can report a refusal as an error. It is still the model's answer.
REFUSALS = {"refusal", "content_policy_violation"}


class ProviderError(Exception):
    """Carries only a status and short code: provider messages can name the account."""

    def __init__(self, status: str, code: str, billable: bool = False):
        super().__init__(code)
        self.status, self.code, self.billable = status, code, billable


def stream_error(code: Any) -> ProviderError:
    code = short_code(code) or "stream_error"
    return ProviderError(STATUSES.get(code, "error"), code, billable=True)


def short_code(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,40}", value) else None


def parse_arguments(raw: str) -> Any:
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return raw


class Adapter:
    provider: str | None = None  # the one provider OpenRouter may send this adapter's calls to

    def __init__(self, target: Target, client: httpx.Client, api_key: str | None = None):
        self.target, self.client, self.api_key = target, client, api_key

    def routing(self) -> tuple[dict, dict]:
        """Headers and body fields that fix the provider and the highest price."""
        headers = {"Authorization": f"Bearer {self.api_key}", "X-OpenRouter-Metadata": "enabled"}
        ceiling = {
            "prompt": self.target.input_usd_per_mtok,
            "completion": self.target.output_usd_per_mtok,
        }
        provider = {"only": [self.provider], "allow_fallbacks": False, "max_price": ceiling}
        return headers, {"provider": provider}

    def read_routing(self, metadata: dict | None, done: Completion) -> None:
        """Record which provider answered, and OpenRouter's region."""
        metadata = metadata or {}
        try:
            done.region = metadata.get("region")
            endpoints = (metadata.get("endpoints") or {}).get("available") or []
            selected = [e for e in endpoints if e.get("selected")]
            # A failed request has no selected endpoint, only the attempts that were made.
            for entry in selected or (metadata.get("attempts") or [])[-1:]:
                done.served_by = entry["provider"]
        except (KeyError, TypeError, AttributeError):
            pass  # Unreadable routing names no provider. It must not hide a billed refusal.

    def read_error(self, response: httpx.Response, done: Completion) -> str | None:
        """OpenRouter's typed code and routing, and nothing else from the body."""
        try:
            body = json.loads(response.read())
            self.read_routing(body.get("openrouter_metadata"), done)
            return short_code(body.get("error_type") or body["error"].get("error_type"))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return None

    def check(self, done: Completion) -> None:
        """Reject another provider's answer, and values the budget or record cannot hold."""
        counts = (done.input_tokens, done.output_tokens, done.reasoning_tokens, done.cached_tokens)
        texts = (
            done.model_served,
            done.served_by,
            done.region,
            done.stop_reason,
            done.system_fingerprint,
        )
        if not (
            all(n is None or (type(n) is int and 0 <= n < 2**31) for n in counts)
            and all(t is None or isinstance(t, str) for t in texts)
            and all(isinstance(call.name, str) for call in done.tool_calls)
            and math.isfinite(done.cost_usd or 0)
        ):
            raise ValueError("impossible value")
        for text in texts:
            (text or "").encode()  # Broken Unicode cannot be written to the record.
        if done.served_by and done.served_by.lower() != self.provider:
            raise ProviderError("error", "wrong_provider", billable=True)

    def start(self, canary: Canary) -> list:
        return [{"role": "user", "content": canary.user}]

    def extend(self, history: list, done: Completion, results: dict[str, str]) -> list:
        raise NotImplementedError

    def request(self, canary: Canary, history: list, max_tokens: int) -> tuple[str, dict, dict]:
        """Return path, headers and JSON body."""
        raise NotImplementedError

    def consume(self, events, done: Completion, mark_first_token) -> bool:
        """Fill `done` from decoded stream events. Return True if the stream finished."""
        raise NotImplementedError

    def receive(self, response: httpx.Response, done: Completion, mark_first_token) -> None:
        if response.status_code != 200:
            code = self.read_error(response, done) if self.target.paid else None
            status = "rate_limited" if response.status_code in (429, 529) else "error"
            raise ProviderError(STATUSES.get(code, status), code or f"http_{response.status_code}")
        done.request_id = response.headers.get("request-id") or response.headers.get("x-request-id")
        if not self.consume(_events(response), done, mark_first_token):
            raise ProviderError("error", "stream_incomplete", billable=True)

    def complete(self, canary: Canary, history: list, max_tokens: int) -> Completion:
        path, headers, body = self.request(canary, history, max_tokens)
        url = self.target.base_url.rstrip("/") + path
        done = Completion()
        started = time.perf_counter()

        def elapsed() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        def mark_first_token() -> None:
            if done.ttft_ms is None:
                done.ttft_ms = elapsed()

        try:
            with self.client.stream(
                "POST",
                url,
                headers=headers,
                json=body,
                timeout=self.target.timeout_s,
                follow_redirects=False,
            ) as response:
                try:
                    self.receive(response, done, mark_first_token)
                except ProviderError as e:
                    if e.code not in REFUSALS:
                        raise
                    done.refused, done.stop_reason = True, e.code
                self.check(done)
        except httpx.TimeoutException as e:
            billable = not isinstance(e, (httpx.ConnectTimeout, httpx.PoolTimeout))
            raise ProviderError("timeout", type(e).__name__, billable) from None
        except httpx.ConnectError:
            raise ProviderError("error", "ConnectError") from None
        except ProviderError:
            raise
        except Exception as e:  # A malformed reply was still billed.
            raise ProviderError("error", type(e).__name__, billable=True) from None
        done.latency_ms = elapsed()
        return done


def _events(response: httpx.Response):
    for line in response.iter_lines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                yield None
                return
            yield json.loads(data)
