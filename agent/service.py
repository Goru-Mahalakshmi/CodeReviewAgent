"""One service shared by the API and the Band adapter.

All work runs on a single thread, which keeps SQLite and the sync Hindsight client safe.
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from agent.config import get_settings
from agent.models import PRInput
from agent.reviewer import CodeReviewer
from storage.db import ReviewStore

DATA = Path(__file__).resolve().parent.parent / "data"


class ReviewService:
    """Coordinates reviews, feedback, Hindsight memory, and metrics."""

    def __init__(
        self,
        reviewer: CodeReviewer | None = None,
        store_path: Path | str = DATA / "reviews.db",
        bank: str | None = None,
    ) -> None:
        self._pool = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="review-service",
        )
        self._closed = False
        self.reviewer = reviewer or CodeReviewer(get_settings())
        self._bank = bank
        self.store = self._run(ReviewStore, store_path)

    def _run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run an operation on the service's single worker thread."""
        if self._closed:
            raise RuntimeError("ReviewService is already closed")

        return self._pool.submit(fn, *args, **kwargs).result()

    @property
    def bank(self) -> str:
        """Return the demo bank from reset/run_demo, else the .env bank."""
        if self._bank:
            return self._bank

        saved = DATA / "demo_bank.txt"

        if saved.exists():
            bank = saved.read_text(encoding="utf-8").strip()
            if bank:
                return bank

        return get_settings().hindsight_bank_id

    def prs(self) -> list[dict[str, Any]]:
        """Load the available demo pull requests."""
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((DATA / "prs").glob("pr-*.json"))]

    def review(
        self,
        use_memory: bool,
        pr_id: str | None = None,
        diff: str | None = None,
    ) -> dict[str, Any]:
        """Review a demo PR or a supplied custom diff."""
        if diff:
            # Stable across restarts; do not use Python's randomized hash().
            custom_id = "custom-" + hashlib.sha1(diff.encode("utf-8")).hexdigest()[:8]

            pr = PRInput(
                pr_id=pr_id or custom_id,
                title="Custom diff",
                diff=diff,
            )
        else:
            data = next(
                (item for item in self.prs() if item["pr_id"] == pr_id),
                None,
            )

            if data is None:
                raise KeyError(f"unknown pr_id: {pr_id}")

            pr = PRInput(
                **{
                    key: data[key]
                    for key in (
                        "pr_id",
                        "title",
                        "author",
                        "files_changed",
                        "diff",
                    )
                }
            )

        def work() -> dict[str, Any]:
            # Resolve the bank once so review and persistence use the same bank.
            bank = self.bank

            out = self.reviewer.review_pr(
                pr,
                use_memory=use_memory,
                bank_id=bank,
            )

            comments = self.store.save_review(
                bank,
                pr,
                out,
                use_memory=use_memory,
            )

            return {
                "pr_id": pr.pr_id,
                "model_used": out.model_used,
                "memory_status": out.memory_status,
                "summary": out.summary,
                "comments": comments,
                "escalations": out.escalations,
            }

        return self._run(work)

    def feedback(
        self,
        pr_id: str,
        comment_id: str,
        accepted: bool,
        reason: str | None = None,
    ) -> bool:
        """Record feedback in Hindsight and SQLite."""

        def work() -> bool:
            # Capture the bank once for the entire feedback operation.
            bank = self.bank

            row = self.store.comment(
                bank,
                pr_id,
                comment_id,
            )

            if row is None:
                raise KeyError(f"unknown comment: {comment_id}")

            author = next(
                (item.get("author", "") for item in self.prs() if item["pr_id"] == pr_id),
                "",
            )

            result = self.reviewer.record_feedback(
                pr_id,
                comment_id,
                accepted,
                reason,
                category=row["category"],
                file_path=row["file"],
                comment_text=row["comment"],
                bank_id=bank,
                author=author,
            )

            if not result or not result.get("success"):
                raise RuntimeError("Hindsight did not save the feedback")

            saved = self.store.save_feedback(
                bank,
                pr_id,
                comment_id,
                accepted,
                reason,
            )

            if not saved:
                raise RuntimeError("Feedback was saved to Hindsight but could not be updated in SQLite")

            return True

        return self._run(work)


    def learned(self) -> dict[str, Any]:
        """Return learned conventions, mistakes, feedback, and decisions."""

        def work() -> dict[str, Any]:
            bank = self.bank

            summary = self.reviewer.get_learned_summary(
                bank_id=bank,
            )

            memories = summary.by_type

            texts = {
                key: [memory.text for memory in items]
                for key, items in memories.items()
            }

            feedback_memories = memories.get("feedback_outcome", [])

            rejected_patterns = []

            for memory in feedback_memories:
                metadata = getattr(memory, "metadata", None) or {}
                outcome = str(metadata.get("outcome", "")).upper()

                # Use structured metadata whenever available.
                if outcome == "REJECTED":
                    rejected_patterns.append(memory.text)

                # Support older memories without outcome metadata.
                elif not outcome:
                    text = memory.text.upper()
                    if ": REJECTED." in text:
                        rejected_patterns.append(memory.text)

            return {
                "summary": summary.reflection_text,
                "memory_status": summary.memory_status,
                "conventions": texts.get("team_convention", []),
                "recurring_mistakes": texts.get("recurring_mistake", []),
                "rejected_patterns": rejected_patterns,
                "decisions": texts.get("past_decision", []),
            }

        return self._run(work)

    def metrics(self) -> dict[str, Any]:
        """Return review metrics for the active Hindsight bank."""

        def work() -> dict[str, Any]:
            bank = self.bank
            return {
                "prs": self.store.metrics(bank),
            }

        return self._run(work)

    def close(self) -> None:
        """Close SQLite and shut down the worker thread safely."""
        if self._closed:
            return

        try:
            self._pool.submit(self.store.close).result()
        finally:
            self._closed = True
            self._pool.shutdown(wait=True)

    def __enter__(self) -> ReviewService:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()
