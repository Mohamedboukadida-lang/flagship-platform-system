import json

import pytest
from pydantic import ValidationError

from lotse.settings import MigrationSettings, Settings, StorageSettings

REQUIRED = {
    "LOTSE_S3_BUCKET": "lotse-test",
    "LOTSE_DATABASE_URL": "postgresql+asyncpg://lotse_app:app-password@db.test/lotse",
    "LOTSE_PLATFORM_DATABASE_URL": "postgresql://lotse_platform:platform-password@db.test/lotse",
    "LOTSE_REDIS_URL": "redis://redis.test/0",
    "LOTSE_OIDC_ISSUER": "http://issuer.test/realms/lotse",
    "LOTSE_OIDC_JWKS_URL": "http://issuer.test/jwks",
}
PROVIDERS = {
    "ollama": {"base_url": "http://ollama:11434/v1"},
    "hosted": {"base_url": "https://models.example.test/v1", "timeout_seconds": 30},
}
KEY = "test-provider-key"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in REQUIRED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("LOTSE_LLM_PROVIDERS", json.dumps(PROVIDERS))
    return monkeypatch


def load() -> Settings:
    return Settings(_env_file=None)


def test_a_providers_key_comes_from_its_own_variable_and_merges_into_it(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("LOTSE_LLM_PROVIDERS__hosted__API_KEY", KEY)
    providers = load().llm_providers
    assert providers["hosted"].api_key is not None
    assert providers["hosted"].api_key.get_secret_value() == KEY
    # The rest of the provider comes from the JSON, untouched.
    assert providers["hosted"].base_url == "https://models.example.test/v1"
    assert providers["hosted"].timeout_seconds == 30
    assert providers["ollama"].api_key is None
    assert KEY not in repr(providers)


def test_a_key_for_a_provider_the_json_does_not_name_is_refused_without_showing_it(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("LOTSE_LLM_PROVIDERS__other__API_KEY", KEY)
    with pytest.raises(ValidationError, match=r"llm_providers\.other\.base_url") as error:
        load()
    assert KEY not in str(error.value)


@pytest.mark.parametrize("name", ["OpenAI", "open-ai", "my_host", "1st", ""])
def test_a_provider_name_must_survive_case_folded_variable_names(
    env: pytest.MonkeyPatch, name: str
) -> None:
    env.setenv("LOTSE_LLM_PROVIDERS", json.dumps({**PROVIDERS, name: PROVIDERS["hosted"]}))
    with pytest.raises(ValidationError, match="lower-case letters and digits"):
        load()


def test_settings_errors_show_no_values(env: pytest.MonkeyPatch) -> None:
    env.setenv("LOTSE_WORKER_CONCURRENCY", "not-a-number")
    env.setenv("LOTSE_S3_SECRET_ACCESS_KEY", KEY)
    with pytest.raises(ValidationError) as error:
        load()
    assert "not-a-number" not in str(error.value)


def test_storage_and_migration_settings_hide_values_too(monkeypatch: pytest.MonkeyPatch) -> None:
    for model in (StorageSettings, MigrationSettings):
        assert model.model_config.get("hide_input_in_errors") is True
    assert Settings.model_config.get("hide_input_in_errors") is True
