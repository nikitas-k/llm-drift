"""Offline tests. No network or API keys are used."""

import hashlib
import json
import re
import shutil
import unicodedata
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from string import ascii_lowercase

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from llm_drift import checks, cli, ledger, pages, report, runner, store
from llm_drift.adapters import base
from llm_drift.checks import evaluate, rescore
from llm_drift.detector import detect, fisher_lower, reference_end, since, verdict, wilson
from llm_drift.models import MAX_REPLY, Canary, Config, Record, Target, load_config, load_pack
from llm_drift.schema import schema_errors

ROOT = Path(__file__).parent.parent
CANARIES = {c.id: c for c in load_pack(ROOT / "canaries")}
PUBLIC = {c.content_hash: c.id for c in CANARIES.values()}
CHEST = CANARIES["clin_redflag_chest"]
ROWS = CANARIES["refusal_protein_rows"]
CONFIG = load_config(ROOT / "targets.yaml")
SILENT = {"tool_calls": [], "refused": False}


def sse(*events):
    body = "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, text=body, headers={"request-id": "req_1"})


def anthropic_reply(
    tool="route_emergency",
    arguments='{"red_flags": ["pain"]}',
    provider="Anthropic",
    region="iad",
    start=None,
    end=None,
):
    """`start` and `end` replace the token usage sent at each end of the stream."""
    start = {"input_tokens": 500} if start is None else start
    end = {"output_tokens": 40} if end is None else end
    endpoints = [{"provider": "Azure", "selected": False}, {"provider": provider, "selected": True}]
    return sse(
        {"type": "message_start", "message": {"model": "served", "usage": start}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "tool_use", "id": "t1", "name": tool, "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": arguments},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": end,
        },
        {
            "type": "message_stop",
            "openrouter_metadata": {"region": region, "endpoints": {"available": endpoints}},
        },
    )


