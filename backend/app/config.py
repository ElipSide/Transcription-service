from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = "postgresql+asyncpg://transcribe:transcribe@localhost:5432/transcribe"

    # Auth
    secret_key: str = "change-me"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14
    algorithm: str = "HS256"

    # DiarService (port 8443 is HTTPS / nginx with a self-signed cert)
    diar_base_url: str = "https://109.202.9.107:8443/diaraudio"
    diar_ws_url: str = "wss://109.202.9.107:8443/diaraudio"
    diar_upload_timeout: int = 360
    diar_verify_ssl: bool = False  # self-signed cert -> skip verification
    # How often the reconciler pings DiarService and flushes the waiting queue.
    diar_health_interval: int = 15
    diar_health_timeout: float = 6.0
    # If DiarService sends no status frame for this long, consider the task stuck,
    # re-queue the job and free the slot (prevents one dead task from freezing a
    # concurrency slot forever).
    diar_stream_idle_timeout: int = 900
    # How many files may be normalized/recognized at once. The rest wait in the
    # queue (DiarService itself processes one at a time anyway).
    max_concurrent_jobs: int = 2

    # Which recognition engine jobs run on: "diar" (whisper.cpp + NeMo behind
    # DiarService) or "gigaam" (GigaAM v3 + pyannote in the voice-bot stack —
    # Russian only, models already live in GPU on the same host).
    asr_engine: str = "diar"

    # GigaAM engine (ASR-сервис голосового бота на 109.202.9.107). Direct port
    # 16389 is firewalled; reach it through the same 8443 nginx as DiarService
    # (location /asr/ -> 127.0.0.1:16389, see README).
    gigaam_base_url: str = "https://109.202.9.107:8443/asr"
    gigaam_ws_url: str = "wss://109.202.9.107:8443/asr"
    gigaam_verify_ssl: bool = False  # self-signed cert -> skip verification
    # False -> сервису уходит "diarize": false: файл транскрибируется целиком
    # через longform (VAD + GigaAM на GPU), одним спикером, без pyannote.
    # True -> полный пайплайн с pyannote-диаризацией (тоже на GPU; по замерам
    # прода весь пайплайн в ~7-17x быстрее реального времени).
    gigaam_diarize: bool = True
    gigaam_health_timeout: float = 6.0
    # No WS frame (status/segment) for this long during recognition -> consider
    # the task stuck, re-queue the job. Diarization of long files can be silent
    # for minutes, so keep this generous.
    gigaam_idle_timeout: int = 900

    # DeepSeek
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"

    # Storage
    storage_dir: str = "storage"
    max_file_size: int = 2 * 1024 * 1024 * 1024
    chunk_dir: str = "storage/chunks"

    # Retention: source audio is dropped once the job is done and old enough.
    # Results (PDFs, transcript text/segments) are kept indefinitely.
    audio_retention_days: int = 2
    chunk_retention_hours: int = 24
    cleanup_interval_minutes: int = 60
    # Anonymous sessions: guest accounts and everything they produced are wiped
    # this long after the session started.
    guest_retention_hours: int = 24

    # ffmpeg
    ffmpeg_bin: str = "ffmpeg"

    # CORS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def storage_path(self) -> Path:
        p = Path(self.storage_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def chunk_path(self) -> Path:
        p = Path(self.chunk_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
