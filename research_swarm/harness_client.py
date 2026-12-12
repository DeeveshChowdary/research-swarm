"""Adapt a pinned gateway response to the upstream OpenHarness client protocol."""

import asyncio
import json
from collections.abc import AsyncIterator

from openharness.api.client import ApiMessageCompleteEvent, ApiMessageRequest, ApiStreamEvent, ApiTextDeltaEvent
from openharness.api.errors import RateLimitFailure, RequestFailure
from openharness.api.openai_client import _convert_messages_to_openai, _convert_tools_to_openai, _token_limit_param_for_model
from openharness.api.usage import UsageSnapshot
from openharness.engine.messages import ConversationMessage, TextBlock, ToolUseBlock

from .gateways import adapter
from .model import SwarmError, Unavailable, canonical


class PinnedClient:
    """A model turn either verifies its identity or fails before invoking a tool."""

    def __init__(self, gateway: dict, target: dict, token: str, audit, request_budget: int):
        self.gateway = adapter(gateway, token=token)
        self.target = target
        self.audit = audit
        self.unavailable = False
        self.failed = False
        self.remaining = request_budget

    async def close(self) -> None:
        pass

    async def stream_message(self, request: ApiMessageRequest) -> AsyncIterator[ApiStreamEvent]:
        body = {
            "messages": _convert_messages_to_openai(request.messages, request.system_prompt),
            "tools": _convert_tools_to_openai(request.tools),
            **_token_limit_param_for_model(self.target["model"], request.max_tokens),
        }
        try:
            if self.remaining <= 0:
                raise SwarmError("Reserved gateway request quota exhausted")
            limit = self.target.get("context_limit")
            if limit and len(canonical(body).encode()) // 3 + request.max_tokens > limit:
                raise SwarmError("Estimated request exceeds the model context limit")
            self.remaining -= 1
            response = await asyncio.to_thread(self.gateway.chat, self.target, body, self.audit)
            choice = response["choices"][0]
            message = choice["message"]
            content = []
            if isinstance(message.get("content"), str) and message["content"]:
                text = message["content"]
                yield ApiTextDeltaEvent(text=text)
                content.append(TextBlock(text=text))
            for call in message.get("tool_calls") or []:
                function = call["function"]
                content.append(ToolUseBlock(
                    id=call["id"], name=function["name"], input=json.loads(function["arguments"]),
                ))
            usage = response.get("usage") or {}
            yield ApiMessageCompleteEvent(
                message=ConversationMessage(role="assistant", content=content),
                usage=UsageSnapshot(input_tokens=usage.get("prompt_tokens") or 0,
                                    output_tokens=usage.get("completion_tokens") or 0),
                stop_reason=choice.get("finish_reason"),
            )
        except Unavailable as exc:
            self.unavailable = True
            raise RateLimitFailure(str(exc)) from exc
        except (SwarmError, KeyError, TypeError, ValueError) as exc:
            self.failed = True
            reason = str(exc) if isinstance(exc, SwarmError) else "Gateway completion had an invalid shape"
            raise RequestFailure(reason) from exc
