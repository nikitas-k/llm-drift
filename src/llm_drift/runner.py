"""Run canaries against targets, with confirmation reruns and a spend cap."""

import json
import os
import platform
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from . import ledger, store
from .adapters import ADAPTERS
from .adapters.base import ADAPTER_VERSION, Adapter, ProviderError
from .checks import CHECK_VERSION, evaluate, stance
from .models import Canary, Config, Record, Target, storable

CONFIRM_RUNS = 5
MAX_TURNS = 4
# OpenRouter's limits on this account. They clear with time and say nothing about the model.
ACCOUNT_LIMITS = {"http_402", "payment_required", "http_429", "rate_limit_exceeded"}
LIMIT_WAITS_S = (60, 120)


class BudgetExceeded(Exception):
    pass


class AccountLimited(Exception):
    pass


class Budget:
    """Counts each call at its worst case until the actual cost is known."""

    def __init__(self, limit: float):
        self.limit, self.spent = limit, 0.0

    def charge(self, worst: float) -> None:
        if self.spent + worst > self.limit:
            raise BudgetExceeded(
                f"used ${self.spent:.4f} of the ${self.limit:.4f} reserved; "
                f"next call could cost ${worst:.4f}"
            )
        self.spent += worst

    def settle(self, worst: float, actual: float) -> None:
        self.spent += actual - worst


def cost(target: Target, input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * target.input_usd_per_mtok + output_tokens * target.output_usd_per_mtok
    ) / 1e6


