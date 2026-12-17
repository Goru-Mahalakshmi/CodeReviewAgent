"""File-backed review cache keyed by PR/diff and memory mode."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from agent.models import PRInput, ReviewOutput

logger = logging.getLogger(__name__)


class ReviewCache:
    """Persistent JSON cache for PR reviews keyed by PR, diff, and memory state."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir

    @staticmethod
    def build_key(
        pr: PRInput,
        *,
        use_memory: bool,
        model: str,
        memory_fingerprint: str = "",
    ) -> str:
        """Build deterministic SHA-256 cache key for a PR review request."""
        diff_hash = hashlib.sha256((pr.diff or "").encode("utf-8")).hexdigest()
        payload = json.dumps(
            {
                "pr_id": pr.pr_id or "",
                "title": pr.title,
                "author": pr.author,
                "repo": pr.repo,
                "diff_hash": diff_hash,
                "use_memory": use_memory,
                "model": model,
                "memory_fingerprint": memory_fingerprint,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> ReviewOutput | None:
        """Load cached ReviewOutput if present and valid."""
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            review = ReviewOutput.model_validate(raw)
            review.cached = True
            return review
        except Exception as exc:
            logger.warning("Failed to read review cache %s: %s", path.name, exc)
            return None

    def set(self, key: str, review: ReviewOutput) -> None:
        """Persist ReviewOutput to cache."""
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path = self.cache_dir / f"{key}.json"
            to_store = review.model_copy(update={"cached": False})
            path.write_text(
                json.dumps(to_store.model_dump(), indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to write review cache %s: %s", key, exc)

    def clear(self) -> int:
        """Remove all cached review files and return count deleted."""
        if not self.cache_dir.exists():
            return 0
        deleted = 0
        for item in self.cache_dir.glob("*.json"):
            try:
                item.unlink()
                deleted += 1
            except OSError:
                pass
        return deleted
