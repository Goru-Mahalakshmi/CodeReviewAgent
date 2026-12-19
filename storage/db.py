"""Stores every review, comment and accept/reject, and computes metrics from those rows.

A `run_id` groups one replay (we use the Hindsight bank id), so runs never mix.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.models import PRInput, ReviewOutput
from memory.schemas import extract_module_from_path

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "reviews.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    pr_id TEXT NOT NULL,
    title TEXT,
    author TEXT,
    use_memory INTEGER NOT NULL,
    model_used TEXT,
    memory_status TEXT,
    summary TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS comments (
    review_id INTEGER NOT NULL REFERENCES reviews(id),
    comment_id TEXT NOT NULL,
    file TEXT,
    line INTEGER,
    severity TEXT,
    category TEXT,
    comment TEXT,
    suggested_fix TEXT,
    memory_basis TEXT,
    accepted INTEGER,
    reason TEXT,
    PRIMARY KEY (review_id, comment_id)
);

CREATE INDEX IF NOT EXISTS idx_reviews_run_pr
ON reviews(run_id, pr_id, use_memory, id);

CREATE INDEX IF NOT EXISTS idx_comments_review
ON comments(review_id);

CREATE INDEX IF NOT EXISTS idx_comments_id
ON comments(comment_id);
"""

LOW_SEVERITIES = frozenset({"low", "nit"})


def _ratio(part: int, whole: int) -> float | None:
    """Return a rounded ratio, or None when the denominator is zero."""
    return round(part / whole, 4) if whole else None


class ReviewStore:
    """Small wrapper around one SQLite file."""

    def __init__(self, path: Path | str = DEFAULT_DB_PATH) -> None:
        db_path = Path(path)
        db_path.parent.mkdir(parents=True, exist_ok=True)

        self.conn = sqlite3.connect(db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row

        # SQLite does not enforce foreign keys unless explicitly enabled.
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        """Close the SQLite connection."""
        self.conn.close()

    def save_review(
        self,
        run_id: str,
        pr: PRInput,
        review: ReviewOutput,
        *,
        use_memory: bool,
    ) -> list[dict[str, Any]]:
        """Insert a review and its comments. Returns comments with their new ids."""
        saved: list[dict[str, Any]] = []

        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO reviews (
                    run_id, pr_id, title, author, use_memory,
                    model_used, memory_status, summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    pr.pr_id,
                    pr.title,
                    pr.author,
                    int(use_memory),
                    review.model_used,
                    review.memory_status,
                    review.summary,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

            for index, item in enumerate(review.comments, start=1):
                row = item.model_dump()
                row["id"] = f"{pr.pr_id}-c{index}"

                self.conn.execute(
                    """
                    INSERT INTO comments (
                        review_id, comment_id, file, line, severity,
                        category, comment, suggested_fix, memory_basis
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cur.lastrowid,
                        row["id"],
                        item.file,
                        item.line,
                        item.severity,
                        item.category,
                        item.comment,
                        item.suggested_fix,
                        item.memory_basis,
                    ),
                )

                saved.append(row)

        return saved

    def save_feedback(
        self,
        run_id: str,
        pr_id: str,
        comment_id: str,
        accepted: bool,
        reason: str | None = None,
    ) -> bool:
        """Attach feedback to the latest memory-enabled review of this PR.

        Returns True only when exactly one comment was updated.
        """
        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE comments
                SET accepted = ?, reason = ?
                WHERE comment_id = ?
                  AND review_id = (
                      SELECT MAX(id)
                      FROM reviews
                      WHERE run_id = ?
                        AND pr_id = ?
                        AND use_memory = 1
                  )
                """,
                (int(accepted), reason, comment_id, run_id, pr_id),
            )

        return cur.rowcount == 1

    def comment(
        self,
        run_id: str,
        pr_id: str,
        comment_id: str,
    ) -> dict[str, Any] | None:
        """Return the latest memory-enabled comment with this id."""
        row = self.conn.execute(
            """
            SELECT c.*
            FROM comments c
            JOIN reviews r ON r.id = c.review_id
            WHERE r.run_id = ?
              AND r.pr_id = ?
              AND r.use_memory = 1
              AND c.comment_id = ?
            ORDER BY r.id DESC
            LIMIT 1
            """,
            (run_id, pr_id, comment_id),
        ).fetchone()

        return dict(row) if row else None

    def metrics(
        self,
        run_id: str,
        *,
        use_memory: bool = True,
    ) -> list[dict[str, Any]]:
        """Return per-PR metrics in replay order.

        Uses the first review of each PR for review-quality metrics.
        Acceptance rate uses feedback from the latest review of that PR
        matching the requested memory setting.
        Custom diffs are skipped.
        """
        reviews = self.conn.execute(
            """
            SELECT *
            FROM reviews
            WHERE id IN (
                SELECT MIN(id)
                FROM reviews
                WHERE run_id = ?
                  AND use_memory = ?
                  AND pr_id NOT LIKE 'custom-%'
                GROUP BY pr_id
            )
            ORDER BY id
            """,
            (run_id, int(use_memory)),
        ).fetchall()

        seen: set[tuple[str, str]] = set()
        series: list[dict[str, Any]] = []

        for review in reviews:
            rows = self.conn.execute(
                "SELECT * FROM comments WHERE review_id = ?",
                (review["id"],),
            ).fetchall()

            # Team alerts are excluded from ordinary review-comment metrics.
            real = [row for row in rows if (row["category"] or "").strip().lower() != "team_escalation"]

            keys = [
                (
                    extract_module_from_path(row["file"] or ""),
                    (row["category"] or "").strip().lower(),
                )
                for row in real
            ]

            # Only use ratings from the latest matching review.
            rated = [
                row["accepted"]
                for row in self.conn.execute(
                    """
                    SELECT c.accepted
                    FROM comments c
                    JOIN reviews r ON r.id = c.review_id
                    WHERE r.id = (
                        SELECT MAX(id)
                        FROM reviews
                        WHERE run_id = ?
                          AND pr_id = ?
                          AND use_memory = ?
                    )
                    AND c.accepted IS NOT NULL
                    """,
                    (run_id, review["pr_id"], int(use_memory)),
                )
            ]

            series.append(
                {
                    "pr_id": review["pr_id"],
                    "model_used": review["model_used"],
                    "total_comments": len(real),
                    "team_alerts": len(rows) - len(real),
                    "memory_informed_ratio": _ratio(
                        sum(bool(row["memory_basis"]) for row in real),
                        len(real),
                    ),
                    "repeated_comment_rate": _ratio(
                        sum(key in seen for key in keys),
                        len(keys),
                    ),
                    "low_severity_share": _ratio(
                        sum((row["severity"] or "").strip().lower() in LOW_SEVERITIES for row in real),
                        len(real),
                    ),
                    "acceptance_rate": _ratio(
                        sum(rated),
                        len(rated),
                    ),
                }
            )

            seen.update(keys)

        return series
