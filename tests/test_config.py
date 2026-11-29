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


def test_default_profile_is_groq(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("")  # never the real .env, which may set ET_MODEL_PROFILE
    monkeypatch.setattr(config, "load_dotenv", lambda **kw: real_load_dotenv(env_file, **kw))
    monkeypatch.delenv("ET_MODEL_PROFILE")
    assert load_settings().profile.name == "groq"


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


GMAIL_SEND_ENV = {"GMAIL_ADDRESS": "support@gmail.test", "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop",
                  "ET_SEND_ALLOWLIST": "Client.One@example.com, client2@example.com ,"}


@pytest.mark.parametrize("value", ["0", "no", "maybe", ""])
def test_dry_run_other_values_are_refused(monkeypatch, value):
    monkeypatch.setenv("ET_DRY_RUN", value)
    with pytest.raises(ConfigError, match="ET_DRY_RUN must be true or false"):
        load_settings()


@pytest.mark.parametrize("missing", list(GMAIL_SEND_ENV))
def test_dry_run_false_needs_gmail_and_allowlist(monkeypatch, missing):
    monkeypatch.setenv("ET_DRY_RUN", "false")
    for name, value in GMAIL_SEND_ENV.items():
        if name != missing:
            monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=f"ET_DRY_RUN=false needs {missing}"):
        load_settings()


def test_dry_run_false_with_everything_set_loads_and_hides_password(monkeypatch):
    monkeypatch.setenv("ET_DRY_RUN", "FALSE")
    for name, value in GMAIL_SEND_ENV.items():
        monkeypatch.setenv(name, value)
    settings = load_settings()
    assert settings.dry_run is False
    assert settings.gmail_address == "support@gmail.test"
    assert settings.send_allowlist == ("client.one@example.com", "client2@example.com")
    assert "abcd efgh" not in repr(settings)


@pytest.mark.parametrize("value", [" , ", ",", " ,, "])
def test_dry_run_false_refuses_an_allowlist_with_no_address(monkeypatch, value):
    monkeypatch.setenv("ET_DRY_RUN", "false")
    for name, setting in GMAIL_SEND_ENV.items():
        monkeypatch.setenv(name, setting)
    monkeypatch.setenv("ET_SEND_ALLOWLIST", value)
    with pytest.raises(ConfigError, match="^ET_SEND_ALLOWLIST must list at least one address when ET_DRY_RUN=false$"):
        load_settings()


def test_dry_run_true_is_the_default_and_needs_no_gmail_settings():
    settings = load_settings()
    assert settings.dry_run is True
    assert (settings.gmail_address, settings.gmail_app_password, settings.send_allowlist) == (None, None, ())


POLLER_ENV = {"GMAIL_ADDRESS": "Support@Gmail.test", "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop",
              "GMAIL_INBOUND_FROM": "Client.One@example.com, client2@example.com"}


@pytest.fixture
def poller_env(monkeypatch):
    for name, value in POLLER_ENV.items():
        monkeypatch.setenv(name, value)


def test_poller_settings_load_without_llm_or_monday_keys(monkeypatch, poller_env):
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.delenv("MONDAY_API_TOKEN")
    settings = config.load_poller_settings()
    assert settings.gmail_address == "support@gmail.test"
    assert settings.inbound_from == ("client.one@example.com", "client2@example.com")
    assert settings.poll_seconds == 20
    text = repr(settings)
    assert "abcd efgh" not in text and "test-inbound-key" not in text


@pytest.mark.parametrize("missing", [*POLLER_ENV, "ET_INBOUND_API_KEY"])
def test_poller_settings_require_each_value(monkeypatch, poller_env, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(ConfigError, match=missing):
        config.load_poller_settings()


def test_poller_accepts_star_alone(monkeypatch, poller_env):
    monkeypatch.setenv("GMAIL_INBOUND_FROM", "*")
    assert config.load_poller_settings().inbound_from == "*"


@pytest.mark.parametrize("value", ["20s", "abc", "", "0", "-1", "4.9", "nan"])
def test_poll_seconds_must_be_a_number_of_at_least_5(monkeypatch, poller_env, value):
    monkeypatch.setenv("GMAIL_POLL_SECONDS", value)
    with pytest.raises(ConfigError, match="^GMAIL_POLL_SECONDS must be a number of at least 5$"):
        config.load_poller_settings()


def test_poll_seconds_of_5_is_accepted(monkeypatch, poller_env):
    monkeypatch.setenv("GMAIL_POLL_SECONDS", " 5 ")
    assert config.load_poller_settings().poll_seconds == 5


@pytest.mark.parametrize("value", ["*, client@example.com", "client@example.com, *", "not-an-address", " , "])
def test_poller_refuses_bad_inbound_from(monkeypatch, poller_env, value):
    monkeypatch.setenv("GMAIL_INBOUND_FROM", value)
    with pytest.raises(ConfigError, match="GMAIL_INBOUND_FROM"):
        config.load_poller_settings()


def test_dry_run_true_and_base_url(monkeypatch):
    monkeypatch.setenv("ET_DRY_RUN", "TRUE")
    monkeypatch.setenv("PUBLIC_BASE_URL", " https://demo.ngrok-free.dev/ ")
    assert load_settings().public_base_url == "https://demo.ngrok-free.dev"
    monkeypatch.delenv("PUBLIC_BASE_URL")
    assert load_settings().public_base_url is None