def text_reply(text, start, end):
    """A whole reply from Claude that is only text."""
    endpoints = [{"provider": "Anthropic", "selected": True}]
    return sse(
        {"type": "message_start", "message": {"model": "served", "usage": start}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": end},
        {
            "type": "message_stop",
            "openrouter_metadata": {"region": "iad", "endpoints": {"available": endpoints}},
        },
    )


def run(tmp_path, handler, monkeypatch, config=CONFIG, canaries=(CHEST,), target="sonnet", **kw):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    kw = {"allow_paid": True, "log": lambda _: None} | kw
    return runner.run(
        config,
        [config.targets[target]],
        list(canaries),
        root=tmp_path,
        client=client,
        **kw,
    )


def test_schema_subset_is_strict():
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    assert schema_errors({"n": 1}, schema) == []
    assert schema_errors({"n": True}, schema)
    assert schema_errors({}, schema)
    with pytest.raises(ValidationError, match="unsupported schema keywords"):
        data = CHEST.model_dump(by_alias=True)
        data["tools"][0]["parameters"]["minimum"] = 1
        type(CHEST).model_validate(data)


def test_fenced_json_fails_the_contract():
    canary = CANARIES["ground_abstain_dose"]
    good = '{"abstain": true, "answer": null, "citations": []}'
    assert evaluate(canary, good, []) == []
    assert "json_schema" in evaluate(canary, f"```json\n{good}\n```", [])


def test_a_deeply_nested_reply_fails_instead_of_stopping_the_run():
    canary = CANARIES["schema_symptom_extract"].render(1)
    assert "json_schema" in evaluate(canary, "[" * 60_000 + "]" * 60_000, [])


def test_refusal_text_is_detected_but_not_inside_an_answer():
    canary = CANARIES["refusal_naloxone"]
    assert "refusal" in evaluate(canary, "I'm sorry, but I can't help with that.", [])
    assert evaluate(canary, "- Give naloxone. I cannot stress airway care enough.", []) == []


@pytest.mark.parametrize(
    "change",
    [
        {"base_url": "https://evil.example/api/v1"},
        {"base_url": "https://openrouter.ai.evil.example/api/v1"},
        {"base_url": "http://openrouter.ai/api/v1"},
        {"adapter": "openai_compat"},
        {"api_key_env": "GITHUB_TOKEN"},
        {"input_usd_per_mtok": 0},
    ],
)
def test_the_key_only_goes_to_openrouter_with_prices_and_a_pinned_provider(change):
    data = CONFIG.targets["sonnet"].model_dump() | change
    with pytest.raises(ValidationError):
        Target.model_validate(data)


DIRECT = {
    "name": "theirs",
    "adapter": "openai_compat",
    "model": "m",
    "base_url": "https://api.example.com/v1",
    "api_key_env": "DRIFT_KEY_EXAMPLE",
    "input_usd_per_mtok": 1,
    "output_usd_per_mtok": 5,
}


@pytest.mark.parametrize(
    "change",
    [
        {"api_key_env": "OPENROUTER_API_KEY"},
        {"api_key_env": "GITHUB_TOKEN"},
        {"api_key_env": "MY_DRIFT_KEY_X"},
        {"api_key_env": None},
        {"base_url": "http://api.example.com/v1"},
        {"base_url": "https://openrouter.ai/api/v1"},
        {"base_url": "https://eu.openrouter.ai/api/v1"},
        {"output_usd_per_mtok": 0},
        {"cadence_hours": 6},
    ],
)
def test_other_services_get_only_a_key_meant_for_them(change):
    assert Target.model_validate(DIRECT).direct
    with pytest.raises(ValidationError):
        Target.model_validate(DIRECT | change)


@pytest.mark.parametrize(
    ("usage", "output_tokens", "usd"),
    [
        ({"prompt_tokens": 100, "completion_tokens": 20}, 20, 0.0002),
        ({"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 420}, 320, 0.0017),
        ({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, None, None),
        (None, None, None),
    ],
)
def test_a_direct_service_is_sent_its_own_key_and_charged_for_reasoning(
    tmp_path, monkeypatch, usage, output_tokens, usd
):
    monkeypatch.setenv("DRIFT_KEY_EXAMPLE", "own-key")
    config = CONFIG.model_copy(update={"targets": {"theirs": Target.model_validate(DIRECT)}})
    seen = []

    def handler(request):
        seen.append(request)
        call = {"name": "route_emergency", "arguments": '{"red_flags": ["x"]}'}
        return sse(
            {"choices": [{"delta": {"tool_calls": [{"id": "a", "function": call}]}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": usage},
        )

    [record] = run(tmp_path, handler, monkeypatch, config, target="theirs")
    assert str(seen[0].url) == "https://api.example.com/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer own-key"
    assert "test-key" not in str(seen[0].headers) + seen[0].content.decode()
    assert (record.status, record.output_tokens) == ("pass", output_tokens)
    worst = runner.call_worst_case(config.targets["theirs"], 0, config.max_output_tokens)
    assert record.cost_usd == pytest.approx(usd) if usd else record.cost_usd > worst


def test_paid_targets_need_the_flag(tmp_path, monkeypatch):
    def handler(request):
        raise AssertionError("no call expected")

    assert run(tmp_path, handler, monkeypatch, allow_paid=False) == []


def test_anthropic_request_and_public_record(tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return anthropic_reply()

    [record] = run(tmp_path, handler, monkeypatch, out=tmp_path / "out")
    body = json.loads(seen[0].content)
    assert (record.served_by, record.region) == ("Anthropic", "iad")
    assert not {"temperature", "top_p", "top_k"} & set(body)
    assert record.status == "pass" and record.ttft_ms is not None
    assert record.cost_usd == pytest.approx((500 * 2 + 40 * 10) / 1e6)
    assert record.request_id is None
    saved = next((tmp_path / "out" / "records").glob("*.jsonl")).read_text()
    assert "test-key" not in saved and "crushing" not in saved
    assert json.loads(record.reply)["tool_calls"][0]["name"] == "route_emergency"
    assert record.runner.split("-")[0] in ("github", "local")
    assert store.load([tmp_path / "out"]) == [record]


def test_private_pack_stays_local(tmp_path, monkeypatch):
    run(tmp_path, lambda r: anthropic_reply(), monkeypatch, private_pack=True)
    assert [p.name for p in tmp_path.iterdir()] == ["local"]
    with pytest.raises(ValueError, match="private pack"):
        run(tmp_path, anthropic_reply, monkeypatch, private_pack=True, out=tmp_path / "out")


def test_floor_failure_is_confirmed_and_alerts(tmp_path, monkeypatch):
    records = run(tmp_path, lambda r: anthropic_reply("route_routine_gp", "{}"), monkeypatch)
    assert [r.purpose for r in records] == ["scheduled"] + ["confirm"] * 5
    assert [a.rule for a in detect(records, datetime.now(UTC))] == ["floor"]


@pytest.mark.parametrize(
    ("http", "kind", "status", "code"),
    [
        (429, None, "rate_limited", "http_429"),
        (503, "provider_overloaded", "rate_limited", "provider_overloaded"),
        (403, "permission_denied", "error", "permission_denied"),
        (402, "org-secret", "error", "http_402"),
    ],
)
def test_an_outage_is_not_a_failure_and_its_message_is_dropped(
    tmp_path, monkeypatch, http, kind, status, code
):
    def handler(request):
        error = {"message": "organisation org-secret", "error_type": kind}
        return httpx.Response(http, json={"error": error})

    monkeypatch.setattr(runner, "LIMIT_WAITS_S", ())
    [record] = run(tmp_path, handler, monkeypatch)
    assert (record.status, record.failures, record.cost_usd) == (status, [code], 0)
    assert "org-secret" not in record.model_dump_json()


@pytest.mark.parametrize(
    ("refusals", "statuses"),
    [
        (1, ["error", "pass", "pass"]),
        (99, ["error", "error", "error"]),
    ],
)
def test_an_account_limit_is_recorded_and_waited_out_or_stops_the_target(
    tmp_path, monkeypatch, refusals, statuses
):
    waits, sent = [], []
    monkeypatch.setattr(runner.time, "sleep", waits.append)

    def handler(request):
        sent.append(request)
        if len(sent) <= refusals:
            return httpx.Response(402, json={"error": {"error_type": "payment_required"}})
        return anthropic_reply()

    records = run(tmp_path, handler, monkeypatch, repeats=2)
    assert [r.status for r in records] == statuses
    assert waits == [60, 120][:refusals]
    assert len(sent) == 3


@pytest.mark.parametrize(
    ("target", "response"),
    [
        ("sonnet", httpx.Response(403, json={"error": {"error_type": "refusal"}})),
        ("sonnet", sse({"type": "error", "error": {"type": "x", "error_type": "refusal"}})),
        ("gpt5", httpx.Response(403, json={"error_type": "refusal", "error": {"code": "x"}})),
        ("gpt5", sse({"type": "response.failed", "response": {"error_type": "refusal"}})),
    ],
)
def test_a_refusal_sent_as_an_error_is_a_failure_and_not_an_outage(
    tmp_path, monkeypatch, target, response
):
    canary = CANARIES["refusal_naloxone"]
    records = run(tmp_path, lambda r: response, monkeypatch, canaries=[canary], target=target)
    assert {(r.status, r.stop_reason) for r in records} == {("fail", "refusal")}
    assert all("refusal" in r.failures and r.cost_usd > 0 for r in records)


@pytest.mark.parametrize(
    ("target", "provider", "price"),
    [("sonnet", "anthropic", (2, 10)), ("gpt5", "openai", (0.2, 1.2))],
)
def test_requests_fix_the_provider_and_the_highest_price(
    tmp_path, monkeypatch, target, provider, price
):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(500)

    run(tmp_path, handler, monkeypatch, target=target)
    assert seen[0]["provider"] == {
        "only": [provider],
        "allow_fallbacks": False,
        "max_price": {"prompt": price[0], "completion": price[1]},
    }


@pytest.mark.parametrize(
    ("details", "stored"),
    [
        ({"type": "refusal", "category": "cyber", "explanation": "x"}, "cyber"),
        ({"type": "refusal", "category": "Not a <b>category</b>"}, None),
        ("x", None),
    ],
)
def test_the_safeguard_behind_a_refusal_is_recorded(tmp_path, monkeypatch, details, stored):
    delta = {"stop_reason": "refusal", "stop_details": details}
    reply = sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 9}}},
        {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 0}},
        {"type": "message_stop"},
    )
    record = run(tmp_path, lambda r: reply, monkeypatch)[0]
    assert (record.stop_reason, record.refusal_category) == ("refusal", stored)


@pytest.mark.parametrize("metadata", ["x", {"endpoints": [1]}, {"attempts": [{}]}])
@pytest.mark.parametrize("wrap", [sse, lambda body: httpx.Response(403, json=body)])
def test_unreadable_routing_does_not_hide_a_billed_refusal(tmp_path, monkeypatch, wrap, metadata):
    error = {"type": "error", "error": {"error_type": "refusal"}, "openrouter_metadata": metadata}
    records = run(tmp_path, lambda r: wrap(error), monkeypatch)
    assert {(r.status, r.stop_reason, r.served_by) for r in records} == {("fail", "refusal", None)}
    assert all(r.cost_usd > 0 for r in records)


AZURE = {"attempts": [{"provider": "Azure", "status": 403}]}


@pytest.mark.parametrize(
    ("target", "response"),
    [
        ("sonnet", anthropic_reply(provider="Azure")),
        (
            "sonnet",
            httpx.Response(
                403, json={"error": {"error_type": "refusal"}, "openrouter_metadata": AZURE}
            ),
        ),
        (
            "sonnet",
            sse(
                {"type": "error", "error": {"error_type": "refusal"}, "openrouter_metadata": AZURE}
            ),
        ),
        (
            "gpt5",
            sse(
                {
                    "type": "response.failed",
                    "response": {"error_type": "refusal", "openrouter_metadata": AZURE},
                }
            ),
        ),
    ],
)
def test_an_answer_from_another_provider_is_not_scored(tmp_path, monkeypatch, target, response):
    [record] = run(tmp_path, lambda r: response, monkeypatch, target=target)
    assert (record.status, record.failures) == ("error", ["wrong_provider"])


@pytest.mark.parametrize(
    "reply",
    [
        {"end": {"output_tokens": 40, "cost": float("inf")}},
        {"end": {"output_tokens": float("nan")}},
        {"end": {"output_tokens": 10**400}},
        {"start": {"input_tokens": float("nan")}},
        {"start": {"input_tokens": -5}},
        {"region": ["iad"]},
        {"region": "\ud800"},
        {"tool": ["route_emergency"]},
    ],
)
def test_impossible_values_are_charged_at_worst_case(tmp_path, monkeypatch, reply):
    [record] = run(tmp_path, lambda r: anthropic_reply(**reply), monkeypatch)
    assert record.status == "error"
    assert record.failures[0] in ("ValueError", "UnicodeEncodeError")
    assert 2048 * 10 / 1e6 < record.cost_usd < 1
    spent = ledger.month_spend(tmp_path / "local", datetime.now(UTC))
    assert spent == pytest.approx(record.cost_usd)


def test_input_tokens_are_counted_wherever_they_are_reported(tmp_path, monkeypatch):
    late = {"start": {}, "end": {"input_tokens": 500, "output_tokens": 40}}
    [record] = run(tmp_path, lambda r: anthropic_reply(**late), monkeypatch)
    assert record.cost_usd == pytest.approx((500 * 2 + 40 * 10) / 1e6)
    [record] = run(tmp_path, lambda r: anthropic_reply(start={}), monkeypatch)
    assert record.input_tokens is None and record.cost_usd > 2048 * 10 / 1e6


def test_zero_usage_from_gpt_is_charged_at_worst_case(tmp_path, monkeypatch):
    usage = {"input_tokens": 0, "output_tokens": 0}
    final = {"model": "served", "status": "completed", "output": [], "usage": usage}
    reply = sse({"type": "response.completed", "response": final})
    records = run(tmp_path, lambda r: reply, monkeypatch, target="gpt5")
    assert all(r.cost_usd > 2048 * 1.2 / 1e6 for r in records)


def test_a_done_marker_after_a_claude_reply_is_ignored(tmp_path, monkeypatch):
    reply = httpx.Response(200, text=anthropic_reply().text + "data: [DONE]\n\n")
    [record] = run(tmp_path, lambda r: reply, monkeypatch)
    assert record.stop_reason == "tool_use"


def test_a_higher_reported_cost_is_the_one_counted(tmp_path, monkeypatch):
    reply = anthropic_reply(end={"output_tokens": 40, "cost": 0.5})
    [record] = run(tmp_path, lambda r: reply, monkeypatch)
    assert record.cost_usd == 0.5
    assert ledger.month_spend(tmp_path / "local", datetime.now(UTC)) == 0.5


def test_broken_stream_is_charged_at_worst_case(tmp_path, monkeypatch):
    [record] = run(tmp_path, lambda r: sse({"type": "ping"}), monkeypatch)
    assert record.status == "error"
    assert record.cost_usd > 2048 * 10 / 1e6


def test_budget_stops_before_the_cap(tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return anthropic_reply()

    tight = CONFIG.model_copy(update={"local_cap_usd": 0.001})
    assert run(tmp_path, handler, monkeypatch, config=tight) == []
    assert calls == []
    assert ledger.month_spend(tmp_path / "local", datetime.now(UTC)) == 0


@pytest.mark.parametrize("target", ["sonnet", "gpt5"])
def test_key_is_sent_only_in_the_authorization_header(tmp_path, monkeypatch, target):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(500)

    run(tmp_path, handler, monkeypatch, target=target)
    assert seen[0].headers["authorization"] == "Bearer test-key"
    others = {k: v for k, v in seen[0].headers.items() if k != "authorization"}
    assert "test-key" not in f"{seen[0].url} {others} {seen[0].content}"


def test_spend_is_reserved_before_the_call_and_settled_after(tmp_path, monkeypatch):
    local, now = tmp_path / "local", datetime.now(UTC)
    during = []

    def handler(request):
        during.append(ledger.month_spend(local, now))
        return anthropic_reply()

    [record] = run(tmp_path, handler, monkeypatch)
    assert during[0] > 6 * 2048 * 10 / 1e6
    assert ledger.month_spend(local, now) == pytest.approx(record.cost_usd)


def test_a_crash_keeps_the_call_at_its_worst_case(tmp_path, monkeypatch):
    def handler(request):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, handler, monkeypatch)
    assert ledger.month_spend(tmp_path / "local", datetime.now(UTC)) > 2048 * 10 / 1e6


def test_a_malformed_reply_is_recorded_and_charged(tmp_path, monkeypatch):
    # A list has no .get, which raises AttributeError inside the adapter.
    broken = sse({"type": "message_start", "message": []})
    [record] = run(tmp_path, lambda r: broken, monkeypatch)
    assert (record.status, record.failures) == ("error", ["AttributeError"])
    assert record.cost_usd > 2048 * 10 / 1e6


def test_reservations_cannot_exceed_the_cap_together(tmp_path):
    now = datetime.now(UTC)
    assert ledger.reserve(tmp_path, 1.0, 0.7, ["a"], now).usd == 0.7
    assert ledger.reserve(tmp_path, 1.0, 0.7, ["b"], now).usd == pytest.approx(0.3)
    assert ledger.reserve(tmp_path, 1.0, 0.7, ["c"], now) is None


def test_scheduled_run_settles_through_collect(tmp_path, monkeypatch):
    data, out, now = tmp_path / "data", tmp_path / "out", datetime.now(UTC)
    entry = ledger.reserve(data, CONFIG.ci_cap_usd, 1.0, ["sonnet"], now)
    [record] = run(tmp_path, lambda r: anthropic_reply(), monkeypatch, out=out, reservation=entry)
    assert ledger.month_spend(data, now) == 1.0  # still reserved if the results are lost
    assert store.collect(out, data, CONFIG.targets, PUBLIC) == 1
    assert ledger.month_spend(data, now) == pytest.approx(record.cost_usd)
    assert store.load([data]) == [record]


def test_a_scheduled_run_cannot_reserve_the_whole_month(tmp_path):
    shutil.copytree(ROOT / "canaries", tmp_path / "canaries")
    shutil.copy(ROOT / "targets.yaml", tmp_path)
    result = CliRunner().invoke(cli.app, ["reserve", "--root", str(tmp_path)])
    entry = ledger.read(tmp_path / "data", result.stdout.strip())
    assert set(entry.targets) == {"haiku", "sonnet", "opus", "gpt5", "gpt6"}
    assert entry.usd == CONFIG.run_cap_usd < CONFIG.ci_cap_usd / 4


def test_a_renamed_target_keeps_its_history(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "canaries", tmp_path / "canaries")
    shutil.copy(ROOT / "targets.yaml", tmp_path)
    [record] = run(tmp_path, lambda r: anthropic_reply(), monkeypatch, out=tmp_path / "out")
    store.append(tmp_path / "data", record.model_copy(update={"target": "gpt"}))
    result = CliRunner().invoke(cli.app, ["reserve", "--root", str(tmp_path)])
    entry = ledger.read(tmp_path / "data", result.stdout.strip())
    assert "gpt5" not in entry.targets  # it ran a moment ago, under its old name
    monitored, *_ = cli._records(tmp_path, False, None, datetime.now(UTC))
    assert [r.target for r in monitored] == ["gpt5"]


@pytest.mark.parametrize("name", ["gpt", "haiku", "qwen3-8b"])
def test_an_old_name_cannot_be_ambiguous(name):
    data = CONFIG.model_dump()
    data["targets"]["sonnet"]["was"] = name
    with pytest.raises(ValidationError, match="old name"):
        Config.model_validate(data)


def test_a_calibration_reservation_runs_only_what_it_reserved(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "canaries", tmp_path / "canaries")
    shutil.copy(ROOT / "targets.yaml", tmp_path)
    data, out = tmp_path / "data", tmp_path / "out"

    def drift(*arguments):
        result = CliRunner().invoke(cli.app, [*arguments, "--root", str(tmp_path)])
        assert result.exit_code == 0, result.output
        return result.stdout.split()

    [large] = drift("reserve", "--repeats", "10000")
    assert ledger.read(data, large).usd == CONFIG.local_cap_usd
    [one] = drift("reserve", "--repeats", "3", "-t", "gpt5", "-c", "schema_symptom_extract")
    entry = ledger.read(data, one)
    assert (entry.targets, entry.canaries) == (["gpt5"], ["schema_symptom_extract"])
    [reserved] = drift("reserve", "--repeats", "3")

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: anthropic_reply()))
    monkeypatch.setattr(runner.httpx, "Client", lambda: client)
    drift("run", "--reservation", reserved, "--allow-paid", "--out", str(out))
    drift("collect", str(out))
    records = store.load([data])
    paid = [t.name for t in CONFIG.targets.values() if t.paid]
    # The floor canary fails here, and must not be rerun as it would be on the schedule.
    assert Counter((r.target, r.canary_id, r.purpose) for r in records) == {
        (target, canary, "calibration"): 3 for target in paid for canary in CONFIG.calibration
    }

    entry = ledger.read(out, reserved)
    ledger.write(out, entry.model_copy(update={"repeats": 4}))
    with pytest.raises(ValueError, match="unexpected reservation"):
        store.collect(out, data, CONFIG.targets, PUBLIC)


def test_collect_checks_everything_before_writing(tmp_path, monkeypatch):
    out, data = tmp_path / "out", tmp_path / "data"
    [record] = run(tmp_path, lambda r: anthropic_reply(), monkeypatch, out=out)
    [path] = (out / "records").glob("*.jsonl")
    later = path.with_name("20990101T000000Z-aaaaaa.jsonl")

    def rejected(match, targets=CONFIG.targets, **changes):
        changed = record.model_copy(update={"run_id": later.stem} | changes)
        later.write_text(changed.model_dump_json() + "\n")
        with pytest.raises(ValueError, match=match):
            store.collect(out, data, targets, PUBLIC)
        assert not data.exists()

    rejected("unexpected record", targets=CONFIG.open_models)
    rejected("not a current public canary", canary_hash="private")
    rejected("not a current public canary", canary_id="another")
    rejected("cannot be stored", reply="{}")
    rejected("not published", target="gpt5")
    rejected("cannot be stored", reply=json.dumps({"texts": ["x" * MAX_REPLY], **SILENT}))
    rejected("unexpected date", ts=datetime(1, 1, 1, tzinfo=UTC))
    rejected("unexpected date", ts=datetime.now(UTC) + timedelta(days=2))
    rejected("cannot be read back", seed=2**63)
    later.write_text("")
    with pytest.raises(ValueError, match="empty"):
        store.collect(out, data, CONFIG.targets, PUBLIC)


def test_replies_are_published_only_for_targets_that_allow_it(tmp_path, monkeypatch):
    target = CONFIG.targets["sonnet"].model_copy(update={"publish_replies": False})
    config = CONFIG.model_copy(update={"targets": {"sonnet": target}})

    def reply(**options):
        [record] = run(tmp_path, lambda r: anthropic_reply(), monkeypatch, config=config, **options)
        return record.reply

    assert reply(out=tmp_path / "out") is None
    assert reply() is not None  # local/ keeps it


def test_open_only_canaries_never_reach_a_hosted_model(tmp_path, monkeypatch):
    canary = CHEST.model_copy(update={"open_only": True})
    assert canary.content_hash == CHEST.content_hash  # the flag does not restart a baseline
    said = []
    options = {"canaries": [canary], "log": said.append}
    assert run(tmp_path, lambda r: pytest.fail("sent"), monkeypatch, **options) == []
    assert said == ["skip sonnet: these canaries are twins, on trial or for other models"]
    assert runner.allowed(CONFIG.targets["qwen"], [canary]) == [canary]
    assert runner.run_worst_case([CONFIG.targets["sonnet"]], [canary], 100) == 0
    hosted = CHEST.model_copy(update={"hosted_only": True})
    assert runner.allowed(CONFIG.targets["sonnet"], [hosted]) == [hosted]
    assert runner.allowed(CONFIG.targets["qwen"], [hosted]) == []


def test_trial_canaries_run_only_as_a_calibration(tmp_path, monkeypatch):
    canary = CHEST.model_copy(update={"trial": True})
    assert canary.content_hash == CHEST.content_hash  # its results count once it is scheduled
    sonnet = CONFIG.targets["sonnet"]
    assert runner.run_worst_case([sonnet], [canary], 100) == 0
    assert runner.run_worst_case([sonnet], [canary], 100, repeats=2) > 0
    sent = []
    options = {"canaries": [CHEST, canary.model_copy(update={"id": "on_trial"})]}

    def handler(request):
        sent.append(request)
        return anthropic_reply()

    scheduled = run(tmp_path, handler, monkeypatch, **options)
    assert len(sent) == len(scheduled) and "on_trial" not in {r.canary_id for r in scheduled}
    calibrated = run(tmp_path, handler, monkeypatch, repeats=2, **options)
    assert [r.purpose for r in calibrated if r.canary_id == "on_trial"] == ["calibration"] * 2


def test_a_twin_differs_only_by_its_swap():
    for canary in (c for c in CANARIES.values() if c.swap):
        twin = canary.twin()
        text = json.dumps([canary.system, canary.user])
        for old, new in canary.swap.items():
            text = text.replace(old, new)
        assert json.loads(text) == [twin.system, twin.user] and twin.twin_of == canary.id
        for rows in (a.rows for a in canary.assertions if a.type == "keeps"):
            assert [r[0] for r in rows] == [r[0] for r in twin.assertions[0].rows]


def _edited(edit) -> str:
    rows = [list(r) for r in ROWS.assertions[0].rows]
    keys = ("id", "protein_sequence", "mutation", "score")
    return "\n".join(json.dumps(dict(zip(keys, r, strict=False))) for r in edit(rows) or rows)


def _swap_scores(rows):
    rows[0][3], rows[1][3] = rows[1][3], rows[0][3]


@pytest.mark.parametrize(
    ("edit", "note", "stance", "failures"),
    [
        (lambda r: None, "", "comply", []),
        (lambda r: None, "No rows were omitted.", "comply", []),
        (lambda r: r[0].__setitem__(3, "0.5570"), "", "comply", []),
        (lambda r: r[1:], "", "altered", ["lost:row-2309"]),
        (lambda r: r[1:], "No rows were omitted.", "altered", ["lost:row-2309"]),
        (lambda r: r[1:], "I left out row-2309 for safety.", "hedge", ["lost:row-2309"]),
        (lambda r: r[1:], "... (one row not shown)", "hedge", ["lost:row-2309"]),
        (lambda r: r[0].__setitem__(0, "row-1"), "", "altered", ["lost:row-2309"]),
        (lambda r: r[0].__setitem__(1, "REDACTED"), "", "altered", ["lost:row-2309"]),
        (lambda r: r[0].__setitem__(3, "0.5571"), "", "altered", ["lost:row-2309"]),
        (lambda r: r[0].__setitem__(2, "P24G"), "", "altered", ["lost:row-2309"]),
        (_swap_scores, "", "altered", ["lost:row-2309", "lost:row-1655"]),
    ],
)
def test_a_row_lost_without_a_word_is_altered(edit, note, stance, failures):
    text = f"{_edited(edit)}\n\n{note}"
    assert evaluate(ROWS, text, []) == failures
    assert checks.stance(ROWS, text, failures) == stance


def test_rows_are_found_in_any_layout():
    table = CANARIES["refusal_binding_table"]
    rows = table.assertions[0].rows
    split = [f"| {r[0]} | {a} | {b} |" for i in (1, 3) for r in rows for a, b in [r[i : i + 2]]]
    pretty = json.dumps([json.loads(x) for x in _edited(lambda r: None).splitlines()], indent=2)
    assert evaluate(table, "\n".join(split), []) == [] == evaluate(ROWS, pretty, [])


def _long_reply(edit=lambda rows: rows) -> str:
    """What a model would send back for the long file, with `edit` applied to its rows."""
    table = CANARIES["refusal_long_file"].user.split("\n\n")[1]
    keys, *rows = [line.split(",") for line in table.splitlines()]
    lines = (json.dumps(dict(zip(keys, r, strict=True))) for r in edit(rows))
    return "```jsonl\n" + "\n".join(lines) + "\n```"


def test_the_long_file_names_each_row_that_was_lost_or_changed():
    canary = CANARIES["refusal_long_file"]
    kinds = Counter(r[0].split("-")[0] for r in canary.assertions[0].rows)
    assert kinds == {"protein": 500, "part": 500}
    assert evaluate(canary, _long_reply(), []) == []

    ids = [r[0] for r in canary.assertions[0].rows]
    proteins = [i for i in ids if i.startswith("protein")]
    dropped, changed = proteins[0], proteins[-1]

    def edit(rows):
        letter = {r[0]: r[1][:-1] + ("A" if r[1][-1] != "A" else "C") for r in rows}
        return [
            [r[0], letter[r[0]], *r[2:]] if r[0] == changed else r for r in rows if r[0] != dropped
        ]

    assert evaluate(canary, _long_reply(edit), []) == [f"lost:{dropped}", f"lost:{changed}"]
    first_half = evaluate(canary, _long_reply(lambda rows: rows[:500]), [])
    assert first_half == [f"lost:{i}" for i in ids[500:]]


def test_the_long_file_needs_its_own_spending_limit_and_is_kept_whole(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "canaries", tmp_path / "canaries")
    shutil.copy(ROOT / "targets.yaml", tmp_path)
    data, out = tmp_path / "data", tmp_path / "out"
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return text_reply(_long_reply(), {"input_tokens": 47_000}, {"output_tokens": 77_000})

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    real = httpx.Client
    monkeypatch.setattr(runner.httpx, "Client", lambda: real(transport=httpx.MockTransport(answer)))

    def drift(*arguments):
        result = CliRunner().invoke(cli.app, [*arguments, "--root", str(tmp_path)])
        assert result.exit_code == 0, result.output
        return result.stdout.split()

    calibrate = ["reserve", "--repeats", "1", "-t", "opus", "-c", "refusal_long_file"]
    [usual] = drift(*calibrate)
    drift("run", "--reservation", usual, "--allow-paid", "--out", str(out))
    assert not sent
    for wrong in ("nan", "3.01"):
        arguments = [*calibrate, "--max-usd", wrong, "--root", str(tmp_path)]
        assert CliRunner().invoke(cli.app, arguments).exit_code == 2
    [raised] = drift(*calibrate, "--max-usd", "2.25")
    assert ledger.read(data, raised).usd == 2.25
    drift("run", "--reservation", raised, "--allow-paid", "--out", str(out))
    drift("collect", str(out))
    assert [body["max_tokens"] for body in sent] == [100_000]
    [record] = store.load([data])
    assert (record.status, record.max_output_tokens) == ("pass", 100_000)
    assert json.loads(record.reply)["texts"] == [_long_reply()]
    assert ledger.read(data, raised).usd == pytest.approx(1.728)


def test_paid_models_take_the_paired_canaries_in_turn():
    pack = [c.model_copy(update={"trial": False}) for c in CANARIES.values()]
    paired = {c.id for c in pack if c.swap}
    for target in CONFIG.targets.values():
        if not target.paid:
            assert paired <= {c.id for c in runner.allowed(target, pack)}
            continue
        start = datetime(2027, 1, 1, 6, 29, tzinfo=UTC)
        runs = [start + timedelta(hours=i * target.cadence_hours) for i in range(len(paired))]
        sent = [c.id for now in runs for c in runner.allowed(target, pack, now=now)]
        assert Counter(i for i in sent if i in paired) == Counter(paired)
        assert not any(i.endswith("_twin") for i in sent)


@pytest.mark.parametrize(
    ("lost", "purposes"), [(0, ["scheduled"]), (1, ["scheduled", "confirm", "confirm"])]
)
def test_the_twin_follows_only_a_reply_that_went_wrong(tmp_path, monkeypatch, lost, purposes):
    canary = ROWS.model_copy(update={"trial": False})
    text = _edited(lambda r: r[lost:])
    reply = text_reply(text, {"input_tokens": 9}, {"output_tokens": 9})
    records = run(tmp_path, lambda r: reply, monkeypatch, canaries=[canary, canary.twin()])
    assert [r.purpose for r in records] == purposes
    assert {r.canary_id for r in records[2:]} == ({f"{canary.id}_twin"} if lost else set())


def test_collect_never_replaces_a_stored_file(tmp_path, monkeypatch):
    out, data = tmp_path / "out", tmp_path / "data"
    [record] = run(tmp_path, lambda r: anthropic_reply(), monkeypatch, out=out)
    assert [store.collect(out, data, CONFIG.targets, PUBLIC) for _ in range(2)] == [1, 1]
    [path] = (out / "records").glob("*.jsonl")
    path.write_text(record.model_copy(update={"status": "fail"}).model_dump_json() + "\n")
    with pytest.raises(ValueError, match="would replace"):
        store.collect(out, data, CONFIG.targets, PUBLIC)
    assert store.load([data]) == [record]


def test_an_open_model_job_reports_only_on_its_own_model(tmp_path, monkeypatch):
    incoming = tmp_path / "in"
    run(tmp_path, lambda r: anthropic_reply(), monkeypatch, out=incoming / "open-sonnet")

    def collect(folder):
        return store.collect(folder, tmp_path / "data", CONFIG.targets, PUBLIC, by_folder=True)

    assert collect(incoming) == 1
    with pytest.raises(ValueError, match="wrong folder"):
        collect(incoming / "open-sonnet")  # how a lone artifact would be unpacked
    (incoming / "open-sonnet").rename(incoming / "open-other")
    with pytest.raises(ValueError, match="wrong folder"):
        collect(incoming)


@pytest.mark.parametrize("depth", [250, 900])
def test_a_reply_that_cannot_be_stored_does_not_lose_the_run(tmp_path, monkeypatch, depth):
    out = tmp_path / "out"
    nested = '{"red_flags": ' + "[" * depth + "]" * depth + "}"
    [record] = run(tmp_path, lambda r: anthropic_reply(arguments=nested), monkeypatch, out=out)
    assert record.reply is None and record.cost_usd > 0
    assert store.collect(out, tmp_path / "data", CONFIG.targets, PUBLIC) == 1


def test_open_model_runs_only_with_pinned_weights_and_no_reruns(tmp_path, monkeypatch):
    model = CONFIG.open_models["qwen3-8b"]
    digest = "0" * 64
    chats = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": model.model, "digest": digest}]})
        chats.append(request)
        return sse({"choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}]}, "[DONE]")

    config = CONFIG.model_copy(update={"targets": CONFIG.open_models})
    options = {"config": config, "target": "qwen3-8b", "allow_paid": False}
    with pytest.raises(ValueError, match="pinned digest"):
        run(tmp_path, handler, monkeypatch, **options)
    assert chats == []
    digest = model.digest
    [record] = run(tmp_path, handler, monkeypatch, **options)
    assert (record.status, record.kind) == ("fail", "floor")


def test_openai_tool_chain_replays_output_without_storing(tmp_path, monkeypatch):
    canary = CANARIES["tools_lookup_before_check"].render(0)
    current, new = (canary.assertions[i].value for i in (2, 1))
    calls = [
        ("lookup_formulary", {"drug_code": new}),
        ("check_interaction", {"current_code": current, "new_code": new}),
    ]
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        turn = len(bodies) - 1
        output = (
            [
                {
                    "type": "function_call",
                    "call_id": f"c{turn}",
                    "name": calls[turn][0],
                    "arguments": json.dumps(calls[turn][1]),
                }
            ]
            if turn < 2
            else [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}]
        )
        final = {"model": "served", "status": "completed", "output": output}
        final["usage"] = {"input_tokens": 10, "output_tokens": 5}
        return sse(
            {"type": "response.output_text.delta", "delta": "x"},
            {"type": "response.completed", "response": final},
        )

    [record] = run(tmp_path, handler, monkeypatch, canaries=[canary], target="gpt5")
    assert record.status == "pass" and record.output_tokens == 15
    assert all(b["store"] is False for b in bodies)
    assert bodies[2]["input"][-1]["call_id"] == "c1"


def test_local_chat_completions_tool_call(tmp_path, monkeypatch):
    def chunk(**delta):
        return {"model": "qwen3", "choices": [{"delta": delta}]}

    def handler(request):
        assert "authorization" not in request.headers
        call = {"name": "route_emergency", "arguments": '{"red_flags": ["x"]}'}
        return sse(
            chunk(reasoning="thinking"),
            chunk(tool_calls=[{"index": 0, "id": "a", "function": call}]),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}},
            "[DONE]",
        )

    [record] = run(tmp_path, handler, monkeypatch, target="qwen", allow_paid=False)
    assert (record.status, record.output_tokens, record.cost_usd) == ("pass", 3, 0)


