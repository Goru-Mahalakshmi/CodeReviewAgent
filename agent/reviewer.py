"""Core pull request code reviewer orchestrating diff parsing, caching, and Groq."""

from __future__ import annotations

import logging
from typing import Any

from agent.cache import ReviewCache
from agent.config import Settings, get_settings
from agent.diff_parser import parse_unified_diff
from agent.groq_client import GroqClient
from agent.models import PRInput, ReviewOutput
from agent.prompts import build_system_prompt, build_user_prompt

logger = logging.getLogger(__name__)


class CodeReviewer:
    """Pull request reviewer supporting memory-OFF baseline and memory-ON modes."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        groq_client: GroqClient | None = None,
        cache: ReviewCache | None = None,
        memory_service: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.groq_client = groq_client or GroqClient(self.settings)
        self.cache = cache or ReviewCache(self.settings.review_cache_dir)
        self.memory_service = memory_service

    def review_pr(
        self,
        pr: PRInput,
        *,
        use_memory: bool = False,
        force_refresh: bool = False,
    ) -> ReviewOutput:
        """Review a PR diff and return structured JSON-compatible ReviewOutput."""
        parsed = parse_unified_diff(pr.diff, max_chars=self.settings.max_diff_chars)

        if parsed.is_empty:
            logger.info("Skipping LLM call for empty diff on PR=%s", pr.pr_id or pr.title)
            return ReviewOutput(
                summary="No code changes found in the provided diff; nothing to review.",
                comments=[],
                model_used="none",
                memory_enabled=use_memory,
                warnings=["empty_diff"],
            )

        if not parsed.code_files:
            skipped_names = ", ".join(f.path for f in parsed.skipped_files)
            logger.info(
                "Only non-code/binary files in PR=%s (%s)",
                pr.pr_id or pr.title,
                skipped_names,
            )
            return ReviewOutput(
                summary=(
                    "Diff contains only non-code or binary files "
                    f"({skipped_names}); no code review comments generated."
                ),
                comments=[],
                model_used="none",
                memory_enabled=use_memory,
                warnings=["non_code_only"],
            )

        memory_context = ""
        memory_fingerprint = ""
        warnings: list[str] = []

        if parsed.was_truncated:
            warnings.append("diff_truncated")
        if parsed.skipped_files:
            warnings.append(
                f"skipped_non_code:{','.join(f.path for f in parsed.skipped_files)}"
            )

        if use_memory and self.memory_service is not None:
            try:
                recall_bundle = self.memory_service.prepare_review_context(pr, parsed)
                memory_context = recall_bundle.prompt_context
                memory_fingerprint = recall_bundle.fingerprint
            except Exception as exc:
                logger.warning(
                    "Memory recall unavailable; proceeding with degraded baseline review: %s",
                    exc,
                )
                warnings.append("memory_unavailable")

        cache_key = ReviewCache.build_key(
            pr,
            use_memory=use_memory,
            model=(
                f"{self.settings.groq_model}|"
                f"{self.settings.groq_fallback_model}|"
                f"{self.settings.groq_last_resort_model}"
            ),
            memory_fingerprint=memory_fingerprint,
        )

        if not force_refresh:
            cached = self.cache.get(cache_key)
            if cached is not None:
                logger.info(
                    "Serving cached review for PR=%s (use_memory=%s, model_used=%s)",
                    pr.pr_id or pr.title,
                    use_memory,
                    cached.model_used,
                )
                return cached

        system_prompt = build_system_prompt(use_memory=use_memory)
        user_prompt = build_user_prompt(pr, parsed, memory_context=memory_context)

        review = self.groq_client.generate_review(
            system_prompt,
            user_prompt,
            use_memory=use_memory,
        )
        review.warnings.extend(warnings)
        logger.info(
            "Completed review for PR=%s using model=%s (use_memory=%s, comments=%d)",
            pr.pr_id or pr.title,
            review.model_used,
            use_memory,
            len(review.comments),
        )

        if use_memory and self.memory_service is not None:
            try:
                review = self.memory_service.post_process_and_retain(pr, parsed, review)
            except Exception as exc:
                logger.warning("Post-review memory processing failed: %s", exc)
                review.warnings.append("memory_retain_failed")

        self.cache.set(cache_key, review)
        return review
