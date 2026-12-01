"""Small opt-in live check of configured provider and Strands tool use."""

from __future__ import annotations

import argparse
import sys

from strands import Agent, tool

from .config import ConfigurationError, load_settings
from .models import create_model


@tool
def echo_for_smoke(text: str) -> str:
    """Return the provided phrase unchanged to verify tool round trips."""
    return f"SMOKE_TOOL_RESULT:{text}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phrase", default="lab-compliance-agent-smoke", help="non-sensitive smoke phrase"
    )
    args = parser.parse_args()

    try:
        settings = load_settings()
        agent = Agent(
            model=create_model(settings),
            tools=[echo_for_smoke],
            system_prompt=(
                "This is a connectivity check. You must call echo_for_smoke exactly once "
                "with the phrase supplied by the user, then report the returned result."
            ),
            callback_handler=None,
        )
        result = agent(f"Call echo_for_smoke with this exact phrase: {args.phrase}")
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # provider failures differ by endpoint
        http_status = getattr(exc, "status_code", None)
        status_summary = f", http_status={http_status}" if http_status is not None else ""
        print(
            "Model smoke failed (authentication, route, model ID, or tool-call compatibility). "
            f"Provider={settings.provider}, model={settings.model_id}, "
            f"error_type={type(exc).__name__}{status_summary}.",
            file=sys.stderr,
        )
        return 1

    if f"SMOKE_TOOL_RESULT:{args.phrase}" not in str(result):
        print(
            "Model responded without the expected tool result; tool calling may be unsupported.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Smoke passed: provider={settings.provider}, model={settings.model_id}, "
        "tool_round_trip=ok"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
