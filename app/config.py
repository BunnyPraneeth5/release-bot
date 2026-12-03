"""Settings from env (pydantic-settings).

Use ``load_settings(mode)`` instead of building ``Settings`` directly. Which
variables are required depends on what is running (see ARCHITECTURE.md, Config):

- ``"poller"`` (poll.py, seed.py): the channel and both platforms.
- ``"server"`` (FastAPI app, subscribe.py): also PUBLIC_BASE_URL, WEBSUB_SECRET, POLL_TOKEN.
- ``STORE_BACKEND=supabase`` in any mode: also SUPABASE_URL, SUPABASE_KEY.

Secrets are ``SecretStr`` so they never show up in reprs, logs or error messages.
Call ``.get_secret_value()`` only at the point of use.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Mode = Literal["poller", "server"]

_ALWAYS_REQUIRED = (
    "youtube_channel_id",
    "discord_webhook_url",
    "telegram_bot_token",
    "telegram_chat_id",
)
_SERVER_REQUIRED = ("public_base_url", "websub_secret", "poll_token")
_SUPABASE_REQUIRED = ("supabase_url", "supabase_key")


class ConfigError(Exception):
    """Config is missing or invalid. The message names env vars, never their values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # `SUPABASE_URL=` in .env means "not set"
        extra="ignore",
    )

    youtube_channel_id: str | None = None
    discord_webhook_url: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    anthropic_api_key: SecretStr | None = None  # optional: no key -> no caption
    caption_model: str = "claude-haiku-5-5"

    public_base_url: str | None = None
    websub_secret: SecretStr | None = None
    poll_token: SecretStr | None = None

    store_backend: Literal["json", "supabase"] = "json"
    supabase_url: str | None = None
    supabase_key: SecretStr | None = None

    max_video_age_hours: int = Field(default=24, gt=0)
    post_types: Literal["videos", "shorts", "both"] = "both"

    @field_validator("youtube_channel_id")
    @classmethod
    def _check_channel_id(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not (v.startswith("UC") and len(v) == 24):
            raise ValueError(
                "must start with 'UC' and be 24 characters (not the @handle)"
            )
        return v

    @field_validator("public_base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str | None) -> str | None:
        if not v:
            return v
        v = v.strip().rstrip("/")
        # The hub needs a full URL, and WebSub only sends hub.secret to https.
        if not v.startswith("https://") or len(v) <= len("https://"):
            raise ValueError(
                "must be a full https:// URL (e.g. https://name.ngrok-free.app)"
            )
        return v

    @field_validator("post_types", "store_backend", mode="before")
    @classmethod
    def _lowercase(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v


def _missing(settings: Settings, names: tuple[str, ...]) -> list[str]:
    return [n.upper() for n in names if getattr(settings, n) is None]


def load_settings(mode: Mode = "poller", env_file: str | None = ".env") -> Settings:
    """Load settings and check the vars ``mode`` needs. Raises ``ConfigError``.

    ``env_file=None`` reads only the process environment (used by tests).
    """
    try:
        settings = Settings(_env_file=env_file)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]).upper()
            # err["msg"] describes the rule, not the value, so it's safe to show.
            problems.append(f"{name}: {err['msg']}")
        raise ConfigError("Invalid config: " + "; ".join(problems)) from None

    required: list[str] = [*_ALWAYS_REQUIRED]
    if mode == "server":
        required.extend(_SERVER_REQUIRED)
    if settings.store_backend == "supabase":
        required.extend(_SUPABASE_REQUIRED)

    missing = _missing(settings, tuple(required))
    if missing:
        raise ConfigError(
            f"Missing required env vars for {mode} mode: {', '.join(missing)}. "
            "Set them in .env (see .env.example)."
        )
    return settings
