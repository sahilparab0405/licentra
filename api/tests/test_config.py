from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.core.config import ConfigurationError, Settings, load_settings
from app.core.db import create_db_engine

_VALID_DB_URL = "postgresql+psycopg://licentra_app:secret_pw@127.0.0.1:5432/licentra"
_VALID_PROXY_SECRET = "test-proxy-shared-secret"
_VALID_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"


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
    monkeypatch.setenv("SECRET_KEY", _VALID_SECRET_KEY)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings = load_settings(env_file=None)
    assert settings.deployment_profile == "demo"
    assert _VALID_PROXY_SECRET not in repr(settings)
    assert _VALID_SECRET_KEY not in repr(settings)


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
        {"secret_key": None},
        {"secret_key": ""},
        {"secret_key": "   "},
        {"secret_key": "too-short-secret"},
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
        "secret_key": _VALID_SECRET_KEY,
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
        secret_key=_VALID_SECRET_KEY,  # type: ignore[arg-type]
    )
    assert valid.deployment_profile == "full"
    assert _VALID_PROXY_SECRET not in repr(valid)
    assert _VALID_SECRET_KEY not in repr(valid)

    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            demo_enabled=False,
            uploads_enabled=False,
            registration_enabled=True,
            ai_provider="gemini",
            proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
            secret_key=_VALID_SECRET_KEY,  # type: ignore[arg-type]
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
            secret_key=_VALID_SECRET_KEY,  # type: ignore[arg-type]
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
            secret_key=_VALID_SECRET_KEY,  # type: ignore[arg-type]
        )
    assert "PROXY_SHARED_SECRET" in str(exc_info.value)


@pytest.mark.parametrize("bad_key", [None, "", "   ", "short-key"])
def test_full_profile_requires_strong_secret_key(bad_key: str | None) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            demo_enabled=False,
            uploads_enabled=True,
            registration_enabled=True,
            ai_provider="disabled",
            proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
            secret_key=bad_key,  # type: ignore[arg-type]
        )
    assert "SECRET_KEY" in str(exc_info.value)
    if bad_key and bad_key.strip():
        assert bad_key not in str(exc_info.value)


@pytest.mark.parametrize("bad_key", ["   \t  ", "too-short-local-key"])
def test_local_profile_rejects_invalid_secret_key_when_set(bad_key: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="local",
            secret_key=bad_key,  # type: ignore[arg-type]
        )
    assert "SECRET_KEY" in str(exc_info.value)
    if bad_key.strip():
        assert bad_key not in str(exc_info.value)


def test_secret_key_32_char_boundary_and_redaction() -> None:
    boundary_key = "k" * 32
    padded_key = f"  {boundary_key}  "

    demo_settings = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="demo",
        demo_enabled=True,
        uploads_enabled=False,
        registration_enabled=False,
        ai_provider="fixture",
        proxy_shared_secret=_VALID_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=boundary_key,  # type: ignore[arg-type]
    )
    local_padded = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        secret_key=padded_key,  # type: ignore[arg-type]
    )
    for cfg in (demo_settings, local_padded):
        assert cfg.secret_key is not None
        assert boundary_key not in repr(cfg)
        assert boundary_key not in str(cfg)

    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            deployment_profile="local",
            secret_key="k" * 31,  # type: ignore[arg-type]
        )
    assert "SECRET_KEY" in str(exc_info.value)
    assert ("k" * 31) not in str(exc_info.value)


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


def test_storage_and_upload_limit_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    settings = load_settings(env_file=None)
    assert settings.storage_backend == "local"
    assert settings.storage_local_path == "./data/storage"
    assert settings.max_upload_mb == 10
    assert settings.max_pages == 40


