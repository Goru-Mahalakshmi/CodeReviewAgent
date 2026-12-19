
"""Phase 3 learning behaviors: rejection suppression, recurring-pattern escalation, and metrics."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.config import Settings, get_settings
from agent.models import ParsedDiff, PRInput, ReviewComment, ReviewOutput
from memory.schemas import RecalledMemory, extract_module_from_path

logger = logging.getLogger(__name__)

SUPPRESSIBLE_SEVERITIES: frozenset[str] = frozenset({"low", "nit"})

SUPPRESSIBLE_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "style", "nit", "formatting", "naming", "convention",
    "readability", "docstring", "documentation", "comment",
    "import", "whitespace", "todo", "typing",
)

SECURITY_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "security", "auth", "injection", "secret", "xss",
    "csrf", "vuln", "crypto", "permission",
)


def normalize_category(category: str) -> str:
    return (category or "maintainability").strip().lower().replace(" ", "_")


def is_security_category(category: str) -> bool:
    norm = normalize_category(category)
    return any(kw in norm for kw in SECURITY_CATEGORY_KEYWORDS)


def is_suppressible_comment(comment: ReviewComment) -> bool:
    if comment.severity not in SUPPRESSIBLE_SEVERITIES:
        return False

    if is_security_category(comment.category):
        return False

    norm_cat = normalize_category(comment.category)
    return any(kw in norm_cat for kw in SUPPRESSIBLE_CATEGORY_KEYWORDS)


def is_naming_text_comment(comment: ReviewComment) -> bool:
    text = (comment.comment or "").lower()

    naming_terms = (
        "camelcase", "snake_case", "function name",
        "parameter name", "variable name", "naming convention",
        "use snake case", "use snake_case",
    )

    return any(term in text for term in naming_terms)


def is_style_only_comment(comment: ReviewComment) -> bool:
    return is_suppressible_comment(comment)


def _is_suppressible_category_name(category: str) -> bool:
    if is_security_category(category):
        return False

    norm_cat = normalize_category(category)
    return any(kw in norm_cat for kw in SUPPRESSIBLE_CATEGORY_KEYWORDS)


@dataclass
class StoredReviewRecord:
    """Persisted per-PR review record used to compute learning metrics."""

    pr_id: str
    title: str
    author: str
    timestamp: str
    memory_enabled: bool
    model_used: str
    comments: list[dict[str, Any]] = field(default_factory=list)
    suppressed_count: int = 0
    escalations: list[str] = field(default_factory=list)


@dataclass
class FeedbackRecord:
    """Persisted developer accept/reject feedback record."""

    pr_id: str
    comment_id: str
    accepted: bool
    category: str
    file_path: str
    reason: str
    timestamp: str


@dataclass
class BankLearningState:
    """Persistent learning state for one team/repo memory bank."""

    bank_id: str
    rejection_counts: dict[str, int] = field(default_factory=dict)
    pattern_prs: dict[str, list[str]] = field(default_factory=dict)
    escalated_keys: list[str] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    feedback: list[dict[str, Any]] = field(default_factory=list)

    # Separate recurrence evidence explicitly confirmed by developers.
    confirmed_pattern_prs: dict[str, list[str]] = field(default_factory=dict)


class LearningEngine:
    """Tracks rejection suppression, recurring-pattern escalation, and metrics."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        state_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.state_dir = state_dir or self.settings.review_cache_dir / "learning"

    def _state_path(self, bank_id: str) -> Path:
        safe_id = "".join(
            ch if ch.isalnum() or ch in "-_" else "_"
            for ch in bank_id
        )
        return self.state_dir / f"{safe_id}.json"

    def load_state(self, bank_id: str) -> BankLearningState:
        """Load persisted learning state for bank_id."""
        path = self._state_path(bank_id)

        if not path.exists():
            return BankLearningState(bank_id=bank_id)

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))

            return BankLearningState(
                bank_id=raw.get("bank_id", bank_id),
                rejection_counts=dict(raw.get("rejection_counts", {})),
                pattern_prs={
                    key: list(value)
                    for key, value in raw.get("pattern_prs", {}).items()
                },
                escalated_keys=list(raw.get("escalated_keys", [])),
                reviews=list(raw.get("reviews", [])),
                feedback=list(raw.get("feedback", [])),
                confirmed_pattern_prs={
                    key: list(value)
                    for key, value in raw.get(
                        "confirmed_pattern_prs", {}
                    ).items()
                },
            )

        except Exception as exc:
            logger.warning(
                "Failed to load learning state %s: %s",
                path.name,
                exc,
            )
            return BankLearningState(bank_id=bank_id)

    def save_state(self, state: BankLearningState) -> None:
        """Persist learning state to disk."""
        self.state_dir.mkdir(parents=True, exist_ok=True)

        path = self._state_path(state.bank_id)
        temp_path = path.with_suffix(".tmp")

        temp_path.write_text(
            json.dumps(asdict(state), indent=2),
            encoding="utf-8",
        )
        temp_path.replace(path)

    def clear_state(self, bank_id: str) -> None:
        """Delete local learning state for bank_id."""
        path = self._state_path(bank_id)

        if path.exists():
            path.unlink()

    def get_suppressed_categories(
        self,
        *,
        bank_id: str,
        recalled_items: list[RecalledMemory] | None = None,
    ) -> list[str]:
        """Return low-severity style/nit categories rejected >= threshold."""
        state = self.load_state(bank_id)
        counts = dict(state.rejection_counts)

        for item in recalled_items or []:
            if item.memory_type != "feedback_outcome":
                continue

            if "REJECTED" not in item.text.upper():
                continue

            for tag in item.tags:
                if tag.startswith("category:"):
                    cat = normalize_category(tag.split(":", 1)[1])
                    counts[cat] = max(counts.get(cat, 0), 1)

        threshold = self.settings.rejection_suppress_threshold

        return [
            cat
            for cat, count in sorted(counts.items())
            if count >= threshold and _is_suppressible_category_name(cat)
        ]

    def get_pending_escalations(
        self,
        *,
        bank_id: str,
        modules: list[str],
        author: str = "",
        recalled_items: list[RecalledMemory] | None = None,
    ) -> list[str]:
        """Return one-time escalation notices for recurring patterns."""
        state = self.load_state(bank_id)

        threshold = self.settings.recurring_escalate_threshold
        escalated_set = set(state.escalated_keys)

        pending: list[str] = []

        for key, pr_list in sorted(state.pattern_prs.items()):
            if key in escalated_set:
                continue

            if len(pr_list) < threshold:
                continue

            module, category = self._split_pattern_key(key)

            if modules and module not in modules and module != "general":
                continue

            pending.append(
                f"Recurring pattern alert ({module}/{category}): "
                f"appeared in {len(pr_list)} PRs "
                f"({', '.join(pr_list[-threshold:])}); "
                "consider a lint rule or team discussion."
            )

        return pending

    @staticmethod
    def _make_pattern_key(module: str, category: str) -> str:
        return f"{module}::{normalize_category(category)}"

    @staticmethod
    def _split_pattern_key(key: str) -> tuple[str, str]:
        if "::" in key:
            mod, cat = key.split("::", 1)
            return mod, cat

        return "general", key

    @staticmethod
    def _adjust_rejection_count(
        state: BankLearningState,
        category: str,
        increment: int,
    ) -> None:
        """Adjust a suppressible category's rejection count safely."""
        norm_cat = normalize_category(category)

        if not _is_suppressible_category_name(norm_cat):
            return

        current = state.rejection_counts.get(norm_cat, 0)
        updated = max(0, current + increment)

        if updated == 0:
            state.rejection_counts.pop(norm_cat, None)
        else:
            state.rejection_counts[norm_cat] = updated

    def _rebuild_confirmed_pattern_prs(
        self,
        state: BankLearningState,
    ) -> None:
        """Rebuild unique PR recurrence from accepted developer feedback."""
        confirmed: dict[str, list[str]] = {}

        for feedback in state.feedback:
            if feedback.get("accepted") is not True:
                continue

            pr_id = str(feedback.get("pr_id", "")).strip()
            file_path = str(feedback.get("file_path", "")).strip()
            category = normalize_category(
                str(feedback.get("category", ""))
            )

            if not pr_id or not file_path or not category:
                continue

            module = extract_module_from_path(file_path)
            pattern_key = self._make_pattern_key(module, category)

            seen_prs = confirmed.setdefault(pattern_key, [])

            if pr_id not in seen_prs:
                seen_prs.append(pr_id)

        state.confirmed_pattern_prs = confirmed

    def record_feedback_event(
        self,
        *,
        bank_id: str,
        pr_id: str,
        comment_id: str,
        accepted: bool,
        category: str = "",
        file_path: str = "",
        reason: str = "",
    ) -> None:
        """Update feedback without counting duplicate events more than once."""
        state = self.load_state(bank_id)
        norm_cat = normalize_category(category)

        identifiable = bool(pr_id.strip() and comment_id.strip())

        existing_index = None

        if identifiable:
            for index, old in enumerate(state.feedback):
                if (
                    str(old.get("pr_id", "")) == pr_id
                    and str(old.get("comment_id", "")) == comment_id
                ):
                    existing_index = index
                    break

        old_feedback = (
            state.feedback[existing_index]
            if existing_index is not None
            else None
        )

        if old_feedback is not None:
            same_event = (
                old_feedback.get("accepted") is accepted
                and normalize_category(
                    str(old_feedback.get("category", ""))
                ) == norm_cat
                and str(old_feedback.get("file_path", "")) == file_path
                and str(old_feedback.get("reason", "")) == reason
            )

            if same_event:
                logger.info(
                    "Ignoring duplicate feedback for PR=%s comment=%s",
                    pr_id,
                    comment_id,
                )
                return

            if old_feedback.get("accepted") is False:
                self._adjust_rejection_count(
                    state,
                    str(old_feedback.get("category", "")),
                    -1,
                )

        event = FeedbackRecord(
            pr_id=pr_id,
            comment_id=comment_id,
            accepted=accepted,
            category=norm_cat,
            file_path=file_path,
            reason=reason,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

        if existing_index is not None:
            state.feedback[existing_index] = asdict(event)
        else:
            state.feedback.append(asdict(event))

        if not accepted and norm_cat:
            if _is_suppressible_category_name(norm_cat):
                self._adjust_rejection_count(state, norm_cat, 1)

                logger.info(
                    "Recorded rejection for suppressible category=%s "
                    "(count=%d/%d)",
                    norm_cat,
                    state.rejection_counts[norm_cat],
                    self.settings.rejection_suppress_threshold,
                )
            else:
                logger.info(
                    "Recorded rejection for protected category=%s",
                    norm_cat,
                )

        # Rebuild from current feedback so reversals are handled correctly.
        self._rebuild_confirmed_pattern_prs(state)

        self.save_state(state)

    def apply_to_review(
        self,
        *,
        bank_id: str,
        pr: PRInput,
        parsed: ParsedDiff,
        review: ReviewOutput,
        recalled_items: list[RecalledMemory],
        suppressed_categories: list[str],
        escalations: list[str],
    ) -> ReviewOutput:
        """Apply rejection suppression, escalation, and review metrics."""
        state = self.load_state(bank_id)

        pr_key = pr.pr_id or pr.title
        suppressed_set = {
            normalize_category(cat)
            for cat in suppressed_categories
        }

        escalated_set = set(state.escalated_keys)
        threshold = self.settings.recurring_escalate_threshold

        already_escalated_low_keys = set(escalated_set)

        kept_comments: list[ReviewComment] = []
        suppressed_count = 0
        new_escalations: list[str] = []
        newly_escalated_keys: set[str] = set()

        for comment in review.comments:
            norm_cat = normalize_category(comment.category)
            module = extract_module_from_path(comment.file)
            pkey = self._make_pattern_key(module, norm_cat)

            is_naming_remark = (
                "naming" in suppressed_set
                and is_naming_text_comment(comment)
            )

            is_suppressed_cat = (
                norm_cat in suppressed_set
                or any(
                    sup in norm_cat or norm_cat in sup
                    for sup in suppressed_set
                )
                or is_naming_remark
            )

            if is_suppressed_cat and is_suppressible_comment(comment):
                suppressed_count += 1
                logger.info(
                    "Suppressed low-severity rejected category=%s on %s:%s",
                    norm_cat,
                    comment.file,
                    comment.line,
                )
                continue

            seen_prs = state.pattern_prs.setdefault(pkey, [])

            if pr_key not in seen_prs:
                seen_prs.append(pr_key)

            if (
                pkey in already_escalated_low_keys
                and is_suppressible_comment(comment)
            ):
                suppressed_count += 1
                logger.info(
                    "Suppressed repeated low-severity nit for pattern=%s",
                    pkey,
                )
                continue

            if (
                len(seen_prs) >= threshold
                and pkey not in escalated_set
                and pkey not in newly_escalated_keys
            ):
                newly_escalated_keys.add(pkey)
                state.escalated_keys.append(pkey)

                alert_msg = (
                    f"Recurring pattern alert: '{norm_cat}' "
                    f"in module '{module}' has appeared in "
                    f"{len(seen_prs)} PRs "
                    f"({', '.join(seen_prs[-threshold:])}); "
                    "consider adding a lint rule or holding a team discussion."
                )

                new_escalations.append(alert_msg)

                kept_comments.append(
                    ReviewComment(
                        file=comment.file,
                        line=comment.line,
                        severity="medium",
                        category="team_escalation",
                        comment=alert_msg,
                        suggested_fix=(
                            f"Add an automated check/lint rule for "
                            f"`{norm_cat}` in `{module}` "
                            "and align on the convention in team review."
                        ),
                        memory_basis=(
                            f"Pattern observed across {len(seen_prs)} "
                            "PRs in team review history."
                        ),
                    )
                )

                if is_suppressible_comment(comment):
                    continue

            kept_comments.append(comment)

        review.comments = kept_comments
        review.suppressed_count = suppressed_count
        review.escalations = new_escalations or escalations

        record = StoredReviewRecord(
            pr_id=pr_key,
            title=pr.title,
            author=pr.author,
            timestamp=datetime.now(timezone.utc).isoformat(),
            memory_enabled=review.memory_enabled,
            model_used=review.model_used,
            comments=[c.model_dump() for c in review.comments],
            suppressed_count=suppressed_count,
            escalations=list(review.escalations),
        )

        state.reviews = [
            r
            for r in state.reviews
            if not (
                r.get("pr_id") == pr_key
                and r.get("memory_enabled") == review.memory_enabled
            )
        ]

        state.reviews.append(asdict(record))

        self.save_state(state)

        return review


def compute_learning_metrics(
    bank_id: str,
    *,
    settings: Settings | None = None,
    state_dir: Path | None = None,
    memory_only: bool = True,
) -> dict[str, Any]:
    """Compute learning-curve metrics from stored reviews and developer feedback."""
    engine = LearningEngine(
        settings=settings,
        state_dir=state_dir,
    )

    state = engine.load_state(bank_id)

    reviews = [
        r
        for r in state.reviews
        if (not memory_only or r.get("memory_enabled", False))
    ]

    feedback_by_pr: dict[str, list[dict[str, Any]]] = {}

    for fb in state.feedback:
        feedback_by_pr.setdefault(
            str(fb.get("pr_id", "")),
            [],
        ).append(fb)

    seen_patterns: set[str] = set()
    per_pr: list[dict[str, Any]] = []

    cum_accepted = 0
    cum_feedback = 0

    for idx, rev in enumerate(reviews, start=1):
        pr_id = str(rev.get("pr_id", f"PR-{idx}"))

        comments = [
            c
            for c in rev.get("comments", [])
            if normalize_category(
                str(c.get("category", ""))
            ) != "team_escalation"
        ]

        total_comments = len(comments)

        memory_informed = sum(
            1
            for c in comments
            if str(c.get("memory_basis", "")).strip() != ""
        )

        repeated = 0

        for c in comments:
            cat = normalize_category(str(c.get("category", "")))
            mod = extract_module_from_path(str(c.get("file", "")))
            pkey = f"{mod}::{cat}"

            if pkey in seen_patterns:
                repeated += 1

            seen_patterns.add(pkey)

        fb_items = feedback_by_pr.get(pr_id, [])

        accepted = sum(
            1 for f in fb_items if f.get("accepted") is True
        )
        rejected = sum(
            1 for f in fb_items if f.get("accepted") is False
        )

        fb_total = accepted + rejected

        cum_accepted += accepted
        cum_feedback += fb_total

        per_pr.append(
            {
                "sequence": idx,
                "pr_id": pr_id,
                "title": rev.get("title", ""),
                "author": rev.get("author", ""),
                "total_comments": total_comments,
                "memory_informed_comments": memory_informed,
                "memory_informed_comment_ratio": (
                    round(memory_informed / total_comments, 4)
                    if total_comments
                    else 0.0
                ),
                "repeated_comments": repeated,
                "repeated_comment_rate": (
                    round(repeated / total_comments, 4)
                    if total_comments
                    else 0.0
                ),
                "accepted_count": accepted,
                "rejected_count": rejected,
                "acceptance_rate": (
                    round(accepted / fb_total, 4)
                    if fb_total
                    else None
                ),
                "cumulative_acceptance_rate": (
                    round(cum_accepted / cum_feedback, 4)
                    if cum_feedback
                    else None
                ),
                "suppressed_count": int(
                    rev.get("suppressed_count", 0)
                ),
                "escalations_count": len(
                    rev.get("escalations", [])
                ),
            }
        )

    total_all_comments = sum(
        item["total_comments"] for item in per_pr
    )
    total_mem_informed = sum(
        item["memory_informed_comments"] for item in per_pr
    )
    total_repeated = sum(
        item["repeated_comments"] for item in per_pr
    )

    return {
        "bank_id": bank_id,
        "total_prs": len(per_pr),
        "overall": {
            "memory_informed_comment_ratio": (
                round(total_mem_informed / total_all_comments, 4)
                if total_all_comments
                else 0.0
            ),
            "repeated_comment_rate": (
                round(total_repeated / total_all_comments, 4)
                if total_all_comments
                else 0.0
            ),
            "acceptance_rate": (
                round(cum_accepted / cum_feedback, 4)
                if cum_feedback
                else None
            ),
            "suppressed_categories": engine.get_suppressed_categories(
                bank_id=bank_id
            ),
            "escalated_patterns": list(state.escalated_keys),
        },
        "series": per_pr,
    }
