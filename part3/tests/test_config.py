import pytest

from lab_compliance_agent.config import (
    OPENROUTER_BASE_URL,
    ConfigurationError,
    load_settings,
)


def test_openrouter_defaults_and_provider_specific_key():
    settings = load_settings(
        {
            "MODEL_PROVIDER": "openrouter",
            "MODEL_ID": "vendor/model-with-tools",
            "OPENROUTER_API_KEY": "secret-value",
        }
    )
    assert settings.base_url == OPENROUTER_BASE_URL
    assert settings.timeout_seconds == 30
    assert settings.max_retries == 2
    assert settings.api_key == "secret-value"
    assert "secret-value" not in repr(settings)


@pytest.mark.parametrize(
    "environment, message",
    [
        ({}, "MODEL_PROVIDER"),
        ({"MODEL_PROVIDER": "openrouter"}, "MODEL_ID"),
        ({"MODEL_PROVIDER": "openrouter", "MODEL_ID": "m"}, "OPENROUTER_API_KEY"),
        (
            {"MODEL_PROVIDER": "invalid", "MODEL_ID": "m", "OPENROUTER_API_KEY": "secret"},
            "MODEL_PROVIDER",
        ),
    ],
)
def test_missing_or_invalid_required_settings_are_named_and_secret_safe(environment, message):
    with pytest.raises(ConfigurationError, match=message) as error:
        load_settings(environment)
    assert "secret" not in str(error.value)


def test_mantle_derives_region_route_but_accepts_model_specific_path():
    base = {
        "MODEL_PROVIDER": "bedrock_mantle",
        "MODEL_ID": "amazon/model",
        "MantleApiKey": "secret",
    }
    assert load_settings({**base, "AWS_REGION": "eu-central-1"}).base_url == (
        "https://bedrock-mantle.eu-central-1.api.aws/v1"
    )
    assert load_settings({**base, "MODEL_BASE_URL": "https://mantle.example/openai/v1"}).base_url == (
        "https://mantle.example/openai/v1"
    )
    with pytest.raises(ConfigurationError, match="MODEL_BASE_URL or AWS_REGION"):
        load_settings(base)


@pytest.mark.parametrize(
    "key, value",
    [
        ("MODEL_BASE_URL", "http://insecure.example/v1"),
        ("MODEL_TIMEOUT_SECONDS", "0"),
        ("MODEL_TIMEOUT_SECONDS", "abc"),
        ("MODEL_MAX_RETRIES", "6"),
        ("MODEL_MAX_RETRIES", "one"),
    ],
)
def test_invalid_optional_values_fail_clearly(key, value):
    environment = {
        "MODEL_PROVIDER": "openrouter",
        "MODEL_ID": "vendor/model",
        "OPENROUTER_API_KEY": "not-for-errors",
        key: value,
    }
    with pytest.raises(ConfigurationError) as error:
        load_settings(environment)
    assert key in str(error.value)
    assert "not-for-errors" not in str(error.value)


def test_model_api_key_remains_a_fallback_and_provider_key_wins():
    common = {"MODEL_PROVIDER": "openrouter", "MODEL_ID": "vendor/model"}
    assert load_settings({**common, "MODEL_API_KEY": "fallback"}).api_key == "fallback"
    assert load_settings(
        {**common, "MODEL_API_KEY": "fallback", "OPENROUTER_API_KEY": "preferred"}
    ).api_key == "preferred"


@pytest.mark.parametrize(
    "provider, key_name, key_value, base_url",
    [
        ("openrouter", "OPENROUTER_API_KEY", "openrouter-secret", ""),
        (
            "bedrock_mantle",
            "MantleApiKey",
            "mantle-secret",
            "MODEL_BASE_URL=https://bedrock-mantle.example/v1\n",
        ),
    ],
)
def test_loads_provider_key_from_env_file(
    tmp_path, monkeypatch, provider, key_name, key_value, base_url
):
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"MODEL_PROVIDER={provider}\n"
        "MODEL_ID=vendor/model-with-tools\n"
        f"{key_name}={key_value}\n"
        f"{base_url}",
        encoding="utf-8",
    )
    for name in (
        "MODEL_PROVIDER",
        "MODEL_ID",
        "MODEL_API_KEY",
        "OPENROUTER_API_KEY",
        "MantleApiKey",
        "MODEL_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = load_settings(dotenv_path=env_path)
    assert settings.provider == provider
    assert settings.api_key == key_value

