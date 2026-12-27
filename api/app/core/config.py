import os
import re
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DeploymentProfile = Literal["local", "demo", "full"]
AiProvider = Literal["fixture", "gemini", "disabled"]

MIGRATION_URL_ENV = "MIGRATION_DATABASE_URL"
MIN_SECRET_KEY_LENGTH = 32
DEMO_SESSION_TTL_SECONDS = 24 * 3600
DEFAULT_SESSION_TTL_SECONDS = 7 * 24 * 3600
_ENV_KEY_RE = re.compile(rf"^\s*(?:export\s+)?{MIGRATION_URL_ENV}\s*=", re.IGNORECASE)
_REPO_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"


def _environ_has_key_ci(key: str) -> bool:
    target = key.upper()
    return any(existing.upper() == target for existing in os.environ)


class ConfigurationError(ValueError):
    """Raised when runtime configuration violates security or profile invariants."""


def _env_file_defines_key(env_file: Path, key_pattern: re.Pattern[str]) -> bool:
    if not env_file.is_file():
        return False
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        if raw_line.lstrip().startswith("#"):
            continue
        if key_pattern.match(raw_line):
            return True
    return False


def assert_migration_url_absent(*, env_file: Path | None = None) -> None:
    if _environ_has_key_ci(MIGRATION_URL_ENV):
        raise ConfigurationError(
            f"{MIGRATION_URL_ENV} must not be present in the running API environment."
        )
    if env_file is not None and _env_file_defines_key(env_file, _ENV_KEY_RE):
        raise ConfigurationError(
            f"{MIGRATION_URL_ENV} must not be present in the runtime environment file."
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    deployment_profile: DeploymentProfile = "local"
    app_origin: str = "http://localhost:5173"
    secret_key: SecretStr | None = None

    database_url: SecretStr
    db_disable_prepared_statements: bool = False
    proxy_shared_secret: SecretStr | None = None

    ai_provider: AiProvider = "disabled"
    gemini_api_key: SecretStr | None = None
    llm_model: str | None = None

    registration_enabled: bool = True
    uploads_enabled: bool = True
    demo_enabled: bool = False

    session_ttl_seconds: int | None = None

    @property
    def effective_session_ttl_seconds(self) -> int:
        if self.session_ttl_seconds is not None:
            return self.session_ttl_seconds
        if self.deployment_profile == "demo":
            return DEMO_SESSION_TTL_SECONDS
        return DEFAULT_SESSION_TTL_SECONDS

    @model_validator(mode="after")
    def validate_invariants(self) -> "Settings":
        if _environ_has_key_ci(MIGRATION_URL_ENV):
            raise ConfigurationError(
                f"{MIGRATION_URL_ENV} must not be present in the running API environment."
            )
        db_url = self.database_url.get_secret_value().strip()
        if not db_url:
            raise ValueError("DATABASE_URL must be set and non-empty.")
        if not db_url.startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must use the postgresql+psycopg:// scheme.")

        has_gemini_key = bool(
            self.gemini_api_key and self.gemini_api_key.get_secret_value().strip()
        )
        raw_proxy_secret = (
            self.proxy_shared_secret.get_secret_value()
            if self.proxy_shared_secret is not None
            else None
        )
        if raw_proxy_secret is not None and raw_proxy_secret != "" and not raw_proxy_secret.strip():
            raise ValueError("PROXY_SHARED_SECRET must not be whitespace-only.")
        has_proxy_secret = bool(raw_proxy_secret and raw_proxy_secret.strip())

        raw_secret_key = self.secret_key.get_secret_value() if self.secret_key is not None else None
        if raw_secret_key is not None and raw_secret_key != "" and not raw_secret_key.strip():
            raise ValueError("SECRET_KEY must not be whitespace-only.")
        secret_key_value = raw_secret_key.strip() if raw_secret_key else ""
        if secret_key_value and len(secret_key_value) < MIN_SECRET_KEY_LENGTH:
            raise ValueError(f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters.")
        has_secret_key = bool(secret_key_value)

        if self.deployment_profile == "demo":
            if not self.demo_enabled:
                raise ValueError("DEMO_ENABLED must be true when DEPLOYMENT_PROFILE=demo.")
            if self.uploads_enabled:
                raise ValueError("UPLOADS_ENABLED must be false when DEPLOYMENT_PROFILE=demo.")
            if self.registration_enabled:
                raise ValueError("REGISTRATION_ENABLED must be false when DEPLOYMENT_PROFILE=demo.")
            if self.ai_provider != "fixture":
                raise ValueError("AI_PROVIDER must be fixture when DEPLOYMENT_PROFILE=demo.")
            if has_gemini_key:
                raise ValueError("GEMINI_API_KEY must not be set when DEPLOYMENT_PROFILE=demo.")
            if not has_proxy_secret:
                raise ValueError(
                    "PROXY_SHARED_SECRET must be set and non-empty when DEPLOYMENT_PROFILE=demo."
                )
            if not has_secret_key:
                raise ValueError(
                    f"SECRET_KEY must be set and at least {MIN_SECRET_KEY_LENGTH} characters "
                    "when DEPLOYMENT_PROFILE=demo."
                )
        elif self.deployment_profile == "full":
            if self.demo_enabled:
                raise ValueError("DEMO_ENABLED must be false when DEPLOYMENT_PROFILE=full.")
            if not self.uploads_enabled:
                raise ValueError("UPLOADS_ENABLED must be true when DEPLOYMENT_PROFILE=full.")
            if self.ai_provider not in {"gemini", "disabled"}:
                raise ValueError(
                    "AI_PROVIDER must be gemini or disabled when DEPLOYMENT_PROFILE=full."
                )
            if not has_proxy_secret:
                raise ValueError(
                    "PROXY_SHARED_SECRET must be set and non-empty when DEPLOYMENT_PROFILE=full."
                )
            if not has_secret_key:
                raise ValueError(
                    f"SECRET_KEY must be set and at least {MIN_SECRET_KEY_LENGTH} characters "
                    "when DEPLOYMENT_PROFILE=full."
                )
        else:
            if self.demo_enabled:
                raise ValueError("DEMO_ENABLED must be false when DEPLOYMENT_PROFILE=local.")

        if self.session_ttl_seconds is not None:
            if self.session_ttl_seconds < 60:
                raise ValueError("SESSION_TTL_SECONDS must be at least 60 seconds.")
            if (
                self.deployment_profile == "demo"
                and self.session_ttl_seconds > DEMO_SESSION_TTL_SECONDS
            ):
                raise ValueError(
                    f"SESSION_TTL_SECONDS must not exceed {DEMO_SESSION_TTL_SECONDS} seconds "
                    "when DEPLOYMENT_PROFILE=demo."
                )

        return self


def load_settings(*, env_file: Path | None = _REPO_ROOT_ENV) -> Settings:
    target_env = env_file if env_file is not None and env_file.is_file() else None
    assert_migration_url_absent(env_file=target_env)
    return Settings(_env_file=target_env)  # type: ignore[call-arg]