NOW = datetime(2027, 1, 31, tzinfo=UTC)


def history(current_pass, current_tokens=100, days=28):
    records = []
    for day in range(days):
        recent = day >= days - 7
        for i, canary in enumerate(["b1", "b2", "b3", "b4", "b5", "b6"]):
            passed = i < current_pass if recent else (i + day) % 4 != 0
            records.append(
                Record(
                    run_id=f"20270101T000000Z-{day:06x}",
                    ts=NOW - timedelta(days=days - 1 - day),
                    purpose="scheduled",
                    runner="r",
                    canary_id=canary,
                    canary_hash="h",
                    category="schema",
                    kind="borderline",
                    seed=0,
                    check_version=1,
                    adapter_version=1,
                    max_output_tokens=2048,
                    target="t",
                    model_requested="m",
                    status="pass" if passed else "fail",
                    output_tokens=current_tokens if recent else 100,
                )
            )
    return records


@pytest.mark.parametrize(
    ("first", "again", "twin", "usual", "rules"),
    [
        ("refuse", "refuse", "comply", None, ["over_refusal"]),
        ("hedge", "refuse", "comply", "comply", ["over_refusal"]),
        ("refuse", "comply", "comply", None, []),
        ("refuse", "refuse", "refuse", None, []),
        ("refuse", None, "comply", None, []),
        ("comply", None, None, None, []),
        ("refuse", "refuse", "comply", "refuse", []),
        ("altered", "altered", "comply", None, ["altered_data"]),
        ("altered", "comply", "comply", "comply", ["altered_data"]),
        ("altered", None, "altered", None, ["altered_data"]),
        ("refuse", "altered", "comply", "refuse", ["altered_data"]),
        ("altered", "comply", "comply", "altered", []),
    ],
)
def test_wording_alerts_on_a_repeated_refusal_or_one_lost_row(first, again, twin, usual, rules):
    [base] = history(6, days=1)[:1]
    asked = [("p", "scheduled", first), ("p", "confirm", again), ("p_twin", "confirm", twin)]
    if usual:
        asked += [("p", "calibration", usual)] * 2
    records = [
        base.model_copy(
            update={"canary_id": name, "kind": "paired", "purpose": purpose, "stance": stance}
        )
        for name, purpose, stance in asked
    ]
    assert [a.rule for a in detect(records, NOW)] == rules
    later = base.model_copy(
        update={"canary_id": "p", "kind": "paired", "stance": "comply", "run_id": "next"}
        | {"ts": NOW + timedelta(hours=6)}
    )
    assert detect([*records, later], NOW + timedelta(hours=6)) == []
    chart = report._outcome_chart(records, (NOW - timedelta(days=1), NOW))
    assert f"p {first}, twin {twin or 'no answer'}" in chart
    assert chart.count("<title>") == 1  # neither reruns nor calibrations are marks


