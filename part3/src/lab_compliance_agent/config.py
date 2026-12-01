"""Validated, secret-safe configuration for remote model access."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TENANT = "demo"
PROVIDER_API_KEY_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "bedrock_mantle": "MantleApiKey",
}


class ConfigurationError(ValueError):
    """Configuration error that never includes secret values."""


def validate_tenant_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value):
        raise ConfigurationError("Invalid tenant identifier.")
    return value


def load_tenant_id() -> str:
    """Resolve the trusted process tenant independently of model credentials."""
    value = os.environ.get("LAB_COMPLIANCE_TENANT")
    if value is None:
        value = dotenv_values(PROJECT_ROOT / ".env").get("LAB_COMPLIANCE_TENANT", DEFAULT_TENANT)
    return validate_tenant_id(value)


@dataclass(frozen=True, slots=True)
class ModelSettings:
    provider: str
    model_id: str
    api_key: str
    base_url: str
    timeout_seconds: float = 30.0
    max_retries: int = 2

    def __repr__(self) -> str:
        return (
            "ModelSettings(provider={!r}, model_id={!r}, api_key=<redacted>, "
            "base_url={!r}, timeout_seconds={!r}, max_retries={!r})"
        ).format(
            self.provider,
            self.model_id,
            self.base_url,
            self.timeout_seconds,
            self.max_retries,
        )


def _positive_float(raw: str | None, name: str, default: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be a positive number") from None
    if value <= 0 or value == float("inf") or value != value:
        raise ConfigurationError(f"{name} must be a positive number")
    return value


def _nonnegative_int(raw: str | None, name: str, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be an integer from 0 to 5") from None
    if not 0 <= value <= 5:
        raise ConfigurationError(f"{name} must be an integer from 0 to 5")
    return value


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    dotenv_path: str | Path | None = None,
) -> ModelSettings:
    """Load settings; process environment values take precedence over .env."""
    if environ is None:
        # Resolve the project-root file explicitly so invocation from another
        # working directory still uses the same local configuration.
        load_dotenv(dotenv_path=dotenv_path or PROJECT_ROOT / ".env", override=False)
        values: Mapping[str, str] = os.environ
    else:
        values = environ

    provider = values.get("MODEL_PROVIDER", "").strip().lower()
    if provider not in {"openrouter", "bedrock_mantle"}:
        raise ConfigurationError(
            "MODEL_PROVIDER must be set to openrouter or bedrock_mantle"
        )

    model_id = values.get("MODEL_ID", "").strip()
    if not model_id:
        raise ConfigurationError("MODEL_ID is required")
    provider_key_name = PROVIDER_API_KEY_ENV[provider]
    api_key = values.get(provider_key_name, "").strip()
    # Keep the generic name as a migration fallback; provider-specific names win.
    api_key = api_key or values.get("MODEL_API_KEY", "").strip()
    if not api_key:
        raise ConfigurationError(f"{provider_key_name} is required")

    base_url = values.get("MODEL_BASE_URL", "").strip()
    if provider == "openrouter":
        base_url = base_url or OPENROUTER_BASE_URL
    elif not base_url:
        region = values.get("AWS_REGION", "").strip()
        if not region:
            raise ConfigurationError(
                "MODEL_BASE_URL or AWS_REGION is required for bedrock_mantle"
            )
        base_url = f"https://bedrock-mantle.{region}.api.aws/v1"

    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigurationError("MODEL_BASE_URL must be a valid HTTPS URL")

    return ModelSettings(
        provider=provider,
        model_id=model_id,
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        timeout_seconds=_positive_float(
            values.get("MODEL_TIMEOUT_SECONDS"), "MODEL_TIMEOUT_SECONDS", 30.0
        ),
        max_retries=_nonnegative_int(
            values.get("MODEL_MAX_RETRIES"), "MODEL_MAX_RETRIES", 2
        ),
    )
