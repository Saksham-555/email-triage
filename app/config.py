import os
from dataclasses import dataclass, field
from functools import lru_cache

from dotenv import load_dotenv


@dataclass(frozen=True)
class Profile:
    name: str
    sdk: str  # "anthropic" or "openai"
    base_url: str
    model: str
    key_env: str
    price_in: float  # USD per 1M input tokens
    price_out: float  # USD per 1M output tokens
    effort: str | None = None

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        return (tokens_in * self.price_in + tokens_out * self.price_out) / 1_000_000


# base_url is always explicit: the Anthropic SDK would otherwise read ANTHROPIC_BASE_URL,
# which the Kimi launcher sets for Claude Code.
PROFILES: dict[str, Profile] = {
    "kimi": Profile("kimi", "anthropic", "https://api.moonshot.ai/anthropic", "kimi-k3.1-pro",
                    "MOONSHOT_API_KEY", 2.00, 10.00, effort="low"),
    "groq": Profile("groq", "openai", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b",
                    "GROQ_API_KEY", 0.075, 0.30),
    "claude": Profile("claude", "anthropic", "https://api.anthropic.com", "claude-haiku-5-5",
                      "CLAUDE_API_KEY", 0.10, 0.50),
    "grok": Profile("grok", "openai", "https://api.x.ai/v1", "grok-4.20",
                    "XAI_API_KEY", 1.25, 2.50),
}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    profile: Profile
    llm_api_key: str = field(repr=False)
    inbound_api_key: str = field(repr=False)
    timeout_seconds: float
    db_path: str
    company_name: str
    allowed_link_domains: tuple[str, ...]
    monday_api_token: str = field(repr=False)
    monday_api_version: str
    slack_webhook_url: str | None = field(repr=False)
    monday_webhook_secret: str = field(repr=False)
    public_base_url: str | None
    dry_run: bool
    gmail_address: str | None
    gmail_app_password: str | None = field(repr=False)
    send_allowlist: tuple[str, ...]


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set (add it to .env or the environment)")
    return value


def _address_list(value: str) -> tuple[str, ...]:
    return tuple(a.strip().lower() for a in value.split(",") if a.strip())


def _dry_run() -> bool:
    value = os.environ.get("ET_DRY_RUN", "true").strip().lower()
    if value not in ("true", "false"):
        raise ConfigError("ET_DRY_RUN must be true or false")
    if value == "true":
        return True
    # Real sending needs a sender account and an allowlist, so a demo cannot email a real client.
    for name in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "ET_SEND_ALLOWLIST"):
        if not os.environ.get(name, "").strip():
            raise ConfigError(f"ET_DRY_RUN=false needs {name} (add it to .env or the environment)")
    if not _address_list(os.environ["ET_SEND_ALLOWLIST"]):
        raise ConfigError("ET_SEND_ALLOWLIST must list at least one address when ET_DRY_RUN=false")
    return False


def load_settings() -> Settings:
    load_dotenv(override=False)  # real OS env vars win over .env
    profile_name = os.environ.get("ET_MODEL_PROFILE", "groq").strip().lower()
    if profile_name not in PROFILES:
        raise ConfigError(f"ET_MODEL_PROFILE must be one of {', '.join(PROFILES)}")
    profile = PROFILES[profile_name]
    domains = os.environ.get("ET_ALLOWED_LINK_DOMAINS", "")
    dry_run = _dry_run()
    return Settings(
        profile=profile,
        llm_api_key=_required(profile.key_env),
        inbound_api_key=_required("ET_INBOUND_API_KEY"),
        timeout_seconds=float(os.environ.get("ET_TIMEOUT_SECONDS", "30")),
        db_path=os.environ.get("ET_DB_PATH", "triage.db"),
        company_name=os.environ.get("ET_COMPANY_NAME", "Support Team"),
        allowed_link_domains=tuple(d.strip().lower() for d in domains.split(",") if d.strip()),
        monday_api_token=_required("MONDAY_API_TOKEN"),
        monday_api_version=os.environ.get("MONDAY_API_VERSION", "2026-10").strip(),
        slack_webhook_url=os.environ.get("SLACK_WEBHOOK_URL", "").strip() or None,
        monday_webhook_secret=_required("MONDAY_WEBHOOK_SECRET"),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or None,
        dry_run=dry_run,
        gmail_address=os.environ.get("GMAIL_ADDRESS", "").strip() or None,
        gmail_app_password=os.environ.get("GMAIL_APP_PASSWORD", "").strip() or None,
        send_allowlist=_address_list(os.environ.get("ET_SEND_ALLOWLIST", "")),
    )


@dataclass(frozen=True)
class PollerSettings:
    gmail_address: str
    gmail_app_password: str = field(repr=False)
    inbound_from: tuple[str, ...] | str  # addresses, or "*" for every sender
    poll_seconds: float
    inbound_api_key: str = field(repr=False)
    db_path: str
    timeout_seconds: float


def _inbound_from(value: str) -> tuple[str, ...] | str:
    if value == "*":
        return "*"
    addresses = _address_list(value)
    if not addresses or "*" in addresses or not all("@" in a for a in addresses):
        raise ConfigError('GMAIL_INBOUND_FROM must be "*" alone or a comma list of email addresses')
    return addresses


MIN_POLL_SECONDS = 5


def _poll_seconds() -> float:
    message = f"GMAIL_POLL_SECONDS must be a number of at least {MIN_POLL_SECONDS}"
    try:
        seconds = float(os.environ.get("GMAIL_POLL_SECONDS", "20"))
    except ValueError:
        raise ConfigError(message) from None
    if not seconds >= MIN_POLL_SECONDS:  # written this way so nan is refused too
        raise ConfigError(message)
    return seconds


def load_poller_settings() -> PollerSettings:
    """The Gmail poller needs no LLM or Monday keys: it only posts to the app."""
    load_dotenv(override=False)
    return PollerSettings(
        gmail_address=_required("GMAIL_ADDRESS").lower(),
        gmail_app_password=_required("GMAIL_APP_PASSWORD"),
        inbound_from=_inbound_from(_required("GMAIL_INBOUND_FROM")),
        poll_seconds=_poll_seconds(),
        inbound_api_key=_required("ET_INBOUND_API_KEY"),
        db_path=os.environ.get("ET_DB_PATH", "triage.db"),
        timeout_seconds=float(os.environ.get("ET_TIMEOUT_SECONDS", "30")),
    )


@lru_cache
def get_settings() -> Settings:
    return load_settings()