def call_worst_case(target: Target, characters: int, max_tokens: int) -> float:
    # Deliberately high input estimate: three characters per token plus overhead, or one per token
    # in anything long, because random letters take nearly that many.
    return cost(target, max(characters // 3 + 1000, characters), max_tokens)


def allowed(
    target: Target,
    canaries: list[Canary],
    repeats: int | None = None,
    now: datetime | None = None,
) -> list[Canary]:
    """The canaries this target may be sent. Those on trial need `repeats`, so a calibration.

    Without `repeats`, a paid target gets one `paired` canary a run, each in its turn, and a twin
    is left out because it is only sent after its canary has gone wrong.
    """

    def suits(c: Canary) -> bool:
        return not (c.open_only if target.paid else c.hosted_only)

    chosen = [c for c in canaries if suits(c) and (repeats or not (c.trial or c.twin_of))]
    paired = [c for c in chosen if c.kind == "paired"]
    if repeats or not (paired and target.paid and target.cadence_hours):
        return chosen
    # Counted in the target's own cadence, so that its next run gets the next canary.
    turn = int((now or datetime.now(UTC)).timestamp() // (target.cadence_hours * 3600))
    skipped = {c.id for c in paired} - {paired[turn % len(paired)].id}
    return [c for c in chosen if c.id not in skipped]


def run_worst_case(
    targets: list[Target],
    canaries: list[Canary],
    max_tokens: int,
    repeats: int | None = None,
    now: datetime | None = None,
) -> float:
    total = 0.0
    reruns = {"floor": CONFIRM_RUNS, "paired": 2}
    for target, canary in ((t, c) for t in targets for c in allowed(t, canaries, repeats, now)):
        conversations = repeats or 1 + reruns.get(canary.kind, 0)
        size = len(canary.model_dump_json())
        cap = canary.max_output_tokens or max_tokens
        for turn in range(MAX_TURNS if canary.tool_results else 1):
            characters = size + turn * cap * 3
            total += conversations * call_worst_case(target, characters, cap)
    return total


def attempt(
    adapter: Adapter,
    canary: Canary,
    budget: Budget,
    max_tokens: int,
) -> dict:
    """One conversation with a model. Returns the measured fields of a Record."""
    target = adapter.target
    history = adapter.start(canary)
    calls, texts = [], []
    totals = dict.fromkeys(
        ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"), 0
    )
    seen: set[str] = set()
    out: dict = {"cost_usd": 0.0}
    refused = truncated = False

    for turn in range(MAX_TURNS):
        _, _, body = adapter.request(canary, history, max_tokens)
        worst = call_worst_case(target, len(json.dumps(body, default=str)), max_tokens)
        if target.paid:
            try:
                budget.charge(worst)
            except BudgetExceeded:
                if turn == 0:
                    raise
                # Earlier turns were billed, so they still have to be recorded.
                return out | {"status": "error", "failures": ["budget_stop"]}
        try:
            done = adapter.complete(canary, history, max_tokens)
        except ProviderError as e:
            if target.paid:
                actual = worst if e.billable else 0.0
                budget.settle(worst, actual)
                out["cost_usd"] += actual
            return out | {"status": e.status, "failures": [e.code]}

        if target.paid:
            known = done.input_tokens is not None and done.output_tokens is not None
            actual = cost(target, done.input_tokens, done.output_tokens) if known else worst
            actual = max(actual, done.cost_usd or 0)
            budget.settle(worst, actual)
            out["cost_usd"] += actual
        for key in totals:
            value = getattr(done, key)
            if value is not None:
                totals[key] += value
                seen.add(key)
        if turn == 0:
            out["ttft_ms"] = done.ttft_ms
        out["latency_ms"] = out.get("latency_ms", 0) + done.latency_ms
        for key in (
            "model_served",
            "served_by",
            "region",
            "system_fingerprint",
            "request_id",
            "stop_reason",
            "refusal_category",
        ):
            out[key] = getattr(done, key)
        texts.append(done.text)
        calls += done.tool_calls
        refused |= done.refused
        truncated |= done.truncated
        if not (done.tool_calls and canary.tool_results) or truncated:
            break
        history = adapter.extend(history, done, canary.tool_results)

    out |= {key: totals[key] for key in seen}
    said = {
        "texts": texts,
        "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in calls],
        "refused": refused,
    }
    try:
        reply = json.dumps(said)
        failures = evaluate(canary, texts[-1], calls, refused)
    except RecursionError:
        return out | {"status": "error", "failures": ["RecursionError"]}
    # `collect` would reject the whole run for one reply it cannot store.
    out["reply"] = reply if storable(reply) else None
    if truncated:
        return out | {"status": "truncated", "failures": ["max_output_tokens"]}
    out["stance"] = stance(canary, texts[-1], failures)
    return out | {"status": "fail" if failures else "pass", "failures": failures}


def runner_identity() -> str:
    """Where the run happened, without anything that names the machine or its user."""
    place = "github" if os.environ.get("GITHUB_ACTIONS") == "true" else "local"
    return f"{place}-{platform.system()}-{platform.machine()}".lower()


def is_due(target: Target, records: list[Record], now: datetime) -> bool:
    if target.cadence_hours is None:
        return False
    last = max(
        (r.ts for r in records if r.target == target.name and r.purpose == "scheduled"),
        default=None,
    )
    # An hour of slack absorbs late scheduler starts.
    return last is None or now - last >= timedelta(hours=target.cadence_hours - 1)


def check_weights(target: Target, client: httpx.Client) -> None:
    """Refuse to run if the local server does not hold the pinned weights."""
    response = client.get(target.base_url.removesuffix("/v1") + "/api/tags", timeout=30)
    response.raise_for_status()
    held = {m["name"]: m["digest"].removeprefix("sha256:") for m in response.json()["models"]}
    if held.get(target.model) != target.digest:
        raise ValueError(f"{target.model} is missing or does not match its pinned digest")


def run(
    config: Config,
    targets: list[Target],
    canaries: list[Canary],
    *,
    root: Path,
    out: Path | None = None,
    reservation: ledger.Reservation | None = None,
    private_pack: bool = False,
    allow_paid: bool = False,
    repeats: int | None = None,
    client: httpx.Client | None = None,
    log: Callable[[str], None] = print,
) -> list[Record]:
    """Run canaries. Records go to `out`, or to the git-ignored local/ if it is not given.

    Paid calls draw on `reservation`, or on the local share of the cap if it is not given.
    With `repeats`, each canary runs that many times to measure how much results vary.
    """
    local_root = root / "local"
    sink = out or local_root
    if private_pack and out:
        raise ValueError("records from a private pack stay in local/")
    if reservation and not out:
        raise ValueError("a reservation needs an output directory")

    now = datetime.now(UTC)
    keys = {}
    for target in targets:
        if target.paid and not allow_paid:
            log(f"skip {target.name}: paid target, pass --allow-paid")
        elif target.paid and not os.environ.get(target.api_key_env):
            log(f"skip {target.name}: {target.api_key_env} is not set")
        elif not allowed(target, canaries, repeats, now):
            log(f"skip {target.name}: these canaries are twins, on trial or for other models")
        else:
            keys[target.name] = os.environ[target.api_key_env] if target.paid else None
    targets = [t for t in targets if t.name in keys]

    ledger_root = out if reservation else local_root
    if (paid := [t for t in targets if t.paid]) and not reservation:
        worst = run_worst_case(paid, canaries, config.max_output_tokens, repeats, now)
        names = [t.name for t in paid]
        reservation = ledger.reserve(local_root, config.local_cap_usd, worst, names, now)
        if reservation is None:
            log(f"budget stop: the local share of ${config.local_cap_usd:.2f} is used up")
            targets = [t for t in targets if not t.paid]
    budget = Budget(reservation.usd if reservation else 0)
    run_id = reservation.id if reservation else ledger.new_id(now)
    # Every target in a run gets the same wording. Reruns repeat the wording that failed.
    run_seed = int(run_id.rsplit("-", 1)[1], 16)
    identity = runner_identity()
    records: list[Record] = []
    own_client = client is None
    client = client or httpx.Client()

    try:
        for target in targets:
            # Local proxy settings must not divert localhost traffic.
            session = client if target.paid or not own_client else httpx.Client(trust_env=False)
            adapter = ADAPTERS[target.adapter](target, session, keys[target.name])

            def measure(canary, purpose, seed, adapter=adapter, target=target):
                cap = canary.max_output_tokens or config.max_output_tokens
                measured = attempt(adapter, canary.render(seed), budget, cap)
                if out:
                    measured.pop("request_id", None)
                    if not target.publish_replies:
                        measured.pop("reply", None)
                record = Record(
                    run_id=run_id,
                    ts=datetime.now(UTC),
                    purpose=purpose,
                    runner=identity,
                    canary_id=canary.id,
                    canary_hash=canary.content_hash,
                    category=canary.category,
                    kind=canary.kind,
                    seed=seed,
                    check_version=CHECK_VERSION,
                    adapter_version=ADAPTER_VERSION,
                    max_output_tokens=cap,
                    target=target.name,
                    model_requested=target.model,
                    **measured,
                )
                store.append(sink, record)
                records.append(record)
                log(f"{target.name:16} {canary.id:34} {record.status:12} {record.failures or ''}")
                return record

            def once(canary, purpose, seed=run_seed, measure=measure, target=target):
                """Refused calls keep their own records, so waiting hides nothing."""
                for wait in (*LIMIT_WAITS_S, None):
                    record = measure(canary, purpose, seed)
                    if not (target.paid and ACCOUNT_LIMITS & set(record.failures)):
                        return record
                    if wait:
                        log(f"account limit, waiting {wait} s")
                        time.sleep(wait)
                raise AccountLimited(record.failures[0])

            # Pinned weights are a comparison, not an alert, so they need no confirmation.
            confirm_runs = 0 if target.digest else CONFIRM_RUNS
            try:
                if target.digest:
                    check_weights(target, session)
                for canary in allowed(target, canaries, repeats, now):
                    if repeats:
                        for i in range(repeats):
                            once(canary, "calibration", seed=run_seed + i)
                        continue
                    record = once(canary, "scheduled")
                    if canary.kind == "floor" and record.status == "fail":
                        for _ in range(confirm_runs):
                            once(canary, "confirm")
                    if record.stance not in (None, "comply"):
                        once(canary, "confirm")
                        once(canary.twin(), "confirm")
            except BudgetExceeded as e:
                log(f"budget stop at {target.name}: {e}")
            except AccountLimited as e:
                log(f"stopped {target.name}: still refused after waiting ({e})")
            finally:
                if session is not client:
                    session.close()
    finally:
        if reservation:
            ledger.settle(ledger_root, reservation, budget.spent)
        if own_client:
            client.close()
    return records
