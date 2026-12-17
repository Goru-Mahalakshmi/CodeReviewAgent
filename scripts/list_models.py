"""List available Groq model IDs from https://api.groq.com/openai/v1/models."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

MODELS_URL = "https://api.groq.com/openai/v1/models"
TARGET_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b")


def main() -> int:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    load_dotenv(dotenv_path=env_path, override=False)
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        print("Error: GROQ_API_KEY is missing or empty in .env", file=sys.stderr)
        return 1

    try:
        response = httpx.get(
            MODELS_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"Error querying Groq models endpoint: {exc}", file=sys.stderr)
        return 1

    payload = response.json()
    model_ids = sorted(
        item["id"] for item in payload.get("data", []) if isinstance(item, dict) and "id" in item
    )

    print(f"Found {len(model_ids)} Groq models:")
    for model_id in model_ids:
        print(f"- {model_id}")

    print("\nTarget model availability:")
    model_set = set(model_ids)
    for target in TARGET_MODELS:
        status = "YES" if target in model_set else "NO"
        print(f"- {target}: {status}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
