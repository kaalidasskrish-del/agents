"""Central configuration loaded from environment variables / .env file, with optional
in-app overrides (e.g. entered via the web UI's Settings tab) persisted to
`local_settings.json` and layered on top so they survive a server restart without
editing `.env` by hand.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

_OVERRIDES_PATH = Path(os.getenv("LOCAL_SETTINGS_FILE", "local_settings.json"))
_OVERRIDABLE_FIELDS = {
    "openai_api_key",
    "openai_base_url",
    "openai_model",
    "jira_base_url",
    "jira_email",
    "jira_api_token",
    "confluence_base_url",
    "confluence_email",
    "confluence_api_token",
}
# Fields safe to echo back in full via the API/UI (not secrets).
_NON_SECRET_FIELDS = {"openai_base_url", "openai_model", "jira_base_url", "jira_email", "confluence_base_url", "confluence_email"}

_lock = threading.Lock()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    openai_base_url: str = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o"))
    llm_temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.2))
    llm_max_output_tokens: int = field(default_factory=lambda: _env_int("LLM_MAX_OUTPUT_TOKENS", 8000))
    use_native_structured_outputs: bool = field(
        default_factory=lambda: _env_bool("USE_NATIVE_STRUCTURED_OUTPUTS", True)
    )
    # --- Google OAuth2 login (organization-based sign-in) ---
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", ""))
    google_redirect_uri: str = field(
        default_factory=lambda: os.getenv("GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/google/callback")
    )
    session_secret_key: str = field(default_factory=lambda: os.getenv("SESSION_SECRET_KEY", ""))
    # --- Stripe billing (subscriptions) ---
    stripe_secret_key: str = field(default_factory=lambda: os.getenv("STRIPE_SECRET_KEY", ""))
    stripe_webhook_secret: str = field(default_factory=lambda: os.getenv("STRIPE_WEBHOOK_SECRET", ""))
    # Price ID for the single "Pro" subscription plan, created in the Stripe Dashboard.
    stripe_price_id: str = field(default_factory=lambda: os.getenv("STRIPE_PRICE_ID", ""))
    # Where Stripe Checkout/Billing Portal send the browser back to after checkout/management.
    app_base_url: str = field(default_factory=lambda: os.getenv("APP_BASE_URL", "http://127.0.0.1:8000"))
    # Caps how many LLM requests may be in flight at once, even though the orchestrator
    # submits multiple pipeline stages concurrently. Lower this (e.g. to 1) for providers
    # with low tokens-per-minute limits (free tiers) to avoid parallel stages colliding
    # on a shared rate limit.
    llm_max_concurrent_requests: int = field(
        default_factory=lambda: _env_int("LLM_MAX_CONCURRENT_REQUESTS", 4)
    )
    # Minimum seconds between the start of consecutive LLM requests, enforced regardless
    # of concurrency. Needed for providers with a hard requests-per-minute cap (e.g. free
    # tier Gemini models capped at ~5 requests/minute) where even small, serialized
    # requests can exceed quota if fired back-to-back.
    llm_min_request_interval_seconds: float = field(
        default_factory=lambda: _env_float("LLM_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    )

    checkpoint_dir: str = field(default_factory=lambda: os.getenv("CHECKPOINT_DIR", "output/.checkpoints"))
    dedup_similarity_threshold: float = field(
        default_factory=lambda: _env_float("DEDUP_SIMILARITY_THRESHOLD", 0.88)
    )

    jira_base_url: str = field(default_factory=lambda: os.getenv("JIRA_BASE_URL", ""))
    jira_email: str = field(default_factory=lambda: os.getenv("JIRA_EMAIL", ""))
    jira_api_token: str = field(default_factory=lambda: os.getenv("JIRA_API_TOKEN", ""))
    # How many sibling issues (other cards under the same immediate parent/epic) to pull
    # full detail for when building hierarchical context for a given task/story key.
    jira_max_siblings: int = field(default_factory=lambda: _env_int("JIRA_MAX_SIBLINGS", 20))

    # Confluence is optional and independent of Jira. If CONFLUENCE_* isn't set but Jira
    # is on the same Atlassian Cloud site, these fall back to the Jira base URL/credentials.
    confluence_base_url: str = field(
        default_factory=lambda: os.getenv("CONFLUENCE_BASE_URL")
        or (f"{os.getenv('JIRA_BASE_URL', '').rstrip('/')}/wiki" if os.getenv("JIRA_BASE_URL") else "")
    )
    confluence_email: str = field(
        default_factory=lambda: os.getenv("CONFLUENCE_EMAIL") or os.getenv("JIRA_EMAIL", "")
    )
    confluence_api_token: str = field(
        default_factory=lambda: os.getenv("CONFLUENCE_API_TOKEN") or os.getenv("JIRA_API_TOKEN", "")
    )

    existing_test_cases_csv: str = field(
        default_factory=lambda: os.getenv("EXISTING_TEST_CASES_CSV", "data/sample_existing_test_cases.csv")
    )
    existing_defects_csv: str = field(
        default_factory=lambda: os.getenv("EXISTING_DEFECTS_CSV", "data/sample_defects.csv")
    )

    @property
    def jira_configured(self) -> bool:
        return bool(self.jira_base_url and self.jira_email and self.jira_api_token)

    @property
    def confluence_configured(self) -> bool:
        return bool(self.confluence_base_url and self.confluence_email and self.confluence_api_token)

    @property
    def llm_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def google_oauth_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret and self.session_secret_key)

    @property
    def billing_enabled(self) -> bool:
        """Whether real Stripe billing is wired up. Off by default (all orgs usable
        unmetered) until an admin configures Stripe — mirrors the OAuth/hybrid pattern
        used elsewhere so nothing breaks for anyone running this without billing."""
        return bool(self.stripe_secret_key and self.stripe_price_id)


def _load_overrides() -> dict:
    if not _OVERRIDES_PATH.exists():
        return {}
    try:
        data = json.loads(_OVERRIDES_PATH.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if k in _OVERRIDABLE_FIELDS and v}
    except (json.JSONDecodeError, OSError):
        return {}


def update_settings(**overrides: str) -> None:
    """Updates the live settings singleton in place and persists the change to
    `local_settings.json`, so edits made via the Settings UI take effect immediately
    (no restart) and survive one.

    Unknown keys are ignored; keys with an empty/None value are ignored (a blank field
    in the UI means "leave this unchanged", not "clear it").
    """
    with _lock:
        clean = {k: v for k, v in overrides.items() if k in _OVERRIDABLE_FIELDS and v}
        for key, value in clean.items():
            setattr(settings, key, value)
        stored = _load_overrides()
        stored.update(clean)
        _OVERRIDES_PATH.write_text(json.dumps(stored, indent=2), encoding="utf-8")


def mask_secret(value: str) -> str:
    """Shows just enough of a secret to confirm it's set, without exposing it."""
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}{'*' * (len(value) - 8)}{value[-4:]}"


def settings_snapshot() -> dict:
    """Current settings for display in the UI: non-secret fields verbatim, secret
    fields masked, plus which integrations are configured."""
    data = asdict(settings)
    out = {}
    for f in fields(settings):
        if f.name not in _OVERRIDABLE_FIELDS:
            continue
        value = data[f.name]
        out[f.name] = value if f.name in _NON_SECRET_FIELDS else mask_secret(value)
    out["llm_configured"] = settings.llm_configured
    out["jira_configured"] = settings.jira_configured
    out["confluence_configured"] = settings.confluence_configured
    return out


settings = Settings()
for _key, _value in _load_overrides().items():
    setattr(settings, _key, _value)
