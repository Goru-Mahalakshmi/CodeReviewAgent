"""Pre-demo checklist. Run before presenting:  python scripts/preflight.py

Checks keys, Groq model ids, the dataset and the demo bank. It never prints key values.
The real Hindsight and Band calls are tested by scripts/live_memory_check.py and the Band adapter.

    python scripts/preflight.py            # includes one call to Groq's model list
    python scripts/preflight.py --offline  # no network
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent.config import Settings  # noqa: E402

GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
PR_KEYS = {"pr_id", "title", "author", "files_changed", "diff", "human_review_comments", "outcomes"}


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def is_set(value: str | None) -> bool:
    """True for a real value; empty text and the `your_..._here` placeholders count as unset."""
    text = (value or "").strip()
    return bool(text) and not text.lower().startswith("your_")


def fetch_groq_models(api_key: str) -> set[str]:
    response = httpx.get(GROQ_MODELS_URL, headers={"Authorization": f"Bearer {api_key}"}, timeout=20.0)
    response.raise_for_status()
    return {item["id"] for item in response.json().get("data", []) if isinstance(item, dict) and "id" in item}


def count_valid_prs(pr_dir: Path) -> int:
    valid = 0
    for path in sorted(pr_dir.glob("pr-*.json")):
        try:
            if PR_KEYS <= set(json.loads(path.read_text(encoding="utf-8"))):
                valid += 1
        except (OSError, ValueError):
            continue
    return valid


def run_checks(
    settings: Any,
    *,
    env_exists: bool,
    groq_models: set[str] | None,
    band_installed: bool,
    pr_dir: Path,
    bank_file: Path,
) -> list[Check]:
    """Pure function: everything it needs is passed in, so it can be tested without a network."""
    checks = [
        Check(".env file", env_exists, "found" if env_exists else "missing (copy .env.example to .env)", False),
        Check("GROQ_API_KEY", is_set(settings.groq_api_key), "set" if is_set(settings.groq_api_key) else "not set"),
        Check(
            "HINDSIGHT_API_KEY",
            is_set(settings.hindsight_api_key),
            "set" if is_set(settings.hindsight_api_key) else "not set",
        ),
    ]
    band_ok = is_set(settings.band_agent_id) and is_set(settings.band_api_key)
    checks.append(
        Check(
            "Band credentials",
            band_ok,
            "set" if band_ok else "not set (dashboard works without Band, the Band room does not)",
            False,
        )
    )
    checks.append(
        Check(
            "band-sdk installed",
            band_installed,
            "yes" if band_installed else "no (pip install -r requirements.txt)",
            False,
        )
    )

    if groq_models is None:
        checks.append(Check("Groq models listed", True, "skipped", False))
    else:
        wanted = [settings.groq_model, settings.groq_fallback_model, settings.groq_last_resort_model]
        missing = [model for model in wanted if model not in groq_models]
        checks.append(
            Check(
                "Groq models listed",
                not missing,
                "all three found" if not missing else "not listed: " + ", ".join(missing),
            )
        )

    valid = count_valid_prs(pr_dir)
    checks.append(Check("Synthetic PRs", valid >= 15, f"{valid} valid files (need at least 15)"))
    checks.append(
        Check(
            "Demo bank", bank_file.exists(), "ready" if bank_file.exists() else "run scripts/reset_demo_bank.py", False
        )
    )
    return checks


def render(checks: list[Check]) -> str:
    lines = []
    for check in checks:
        tag = "OK  " if check.ok else ("FAIL" if check.required else "warn")
        lines.append(f"[{tag}] {check.name}: {check.detail}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="skip the Groq model list call")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    env_path = REPO_ROOT / ".env"
    settings = Settings.from_env(env_path)
    models: set[str] | None = None
    if not args.offline and is_set(settings.groq_api_key):
        try:
            models = fetch_groq_models(settings.groq_api_key)
        except httpx.HTTPError as exc:
            print(f"[FAIL] Groq model list: {type(exc).__name__} (check the key and your network)")
            return 1

    checks = run_checks(
        settings,
        env_exists=env_path.exists(),
        groq_models=models,
        band_installed=importlib.util.find_spec("band") is not None,
        pr_dir=REPO_ROOT / "data" / "prs",
        bank_file=REPO_ROOT / "data" / "demo_bank.txt",
    )
    print(render(checks))
    failed = [c for c in checks if c.required and not c.ok]
    print("\nReady for the live checks." if not failed else f"\n{len(failed)} required check(s) failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
