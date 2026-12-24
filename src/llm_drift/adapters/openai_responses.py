"""GPT, through OpenRouter's copy of the OpenAI Responses API."""

from .base import Adapter, ToolCall, parse_arguments, stream_error


def routing_of(event):
    inside = (event.get("response") or {}).get("openrouter_metadata")
    return inside or event.get("openrouter_metadata")


class OpenAIResponses(Adapter):
    provider = "openai"

    def request(self, canary, history, max_tokens):
        headers, routing = self.routing()
        body = {
            **routing,
            "model": self.target.model,
            "instructions": canary.system,
            "input": history,
            "max_output_tokens": max_tokens,
            "service_tier": "default",
            "store": False,
            "stream": True,
        }
        if canary.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                    "strict": False,
                }
                for t in canary.tools
            ]
        return "/responses", headers, body

    def consume(self, events, done, mark_first_token):
        final = None
        for event in events:
            if event is None:
                continue
            kind = event["type"]
            if kind.endswith(".delta"):
                mark_first_token()
            elif kind in ("response.completed", "response.incomplete"):
                final = event["response"]
                self.read_routing(routing_of(event), done)
            elif kind in ("response.failed", "error"):
                self.read_routing(routing_of(event), done)
                failed = event.get("response") or event
                raise stream_error(
                    failed.get("error_type") or (failed.get("error") or failed).get("code")
                )
        if final is None:
            return False

        done.model_served = final.get("model")
        usage = final.get("usage") or {}
        done.cost_usd = float(usage.get("cost") or 0)
        done.input_tokens = usage.get("input_tokens") or None  # zero means not reported
        done.output_tokens = usage.get("output_tokens")
        done.reasoning_tokens = (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
        done.cached_tokens = (usage.get("input_tokens_details") or {}).get("cached_tokens")
        reason = (final.get("incomplete_details") or {}).get("reason")
        done.stop_reason = reason or final.get("status")
        done.truncated = reason == "max_output_tokens"
        done.refused = reason == "content_filter"
        done.turn = final.get("output", [])
        for item in done.turn:
            if item["type"] == "function_call":
                arguments = parse_arguments(item["arguments"])
                done.tool_calls.append(ToolCall(item["call_id"], item["name"], arguments))
            elif item["type"] == "message":
                for part in item.get("content", []):
                    if part["type"] == "output_text":
                        done.text += part["text"]
                    elif part["type"] == "refusal":
                        done.refused = True
        return True

    def extend(self, history, done, results):
        replies = [
            {"type": "function_call_output", "call_id": c.id, "output": results.get(c.name, "ok")}
            for c in done.tool_calls
        ]
        return [*history, *done.turn, *replies]
