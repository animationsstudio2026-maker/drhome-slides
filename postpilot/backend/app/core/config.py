"""Application settings. Every secret comes from the environment (.env), never from code."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- core ---
    app_env: Literal["dev", "test", "prod"] = "dev"
    secret_key: str = Field(default="dev-insecure-secret-change-me", min_length=16)
    public_base_url: str = "http://localhost:8000"  # where the API is reachable (OAuth callbacks)
    web_base_url: str = "http://localhost:3000"  # where the UI is reachable
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    default_timezone: str = "America/Los_Angeles"
    log_level: str = "INFO"
    log_json: bool = False

    # --- data stores ---
    database_url: str = "sqlite:///./postpilot.db"
    redis_url: str = "redis://localhost:6379/0"

    # --- security ---
    # Comma-separated Fernet keys; the first encrypts, all decrypt (rotation).
    token_encryption_keys: str = ""
    session_ttl_hours: int = 24 * 14
    require_2fa_for_owners: bool = True
    password_min_length: int = 10
    login_rate_limit: int = 10  # attempts per window per ip+email
    login_rate_window_s: int = 15 * 60

    # --- publishing safety ---
    postpilot_mode: Literal["dry_run", "live"] = "dry_run"
    kill_switch: bool = False

    # --- bootstrap (optional): create the first owner on startup if no users exist ---
    owner_email: str | None = None
    owner_password: str | None = None

    # --- email ---
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "PostPilot <postpilot@localhost>"
    smtp_starttls: bool = True

    # --- publishing engine ---
    publish_max_attempts: int = 8  # transient failures before a publication is marked failed
    publish_lease_seconds: int = 15 * 60
    dispatcher_interval_s: float = 30.0
    missed_slot_grace_minutes: int = 60  # later than this, a queued post moves to its next slot
    coverage_days: int = 7  # the daily-minimum check looks this far ahead
    runway_alert_days: int = 3
    # Override platform quota defaults, JSON: {"youtube": {"uploads": 200, "units": 10000}}
    quota_overrides: dict[str, dict[str, int]] = Field(default_factory=dict)

    # --- media ---
    media_root: str = "./media"  # local storage (dev, and scratch space for workers)
    # Server folders the CLI/MCP may import from by path (comma list). Empty = path import off.
    import_roots: Annotated[list[str], NoDecode] = Field(default_factory=list)
    max_upload_mb: int = 4096
    storage_backend: Literal["auto", "local", "s3"] = "auto"  # auto: s3 when S3 keys are set
    ffmpeg_timeout_s: float = 1800.0
    ffmpeg_max_output_mb: int = 8192
    ffmpeg_preset: str = "medium"  # libx264 preset; "veryfast" trades size for speed
    media_auto_fix: bool = True  # make per-platform renditions before publishing
    media_retention_days: int = 0  # >0: delete files of finished posts after N days (small disks)
    media_loudnorm: bool = True  # two-pass loudness normalisation to -14 LUFS
    watch_interval_s: float = 60.0
    watch_settle_s: float = 30.0  # a file must be unchanged this long before import
    url_import_timeout_s: float = 600.0

    # --- object storage (S3 / R2 / MinIO) ---
    s3_endpoint_url: str | None = None
    s3_public_endpoint_url: str | None = None
    s3_region: str = "auto"
    s3_bucket: str = "postpilot"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None

    # --- platforms ---
    google_client_id: str | None = None
    google_client_secret: str | None = None
    youtube_chunk_size_mb: int = 8  # resumable upload chunk (multiple of 256 KiB)
    instagram_app_id: str | None = None
    instagram_app_secret: str | None = None
    instagram_api_version: str = "v25.0"
    instagram_upload_mode: str = "auto"  # auto | url | resumable
    instagram_poll_interval_s: float = 5.0
    instagram_max_wait_s: float = 300.0
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    tiktok_chunk_size_mb: int = 10  # 5-64 MB
    tiktok_video_source: str = "file"  # file (chunked upload) | url (needs a verified domain)
    tiktok_poll_interval_s: float = 5.0
    tiktok_max_wait_s: float = 300.0

    # --- AI ---
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"

    # --- monitoring ---
    sentry_dsn: str | None = None

    @field_validator("cors_origins", "import_roots", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str):
            v = v.strip()
            if v.startswith("["):
                return json.loads(v)
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @property
    def oauth_redirect_base(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/v1/oauth"

    def platform_configured(self, platform: str) -> bool:
        pairs = {
            "youtube": (self.google_client_id, self.google_client_secret),
            "instagram": (self.instagram_app_id, self.instagram_app_secret),
            "tiktok": (self.tiktok_client_key, self.tiktok_client_secret),
        }
        return all(pairs.get(platform, (None, None)))

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def cookie_secure(self) -> bool:
        return self.app_env == "prod" or self.web_base_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