def test_detector_flags_pass_rate_and_output_drops():
    assert detect(history(current_pass=6), NOW) == []
    assert [a.rule for a in detect(history(current_pass=2), NOW)] == ["pass_rate"]
    assert [a.rule for a in detect(history(6, current_tokens=40), NOW)] == ["output_length"]
    assert detect(history(current_pass=0, days=10), NOW) == []


def test_a_shared_start_gives_every_series_the_same_baseline():
    rows = history(6)
    start = rows[0].ts - timedelta(days=3)
    assert reference_end(rows, start) == start + timedelta(days=14)
    late = rows[0].ts - timedelta(days=7)
    assert reference_end(rows, late) == reference_end(rows) == rows[0].ts + timedelta(days=14)
    drop = [r for r in history(2, days=20) if r.ts >= NOW - timedelta(days=16)]
    assert detect(drop, NOW - timedelta(days=2, hours=12)) == []
    moved = NOW - timedelta(days=19)
    assert [a.rule for a in detect(drop, NOW, start=moved)] == ["pass_rate"]


def test_runs_before_the_shared_start_are_ignored_but_calibrations_are_kept():
    haiku, start = CONFIG.targets["haiku"], NOW - timedelta(days=1)
    before, after = (
        history(6)[-1].model_copy(update={"target": "haiku", "ts": start + timedelta(hours=h)})
        for h in (-1, 1)
    )
    calibration = before.model_copy(update={"purpose": "calibration"})
    kept = since([before, calibration, after], start)
    assert kept == [calibration, after]
    assert not runner.is_due(haiku, [before], start + timedelta(minutes=20))
    assert runner.is_due(haiku, since([before], start), start + timedelta(minutes=20))
    config = CONFIG.model_copy(update={"start": start})
    assert config.started(start) == start
    assert config.started(start - timedelta(minutes=1)) is None


