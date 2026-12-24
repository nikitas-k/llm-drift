"""Chat Completions, as served locally by Ollama, vLLM and llama.cpp, and by paid services."""

import json

from .base import Adapter, ProviderError, ToolCall, parse_arguments


class OpenAICompat(Adapter):
    def start(self, canary):
        return [
            {"role": "system", "content": canary.system},
            {"role": "user", "content": canary.user},
        ]

    def request(self, canary, history, max_tokens):
        body = {
            "model": self.target.model,
            "messages": history,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if canary.tools:
            body["tools"] = [{"type": "function", "function": t.model_dump()} for t in canary.tools]
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return "/chat/completions", headers, body

    def consume(self, events, done, mark_first_token):
        calls: dict[int, dict] = {}
        finished = False
        for event in events:
            if event is None:
                continue
            if "error" in event:
                raise ProviderError("error", "stream_error", billable=True)
            done.model_served = event.get("model") or done.model_served
            done.system_fingerprint = event.get("system_fingerprint") or done.system_fingerprint
            if usage := event.get("usage"):
                done.input_tokens = usage.get("prompt_tokens")
                done.output_tokens = usage.get("completion_tokens")
                if self.target.paid and done.input_tokens and done.output_tokens is not None:
                    # Some services bill for reasoning but only count it in the total.
                    rest = (usage.get("total_tokens") or 0) - done.input_tokens
                    done.output_tokens = max(done.output_tokens, rest)
                details = usage.get("prompt_tokens_details") or {}
                done.cached_tokens = details.get("cached_tokens")
            for choice in event.get("choices", []):
                delta = choice.get("delta", {})
                if any(
                    delta.get(k)
                    for k in ("content", "reasoning", "reasoning_content", "tool_calls")
                ):
                    mark_first_token()
                done.text += delta.get("content") or ""
                for i, part in enumerate(delta.get("tool_calls") or []):
                    index = part.get("index", i)
                    call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.get("id") or call["id"]
                    call["name"] += part.get("function", {}).get("name") or ""
                    call["arguments"] += part.get("function", {}).get("arguments") or ""
                if choice.get("finish_reason"):
                    done.stop_reason = choice["finish_reason"]
                    finished = True
        for _, c in sorted(calls.items()):
            done.tool_calls.append(ToolCall(c["id"], c["name"], parse_arguments(c["arguments"])))
        if self.target.paid and not (done.input_tokens and done.output_tokens):
            done.input_tokens = done.output_tokens = None  # Unknown, so charged at worst case.
        done.truncated = done.stop_reason == "length"
        done.refused = done.stop_reason == "content_filter"
        return finished

    def extend(self, history, done, results):
        assistant = {
            "role": "assistant",
            "content": done.text,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {
                        "name": c.name,
                        "arguments": c.arguments
                        if isinstance(c.arguments, str)
                        else json.dumps(c.arguments),
                    },
                }
                for c in done.tool_calls
            ],
        }
        replies = [
            {"role": "tool", "tool_call_id": c.id, "content": results.get(c.name, "ok")}
            for c in done.tool_calls
        ]
        return [*history, assistant, *replies]
