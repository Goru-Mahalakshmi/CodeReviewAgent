"""Shared helpers for the demo scripts."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent.config import Settings  # noqa: E402
from memory.hindsight_client import HindsightMemoryService  # noqa: E402

PR_DIR = REPO_ROOT / "data" / "prs"
BANK_FILE = REPO_ROOT / "data" / "demo_bank.txt"


def setup() -> Settings:
    """UTF-8 console output (Windows) plus settings from .env."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings = Settings.from_env(REPO_ROOT / ".env")
    if not settings.hindsight_api_key or not settings.groq_api_key:
        sys.exit("Error: HINDSIGHT_API_KEY and GROQ_API_KEY must be set in .env")
    return settings


def load_prs() -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(PR_DIR.glob("pr-*.json"))]


def new_empty_bank(memory: HindsightMemoryService, settings: Settings) -> str:
    """Create a timestamped empty demo bank and remember its id."""
    bank = memory.create_fresh_bank(prefix=f"{settings.hindsight_bank_id}-demo")
    if not memory.ensure_bank(bank):
        sys.exit("Error: Hindsight did not create the bank. Check the warning above.")
    BANK_FILE.write_text(bank, encoding="utf-8")
    return bank


def saved_bank() -> str:
    if not BANK_FILE.exists():
        sys.exit("Error: no bank yet. Run scripts/reset_demo_bank.py first.")
    return BANK_FILE.read_text(encoding="utf-8").strip()