def test_s3_storage_settings_validation_and_redaction() -> None:
    valid_s3 = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        storage_backend="s3",
        s3_endpoint="https://s3.example.invalid",
        s3_bucket="private-docs",
        s3_access_key_id="AKIA_FAKE_KEY",  # type: ignore[arg-type]
        s3_secret_access_key="FAKE_SECRET_VALUE",  # type: ignore[arg-type]
    )
    assert valid_s3.storage_backend == "s3"
    assert "AKIA_FAKE_KEY" not in repr(valid_s3)
    assert "FAKE_SECRET_VALUE" not in repr(valid_s3)

    # Empty strings (matching .env.example) are treated as unset for local.
    local_empty_s3 = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        storage_backend="local",
        s3_endpoint="",
        s3_bucket="",
        s3_access_key_id="",  # type: ignore[arg-type]
        s3_secret_access_key="",  # type: ignore[arg-type]
    )
    assert local_empty_s3.storage_backend == "local"

    # Missing required S3 settings fail without leaking secret values.
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            storage_backend="s3",
            s3_endpoint="https://s3.example.invalid",
            s3_secret_access_key="DO_NOT_LEAK_SECRET",  # type: ignore[arg-type]
        )
    assert "DO_NOT_LEAK_SECRET" not in str(exc_info.value)

    # Inconsistent S3 config on local backend is rejected.
    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            storage_backend="local",
            s3_bucket="unexpected-bucket",
        )

    # Invalid endpoint URLs and whitespace-only values are rejected.
    for bad_endpoint in ("ftp://s3.example.invalid", "https://", "https://u:p@s3.example.invalid"):
        with pytest.raises(ValidationError):
            Settings(
                database_url=_VALID_DB_URL,  # type: ignore[arg-type]
                storage_backend="s3",
                s3_endpoint=bad_endpoint,
                s3_bucket="b",
                s3_access_key_id="k",  # type: ignore[arg-type]
                s3_secret_access_key="s",  # type: ignore[arg-type]
            )

    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            storage_backend="local",
            storage_local_path="   ",
        )
    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            storage_backend="local",
            s3_bucket="   ",
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_upload_mb": 0},
        {"max_upload_mb": -1},
        {"max_pages": 0},
        {"max_pages": -5},
        {"storage_backend": "s3"},
        {"s3_bucket": "demo-should-reject"},
    ],
)
def test_demo_and_limit_storage_rejections(overrides: dict[str, object]) -> None:
    kwargs: dict[str, object] = {
        "database_url": _VALID_DB_URL,
        "deployment_profile": "demo",
        "demo_enabled": True,
        "uploads_enabled": False,
        "registration_enabled": False,
        "ai_provider": "fixture",
        "proxy_shared_secret": _VALID_PROXY_SECRET,
        "secret_key": _VALID_SECRET_KEY,
    }
    kwargs.update(overrides)
    with pytest.raises(ValidationError):
        Settings(**kwargs)  # type: ignore[arg-type]


def test_worker_mode_profile_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("WORKER_MODE", raising=False)

    # local: defaults to off, accepts off, rejects embedded/external.
    local = Settings(database_url=_VALID_DB_URL)  # type: ignore[arg-type]
    assert local.worker_mode is None
    assert local.effective_worker_mode == "off"
    assert (
        Settings(database_url=_VALID_DB_URL, worker_mode="off").effective_worker_mode  # type: ignore[arg-type]
        == "off"
    )
    for forbidden in ("embedded", "external"):
        with pytest.raises(ValidationError):
            Settings(
                database_url=_VALID_DB_URL,  # type: ignore[arg-type]
                worker_mode=forbidden,
            )

    # demo: defaults to off, accepts off, rejects embedded/external.
    demo_base: dict[str, object] = {
        "database_url": _VALID_DB_URL,
        "deployment_profile": "demo",
        "demo_enabled": True,
        "uploads_enabled": False,
        "registration_enabled": False,
        "ai_provider": "fixture",
        "proxy_shared_secret": _VALID_PROXY_SECRET,
        "secret_key": _VALID_SECRET_KEY,
    }
    demo = Settings(**demo_base)  # type: ignore[arg-type]
    assert demo.effective_worker_mode == "off"
    assert Settings(**{**demo_base, "worker_mode": "off"}).effective_worker_mode == "off"  # type: ignore[arg-type]
    for forbidden in ("embedded", "external"):
        with pytest.raises(ValidationError):
            Settings(**{**demo_base, "worker_mode": forbidden})  # type: ignore[arg-type]

    # full: defaults to embedded and accepts all three explicit modes.
    full_base: dict[str, object] = {
        "database_url": _VALID_DB_URL,
        "deployment_profile": "full",
        "demo_enabled": False,
        "uploads_enabled": True,
        "registration_enabled": True,
        "ai_provider": "disabled",
        "proxy_shared_secret": _VALID_PROXY_SECRET,
        "secret_key": _VALID_SECRET_KEY,
    }
    full = Settings(**full_base)  # type: ignore[arg-type]
    assert full.effective_worker_mode == "embedded"
    for mode in ("embedded", "external", "off"):
        explicit = Settings(**{**full_base, "worker_mode": mode})  # type: ignore[arg-type]
        assert explicit.effective_worker_mode == mode

    monkeypatch.setenv("DATABASE_URL", _VALID_DB_URL)
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "full")
    monkeypatch.setenv("DEMO_ENABLED", "false")
    monkeypatch.setenv("UPLOADS_ENABLED", "true")
    monkeypatch.setenv("AI_PROVIDER", "disabled")
    monkeypatch.setenv("PROXY_SHARED_SECRET", _VALID_PROXY_SECRET)
    monkeypatch.setenv("SECRET_KEY", _VALID_SECRET_KEY)
    monkeypatch.setenv("WORKER_MODE", "off")
    assert load_settings(env_file=None).effective_worker_mode == "off"

    with pytest.raises(ValidationError):
        Settings(
            database_url=_VALID_DB_URL,  # type: ignore[arg-type]
            worker_mode="invalid",  # type: ignore[arg-type]
        )
