"""Strands model construction for OpenRouter and Bedrock Mantle."""

from strands.models.openai import OpenAIModel

from .config import ModelSettings


def create_model(settings: ModelSettings) -> OpenAIModel:
    """Create the common OpenAI-compatible Chat Completions model client."""
    params = {"max_tokens": 1024}
    if settings.provider == "openrouter":
        # DeepSeek's reasoning blocks cannot be replayed by the Strands
        # Chat Completions adapter on the next tool turn. OpenRouter supports
        # the standard effort setting; disabling it avoids dropped-block noise.
        params["reasoning_effort"] = "none"
    return OpenAIModel(
        model_id=settings.model_id,
        client_args={
            "api_key": settings.api_key,
            "base_url": settings.base_url,
            "timeout": settings.timeout_seconds,
            "max_retries": settings.max_retries,
        },
        # Avoid reserving the model's full context as output capacity.
        params=params,
    )