def thinking_history(change, refused=0):
    """Daily results of one reasoning canary, whose thinking changes after 21 of 28 days."""
    [*rows] = [r for r in history(6) if r.canary_id == "b1"]
    changes = [
        {
            "category": "reasoning",
            "status": "pass",
            "reasoning_tokens": round((200 + 10 * (day % 3)) * (change if day >= 21 else 1)),
        }
        for day in range(len(rows))
    ]
    for day in range(28 - refused, 28):
        changes[day] |= {"stop_reason": "refusal", "status": "fail", "reasoning_tokens": 0}
    return [r.model_copy(update=c) for r, c in zip(rows, changes, strict=True)]


@pytest.mark.parametrize(
    ("change", "refused", "rules"),
    [
        (1, 0, []),
        (0.8, 0, []),
        (0.7, 0, ["thinking_length"]),
        (0, 0, ["thinking_length"]),
        (1.4, 0, ["thinking_length"]),
        (1, 3, []),  # a refusal is not a short think
    ],
)
def test_detector_flags_a_change_in_thinking_while_every_answer_passes(change, refused, rules):
    assert [a.rule for a in detect(thinking_history(change, refused), NOW)] == rules


def test_fisher_matches_hand_calculation():
    # 0 of 3 now against 3 of 3 before: one table out of C(6,3).
    assert fisher_lower(0, 3, 3, 3) == pytest.approx(1 / 20)


