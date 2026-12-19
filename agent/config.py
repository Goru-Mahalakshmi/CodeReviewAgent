"""Configuration and logging setup for CodeReviewAgent."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

MAX_COMPLETION_TOKENS_CAP = 16384
BankMode = Literal["demo", "dev", "fresh"]


def configure_logging(level: str = "INFO") -> None:
    """Configure structured application logging without exposing secrets."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=numeric_level,
            format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        )
    else:
        root.setLevel(numeric_level)


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    groq_api_key: str
    groq_model: str
    groq_fallback_model: str
    groq_last_resort_model: str
    groq_max_tokens: int
    hindsight_api_key: str
    hindsight_base_url: str
    hindsight_bank_id: str
    hindsight_bank_mode: BankMode
    band_agent_id: str
    band_api_key: str
    band_rest_url: str
    band_ws_url: str
    review_cache_dir: Path
    max_diff_chars: int
    max_retries: int
    base_backoff_seconds: float
    rejection_suppress_threshold: int
    recurring_escalate_threshold: int
    log_level: str

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> "Settings":
        """Load settings from `.env` (if present) and process environment."""
        load_dotenv(dotenv_path=env_path, override=False)
        log_level = os.getenv("LOG_LEVEL", "INFO").strip() or "INFO"
        configure_logging(log_level)

        requested_tokens = int(os.getenv("GROQ_MAX_TOKENS", "8192"))
        capped_tokens = max(256, min(requested_tokens, MAX_COMPLETION_TOKENS_CAP))

        raw_mode = os.getenv("HINDSIGHT_BANK_MODE", "demo").strip().lower() or "demo"
        bank_mode: BankMode = (
            raw_mode if raw_mode in {"demo", "dev", "fresh"} else "demo"  # type: ignore[assignment]
        )

        return cls(
            groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
            groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b",
            groq_fallback_model=os.getenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b").strip() or "qwen/qwen3.8-27b",
            groq_last_resort_model=os.getenv("GROQ_LAST_RESORT_MODEL", "openai/gpt-oss-20b").strip()
            or "openai/gpt-oss-20b",
            groq_max_tokens=capped_tokens,
            hindsight_api_key=os.getenv("HINDSIGHT_API_KEY", "").strip(),
            hindsight_base_url=os.getenv("HINDSIGHT_BASE_URL", "https://api.hindsight.vectorize.io").strip()
            or "https://api.hindsight.vectorize.io",
            hindsight_bank_id=os.getenv("HINDSIGHT_BANK_ID", "payflow-orders-team").strip() or "payflow-orders-team",
            hindsight_bank_mode=bank_mode,
            band_agent_id=os.getenv("BAND_AGENT_ID", "").strip(),
            band_api_key=os.getenv("BAND_API_KEY", "").strip(),
            band_rest_url=os.getenv("BAND_REST_URL", "https://app.band.ai").strip() or "https://app.band.ai",
            band_ws_url=os.getenv("BAND_WS_URL", "wss://app.band.ai/api/v1/socket/websocket").strip()
            or "wss://app.band.ai/api/v1/socket/websocket",
            review_cache_dir=Path(os.getenv("REVIEW_CACHE_DIR", ".cache/reviews").strip() or ".cache/reviews"),
            max_diff_chars=int(os.getenv("MAX_DIFF_CHARS", "28000")),
            max_retries=int(os.getenv("GROQ_MAX_RETRIES", "3")),
            base_backoff_seconds=float(os.getenv("GROQ_BASE_BACKOFF", "1.0")),
            rejection_suppress_threshold=max(1, int(os.getenv("REJECTION_SUPPRESS_THRESHOLD", "2"))),
            recurring_escalate_threshold=max(2, int(os.getenv("RECURRING_ESCALATE_THRESHOLD", "3"))),
            log_level=log_level,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings.from_env()
