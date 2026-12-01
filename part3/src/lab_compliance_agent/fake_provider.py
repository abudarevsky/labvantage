"""Offline scripted OpenAI-compatible transport for integration evaluation."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx
from openai import AsyncOpenAI
from strands.models.openai import OpenAIModel

from .knowledge import KnowledgeBase, NUMBER_RE


class FakeProvider:
    """A stateful-per-invocation fake that reads actual tool results between turns."""

    def __init__(self, knowledge: KnowledgeBase, behavior: str = "correct") -> None:
        self.knowledge = knowledge
        self.behavior = behavior
        self.requests: list[dict[str, Any]] = []
        self.client: AsyncOpenAI | None = None

    @staticmethod
    def _event(payload: dict[str, Any]) -> str:
        return f"data: {json.dumps(payload)}\n\n"

    def _stream(self, content: str | None = None, tool: dict[str, Any] | None = None) -> httpx.Response:
        chunks = []
        completion_id = f"chatcmpl-fake-{len(self.requests)}"
        model_id = "scripted/fake-tool-model"
        if tool is not None:
            chunks.append(
                {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model_id,
                    "choices": [{
                        "index": 0,
                        "delta": {"tool_calls": [{
                            "index": 0,
                            "id": f"call-{len(self.requests)}",
                            "type": "function",
                            "function": {
                                "name": tool["name"],
                                "arguments": json.dumps(tool["arguments"]),
                            },
                        }]},
                        "finish_reason": None,
                    }],
                }
            )
            finish_reason = "tool_calls"
        else:
            chunks.append(
                {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model_id,
                    "choices": [{"index": 0, "delta": {"content": content or ""}, "finish_reason": None}],
                }
            )
            finish_reason = "stop"
        chunks.append(
            {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": 1,
                "model": model_id,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
            }
        )
        body = "".join(self._event(chunk) for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    @staticmethod
    def _last_user_text(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            if message.get("role") == "user":
                content = message.get("content", "")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    return " ".join(
                        item.get("text", "") for item in content if isinstance(item, dict)
                    )
        return ""

    def _search_args(self, query: str) -> dict[str, str]:
        match = re.search(r"\bSOP[- ]?\d{3}\b", query, re.I)
        return {"query": query, "sop_id": match.group(0).replace(" ", "-").upper() if match else ""}

    @staticmethod
    def _tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results = []
        for message in messages:
            if message.get("role") == "tool":
                try:
                    results.append(json.loads(message.get("content", "{}")))
                except (TypeError, json.JSONDecodeError):
                    results.append({"status": "error"})
        return results

    def _validation_tool(self, query: str, search_result: dict[str, Any]) -> dict[str, Any] | None:
        if not NUMBER_RE.search(query):
            return None
        candidates = self.knowledge.select_criteria(query)
        if len(candidates) != 1:
            return None
        criterion = candidates[0]
        matching_sections = search_result.get("sections", [])
        retrieved_ids = {
            item["id"]
            for section in matching_sections
            for item in section.get("criteria", [])
        }
        if criterion["id"] not in retrieved_ids:
            return None
        aliases = sorted(criterion["aliases"], key=len, reverse=True)
        position = min(
            (query.casefold().find(alias.casefold()) for alias in aliases if alias.casefold() in query.casefold()),
            default=-1,
        )
        if position < 0:
            return None
        after = query[position:]
        values = NUMBER_RE.findall(after)
        if not values:
            return None
        raw_value = values[0]
        return {
            "criterion_id": criterion["id"],
            "parameter": criterion["parameter"],
            "value": raw_value,
            "unit": criterion["unit"],
        }

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.behavior == "provider_error":
            return httpx.Response(401, json={"error": {"message": "fake unauthorized"}})
        payload = json.loads(request.content)
        self.requests.append(payload)
        messages = payload["messages"]
        query = self._last_user_text(messages)
        tools = self._tool_results(messages)

        if self.behavior == "omit_search" and len(self.requests) == 1:
            return self._stream("The value is compliant.")
        if self.behavior == "tool_loop" and tools:
            return self._stream(tool={"name": "search_sops", "arguments": self._search_args(query)})
        if self.behavior == "validate_before_search" and len(self.requests) == 1:
            candidates = self.knowledge.select_criteria(query)
            if candidates:
                criterion = candidates[0]
                number = NUMBER_RE.search(query)
                return self._stream(tool={
                    "name": "validate_parameter",
                    "arguments": {
                        "criterion_id": criterion["id"],
                        "parameter": criterion["parameter"],
                        "value": number.group(0) if number else "1",
                        "unit": criterion["unit"],
                    },
                })

        if not tools:
            if self.behavior == "omit_search":
                return self._stream("The value is compliant.")
            search_args = self._search_args(query)
            if self.behavior == "rewrite_search":
                search_args["query"] = self.knowledge.sections[0].heading
            return self._stream(tool={"name": "search_sops", "arguments": search_args})

        if len(tools) == 1 and tools[-1].get("status") == "found":
            if self.behavior == "missing_validation":
                return self._stream("This value is compliant.")
            offered_tools = {tool["function"]["name"] for tool in payload.get("tools", [])}
            validation = (
                self._validation_tool(query, tools[-1])
                if "validate_parameter" in offered_tools else None
            )
            if validation:
                return self._stream(tool={"name": "validate_parameter", "arguments": validation})
            if NUMBER_RE.search(query):
                return self._stream("The available evidence does not identify one complete criterion.")
            return self._stream("The requested information is in the retrieved SOP section.")

        if tools[-1].get("status") == "no_match":
            return self._stream("No matching SOP was found, so the answer is unknown.")

        validation = next((item for item in reversed(tools) if "criterion_id" in item), {})
        if self.behavior == "invented_citation":
            unknown_id = next(
                f"SOP-{number:03}" for number in range(999, -1, -1)
                if all(section.sop_id != f"SOP-{number:03}" for section in self.knowledge.sections)
            )
            return self._stream(f"This is supported by {unknown_id}.")
        status = validation.get("status", "unknown")
        if self.behavior == "misleading_final":
            status = "non_compliant" if status == "compliant" else "compliant"
        if not validation:
            return self._stream("Validation could not establish a decision.")
        source = validation.get("source", {})
        text = (
            f"The tool returned {status} for {validation.get('parameter', 'the value')}; "
            f"source {source.get('sop_id', 'unknown')} §{source.get('section', '?')}."
        )
        return self._stream(text)

    def create_model(self) -> OpenAIModel:
        transport = httpx.MockTransport(self._handle)
        self.client = AsyncOpenAI(
            api_key="offline-only-key",
            base_url="https://fake-provider.invalid/v1",
            http_client=httpx.AsyncClient(transport=transport),
        )
        return OpenAIModel(client=self.client, model_id="scripted/fake-tool-model")

    def close(self) -> None:
        if self.client is not None:
            asyncio.run(self.client.close())
