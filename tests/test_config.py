import pytest
from dotenv import load_dotenv as real_load_dotenv

from app import config
from app.config import PROFILES, ConfigError, load_settings


def test_all_four_profiles_defined_with_spec_values():
    assert set(PROFILES) == {"kimi", "groq", "claude", "grok"}
    kimi, groq = PROFILES["kimi"], PROFILES["groq"]
    assert (kimi.sdk, kimi.base_url, kimi.model, kimi.key_env, kimi.effort) == (
        "anthropic", "https://api.moonshot.ai/anthropic", "kimi-k3.1-pro", "MOONSHOT_API_KEY", "low")
    assert (groq.sdk, groq.base_url, groq.model, groq.key_env) == (
        "openai", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b", "GROQ_API_KEY")
    assert (PROFILES["claude"].sdk, PROFILES["claude"].model, PROFILES["claude"].key_env) == (
        "anthropic", "claude-haiku-5-5", "CLAUDE_API_KEY")
    assert (PROFILES["grok"].sdk, PROFILES["grok"].model, PROFILES["grok"].key_env) == (
        "openai", "grok-4.20", "XAI_API_KEY")


def test_no_anthropic_env_names():
    assert not any(p.key_env.startswith("ANTHROPIC_") for p in PROFILES.values())


def test_every_profile_has_explicit_base_url():
    assert all(p.base_url.startswith("https://") for p in PROFILES.values())


def test_cost_from_price_table():
    assert PROFILES["groq"].cost(1_000_000, 1_000_000) == pytest.approx(0.375)
    assert PROFILES["kimi"].cost(1000, 200) == pytest.approx(0.004)


def test_settings_load_and_repr_hides_keys(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/services/secret-path")
    settings = load_settings()
    assert settings.profile.name == "groq"
    assert settings.llm_api_key == "fake-groq-key"
    assert (settings.monday_api_token, settings.monday_api_version) == ("fake-monday-token", "2026-10")
    assert settings.slack_webhook_url == "https://hooks.slack.test/services/secret-path"
    text = repr(settings)
    assert settings.monday_webhook_secret == "test-webhook-secret"
    for secret in ("fake-groq-key", "test-inbound-key", "fake-monday-token", "secret-path", "test-webhook-secret"):
        assert secret not in text


def test_slack_webhook_optional():
    assert load_settings().slack_webhook_url is None


def test_missing_monday_token_raises(monkeypatch):
    monkeypatch.delenv("MONDAY_API_TOKEN")
    with pytest.raises(ConfigError, match="MONDAY_API_TOKEN"):
        load_settings()


def test_os_env_beats_dotenv(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ET_MODEL_PROFILE=kimi\nET_COMPANY_NAME=FromDotenv\n")
    monkeypatch.delenv("ET_COMPANY_NAME")
    monkeypatch.setattr(config, "load_dotenv", lambda **kw: real_load_dotenv(env_file, **kw))
    settings = load_settings()
    assert settings.profile.name == "groq"  # OS env var wins
    assert settings.company_name == "FromDotenv"  # filled from .env


def test_missing_provider_key_raises_without_value(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(ConfigError, match="GROQ_API_KEY"):
        load_settings()


def test_unknown_profile_raises(monkeypatch):
    monkeypatch.setenv("ET_MODEL_PROFILE", "gpt9")
    with pytest.raises(ConfigError):
        load_settings()


def test_allowed_link_domains_parsed(monkeypatch):
    monkeypatch.setenv("ET_ALLOWED_LINK_DOMAINS", "Acme.com, calendly.com ,")
    assert load_settings().allowed_link_domains == ("acme.com", "calendly.com")


def test_missing_webhook_secret_raises(monkeypatch):
    monkeypatch.delenv("MONDAY_WEBHOOK_SECRET")
    with pytest.raises(ConfigError, match="MONDAY_WEBHOOK_SECRET"):
        load_settings()


@pytest.mark.parametrize("value", ["false", "0", "no"])
def test_dry_run_off_is_refused(monkeypatch, value):
    monkeypatch.setenv("ET_DRY_RUN", value)
    with pytest.raises(ConfigError, match="only ET_DRY_RUN=true is supported"):
        load_settings()


def test_dry_run_true_and_base_url(monkeypatch):
    monkeypatch.setenv("ET_DRY_RUN", "TRUE")
    monkeypatch.setenv("PUBLIC_BASE_URL", " https://demo.ngrok-free.dev/ ")
    assert load_settings().public_base_url == "https://demo.ngrok-free.dev"
    monkeypatch.delenv("PUBLIC_BASE_URL")
    assert load_settings().public_base_url is None