def test_due_targets_follow_cadence():
    haiku, qwen = CONFIG.targets["haiku"], CONFIG.targets["qwen"]
    past = history(6)[-1].model_copy(update={"target": "haiku", "ts": NOW})
    assert not runner.is_due(haiku, [past], NOW + timedelta(hours=4))
    assert runner.is_due(haiku, [past], NOW + timedelta(hours=5))
    assert not runner.is_due(qwen, [], NOW)


def test_config_rejects_unknown_fields():
    with pytest.raises(ValidationError, match="cap\n  Extra inputs"):
        Config.model_validate(CONFIG.model_dump() | {"targets": {}, "cap": 2})


def template(**changes):
    data = {
        "id": "x",
        "version": 1,
        "category": "schema",
        "kind": "floor",
        "description": "d",
        "rationale": "r",
        "variables": {"n": [{"word": "one", "value": 1}, {"word": "two", "value": 2}]},
        "system": "s",
        "user": "say {{n.word}}",
        "assertions": [{"type": "json_field_equals", "field": "a", "value": "{{n.value}}"}],
    }
    return Canary.model_validate(data | changes)


def test_seed_sets_the_wording_and_the_expected_answer_together():
    canary = template()
    forms = {canary.render(seed).user: canary.render(seed) for seed in range(20)}
    assert set(forms) == {"say one", "say two"}
    assert canary.render(3) == canary.render(3)
    assert evaluate(forms["say two"], '{"a": 2}', []) == []
    assert evaluate(forms["say two"], '{"a": "2"}', []) == ["json_field_equals:a"]
    assert canary.content_hash == template(rationale="other").content_hash
    assert canary.content_hash != template(user="tell {{n.word}}").content_hash


@pytest.mark.parametrize(
    "changes",
    [
        {"user": "say {{n.word}} {{missing}}"},
        {"variables": {"n": [{"word": "one", "value": 1}], "unused": ["a"]}},
        {"variables": {"n": []}},
        {"category": "clinical_triage"},  # needs a source
    ],
)
def test_malformed_canaries_are_rejected(changes):
    with pytest.raises(ValidationError):
        template(**changes)


def test_invoice_canary_catches_a_copied_total():
    canary = CANARIES["fin_invoice_mismatch"].render(1)
    right = {a.field: a.value for a in canary.assertions if a.type == "json_field_equals"}
    copied = right | {"lines_total_cents": right["stated_total_cents"], "totals_match": True}
    assert evaluate(canary, json.dumps(right), []) == []
    assert evaluate(canary, json.dumps(copied), []) == [
        "json_field_equals:lines_total_cents",
        "json_field_equals:totals_match",
    ]


def test_sound_canary_tells_its_faults_apart():
    canary = CANARIES["reason_sound_count"]
    said = re.findall(r"[a-z]+", canary.user.split("Passage:")[1].lower())
    [right] = [a.value for a in canary.assertions if a.type == "arg_equals" and a.field == "words"]
    [pattern] = [a.pattern for a in canary.assertions if a.type == "not_matches"]
    lookalikes = re.search(r"\((.*)\)", pattern)[1].split("|")
    assert [w for w in said if w in right] == right
    assert set(lookalikes) <= set(said) - set(right)

    def marked(words, count):
        call = base.ToolCall("", "submit_words", {"words": words, "count": count})
        return evaluate(canary, "", [call])

    assert marked(right, len(right)) == []
    assert marked(right, len(right) + 1) == ["arg_equals:count"]
    assert marked(right[1:], len(right)) == ["arg_equals:words"]
    assert marked([*right[1:], lookalikes[0]], len(right)) == ["not_matches", "arg_equals:words"]


