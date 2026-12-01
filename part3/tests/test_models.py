import asyncio
import json

import httpx
from openai import AsyncOpenAI
from strands import Agent, tool
from strands.models.openai import OpenAIModel

from lab_compliance_agent.config import ModelSettings
from lab_compliance_agent.models import create_model


def test_model_factory_wires_id_url_key_timeout_and_retry_limit():
    settings = ModelSettings(
        provider="openrouter",
        model_id="vendor/model-with-tools",
        api_key="fake-test-key",
        base_url="https://openrouter.ai/api/v1",
        timeout_seconds=12.5,
        max_retries=1,
    )
    model = create_model(settings)
    assert isinstance(model, OpenAIModel)
    assert model.get_config()["model_id"] == settings.model_id
    assert model.get_config()["params"] == {
        "max_tokens": 1024,
        "reasoning_effort": "none",
    }
    assert model.client_args == {
        "api_key": "fake-test-key",
        "base_url": settings.base_url,
        "timeout": 12.5,
        "max_retries": 1,
    }


def test_strands_openai_adapter_completes_tool_call_and_result_round_trip():
    requests = []

    def stream_response(chunks):
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        return httpx.Response(200, text=body + "data: [DONE]\n\n")

    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            response = stream_response(
                [
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "vendor/model-with-tools",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_echo",
                                            "type": "function",
                                            "function": {
                                                "name": "echo_for_test",
                                                "arguments": '{"text":"round-trip"}',
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": None,
                            },
                            {
                                "id": "chatcmpl-test",
                                "object": "chat.completion.chunk",
                                "created": 1,
                                "model": "vendor/model-with-tools",
                                "choices": [
                                    {"index": 0, "delta": {}, "finish_reason": "tool_calls"}
                                ],
                            },
                        ]
                    }
                ]
            )
            return response

        assert any(message.get("role") == "tool" for message in payload["messages"])
        return stream_response(
            [
                {
                    "id": "chatcmpl-test-2",
                    "object": "chat.completion.chunk",
                    "created": 2,
                    "model": "vendor/model-with-tools",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "Tool result received: RESULT:round-trip"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "chatcmpl-test-2",
                    "object": "chat.completion.chunk",
                    "created": 2,
                    "model": "vendor/model-with-tools",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                },
            ]
        )

    client = AsyncOpenAI(
        api_key="offline-test-key",
        base_url="https://mock-provider.invalid/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    @tool
    def echo_for_test(text: str) -> str:
        """Return a deterministic tool result."""
        return f"RESULT:{text}"

    try:
        model = OpenAIModel(client=client, model_id="vendor/model-with-tools")
        agent = Agent(model=model, tools=[echo_for_test], callback_handler=None)
        result = agent("Use echo_for_test with the text round-trip")
        assert "RESULT:round-trip" in str(result)
        assert len(requests) == 2
        assert requests[0]["tools"][0]["function"]["name"] == "echo_for_test"
    finally:
        asyncio.run(client.close())
