"""Claude, through OpenRouter's copy of the Anthropic Messages API."""

import re

from .base import Adapter, ToolCall, parse_arguments, stream_error

INPUT_COUNTS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def read_input(usage, done):
    """Input counts can come at the start, the end or both. Zero means none were reported."""
    total = sum(usage.get(k) or 0 for k in INPUT_COUNTS)
    if total:
        seen = done.input_tokens
        done.input_tokens = total if seen is None else max(total, seen)
    if usage.get("cache_read_input_tokens") is not None:
        done.cached_tokens = usage["cache_read_input_tokens"]


class Anthropic(Adapter):
    provider = "anthropic"

    def request(self, canary, history, max_tokens):
        headers, routing = self.routing()
        body = {
            **routing,
            "model": self.target.model,
            "max_tokens": max_tokens,
            "system": canary.system,
            "messages": history,
            "stream": True,
        }
        if canary.tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in canary.tools
            ]
        return "/messages", headers, body

    def consume(self, events, done, mark_first_token):
        blocks: dict[int, dict] = {}
        partial: dict[int, str] = {}
        finished = False
        for event in events:
            if event is None:
                continue
            match event["type"]:
                case "message_start":
                    message = event["message"]
                    done.model_served = message.get("model")
                    done.served_by = message.get("provider")
                    read_input(message.get("usage") or {}, done)
                case "content_block_start":
                    blocks[event["index"]] = dict(event["content_block"])
                case "content_block_delta":
                    mark_first_token()
                    block, delta = blocks[event["index"]], event["delta"]
                    match delta["type"]:
                        case "text_delta":
                            block["text"] = block.get("text", "") + delta["text"]
                        case "thinking_delta":
                            block["thinking"] = block.get("thinking", "") + delta["thinking"]
                        case "signature_delta":
                            block["signature"] = block.get("signature", "") + delta["signature"]
                        case "input_json_delta":
                            index = event["index"]
                            partial[index] = partial.get(index, "") + delta["partial_json"]
                case "message_delta":
                    done.stop_reason = event["delta"].get("stop_reason")
                    why = event["delta"].get("stop_details")
                    category = why.get("category") if isinstance(why, dict) else None
                    if isinstance(category, str) and re.fullmatch(r"[a-z_]{1,40}", category):
                        done.refusal_category = category
                    usage = event.get("usage") or {}
                    read_input(usage, done)
                    done.output_tokens = usage.get("output_tokens")
                    done.cost_usd = float(usage.get("cost") or 0)
                    details = usage.get("output_tokens_details") or {}
                    done.reasoning_tokens = details.get("thinking_tokens")
                case "message_stop":
                    self.read_routing(event.get("openrouter_metadata"), done)
                    finished = True
                case "error":
                    self.read_routing(event.get("openrouter_metadata"), done)
                    error = event.get("error") or {}
                    raise stream_error(error.get("error_type") or error.get("type"))
        for index, block in sorted(blocks.items()):
            if block["type"] == "text":
                done.text += block.get("text", "")
            elif block["type"] == "tool_use":
                block["input"] = parse_arguments(partial.get(index, ""))
                done.tool_calls.append(ToolCall(block["id"], block["name"], block["input"]))
            done.turn.append(block)
        done.refused = done.stop_reason == "refusal"
        done.truncated = done.stop_reason in ("max_tokens", "model_context_window_exceeded")
        return finished

    def extend(self, history, done, results):
        replies = [
            {"type": "tool_result", "tool_use_id": c.id, "content": results.get(c.name, "ok")}
            for c in done.tool_calls
        ]
        return [
            *history,
            {"role": "assistant", "content": done.turn},
            {"role": "user", "content": replies},
        ]
