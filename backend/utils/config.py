"""Environment-driven configuration. Secrets are only ever read from the environment."""
import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    database_path: Path
    output_dir: Path
    input_dir: Path          # local reference images live here (read-only for the API)
    prompts_dir: Path
    audio_dir: Path          # licensed ASMR sound assets
    video_provider: str
    magic_hour_api_key: str
    magic_hour_base_url: str
    magic_hour_model: str
    magic_hour_resolution: str
    magic_hour_audio: bool
    max_concurrent_jobs: int
    poll_interval_s: int
    job_timeout_s: int
    daily_max_tasks: int      # 0 = unlimited
    daily_max_credits: int    # 0 = unlimited
    http_timeout_s: int
    max_retries: int
    auto_assemble: bool

    def __repr__(self) -> str:  # never leak the key
        return "Settings(<redacted>)"


def load_settings() -> Settings:
    return Settings(
        database_path=Path(os.getenv("DATABASE_PATH", "./data/factory.db")),
        output_dir=Path(os.getenv("OUTPUT_DIR", "./outputs")),
        input_dir=Path(os.getenv("INPUT_DIR", "./inputs")),
        prompts_dir=Path(os.getenv("PROMPTS_DIR", "./prompts")),
        audio_dir=Path(os.getenv("AUDIO_DIR", "./assets/audio")),
        video_provider=os.getenv("VIDEO_PROVIDER", "mock").strip().lower(),
        magic_hour_api_key=os.getenv("MAGIC_HOUR_API_KEY", "").strip(),
        magic_hour_base_url=os.getenv("MAGIC_HOUR_BASE_URL", "https://api.magichour.ai").rstrip("/"),
        magic_hour_model=os.getenv("MAGIC_HOUR_MODEL", "default"),
        magic_hour_resolution=os.getenv("MAGIC_HOUR_RESOLUTION", "720p"),
        magic_hour_audio=_bool("MAGIC_HOUR_AUDIO", False),
        max_concurrent_jobs=max(1, _int("MAX_CONCURRENT_JOBS", 2)),
        poll_interval_s=max(1, _int("POLL_INTERVAL_SECONDS", 10)),
        job_timeout_s=_int("JOB_TIMEOUT_SECONDS", 1800),
        daily_max_tasks=_int("DAILY_MAX_TASKS", 50),
        daily_max_credits=_int("DAILY_MAX_CREDITS", 0),
        http_timeout_s=_int("HTTP_TIMEOUT_SECONDS", 30),
        max_retries=_int("HTTP_MAX_RETRIES", 4),
        auto_assemble=_bool("AUTO_ASSEMBLE", True),
    )


settings = load_settings()
