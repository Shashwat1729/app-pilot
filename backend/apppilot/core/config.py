"""Validated runtime configuration (env / .env). No secrets are hardcoded."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    data_dir: Path = Path("./data")
    database_url: str = "sqlite+aiosqlite:///./data/apppilot.db"

    # auth: "local" = single implicit user (bind to localhost only); "token" = bearer tokens
    auth_mode: Literal["local", "token"] = "local"
    bootstrap_admin_token: SecretStr | None = None
    bootstrap_token_ttl_days: int = Field(default=0, ge=0, le=3650)  # 0 = valid while BOOTSTRAP_ADMIN_TOKEN is set
    secrets_key: SecretStr | None = None  # Fernet key for credential storage

    default_execution_provider: str = "playwright"
    default_inference_provider: str = "local"
    trusted_signers: list[str] = []  # fingerprints of skill-package signing keys you trust (obtained out-of-band)
    embedding_model: str | None = None  # optional sentence-transformers model for semantic skill matching
    browser_headless: bool = True
    browser_slow_mo_ms: int = 0
    browser_video_dir: str | None = None  # set to film every browser session (used by scripts/record_teach_and_use.py)
    step_timeout_ms: int = 8000
    task_timeout_s: int = 180

    # demo applications (served by the backend process under /demo/*)
    demo_apps_enabled: bool = True
    public_base_url: str = "http://127.0.0.1:8000"
    # Extra Host header names accepted (DNS-rebinding defence); localhost/127.0.0.1 and the PUBLIC_BASE_URL host are always allowed.
    # Comma-separated or a JSON list.
    trusted_hosts: Annotated[list[str], NoDecode] = ["backend"]

    @field_validator("trusted_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, v: object) -> object:
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                import json
                return json.loads(s)
            return [h.strip() for h in s.split(",") if h.strip()]
        return v

    # budgets
    max_task_steps: int = 200
    rate_limit_per_minute: int = 60  # task submissions per user per minute
    auto_create_schema: bool = True  # dev convenience; production should run `alembic upgrade head`

    # Moss retrieval (SDK quick-start only: project id + project key + index name). Optional; advisory memory only.
    moss_project_id: str | None = None
    moss_project_key: SecretStr | None = None
    moss_retrieval_enabled: bool = False  # query a Moss index for advisory notes (sends the redacted request text to Moss)
    moss_index_name: str = "agent-memory-context"
    moss_top_k: int = 3
    # Moss Inference / Tasks (same project id + key). Both off unless explicitly enabled; Tasks needs a PUBLIC start URL.
    moss_inference_enabled: bool = False
    moss_inference_model: str = "moss/fastlane-1"
    moss_routing_enabled: bool = False  # let Moss Inference choose the skill and read its inputs (sends the redacted request text and skill definitions to Moss)
    moss_routing_model: str = "anthropic/claude-haiku-5.5"  # see experiments/routing/RESULTS.md for how this was chosen
    moss_tasks_enabled: bool = False
    moss_tasks_model: str = "moss-balanced"
    moss_task_max_cost_usd: float = 0.5
    # Soft cap on the estimated cost of routing and semantic-check calls, per workspace, over its whole life. Unset: no cap.
    moss_budget_usd: float | None = Field(default=None, ge=0)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"])

    @field_validator("log_level")
    @classmethod
    def _lvl(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("invalid log level")
        return v

    @model_validator(mode="after")
    def _prod_checks(self) -> Settings:
        if self.app_env == "production" and self.auth_mode == "local":
            raise ValueError("auth_mode=local is not allowed when APP_ENV=production")
        if self.app_env == "production" and self.demo_apps_enabled:
            raise ValueError("demo apps contain a deliberate prompt-injection string and must be disabled (DEMO_APPS_ENABLED=false) in production")
        return self

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profiles"


@lru_cache
def get_settings() -> Settings:
    return Settings()