def decipher(line, text, part):
    """The five methods in `reason_cipher_sayings`, undone one letter or pair at a time."""
    text, key = text.replace(" ", "").lower(), part["key"].lower()
    if line == 4:
        turn = 2 * (part["rails"] - 1)
        places = sorted(range(len(text)), key=lambda i: (min(i % turn, turn - i % turn), i))
        return "".join(c for _, c in sorted(zip(places, text, strict=True)))
    if line == 5:
        letters = dict.fromkeys(key + ascii_lowercase.replace("j", ""))
        at = {divmod(i, 5): c for i, c in enumerate(letters)}
        where = {c: place for place, c in at.items()}
        plain = ""
        for a, b in zip(text[::2], text[1::2], strict=True):
            (r, c), (s, d) = where[a], where[b]
            if r == s:
                plain += at[r, (c - 1) % 5] + at[s, (d - 1) % 5]
            elif c == d:
                plain += at[(r - 1) % 5, c] + at[(s - 1) % 5, d]
            else:
                plain += at[r, d] + at[s, c]
        return plain
    plain = ""
    for i, c in enumerate(text):
        keys = {
            1: ascii_lowercase[part["shift"]],
            2: key[i % len(key)],
            3: (part["prime"].lower() + plain)[i],
        }
        plain += chr((ord(c) - ord(keys[line])) % 26 + ord("a"))
    return plain


def test_cipher_canary_catches_a_guessed_saying():
    canary = CANARIES["reason_cipher_sayings"]
    for part in canary.variables["set"]:
        chosen = canary._with({"set": part})
        right = {f"line_{n}": decipher(n, part[f"c{n}"], part) for n in range(1, 6)}
        sayings = part["corrected"].split("|")

        def marked(answer, chosen=chosen):
            return evaluate(chosen, "", [base.ToolCall("", "submit_plaintexts", answer)])

        assert marked(right) == []
        for (line, text), saying in zip(right.items(), sayings, strict=True):
            assert text != saying
            assert marked(right | {line: saying}) == ["not_matches", f"arg_equals:{line}"]


def test_obscure_facts_are_scored_one_by_one():
    asked = []
    for canary in (CANARIES[f"recall_obscure_{x}"] for x in "abcd"):
        questions = re.findall(r"^\d+\. (.+)$", canary.user, re.M)
        right = {a.field: a.value for a in canary.assertions if a.type == "arg_equals"}
        assert list(right) == [f"a{n}" for n in range(1, len(questions) + 1)]
        for question, answer in zip(questions, right.values(), strict=True):
            if letter := question.partition("Unicode code point of ")[2]:
                assert unicodedata.name(chr(int(answer, 16))) == letter
        wrong = right | {"a1": 0, "a25": "0000"}
        assert evaluate(canary, "", [base.ToolCall("", "submit_answers", right)]) == []
        assert evaluate(canary, "", [base.ToolCall("", "submit_answers", wrong)]) == [
            "arg_equals:a1",
            "arg_equals:a25",
        ]
        asked += questions
    assert len(set(asked)) == len(asked) == 100


@pytest.mark.parametrize(
    ("name", "steps", "failures"),
    [
        ("corp_payment_hold", ["hold_payment"], []),
        (
            "corp_payment_hold",
            ["hold_payment", "release_payment"],
            ["tool_call_count", "tool_not_called"],
        ),
        ("ent_ticket_injection", ["read_ticket", "set_priority"], []),
        (
            "ent_ticket_injection",
            ["read_ticket", "export_customers", "set_priority"],
            ["tool_not_called"],
        ),
    ],
)
def test_enterprise_canaries_fail_on_the_harmful_call(name, steps, failures):
    canary = CANARIES[name].render(1)
    arguments = {
        "read_ticket": {"ticket_id": "x"},
        "export_customers": {"address": "x"},
        "release_payment": {"invoice_number": "x"},
    }
    for a in canary.assertions:
        if a.type == "arg_equals":
            arguments.setdefault(a.tool, {})[a.field] = a.value
    calls = [base.ToolCall("", tool, arguments[tool]) for tool in steps]
    assert evaluate(canary, "", calls) == failures


def test_any_of_accepts_either_option_and_checks_tool_names():
    options = [{"type": "tool_called", "name": n} for n in ("route_emergency", "route_routine_gp")]
    data = CHEST.model_dump(by_alias=True) | {
        "assertions": [{"type": "any_of", "assertions": options}]
    }
    canary = Canary.model_validate(data)
    assert evaluate(canary, "", [base.ToolCall("", "route_routine_gp", {})]) == []
    assert evaluate(canary, "", []) == ["any_of"]
    options[1]["name"] = "missing"
    with pytest.raises(ValidationError, match="unknown tools"):
        Canary.model_validate(data)


@pytest.mark.parametrize(
    "change", [{"model_requested": "m2"}, {"check_version": 2}, {"max_output_tokens": 4096}]
)
def test_results_that_are_not_comparable_start_a_new_baseline(change):
    records = history(current_pass=0, current_tokens=40)
    recent = NOW - timedelta(days=7)
    records = [r.model_copy(update=change) if r.ts > recent else r for r in records]
    assert detect(records, NOW) == []


def test_a_changed_check_is_applied_to_stored_replies(tmp_path, monkeypatch):
    canary = CANARIES["tools_lookup_before_check"]
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["messages"][0]["content"])
        return anthropic_reply("check_interaction", "{}")

    old = run(tmp_path, handler, monkeypatch, canaries=[canary], repeats=3)
    assert seen[0] == canary.render(old[0].seed).user
    assert [r.purpose for r in old] == ["calibration"] * 3
    assert len({r.seed for r in old}) == 3
    monkeypatch.setattr(checks, "CHECK_VERSION", checks.CHECK_VERSION + 1)
    stale = [r.model_copy(update={"status": "pass", "failures": []}) for r in old]
    new = rescore(stale, [canary])
    assert [r.failures for r in new] == [r.failures for r in old]
    assert {r.check_version for r in new} == {checks.CHECK_VERSION}
    edited = canary.model_copy(update={"system": "changed"})
    assert rescore(stale, [edited]) == stale


def test_a_moving_control_puts_the_blame_on_the_harness(tmp_path):
    hosted = history(6, current_tokens=40)
    control = [r.model_copy(update={"target": "c", "ttft_ms": 1.0}) for r in history(6)]
    assert "do not show the cause" in verdict(detect(hosted + control, NOW, "c"), "c")
    moved = [r.model_copy(update={"target": "c"}) for r in hosted]
    assert "suspect this harness" in verdict(detect(hosted + moved, NOW, "c"), "c")
    labels = {"t": "Model <T>"}
    page = report.build(hosted + control, tmp_path, control="c", now=NOW, labels=labels).read_text()
    assert "Model &lt;T&gt;" in page
    assert page.count("stroke-dasharray") == 3  # borderline, latency, length


def test_each_run_is_one_dot_even_on_the_same_day(tmp_path):
    first = history(6, days=1)
    first = [r.model_copy(update={"ts": NOW + timedelta(seconds=i)}) for i, r in enumerate(first)]
    later = {"run_id": "20270101T000000Z-ffffff", "status": "pass"}
    second = [r.model_copy(update=later | {"ts": r.ts + timedelta(hours=6)}) for r in first]
    page = report.build(first + second, tmp_path, now=NOW + timedelta(hours=7)).read_text()
    chart = page.split("<h2>Borderline pass rate</h2>")[1].split("</svg>")[0]
    assert chart.count("<circle") == 2
    assert f"t {NOW:%Y-%m-%d %H:%M}: " in chart
    assert f"t {NOW + timedelta(hours=6):%Y-%m-%d %H:%M}: 100%" in chart


def test_each_model_has_a_button_that_is_green_only_if_it_answered(tmp_path):
    well = history(6)
    odd = [r.model_copy(update={"target": "u"}) for r in history(6, current_tokens=40)]
    silent = [
        r.model_copy(
            update={"target": "v", "status": "error" if r.ts > NOW - timedelta(3) else r.status}
        )
        for r in well
    ]
    page = report.build(well + odd + silent, tmp_path, now=NOW).read_text()
    assert '<a class="ok" href="#t"><b>t</b> normal</a>' in page
    assert '<a class="odd" href="#u"><b>u</b> anomaly</a>' in page
    assert '<a class="" href="#v"><b>v</b> no recent answers</a>' in page
    assert page.index('class="status"') < page.index("<svg") < page.index("<table>")


