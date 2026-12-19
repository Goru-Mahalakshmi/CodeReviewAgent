"""Core pull request code reviewer orchestrating diff parsing, Hindsight memory, and Groq."""

from __future__ import annotations

import logging
import re
from typing import Any

from agent.cache import ReviewCache
from agent.config import BankMode, Settings, get_settings
from agent.diff_parser import parse_unified_diff
from agent.groq_client import GroqClient
from agent.learning import LearningEngine
from agent.models import PRInput, ReviewComment, ReviewOutput
from agent.prompts import build_system_prompt, build_user_prompt
from memory.hindsight_client import HindsightMemoryService
from memory.schemas import LearnedSummary, RecalledMemory

logger = logging.getLogger(__name__)

_MEM_REF_RE = re.compile(r"\b(MEM-\d+)\b", re.IGNORECASE)

_STOPWORDS = frozenset(
    {
        "that",
        "this",
        "with",
        "from",
        "have",
        "been",
        "were",
        "will",
        "when",
        "into",
        "your",
        "their",
        "team",
        "code",
        "review",
        "memory",
        "flagged",
        "because",
        "based",
        "earlier",
        "pattern",
        "should",
        "could",
        "would",
        "comment",
        "issue",
        "previous",
        "convention",
        "standard",
        "according",
    }
)


def _content_tokens(text: str) -> set[str]:
    """Extract meaningful tokens for citation-support comparison."""
    return {token for token in re.findall(r"[a-z0-9_-]{4,}", text.lower()) if token not in _STOPWORDS}


def _memory_supports_basis(
    basis: str,
    comment: ReviewComment,
    memory: RecalledMemory,
) -> bool:
    """Check whether the cited memory has meaningful textual support."""
    basis_tokens = _content_tokens(basis)
    comment_tokens = _content_tokens(f"{comment.comment} {comment.suggested_fix or ''}")
    memory_tokens = _content_tokens(memory.text)

    if not memory_tokens:
        return False

    basis_lower = basis.lower().strip()
    memory_lower = memory.text.lower()

    # Explicit phrase match.
    if len(basis_lower) >= 12 and basis_lower in memory_lower:
        return True

    # Explanation must share meaningful content with the memory.
    basis_overlap = basis_tokens & memory_tokens

    if len(basis_overlap) >= 2:
        return True

    # Consider the finding itself when the explanation is short.
    combined_overlap = (basis_tokens | comment_tokens) & memory_tokens

    return len(combined_overlap) >= 3


def validate_memory_basis(
    comments: list[ReviewComment],
    recalled_items: list[RecalledMemory],
) -> list[ReviewComment]:
    """Ensure memory citations reference relevant recalled memories.

    Invalid, unknown, or unsupported memory citations are cleared.
    """
    if not comments:
        return comments

    if not recalled_items:
        for comment in comments:
            if comment.memory_basis.strip():
                logger.warning(
                    "Clearing memory citation without recalled memories for file=%s line=%s",
                    comment.file,
                    comment.line,
                )
                comment.memory_basis = ""

        return comments

    by_label = {item.ref_label.upper(): item for item in recalled_items if item.ref_label}

    for comment in comments:
        basis = (comment.memory_basis or "").strip()

        if not basis:
            comment.memory_basis = ""
            continue

        references = {match.upper() for match in _MEM_REF_RE.findall(basis)}

        if not references:
            logger.warning(
                "Clearing memory citation without a reference ID for file=%s line=%s",
                comment.file,
                comment.line,
            )
            comment.memory_basis = ""
            continue

        # Every explicitly cited memory must exist and support the finding.
        valid = True

        for label in references:
            memory = by_label.get(label)

            if memory is None:
                valid = False
                break

            if not _memory_supports_basis(basis, comment, memory):
                valid = False
                break

        if not valid:
            logger.warning(
                "Clearing unsupported memory citation for file=%s line=%s",
                comment.file,
                comment.line,
            )
            comment.memory_basis = ""

    return comments


