
"""Hindsight persistent memory wrapper for CodeReviewAgent.

Official Hindsight documentation:
- Python SDK: https://hindsight.ai/oss/sdks/python
- create_bank: https://hindsight.ai/oss/developer/api/memory-banks
- retain: https://hindsight.ai/oss/developer/api/retain
- operations: https://hindsight.ai/oss/developer/api/operations
- recall: https://hindsight.ai/oss/developer/api/recall
- reflect: https://hindsight.ai/oss/developer/api/reflect
- list_memories: https://hindsight.ai/oss/developer/api/memories
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

import aiohttp
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException

from agent.config import Settings
from agent.models import ParsedDiff, PRInput, ReviewOutput
from memory.schemas import (
    ALL_MEMORY_TYPES,
    BankMode,
    LearnedSummary,
    MemoryType,
    RecallBundle,
    RecalledMemory,
    _slug,
    build_memory_tags,
    extract_module_from_path,
)

logger = logging.getLogger(__name__)


def infer_memory_type_from_tags(
    tags: list[str] | None,
    fallback: str = "general",
) -> str:
    """Determine our four-category memory type from Hindsight tags."""
    tag_set = set(tags or [])

    for memory_type in ALL_MEMORY_TYPES:
        if memory_type in tag_set or f"type:{memory_type}" in tag_set:
            return memory_type

    return fallback


class HindsightMemoryService:
    """High-level memory layer wrapping hindsight_client.Hindsight."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Hindsight | None = None,
        bank_mode: BankMode | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        learning_tracker: Any | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self._sleep = sleep_fn
        self._bank_mode: BankMode = bank_mode or settings.hindsight_bank_mode
        self._fresh_bank_id: str | None = None
        self._bank_versions: dict[str, int] = {}
        self._ensured_banks: set[str] = set()
        self.learning_tracker = learning_tracker

    def close(self) -> None:
        """Close the underlying Hindsight HTTP session cleanly."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception as exc:
                logger.debug(
                    "Ignoring Hindsight close error: %s",
                    type(exc).__name__,
                )

    def __enter__(self) -> HindsightMemoryService:
        return self

    def __exit__(
        self,
        exc_type: Any,
        exc_val: Any,
        exc_tb: Any,
    ) -> None:
        self.close()

    def _get_client(self) -> Hindsight:
        """Lazily initialize the Hindsight client without logging credentials."""
        if self._client is None:
            if not self.settings.hindsight_api_key:
                raise RuntimeError(
                    "HINDSIGHT_API_KEY is not configured; memory unavailable."
                )

            self._client = Hindsight(
                base_url=self.settings.hindsight_base_url,
                api_key=self.settings.hindsight_api_key,
                timeout=30.0,
            )

        return self._client

    def resolve_bank_id(
        self,
        *,
        mode: BankMode | None = None,
        repo: str | None = None,
        explicit_bank_id: str | None = None,
    ) -> str:
        """Resolve bank ID for dev, demo, or fresh empty bank mode."""
        if explicit_bank_id and explicit_bank_id.strip():
            return explicit_bank_id.strip()

        base = self.settings.hindsight_bank_id

        # Preserve the existing demo bank ID for payflow-orders.
        if repo and repo.strip() and repo.strip() != "payflow-orders":
            base = f"{base}-{repo.strip().lower()}"

        selected_mode = mode or self._bank_mode

        if selected_mode == "dev":
            return f"{base}-dev"

        if selected_mode == "fresh":
            if not self._fresh_bank_id:
                self._fresh_bank_id = self.create_fresh_bank(prefix=base)

            return self._fresh_bank_id

        return base

    def create_fresh_bank(self, prefix: str | None = None) -> str:
        """Create a new timestamped empty bank ID."""
        base = (prefix or self.settings.hindsight_bank_id).strip()
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        short_id = uuid.uuid4().hex[:6]

        bank_id = f"{base}-fresh-{timestamp}-{short_id}"
        self._fresh_bank_id = bank_id
        self.ensure_bank(bank_id)

        return bank_id

    def ensure_bank(self, bank_id: str) -> bool:
        """Create or configure a Hindsight bank once per service session."""
        if bank_id in self._ensured_banks:
            return True

        try:
            client = self._get_client()

            client.create_bank(
                bank_id=bank_id,
                reflect_mission=(
                    "You are CodeReviewAgent's engineering memory. "
                    "Synthesize team coding conventions, recurring bug patterns, "
                    "architectural decisions, and accepted/rejected review feedback."
                ),
                retain_mission=(
                    "Extract concrete coding conventions, recurring mistakes "
                    "by module/author, architectural decisions, and explicit "
                    "feedback outcomes (accepted vs rejected)."
                ),
                retain_extraction_mode="concise",
                enable_observations=True,
            )

            self._ensured_banks.add(bank_id)
            return True

        except Exception as exc:
            self._log_hindsight_error("create_bank", bank_id, exc)
            return False

    def bump_bank_version(self, bank_id: str) -> int:
        """Increment local bank mutation counter."""
        next_version = self._bank_versions.get(bank_id, 0) + 1
        self._bank_versions[bank_id] = next_version
        return next_version

    def get_bank_version(self, bank_id: str) -> int:
        """Return local bank mutation version."""
        return self._bank_versions.get(bank_id, 0)

    @staticmethod
    def _stable_document_id(prefix: str, value: str) -> str:
        """Build a deterministic document ID without exposing raw content."""
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
        return f"{prefix}-{digest}"

    def retain_memory(
        self,
        *,
        bank_id: str,
        memory_type: MemoryType,
        content: str,
        context: str = "",
        file_paths: list[str] | None = None,
        modules: list[str] | None = None,
        languages: list[str] | None = None,
        author: str | None = None,
        category: str | None = None,
        pattern_key: str | None = None,
        metadata: dict[str, str] | None = None,
        document_id: str | None = None,
        timestamp: datetime | str | None = None,
        retain_async: bool = False,
        wait_searchable: bool = False,
        searchable_probe: str | None = None,
        wait_timeout_seconds: float = 10.0,
    ) -> dict[str, Any]:
        """Store a tagged memory item and report asynchronous failures accurately."""
        tags = build_memory_tags(
            memory_type,
            file_paths=file_paths,
            modules=modules,
            languages=languages,
            author=author,
            category=category,
            pattern_key=pattern_key,
        )

        merged_meta = {"memory_type": memory_type}

        if metadata:
            merged_meta.update(
                {str(key): str(value) for key, value in metadata.items()}
            )

        try:
            if not self.ensure_bank(bank_id):
                raise RuntimeError(
                    f"Unable to create or access Hindsight bank: {bank_id}"
                )

            response = self._get_client().retain(
                bank_id=bank_id,
                content=content,
                timestamp=timestamp,
                context=context or f"codereview:{memory_type}",
                document_id=document_id,
                metadata=merged_meta,
                tags=tags,
                retain_async=retain_async,
            )

            response_success = bool(getattr(response, "success", True))

            if not response_success:
                return {
                    "success": False,
                    "bank_id": bank_id,
                    "memory_type": memory_type,
                    "tags": tags,
                    "error": "Hindsight did not accept the retain request.",
                }

            operation_id = getattr(response, "operation_id", None)
            is_async = bool(getattr(response, "var_async", False))

            if is_async:
                if not operation_id:
                    return {
                        "success": False,
                        "bank_id": bank_id,
                        "memory_type": memory_type,
                        "tags": tags,
                        "var_async": True,
                        "error": (
                            "Hindsight returned an asynchronous response "
                            "without an operation ID."
                        ),
                    }

                operation_completed = self._wait_for_operation(
                    bank_id,
                    str(operation_id),
                    timeout_seconds=wait_timeout_seconds,
                )

                if not operation_completed:
                    return {
                        "success": False,
                        "bank_id": bank_id,
                        "memory_type": memory_type,
                        "tags": tags,
                        "var_async": True,
                        "operation_id": str(operation_id),
                        "error": (
                            "Hindsight asynchronous retain operation "
                            "failed or timed out."
                        ),
                    }

            self.bump_bank_version(bank_id)

            searchable = True

            if wait_searchable:
                probe = searchable_probe or content[:80]

                searchable = self.wait_until_searchable(
                    bank_id=bank_id,
                    query=probe,
                    tags=[memory_type],
                    timeout_seconds=wait_timeout_seconds,
                )

            return {
                "success": True,
                "bank_id": bank_id,
                "memory_type": memory_type,
                "tags": tags,
                "items_count": getattr(response, "items_count", 1),
                "var_async": is_async,
                "operation_id": operation_id,
                "searchable": searchable,
            }

        except Exception as exc:
            self._log_hindsight_error("retain", bank_id, exc)

            return {
                "success": False,
                "bank_id": bank_id,
                "memory_type": memory_type,
                "tags": tags,
                "error": f"Hindsight retain failed ({type(exc).__name__}).",
            }

    def _wait_for_operation(
        self,
        bank_id: str,
        operation_id: str,
        *,
        timeout_seconds: float = 10.0,
    ) -> bool:
        """Poll Hindsight operation status until success, failure, or timeout."""
        client = self._get_client()
        deadline = time.monotonic() + max(0.0, timeout_seconds)

        def poll_once() -> Any:
            async def fetch_status() -> Any:
                return await client.operations.get_operation_status(
                    bank_id,
                    operation_id,
                )

            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(fetch_status())

            # The caller already has an event loop. Use a separate thread
            # and create the coroutine inside that thread's event loop.
            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(
                    lambda: asyncio.run(fetch_status())
                ).result()

        while time.monotonic() < deadline:
            try:
                status_object = poll_once()
                status_value = str(
                    getattr(status_object, "status", "")
                ).strip().lower()

                if status_value in {
                    "completed",
                    "done",
                    "succeeded",
                    "success",
                }:
                    return True

                if status_value in {
                    "failed",
                    "error",
                    "cancelled",
                    "canceled",
                }:
                    logger.warning(
                        "Hindsight operation %s finished with status=%s",
                        operation_id,
                        status_value,
                    )
                    return False

            except Exception as exc:
                logger.debug(
                    "Hindsight operation poll warning (%s): %s",
                    operation_id,
                    type(exc).__name__,
                )

            self._sleep(
                min(0.5, max(0.0, deadline - time.monotonic()))
            )

        logger.warning(
            "Hindsight operation %s timed out after %.1fs",
            operation_id,
            timeout_seconds,
        )
        return False

    def wait_until_searchable(
        self,
        *,
        bank_id: str,
        query: str,
        tags: list[str] | None = None,
        timeout_seconds: float = 10.0,
        poll_interval: float = 0.6,
    ) -> bool:
        """Poll recall until a result with the requested tags is returned."""
        client = self._get_client()
        deadline = time.monotonic() + max(0.0, timeout_seconds)

        while time.monotonic() < deadline:
            try:
                response = client.recall(
                    bank_id=bank_id,
                    query=query,
                    tags=tags,
                    tags_match="any_strict" if tags else "any",
                    budget="low",
                    max_tokens=1024,
                )

                results = getattr(response, "results", None) or []

                if results:
                    requested_tags = set(tags or [])

                    if not requested_tags:
                        return True

                    for result in results:
                        result_tags = set(
                            getattr(result, "tags", None) or []
                        )

                        if requested_tags.intersection(result_tags):
                            return True

            except Exception as exc:
                logger.debug(
                    "wait_until_searchable poll error: %s",
                    type(exc).__name__,
                )

            remaining = deadline - time.monotonic()

            if remaining > 0:
                self._sleep(min(poll_interval, remaining))

        logger.warning(
            "Timed out after %.1fs waiting for retained memory "
            "to become searchable in bank=%s",
            timeout_seconds,
            bank_id,
        )
        return False

    def recall_memories(
        self,
        *,
        bank_id: str,
        query: str,
        tags: list[str] | None = None,
        tags_match: str = "any",
        budget: str = "mid",
        max_tokens: int = 2048,
    ) -> list[RecalledMemory]:
        """Query Hindsight and normalize recalled results."""
        response = self._get_client().recall(
            bank_id=bank_id,
            query=query,
            tags=tags,
            tags_match=tags_match,  # type: ignore[arg-type]
            budget=budget,
            max_tokens=max_tokens,
        )

        items: list[RecalledMemory] = []

        for raw in getattr(response, "results", None) or []:
            raw_tags = list(getattr(raw, "tags", None) or [])

            items.append(
                RecalledMemory(
                    memory_id=str(getattr(raw, "id", "") or ""),
                    text=str(getattr(raw, "text", "") or "").strip(),
                    memory_type=infer_memory_type_from_tags(
                        raw_tags,
                        fallback=str(getattr(raw, "type", "general")),
                    ),
                    tags=raw_tags,
                    context=str(getattr(raw, "context", "") or ""),
                    metadata=dict(
                        getattr(raw, "metadata", None) or {}
                    ),
                )
            )

        return [item for item in items if item.text]

    def prepare_review_context(
        self,
        pr: PRInput,
        parsed: ParsedDiff,
        *,
        bank_id: str | None = None,
    ) -> RecallBundle:
        """Recall relevant memories before reviewing a PR."""
        target_bank = self.resolve_bank_id(
            explicit_bank_id=bank_id,
            repo=pr.repo,
        )

        file_paths = pr.files_changed or [
            code_file.path for code_file in parsed.code_files
        ]

        modules = sorted(
            {extract_module_from_path(path) for path in file_paths}
        )

        languages = parsed.languages or []
        patterns = parsed.detected_patterns or []

        scope_tags = [
            *(
                f"file:{path.replace(chr(92), '/').lower()}"
                for path in file_paths
            ),
            *(f"module:{module}" for module in modules),
            *(
                f"lang:{language}"
                for language in languages
                if language != "text"
            ),
            *(
                [f"author:{_slug(pr.author)}"]
                if pr.author and pr.author != "unknown"
                else []
            ),
        ]

        queries: list[tuple[str, list[str] | None, str]] = [
            (
                (
                    "Code review conventions, past architectural decisions, "
                    "and mistakes for files "
                    f"{', '.join(file_paths)} modules {', '.join(modules)} "
                    f"languages {', '.join(languages)} "
                    f"patterns {', '.join(patterns)} author {pr.author}"
                ),
                None,
                "any",
            ),
            (
                (
                    "Team coding conventions and past architectural decisions "
                    f"for {', '.join(modules)} {', '.join(languages)}"
                ),
                ["team_convention", "past_decision"],
                "any_strict",
            ),
            (
                (
                    "Recurring mistakes and rejected review feedback for "
                    f"{', '.join(file_paths)} {pr.author} "
                    f"{', '.join(patterns)}"
                ),
                ["recurring_mistake", "feedback_outcome"],
                "any_strict",
            ),
        ]

        if scope_tags:
            queries.append(
                (
                    (
                        f"History for {' '.join(file_paths)} "
                        f"{' '.join(patterns)}"
                    ),
                    scope_tags,
                    "any_strict",
                )
            )

        merged: list[RecalledMemory] = []
        seen_keys: set[str] = set()

        try:
            if not self.ensure_bank(target_bank):
                raise RuntimeError(
                    f"Unable to create or access Hindsight bank: {target_bank}"
                )

            for query, tags, match_mode in queries:
                batch = self.recall_memories(
                    bank_id=target_bank,
                    query=query,
                    tags=tags,
                    tags_match=match_mode,
                    budget="mid",
                    max_tokens=2048,
                )

                for item in batch:
                    dedup_key = item.memory_id or item.text.lower()

                    if dedup_key not in seen_keys:
                        seen_keys.add(dedup_key)
                        merged.append(item)

        except Exception as exc:
            self._log_hindsight_error("recall", target_bank, exc)

            return RecallBundle(
                bank_id=target_bank,
                items=[],
                prompt_context="",
                fingerprint=f"degraded:{target_bank}",
                memory_status="degraded",
                error_message=(
                    f"Hindsight recall failed ({type(exc).__name__})."
                ),
            )

        suppressed_categories: list[str] = []
        escalations: list[str] = []
        learning_lines: list[str] = []

        if self.learning_tracker is not None:
            suppressed_categories = (
                self.learning_tracker.get_suppressed_categories(
                    bank_id=target_bank,
                    recalled_items=merged,
                )
            )

            escalations = self.learning_tracker.get_pending_escalations(
                bank_id=target_bank,
                modules=modules,
                author=pr.author,
                recalled_items=merged,
            )

            if suppressed_categories:
                learning_lines.append(
                    "SUPPRESSED LOW-SEVERITY CATEGORIES "
                    "(rejected repeatedly by this team — "
                    "do NOT emit low/nit comments in these categories, "
                    "though high/critical/security issues MUST still be flagged): "
                    f"{', '.join(suppressed_categories)}"
                )

            if escalations:
                learning_lines.append(
                    "RECURRING PATTERN ESCALATIONS TO INCLUDE:\n"
                    + "\n".join(
                        f"- {escalation}" for escalation in escalations
                    )
                )

        lines: list[str] = []

        for index, item in enumerate(merged[:18], start=1):
            item.ref_label = f"MEM-{index}"
            tag_preview = (
                ", ".join(item.tags[:6])
                if item.tags
                else item.memory_type
            )
            lines.append(
                f"[{item.ref_label}] ({item.memory_type} | "
                f"tags: {tag_preview}) {item.text}"
            )

        if learning_lines:
            lines.extend(["", *learning_lines])

        prompt_context = "\n".join(lines)

        fingerprint_source = json.dumps(
            {
                "bank_id": target_bank,
                "version": self.get_bank_version(target_bank),
                "texts": [item.text for item in merged[:18]],
                "suppressed": suppressed_categories,
                "escalations": escalations,
            },
            sort_keys=True,
        )

        fingerprint = hashlib.sha256(
            fingerprint_source.encode("utf-8")
        ).hexdigest()[:16]

        return RecallBundle(
            bank_id=target_bank,
            items=merged[:18],
            prompt_context=prompt_context,
            fingerprint=fingerprint,
            memory_status="active",
            suppressed_categories=suppressed_categories,
            escalations=escalations,
        )

    def _get_confirmed_recurring_patterns(
        self,
        *,
        bank_id: str,
        pr: PRInput,
        review: ReviewOutput,
    ) -> list[dict[str, Any]]:
        """Find recurrence supported by human-accepted feedback.

        AI-observed patterns are stored separately in pattern_prs.
        Only confirmed_pattern_prs is used to create trusted
        recurring_mistake memories in Hindsight.
        """
        tracker = self.learning_tracker

        if tracker is None:
            return []

        if not hasattr(tracker, "load_state"):
            logger.warning(
                "Learning tracker does not expose load_state; "
                "skipping recurring-memory retention."
            )
            return []

        state = tracker.load_state(bank_id)

        threshold = int(
            getattr(
                getattr(tracker, "settings", None),
                "recurring_escalate_threshold",
                3,
            )
        )
        threshold = max(1, threshold)

        pr_key = pr.pr_id or pr.title
        confirmed: list[dict[str, Any]] = []

        # Use only patterns explicitly accepted by human reviewers.
        confirmed_pattern_prs = getattr(
            state,
            "confirmed_pattern_prs",
            {},
        )

        for pattern_key, accepted_prs in confirmed_pattern_prs.items():
            unique_prs = list(dict.fromkeys(accepted_prs))

            if pr_key not in unique_prs:
                continue

            if len(unique_prs) < threshold:
                continue

            if "::" not in pattern_key:
                continue

            module, category = pattern_key.split("::", 1)

            module = module.strip()
            category = category.strip().lower()

            if not module or not category:
                continue

            matching_comments = [
                comment
                for comment in review.comments
                if comment.category != "team_escalation"
                and comment.category.strip().lower() == category
                and extract_module_from_path(comment.file) == module
            ]

            matching_comment = (
                matching_comments[0] if matching_comments else None
            )

            matching_files = [
                path
                for path in (pr.files_changed or [])
                if extract_module_from_path(path) == module
            ]

            file_path = (
                matching_comment.file
                if matching_comment
                else matching_files[0]
                if matching_files
                else module
            )

            confirmed.append(
                {
                    "pattern_key": pattern_key,
                    "module": module,
                    "category": category,
                    "file": file_path,
                    "comment": (
                        matching_comment.comment
                        if matching_comment
                        else (
                            f"Human-confirmed recurring {category} "
                            f"pattern in module {module}."
                        )
                    ),
                    "severity": (
                        matching_comment.severity
                        if matching_comment
                        else "recurring"
                    ),
                    "pr_count": len(unique_prs),
                    "pr_ids": unique_prs[-threshold:],
                    "confirmation_source": "human_accepted_feedback",
                }
            )

        return confirmed

    def post_process_and_retain(
        self,
        pr: PRInput,
        parsed: ParsedDiff,
        review: ReviewOutput,
        *,
        bank_id: str | None = None,
        wait_searchable: bool = False,
    ) -> ReviewOutput:
        """Retain only human-confirmed recurring review patterns in Hindsight."""
        target_bank = self.resolve_bank_id(
            explicit_bank_id=bank_id,
            repo=pr.repo,
        )

        file_paths = pr.files_changed or [
            code_file.path for code_file in parsed.code_files
        ]

        recurring_patterns = self._get_confirmed_recurring_patterns(
            bank_id=target_bank,
            pr=pr,
            review=review,
        )

        # An ordinary AI review is not proof of a recurring mistake.
        if not recurring_patterns:
            return review

        pattern_lines = []

        for pattern in recurring_patterns:
            pattern_lines.append(
                (
                    f"- Pattern: {pattern['pattern_key']}; "
                    f"severity: {pattern['severity']}; "
                    f"confirmed in {pattern['pr_count']} unique PRs "
                    f"({', '.join(pattern['pr_ids'])}). "
                    f"Confirmation: {pattern['confirmation_source']}. "
                    f"Example: {pattern['comment']}"
                )
            )

        pattern_keys = sorted(
            pattern["pattern_key"] for pattern in recurring_patterns
        )

        modules = sorted(
            {pattern["module"] for pattern in recurring_patterns}
        )

        categories = sorted(
            {pattern["category"] for pattern in recurring_patterns}
        )

        content = (
            f"Human-confirmed recurring review patterns for PR "
            f"{pr.pr_id or pr.title} by {pr.author}. "
            f"Files: {', '.join(file_paths)}.\n"
            f"Review summary: {review.summary}\n"
            f"Human acceptance evidence:\n"
            + "\n".join(pattern_lines)
        )

        identity = f"{pr.pr_id or pr.title}|" + "|".join(pattern_keys)

        result = self.retain_memory(
            bank_id=target_bank,
            memory_type="recurring_mistake",
            content=content,
            context=f"recurring_review:{pr.pr_id or pr.title}",
            file_paths=file_paths,
            modules=modules,
            languages=parsed.languages,
            author=pr.author,
            category=(
                categories[0] if len(categories) == 1 else "multiple"
            ),
            pattern_key=(
                pattern_keys[0] if len(pattern_keys) == 1 else None
            ),
            document_id=self._stable_document_id(
                "recurring-review",
                identity,
            ),
            metadata={
                "pr_id": pr.pr_id or "",
                "author": pr.author,
                "pattern_keys": ",".join(pattern_keys),
                "recurrence_threshold": str(
                    getattr(
                        getattr(
                            self.learning_tracker,
                            "settings",
                            None,
                        ),
                        "recurring_escalate_threshold",
                        3,
                    )
                ),
                "confirmation_source": "human_accepted_feedback",
            },
            wait_searchable=wait_searchable,
        )

        if not result.get("success"):
            review.warnings.append("memory_retain_failed")

            if review.memory_status == "active":
                review.memory_status = "degraded"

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
        """Retain accepted/rejected feedback and update local learning state."""
        target_bank = self.resolve_bank_id(explicit_bank_id=bank_id)

        outcome = "ACCEPTED" if accepted else "REJECTED"

        category_part = f" category={category}" if category else ""
        file_part = f" on {file_path}" if file_path else ""
        reason_part = (
            f" Reason: {reason.strip()}"
            if reason and reason.strip()
            else ""
        )
        snippet = (
            f' Suggestion: "{comment_text[:180]}"'
            if comment_text
            else ""
        )

        content = (
            f"Feedback outcome for PR {pr_id} comment {comment_id}"
            f"{file_part}{category_part}: {outcome}."
            f"{reason_part}{snippet}"
        )

        # Keep feedback identity stable when the reason or text changes.
        feedback_identity = f"{target_bank}|{pr_id}|{comment_id}"

        result = self.retain_memory(
            bank_id=target_bank,
            memory_type="feedback_outcome",
            content=content,
            context=f"feedback:{pr_id}:{comment_id}",
            file_paths=[file_path] if file_path else None,
            author=author or None,
            category=category or None,
            pattern_key=f"{category or 'general'}:{outcome.lower()}",
            document_id=self._stable_document_id(
                "feedback",
                feedback_identity,
            ),
            metadata={
                "pr_id": pr_id,
                "comment_id": comment_id,
                "outcome": outcome,
                "category": category,
            },
            wait_searchable=wait_searchable,
            searchable_probe=f"{pr_id} {outcome} {category}".strip(),
        )

        # Local feedback tracking must still work if Hindsight is unavailable.
        if self.learning_tracker is not None:
            self.learning_tracker.record_feedback_event(
                bank_id=target_bank,
                pr_id=pr_id,
                comment_id=comment_id,
                accepted=accepted,
                category=category,
                file_path=file_path,
                reason=reason or "",
            )

        return result

    def get_learned_summary(
        self,
        *,
        bank_id: str | None = None,
    ) -> LearnedSummary:
        """Synthesize what the agent has learned using reflect and recall."""
        target_bank = self.resolve_bank_id(explicit_bank_id=bank_id)

        by_type: dict[str, list[RecalledMemory]] = {
            memory_type: [] for memory_type in ALL_MEMORY_TYPES
        }

        try:
            client = self._get_client()

            if not self.ensure_bank(target_bank):
                raise RuntimeError(
                    f"Unable to create or access Hindsight bank: {target_bank}"
                )

            reflect_response = client.reflect(
                bank_id=target_bank,
                query=(
                    "Summarize what CodeReviewAgent has learned about this "
                    "engineering team so far, organized into: "
                    "(1) Team Conventions, "
                    "(2) Recurring Mistakes by module/author, "
                    "(3) Past Architectural Decisions, and "
                    "(4) Feedback Outcomes "
                    "(what suggestions the team accepts vs rejects)."
                ),
                budget="mid",
                include_facts=True,
            )

            reflection_text = str(
                getattr(reflect_response, "text", "") or ""
            ).strip()

            for memory_type in ALL_MEMORY_TYPES:
                recalled = self.recall_memories(
                    bank_id=target_bank,
                    query=(
                        f"{memory_type.replace('_', ' ')} for team repository"
                    ),
                    tags=[memory_type],
                    tags_match="any_strict",
                    budget="low",
                    max_tokens=1500,
                )

                if not recalled:
                    listed = client.list_memories(
                        bank_id=target_bank,
                        tags=[memory_type],
                        tags_match="any_strict",
                        limit=25,
                    )

                    for unit in getattr(listed, "items", None) or []:
                        raw_tags = list(
                            getattr(unit, "tags", None) or []
                        )
                        text = str(
                            getattr(unit, "text", "") or ""
                        ).strip()

                        if text:
                            recalled.append(
                                RecalledMemory(
                                    memory_id=str(
                                        getattr(unit, "id", "") or ""
                                    ),
                                    text=text,
                                    memory_type=memory_type,
                                    tags=raw_tags,
                                    context=str(
                                        getattr(unit, "context", "") or ""
                                    ),
                                    metadata=dict(
                                        getattr(unit, "metadata", None) or {}
                                    ),
                                )
                            )

                by_type[memory_type] = recalled

            counts = {
                key: len(value) for key, value in by_type.items()
            }

            if not any(counts.values()) and not reflection_text:
                reflection_text = (
                    "No stored engineering memories were found in this bank yet."
                )

            return LearnedSummary(
                bank_id=target_bank,
                reflection_text=reflection_text,
                by_type=by_type,
                counts=counts,
                memory_status="active",
            )

        except Exception as exc:
            self._log_hindsight_error("reflect", target_bank, exc)

            return LearnedSummary(
                bank_id=target_bank,
                reflection_text=(
                    "Memory service unavailable; cannot generate learned summary."
                ),
                by_type=by_type,
                counts={
                    key: 0 for key in ALL_MEMORY_TYPES
                },
                memory_status="degraded",
                error_message=(
                    f"Hindsight summary failed ({type(exc).__name__})."
                ),
            )

    @staticmethod
    def _log_hindsight_error(
        operation: str,
        bank_id: str,
        exc: Exception,
    ) -> None:
        """Log Hindsight errors without intentionally exposing credentials."""
        status = getattr(exc, "status", None)

        if isinstance(exc, ApiException):
            logger.warning(
                "Hindsight %s failed (bank=%s, status=%s): %s",
                operation,
                bank_id,
                status,
                getattr(exc, "reason", "API request failed"),
            )

        elif isinstance(
            exc,
            (aiohttp.ClientError, TimeoutError, OSError),
        ):
            logger.warning(
                "Hindsight %s network/timeout error (bank=%s): %s",
                operation,
                bank_id,
                type(exc).__name__,
            )

        else:
            logger.warning(
                "Hindsight %s unavailable (bank=%s): %s",
                operation,
                bank_id,
                type(exc).__name__,
            )