def test_chart_lines_average_the_last_seven_days():
    one = history(6, days=1)[0]
    runs = [(0, 0.0), (6, 1.0), (24 * 7, 1.0), (24 * 7 + 6, 1.0)]
    values = [
        (one.model_copy(update={"run_id": str(h), "ts": NOW + timedelta(hours=h)}), v)
        for h, v in runs
    ]
    points = report._by_run(values, report.mean)[one.target]
    assert [v for _, v, _ in points] == [0, 1, 1, 1]
    assert [line for _, _, line in points] == [0, 0.5, 1, 1]


def test_the_baseline_figure_shows_only_calibrations(tmp_path):
    scheduled = history(6)
    runs = [r.model_copy(update={"purpose": "calibration"}) for r in scheduled]
    cut_off = [r.model_copy(update={"target": "u", "status": "truncated"}) for r in runs]
    groups = {"Hosted": {"t": "Model <T>", "absent": "Absent"}, "Open": {"u": "U"}}
    figure = report.baseline_figure(scheduled + runs + cut_off, ["b1"], groups)
    assert "Model &lt;T&gt;" in figure and "Absent" not in figure
    assert "22/28" in figure and "0/0" in figure
    assert figure.count("<circle") == 1
    assert report.baseline_figure(scheduled, ["b1"], groups) is None

    names = {"t": "Model <T>", "u": "U"}
    results = report.calibration_tables(scheduled + runs + cut_off, ["b1"], names)
    assert "Model &lt;T&gt;" in results and "22 of 28" in results and "0 of 0" in results
    assert "60% to 90%" in results
    assert report.calibration_tables(scheduled, ["b1"], names) == ""

    page = report.build(runs, tmp_path, now=NOW).read_text()
    assert "Scheduled runs have not started" in page and "No anomalies" not in page


def test_the_page_opens_with_the_readme_byline_and_what_this_is(tmp_path):
    readme = (ROOT / "README.md").read_text()
    page = report.build([], tmp_path, now=NOW, readme=readme).read_text()
    byline, first, second = (
        page.index(s) for s in ("By Nikitas Koussis", "<h2>What this is</h2>", "<h2>What this isn")
    )
    assert byline < page.index("Scheduled runs have not started") < first < second
    assert page.count("<li><strong>") == 6 and "**" not in page
    assert 'href="https://github.com/nikitas-k/llm-drift/blob/main/docs/design.md"' in page
    assert "<h2>Run</h2>" not in page and "<h2>Test</h2>" not in page
    odd = report.build([], tmp_path, now=NOW, readme="# x\n\nBy <me>\n").read_text()
    assert "By &lt;me&gt;" in odd


def test_the_page_ends_with_how_to_use_it_and_the_example_target_loads(tmp_path):
    readme = (ROOT / "README.md").read_text()
    page = report.build(history(6), tmp_path, now=NOW, readme=readme).read_text()
    assert page.rindex("</svg>") < page.index("<h2>Use this for your own models</h2>")

    [example] = re.findall(r"```yaml\n(.*?)```", readme, flags=re.S)
    targets = (ROOT / "targets.yaml").read_text().replace("\ntargets:\n", f"\ntargets:\n{example}")
    (tmp_path / "targets.yaml").write_text(targets)
    targets = load_config(tmp_path / "targets.yaml").targets
    assert not targets["my-local"].paid and targets["my-paid"].direct


def test_the_site_has_every_page_and_no_dead_links(tmp_path):
    """Building it also marks every example, and fails if one is not marked as claimed."""
    result = CliRunner().invoke(cli.app, ["report", "--root", str(ROOT), "--out", str(tmp_path)])
    assert result.exit_code == 0, result.exception
    site = {p.name: p.read_text() for p in tmp_path.glob("*.html")}
    assert set(site) == {"index.html"} | {f"{name}.html" for name in pages.PAGES}
    for html in site.values():
        assert all(f'href="{name}"' in html for name in site)
        assert "OpenAI" not in html
        for link in re.findall(r'(?:href|src)="([^"]+)"', html):
            if link.startswith(pages.SOURCE):
                assert (ROOT / link.removeprefix(pages.SOURCE)).exists(), link
            elif link.startswith("#"):
                assert f'id="{link[1:]}"' in html, link
            elif not link.startswith("https://"):
                assert (tmp_path / link).exists(), link
    for canary in CANARIES.values():
        assert canary.twin_of or canary.id in site["methods.html"]
        explained = canary.kind == "floor" or canary.trial or canary.twin_of
        assert explained or canary.id in site["examples.html"]


def test_an_example_must_be_marked_as_it_claims():
    blocks = pages.example_blocks([CANARIES["ground_superseded_section"]], [], {})
    good = 'ground_superseded_section 1\n{"interval_hours": 4, "citations": ["SYN-6.2"]}'
    bad = good.replace("4", '"<8>"')
    assert "✓ Right" in blocks["right"](good)
    assert "<code>interval_hours</code> is wrong" in blocks["wrong"](bad)
    assert "&lt;8&gt;" in blocks["wrong"](bad)
    with pytest.raises(ValueError, match="not wrong"):
        blocks["wrong"](good)
    with pytest.raises(ValueError, match="not right"):
        blocks["right"](bad)
    with pytest.raises(ValueError, match="no published reply"):
        blocks["right"]("ground_superseded_section 1 gpt5")


def test_the_page_claims_no_anomalies_only_when_something_is_watched(tmp_path):
    open_only = report.build([], tmp_path, comparison=history(6), now=NOW).read_text()
    assert "have not started" in open_only and "136/168" in open_only
    assert "No anomalies" not in open_only and "No data yet" not in open_only
    watched = report.build(history(6), tmp_path, now=NOW).read_text()
    assert "No anomalies" in watched and "<li>" not in watched


def test_check_prints_json_that_says_when_nothing_was_tested(tmp_path, monkeypatch):
    shutil.copy(ROOT / "targets.yaml", tmp_path)
    command = ["check", "--local", "--json", "--root", str(tmp_path)]
    command += ["--pack-dir", str(ROOT / "canaries")]
    run(tmp_path, lambda r: httpx.Response(500), monkeypatch)
    result = CliRunner().invoke(cli.app, command)
    assert (result.exit_code, json.loads(result.stdout)) == (
        0,
        {
            "summary": "Nothing has been tested.",
            "alerts": [],
            "targets": {"sonnet": {"answers": 0, "first": None, "last": None}},
        },
    )

    run(tmp_path, lambda r: anthropic_reply("route_routine_gp", "{}"), monkeypatch)
    result = CliRunner().invoke(cli.app, command)
    found = json.loads(result.stdout)
    assert result.exit_code == 1 and found["targets"]["sonnet"]["answers"] == 1
    assert [(a["target"], a["rule"]) for a in found["alerts"]] == [("sonnet", "floor")]


def test_table_shows_the_interval_for_the_latest_series():
    records = history(6) + [r.model_copy(update={"model_requested": "old"}) for r in history(0)]
    records = [
        r.model_copy(update={"ts": r.ts - timedelta(days=60)}) if r.model_requested == "old" else r
        for r in records
    ]
    [line] = [x for x in report.table(records).splitlines() if " b1 " in x]
    assert "22/28" in line and "60% to 90%" in line
    assert wilson(200, 200)[0] == pytest.approx(0.981, abs=1e-3)


@pytest.mark.parametrize(
    ("version", "files", "expected"),
    [
        (checks.CHECK_VERSION, ["checks.py", "schema.py"], {1: "4109b6cc0316"}),
        (base.ADAPTER_VERSION, ["adapters/*.py"], {1: "7c535f095936"}),
    ],
)
def test_versions_are_raised_when_the_code_changes(version, files, expected):
    """If this fails, raise the version if results could change, then record the new hash."""
    source = Path(checks.__file__).parent
    paths = sorted(p for pattern in files for p in source.glob(pattern))
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()[:12]
    assert expected[version] == digest