class CodeReviewer:
    """Pull request reviewer supporting memory-OFF and memory-ON modes."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        groq_client: GroqClient | None = None,
        cache: ReviewCache | None = None,
        memory_service: HindsightMemoryService | None = None,
        learning_engine: LearningEngine | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.groq_client = groq_client or GroqClient(self.settings)
        self.cache = cache or ReviewCache(self.settings.review_cache_dir)
        self.learning_engine = learning_engine or LearningEngine(self.settings)
        self.memory_service = memory_service

        if self.memory_service is not None and self.memory_service.learning_tracker is None:
            self.memory_service.learning_tracker = self.learning_engine

    def _get_memory_service(self) -> HindsightMemoryService:
        """Return initialized Hindsight memory service."""
        if self.memory_service is None:
            self.memory_service = HindsightMemoryService(
                self.settings,
                learning_tracker=self.learning_engine,
            )
        elif self.memory_service.learning_tracker is None:
            self.memory_service.learning_tracker = self.learning_engine

        return self.memory_service

    def review_pr(
        self,
        pr: PRInput,
        *,
        use_memory: bool = False,
        force_refresh: bool = False,
        bank_id: str | None = None,
        bank_mode: BankMode | None = None,
        wait_searchable: bool = False,
    ) -> ReviewOutput:
        """Review a PR diff and return structured ReviewOutput."""

        parsed = parse_unified_diff(
            pr.diff,
            max_chars=self.settings.max_diff_chars,
        )

        # Skip empty diffs.
        if parsed.is_empty:
            logger.info(
                "Skipping LLM call for empty diff on PR=%s",
                pr.pr_id or pr.title,
            )

            return ReviewOutput(
                summary=("No code changes found in the provided diff; nothing to review."),
                comments=[],
                model_used="none",
                memory_enabled=use_memory,
                memory_status="disabled" if not use_memory else "skipped",
                warnings=["empty_diff"],
            )

        # Skip non-code-only diffs.
        if not parsed.code_files:
            skipped_names = ", ".join(file.path for file in parsed.skipped_files)

            logger.info(
                "Only non-code/binary files in PR=%s (%s)",
                pr.pr_id or pr.title,
                skipped_names,
            )

            return ReviewOutput(
                summary=(
                    f"Diff contains only non-code or binary files ({skipped_names}); no code review comments generated."
                ),
                comments=[],
                model_used="none",
                memory_enabled=use_memory,
                memory_status="disabled" if not use_memory else "skipped",
                warnings=["non_code_only"],
            )

        memory_context = ""
        memory_fingerprint = ""
        memory_status = "disabled"

        recalled_items: list[RecalledMemory] = []
        suppressed_categories: list[str] = []
        escalations: list[str] = []
        warnings: list[str] = []

        if parsed.was_truncated:
            warnings.append("diff_truncated")

        if parsed.skipped_files:
            warnings.append("skipped_non_code:" + ",".join(file.path for file in parsed.skipped_files))

        effective_use_memory = use_memory
        resolved_bank: str | None = None
        mem_svc: HindsightMemoryService | None = None

        # Retrieve memory context.
        if use_memory:
            mem_svc = self._get_memory_service()

            resolved_bank = mem_svc.resolve_bank_id(
                mode=bank_mode,
                repo=pr.repo,
                explicit_bank_id=bank_id,
            )

            try:
                recall_bundle = mem_svc.prepare_review_context(
                    pr,
                    parsed,
                    bank_id=resolved_bank,
                )

                memory_status = recall_bundle.memory_status

                if memory_status == "degraded":
                    warnings.append("memory_unavailable")
                    effective_use_memory = False
                    memory_fingerprint = f"degraded:{resolved_bank}"

                else:
                    memory_context = recall_bundle.prompt_context
                    memory_fingerprint = recall_bundle.fingerprint
                    recalled_items = recall_bundle.items
                    suppressed_categories = recall_bundle.suppressed_categories
                    escalations = recall_bundle.escalations

            except Exception as exc:
                logger.warning(
                    "Memory recall failed; using baseline mode. Error type: %s",
                    type(exc).__name__,
                )

                memory_status = "degraded"
                effective_use_memory = False
                memory_fingerprint = f"degraded:{resolved_bank or 'unknown'}"
                warnings.append("memory_unavailable")

        # Build cache key.
        cache_key = ReviewCache.build_key(
            pr,
            use_memory=effective_use_memory,
            model=(
                f"{self.settings.groq_model}|{self.settings.groq_fallback_model}|{self.settings.groq_last_resort_model}"
            ),
            memory_fingerprint=memory_fingerprint,
        )

        # Return cached review if available.
        if not force_refresh:
            cached = self.cache.get(cache_key)

            if cached is not None:
                logger.info(
                    "Serving cached review for PR=%s (use_memory=%s, model_used=%s)",
                    pr.pr_id or pr.title,
                    effective_use_memory,
                    cached.model_used,
                )
                return cached

        # Generate new review.
        system_prompt = build_system_prompt(use_memory=effective_use_memory)

        user_prompt = build_user_prompt(
            pr,
            parsed,
            memory_context=memory_context,
        )

        review = self.groq_client.generate_review(
            system_prompt,
            user_prompt,
            use_memory=effective_use_memory,
        )

        review.memory_enabled = effective_use_memory
        review.memory_status = memory_status
        review.recalled_count = len(recalled_items)
        review.warnings.extend(warnings)

        # Validate memory citations.
        if effective_use_memory:
            review.comments = validate_memory_basis(
                review.comments,
                recalled_items,
            )

        # Apply learning engine.
        if effective_use_memory and self.learning_engine is not None and resolved_bank:
            review = self.learning_engine.apply_to_review(
                bank_id=resolved_bank,
                pr=pr,
                parsed=parsed,
                review=review,
                recalled_items=recalled_items,
                suppressed_categories=suppressed_categories,
                escalations=escalations,
            )

        # Retain review in Hindsight.
        if effective_use_memory and mem_svc is not None:
            try:
                review = mem_svc.post_process_and_retain(
                    pr,
                    parsed,
                    review,
                    bank_id=resolved_bank,
                    wait_searchable=wait_searchable,
                )

            except Exception as exc:
                logger.warning(
                    "Post-review memory retention failed. Error type: %s",
                    type(exc).__name__,
                )

                review.memory_status = "degraded"

                if "memory_retain_failed" not in review.warnings:
                    review.warnings.append("memory_retain_failed")

        logger.info(
            "Completed review for PR=%s using model=%s (use_memory=%s, memory_status=%s, comments=%d)",
            pr.pr_id or pr.title,
            review.model_used,
            use_memory,
            review.memory_status,
            len(review.comments),
        )

        self.cache.set(cache_key, review)

        return review

    def record_feedback(
        self,
        pr_id: str,
        comment_id: str,
        accepted: bool,
        reason: str | None = None,
        *,
        category: str = "",
        file_path: str = "",
        comment_text: str = "",
        author: str = "",
        bank_id: str | None = None,
        wait_searchable: bool = True,
    ) -> dict[str, Any]:
        """Record developer feedback and invalidate stale review caches."""

        result = self._get_memory_service().record_feedback(
            pr_id=pr_id,
            comment_id=comment_id,
            accepted=accepted,
            reason=reason,
            category=category,
            file_path=file_path,
            comment_text=comment_text,
            author=author,
            bank_id=bank_id,
            wait_searchable=wait_searchable,
        )

        # Invalidate old reviews after feedback recording returns.
        deleted = self.cache.clear()

        logger.info(
            "Feedback recorded for PR=%s; invalidated %d cached reviews",
            pr_id,
            deleted,
        )

        return result

    def get_learned_summary(
        self,
        *,
        bank_id: str | None = None,
    ) -> LearnedSummary:
        """Return Hindsight summary and structured memories."""
        return self._get_memory_service().get_learned_summary(bank_id=bank_id)
