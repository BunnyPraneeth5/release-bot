"""Tests for app.config. Never reads the real .env (env_file=None everywhere)."""

import pytest

from app.config import ConfigError, Settings, load_settings

ALL_VARS = [
    "YOUTUBE_CHANNEL_ID",
    "DISCORD_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "ANTHROPIC_API_KEY",
    "CAPTION_MODEL",
    "PUBLIC_BASE_URL",
    "WEBSUB_SECRET",
    "POLL_TOKEN",
    "STORE_BACKEND",
    "SUPABASE_URL",
    "SUPABASE_KEY",
    "MAX_VIDEO_AGE_HOURS",
    "POST_TYPES",
]

CHANNEL = "UC" + "x" * 22
POLLER_VARS = {
    "YOUTUBE_CHANNEL_ID": CHANNEL,
    "DISCORD_WEBHOOK_URL": "https://discord.example/webhook/fake-secret-hook",
    "TELEGRAM_BOT_TOKEN": "123:fake-secret-token",
    "TELEGRAM_CHAT_ID": "-1001234567890",
}
SERVER_VARS = {
    **POLLER_VARS,
    "PUBLIC_BASE_URL": "https://example.ngrok-free.app/",
    "WEBSUB_SECRET": "fake-websub-secret",
    "POLL_TOKEN": "fake-poll-token",
}


@pytest.fixture
def env(monkeypatch):
    """Start from an empty environment, then set only what the test passes."""
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)

    def _set(values):
        for k, v in values.items():
            monkeypatch.setenv(k, v)

    return _set


def test_poller_mode_loads_with_minimal_vars_and_defaults(env):
    env(POLLER_VARS)
    s = load_settings("poller", env_file=None)
    assert s.youtube_channel_id == CHANNEL
    assert s.caption_model == "claude-haiku-5-5"
    assert s.store_backend == "json"
    assert s.max_video_age_hours == 24
    assert s.post_types == "both"
    assert s.anthropic_api_key is None  # optional


def test_missing_always_required_vars_are_named(env):
    env({"YOUTUBE_CHANNEL_ID": CHANNEL})
    with pytest.raises(ConfigError) as exc:
        load_settings("poller", env_file=None)
    msg = str(exc.value)
    for name in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        assert name in msg
    assert "YOUTUBE_CHANNEL_ID" not in msg
    assert ".env.example" in msg


def test_server_mode_requires_server_vars(env):
    env(POLLER_VARS)
    with pytest.raises(ConfigError) as exc:
        load_settings("server", env_file=None)
    msg = str(exc.value)
    for name in ("PUBLIC_BASE_URL", "WEBSUB_SECRET", "POLL_TOKEN"):
        assert name in msg
    assert "server mode" in msg


def test_server_mode_loads_and_strips_trailing_slash(env):
    env(SERVER_VARS)
    s = load_settings("server", env_file=None)
    assert s.public_base_url == "https://example.ngrok-free.app"


@pytest.mark.parametrize(
    "url",
    [
        "example.ngrok-free.app",
        "http://example.ngrok-free.app",
        "https://",
        "ftp://x.example",
    ],
)
def test_public_base_url_must_be_full_https_url(env, url):
    env({**SERVER_VARS, "PUBLIC_BASE_URL": url})
    with pytest.raises(ConfigError) as exc:
        load_settings("server", env_file=None)
    msg = str(exc.value)
    assert "PUBLIC_BASE_URL" in msg and "https://" in msg


def test_poller_mode_does_not_need_server_vars(env):
    env(POLLER_VARS)
    load_settings("poller", env_file=None)  # no error


def test_supabase_backend_requires_its_vars(env):
    env({**POLLER_VARS, "STORE_BACKEND": "supabase"})
    with pytest.raises(ConfigError) as exc:
        load_settings("poller", env_file=None)
    assert "SUPABASE_URL" in str(exc.value)
    assert "SUPABASE_KEY" in str(exc.value)


def test_empty_values_count_as_missing(env):
    env({**POLLER_VARS, "TELEGRAM_CHAT_ID": ""})
    with pytest.raises(ConfigError) as exc:
        load_settings("poller", env_file=None)
    assert "TELEGRAM_CHAT_ID" in str(exc.value)


@pytest.mark.parametrize("value", ["videos", "shorts", "both", "BOTH"])
def test_post_types_accepts_valid_values(env, value):
    env({**POLLER_VARS, "POST_TYPES": value})
    assert load_settings("poller", env_file=None).post_types == value.lower()


@pytest.mark.parametrize("value", ["all", "video", "reels"])
def test_post_types_rejects_bad_values(env, value):
    env({**POLLER_VARS, "POST_TYPES": value})
    with pytest.raises(ConfigError) as exc:
        load_settings("poller", env_file=None)
    assert "POST_TYPES" in str(exc.value)


def test_bad_store_backend_is_rejected(env):
    env({**POLLER_VARS, "STORE_BACKEND": "redis"})
    with pytest.raises(ConfigError, match="STORE_BACKEND"):
        load_settings("poller", env_file=None)


@pytest.mark.parametrize("value", ["0", "-5", "abc"])
def test_bad_max_age_is_rejected(env, value):
    env({**POLLER_VARS, "MAX_VIDEO_AGE_HOURS": value})
    with pytest.raises(ConfigError, match="MAX_VIDEO_AGE_HOURS"):
        load_settings("poller", env_file=None)


@pytest.mark.parametrize("value", ["@mychannel", "UCtooshort", "AB" + "x" * 22])
def test_bad_channel_id_is_rejected(env, value):
    env({**POLLER_VARS, "YOUTUBE_CHANNEL_ID": value})
    with pytest.raises(ConfigError, match="YOUTUBE_CHANNEL_ID"):
        load_settings("poller", env_file=None)


def test_bad_value_is_not_echoed_in_error(env):
    env({**POLLER_VARS, "YOUTUBE_CHANNEL_ID": "UC-leaky-value-should-not-print"})
    with pytest.raises(ConfigError) as exc:
        load_settings("poller", env_file=None)
    assert "leaky" not in str(exc.value)


def test_secrets_are_hidden_in_repr(env):
    env({**SERVER_VARS, "ANTHROPIC_API_KEY": "sk-fake-anthropic-secret"})
    s = load_settings("server", env_file=None)
    text = repr(s) + str(s)
    for secret in (
        "fake-secret-hook",
        "fake-secret-token",
        "sk-fake-anthropic-secret",
        "fake-websub-secret",
        "fake-poll-token",
    ):
        assert secret not in text
    assert s.telegram_bot_token is not None
    assert s.telegram_bot_token.get_secret_value() == "123:fake-secret-token"


def test_reads_values_from_env_file(env, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in POLLER_VARS.items()) + "\nSUPABASE_URL=\n",
        encoding="utf-8",
    )
    s = load_settings("poller", env_file=str(env_file))
    assert s.youtube_channel_id == CHANNEL
    assert s.supabase_url is None


def test_settings_default_env_file_is_dot_env():
    assert Settings.model_config["env_file"] == ".env"
