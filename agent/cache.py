"""File-backed review cache keyed by PR/diff and memory mode."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

from agent.models import PRInput, ReviewOutput

logger = logging.getLogger(__name__)


class ReviewCache:
    """Persistent JSON cache for PR reviews keyed by PR, diff, and memory state."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)

    @staticmethod
    def build_key(
        pr: PRInput,
        *,
        use_memory: bool,
        model: str,
        memory_fingerprint: str = "",
    ) -> str:
        """Build a deterministic SHA-256 cache key."""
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
        """Load a cached review if the file exists and is valid."""
        if not key or Path(key).name != key:
            logger.warning("Rejected invalid review cache key")
            return None

        path = self.cache_dir / f"{key}.json"

        if not path.is_file():
            return None

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            review = ReviewOutput.model_validate(raw)
            review.cached = True
            return review

        except (OSError, ValueError, TypeError) as exc:
            logger.warning(
                "Review cache read failed (%s)",
                type(exc).__name__,
            )
            return None

    def set(self, key: str, review: ReviewOutput) -> None:
        """Atomically persist a review to avoid partial JSON files."""
        if not key or Path(key).name != key:
            logger.warning("Rejected invalid review cache key")
            return

        temp_path: Path | None = None

        try:
            self.cache_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            path = self.cache_dir / f"{key}.json"

            to_store = review.model_copy(update={"cached": False})

            content = json.dumps(
                to_store.model_dump(),
                indent=2,
            )

            # Write to a temporary file in the same directory.
            # os.replace provides an atomic replacement on the same volume.
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.cache_dir,
                suffix=".tmp",
                prefix=".review-",
                delete=False,
            ) as temp_file:
                temp_path = Path(temp_file.name)
                temp_file.write(content)
                temp_file.flush()
                os.fsync(temp_file.fileno())

            os.replace(temp_path, path)
            temp_path = None

        except (OSError, TypeError, ValueError) as exc:
            logger.warning(
                "Review cache write failed (%s)",
                type(exc).__name__,
            )

        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove temporary cache file")

    def invalidate(self, key: str) -> bool:
        """Invalidate one cached review."""
        if not key or Path(key).name != key:
            return False

        path = self.cache_dir / f"{key}.json"

        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            logger.warning("Could not invalidate review cache entry")
            return False

    def clear(self) -> int:
        """Remove all cached review JSON files and return count deleted."""
        if not self.cache_dir.exists():
            return 0

        deleted = 0

        for item in self.cache_dir.glob("*.json"):
            try:
                item.unlink()
                deleted += 1
            except OSError:
                logger.warning("Could not remove a review cache entry")

        return deleted
