from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.core.config import ConfigurationError, Settings, load_settings
from app.core.db import create_db_engine

_VALID_DB_URL = "postgresql+psycopg://licentra_app:secret_pw@127.0.0.1:5432/licentra"
_VALID_PROXY_SECRET = "test-proxy-shared-secret"


def test_local_profile_defaults_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    settings = load_settings(env_file=None)
    assert settings.deployment_profile == "local"
    assert settings.db_disable_prepared_statements is False
    assert "secret_pw" not in repr(settings)


def test_demo_profile_valid_with_fixture_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "demo")
    monkeypatch.setenv("DEMO_ENABLED", "true")
    monkeypatch.setenv("UPLOADS_ENABLED", "false")
    monkeypatch.setenv("REGISTRATION_ENABLED", "false")
    monkeypatch.setenv("AI_PROVIDER", "fixture")
    monkeypatch.setenv("PROXY_SHARED_SECRET", _VALID_PROXY_SECRET)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings = load_settings(env_file=None)
    assert settings.deployment_profile == "demo"
    assert _VALID_PROXY_SECRET not in repr(settings)


@pytest.mark.parametrize(
    "overrides",
    [
        {"gemini_api_key": "fake-key"},
        {"uploads_enabled": True},
        {"registration_enabled": True},
        {"demo_enabled": False},
        {"ai_provider": "gemini"},
        {"ai_provider": "disabled"},
        {"proxy_shared_secret": None},
        {"proxy_shared_secret": ""},
        {"proxy_shared_secret": "   "},
    ],
)
def test_demo_profile_rejects_unsafe_flags(overrides: dict[str, object]) -> None:
    kwargs: dict[str, object] = {
        "database_url": _VALID_DB_URL,
        "deployment_profile": "demo",
        "demo_enabled": True,
        "uploads_enabled": False,
        "registration_enabled": False,
        "ai_provider": "fixture",
        "proxy_shared_secret": _VALID_PROXY_SECRET,
    }
    kwargs.update(overrides)
    with pytest.raises(ValidationError):
        Settings(**kwargs)  # type: ignore[arg-type]


def test_full_profile_validation() -> None:
    valid = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="full",
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=False,
        ai_provider="disabled",
        proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
    )
    assert valid.deployment_profile == "full"
    assert _VALID_PROXY_SECRET not in repr(valid)

    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            demo_enabled=False,
            uploads_enabled=False,
            registration_enabled=True,
            ai_provider="gemini",
            proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            demo_enabled=False,
            uploads_enabled=True,
            registration_enabled=True,
            ai_provider="fixture",
            proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad_secret", [None, "", "   "])
def test_full_profile_requires_non_empty_proxy_secret(bad_secret: str | None) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            demo_enabled=False,
            uploads_enabled=True,
            registration_enabled=True,
            ai_provider="disabled",
            proxy_shared_secret=bad_secret,  # type: ignore[arg-type]
        )
    assert "PROXY_SHARED_SECRET" in str(exc_info.value)


@pytest.mark.parametrize("optional_secret", [None, ""])
def test_local_profile_allows_missing_or_empty_proxy_secret(optional_secret: str | None) -> None:
    settings = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        proxy_shared_secret=optional_secret,  # type: ignore[arg-type]
    )
    assert settings.deployment_profile == "local"


def test_local_profile_rejects_whitespace_proxy_secret_and_hides_value() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="local",
            proxy_shared_secret="   \t  ",  # type: ignore[arg-type]
        )
    assert "PROXY_SHARED_SECRET" in str(exc_info.value)

    configured = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        proxy_shared_secret="super-secret-value",  # type: ignore[arg-type]
    )
    assert "super-secret-value" not in repr(configured)
    assert "super-secret-value" not in str(configured)


def test_padded_proxy_secret_accepted_and_redacted() -> None:
    configured = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        proxy_shared_secret="  padded-secret-value  ",  # type: ignore[arg-type]
    )
    assert configured.proxy_shared_secret is not None
    assert "padded-secret-value" not in repr(configured)
    assert "padded-secret-value" not in str(configured)


@pytest.mark.parametrize("profile", ["local", "demo", "full"])
@pytest.mark.parametrize(
    "env_name",
    ["MIGRATION_DATABASE_URL", "migration_database_url", "Migration_Database_Url"],
)
@pytest.mark.parametrize("value", ["", "postgresql+psycopg://licentra_owner:pw@localhost/db"])
def test_migration_database_url_rejected_in_every_profile_env(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    env_name: str,
    value: str,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", profile)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    monkeypatch.setenv(env_name, value)
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env_file=None)
    assert "pw" not in str(exc_info.value)


@pytest.mark.parametrize(
    "line",
    [
        "MIGRATION_DATABASE_URL=",
        "MIGRATION_DATABASE_URL=secret",
        "migration_database_url=",
        "migration_database_url=secret",
        "Migration_Database_Url=",
        "Migration_Database_Url=secret",
    ],
)
def test_migration_database_url_rejected_in_env_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    line: str,
) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    env_file = tmp_path / ".env"
    env_file.write_text(f"{line}\n", encoding="utf-8")
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env_file=env_file)
    assert "secret" not in str(exc_info.value)


def test_commented_migration_url_in_env_file_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    env_file = tmp_path / ".env"
    env_file.write_text("# MIGRATION_DATABASE_URL=postgresql+psycopg://x\n", encoding="utf-8")
    settings = load_settings(env_file=env_file)
    assert settings.deployment_profile == "local"


def test_database_url_scheme_required() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://user:pass@localhost/db")  # type: ignore[arg-type]


def test_disable_prepared_statements_passes_prepare_threshold() -> None:
    with patch("app.core.db.create_engine") as mock_create:
        create_db_engine(_VALID_DB_URL, disable_prepared_statements=True)
        _, kwargs = mock_create.call_args
        assert kwargs["connect_args"] == {"prepare_threshold": None}
