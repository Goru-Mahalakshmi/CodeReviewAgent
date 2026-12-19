
"""Mocked unit tests for Hindsight memory wrapper, recall injection,
memory_basis validation, feedback, degradation, and recurring retention.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from hindsight_client_api.exceptions import ApiException

from agent.cache import ReviewCache
from agent.config import Settings
from agent.models import PRInput, ReviewComment, ReviewOutput
from agent.reviewer import CodeReviewer, validate_memory_basis
from memory.hindsight_client import HindsightMemoryService
from memory.schemas import RecalledMemory, build_memory_tags


def _make_settings(tmp_path: Path, *, bank_mode: str = "demo") -> Settings:
    return Settings(
        groq_api_key="test-key",
        groq_model="openai/gpt-oss-120b",
        groq_fallback_model="qwen/qwen3.8-27b",
        groq_last_resort_model="openai/gpt-oss-20b",
        groq_max_tokens=8192,
        hindsight_api_key="test-hs-key",
        hindsight_base_url="https://api.hindsight.vectorize.io",
        hindsight_bank_id="payflow-orders-team",
        hindsight_bank_mode=bank_mode,  # type: ignore[arg-type]
        band_agent_id="",
        band_api_key="",
        band_rest_url="https://app.band.ai",
        band_ws_url="wss://app.band.ai/api/v1/socket/websocket",
        review_cache_dir=tmp_path / "cache",
        max_diff_chars=28000,
        max_retries=2,
        base_backoff_seconds=0.1,
        rejection_suppress_threshold=2,
        recurring_escalate_threshold=3,
        log_level="INFO",
    )


def _sample_pr() -> PRInput:
    return PRInput(
        pr_id="PR-10",
        title="Add refund validation",
        author="ananya.sharma",
        diff=(
            "diff --git a/services/payments/refund.py b/services/payments/refund.py\n"
            "--- a/services/payments/refund.py\n"
            "+++ b/services/payments/refund.py\n"
            "@@ -10,1 +10,3 @@\n"
            "+    db.execute(f\"UPDATE orders SET status='refunded' WHERE id='{order_id}'\")\n"
            "+    return True\n"
        ),
    )


def test_bank_modes_dev_demo_fresh(tmp_path: Path) -> None:
    fake_hs = MagicMock()

    svc_demo = HindsightMemoryService(
        _make_settings(tmp_path, bank_mode="demo"),
        client=fake_hs,
    )
    assert svc_demo.resolve_bank_id() == "payflow-orders-team"

    svc_dev = HindsightMemoryService(
        _make_settings(tmp_path, bank_mode="dev"),
        client=fake_hs,
    )
    assert svc_dev.resolve_bank_id() == "payflow-orders-team-dev"

    svc_fresh = HindsightMemoryService(
        _make_settings(tmp_path, bank_mode="fresh"),
        client=fake_hs,
    )
    fresh_id = svc_fresh.resolve_bank_id()

    assert fresh_id.startswith("payflow-orders-team-fresh-")
    fake_hs.create_bank.assert_called()


def test_build_memory_tags_includes_type_file_module_lang_author() -> None:
    tags = build_memory_tags(
        "past_decision",
        file_paths=["services/payments/refund.py"],
        languages=["python"],
        author="ananya.sharma",
        category="security",
    )

    assert "past_decision" in tags
    assert "type:past_decision" in tags
    assert "file:services/payments/refund.py" in tags
    assert "module:payments" in tags
    assert "lang:python" in tags
    assert "author:ananya.sharma" in tags
    assert "category:security" in tags


def test_recall_injection_and_cache_without_learning_tracker(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.retain.return_value = SimpleNamespace(
        success=True,
        items_count=1,
        var_async=False,
        operation_id=None,
    )

    recalled_item = SimpleNamespace(
        id="mem-1",
        text=(
            "Team architectural decision PR-04: Never build raw SQL strings; "
            "use SQLAlchemy query builder."
        ),
        type="world",
        tags=["past_decision", "module:payments"],
        context="decision",
        metadata={},
    )
    fake_hs.recall.return_value = SimpleNamespace(results=[recalled_item])

    mem_svc = HindsightMemoryService(
        settings,
        client=fake_hs,
        sleep_fn=lambda _: None,
    )

    mock_groq = MagicMock()
    mock_groq.generate_review.return_value = ReviewOutput(
        summary="SQL query builder violation.",
        comments=[
            ReviewComment(
                file="services/payments/refund.py",
                line=11,
                severity="critical",
                category="security",
                comment="Raw SQL f-string violates team decision.",
                suggested_fix=(
                    "Use SQLAlchemy update(Order).where(Order.id == order_id)"
                ),
                memory_basis=(
                    "[MEM-1] Team architectural decision PR-04: use query builder."
                ),
            )
        ],
        model_used="openai/gpt-oss-120b",
        memory_enabled=True,
    )

    reviewer = CodeReviewer(
        settings,
        groq_client=mock_groq,
        cache=ReviewCache(settings.review_cache_dir),
        memory_service=mem_svc,
    )

    pr = _sample_pr()

    first = reviewer.review_pr(pr, use_memory=True)

    assert first.memory_status == "active"
    assert first.recalled_count == 1
    assert "[MEM-1]" in first.comments[0].memory_basis

    injected_user_prompt = mock_groq.generate_review.call_args[0][1]

    assert "[MEM-1]" in injected_user_prompt
    assert "SQLAlchemy query builder" in injected_user_prompt

    fake_hs.retain.assert_not_called()

    second = reviewer.review_pr(pr, use_memory=True)

    assert second.cached is True
    assert mock_groq.generate_review.call_count == 1


def test_validate_memory_basis_clears_invented_citations() -> None:
    recalled = [
        RecalledMemory(
            memory_id="m1",
            text="Always use Decimal instead of float for currency values in payments.",
            memory_type="team_convention",
            ref_label="MEM-1",
        )
    ]

    comments = [
        ReviewComment(
            file="payments.py",
            line=5,
            severity="medium",
            category="convention",
            comment="Avoid float for money.",
            memory_basis="[MEM-1] Team requires Decimal for currency values.",
        ),
        ReviewComment(
            file="payments.py",
            line=8,
            severity="low",
            category="style",
            comment="Use snake_case.",
            memory_basis="Hallucinated memory from PR-999 about GraphQL schemas.",
        ),
    ]

    validated = validate_memory_basis(comments, recalled)

    assert "[MEM-1]" in validated[0].memory_basis
    assert validated[1].memory_basis == ""


def test_record_feedback_and_wait_until_searchable(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.retain.return_value = SimpleNamespace(
        success=True,
        items_count=1,
        var_async=False,
        operation_id=None,
    )

    fake_hs.recall.side_effect = [
        SimpleNamespace(results=[]),
        SimpleNamespace(
            results=[
                SimpleNamespace(
                    id="fb-1",
                    text="PR-10 REJECTED",
                    tags=["feedback_outcome"],
                )
            ]
        ),
    ]

    sleeps: list[float] = []

    svc = HindsightMemoryService(
        settings,
        client=fake_hs,
        sleep_fn=sleeps.append,
    )

    res = svc.record_feedback(
        pr_id="PR-10",
        comment_id="c-1",
        accepted=False,
        reason="Too noisy for helper methods",
        category="style",
        file_path="services/payments/refund.py",
        wait_searchable=True,
    )

    assert res["success"] is True
    assert res["searchable"] is True
    assert len(sleeps) == 1
    assert "feedback_outcome" in fake_hs.retain.call_args.kwargs["tags"]


def test_get_learned_summary_uses_reflect_and_breakdown(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.reflect.return_value = SimpleNamespace(
        text="Team enforces Decimal for money and SQLAlchemy query builder."
    )

    fake_hs.recall.return_value = SimpleNamespace(
        results=[
            SimpleNamespace(
                id="m1",
                text="Use Decimal for currency",
                type="world",
                tags=["team_convention"],
                context="review",
                metadata={},
            )
        ]
    )

    svc = HindsightMemoryService(settings, client=fake_hs)
    summary = svc.get_learned_summary()

    assert summary.memory_status == "active"
    assert "Decimal" in summary.reflection_text
    assert summary.counts["team_convention"] == 1


def test_get_learned_summary_fallback_preserves_feedback_metadata(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.reflect.return_value = SimpleNamespace(
        text="Team feedback history."
    )

    fake_hs.recall.return_value = SimpleNamespace(results=[])

    feedback_unit = SimpleNamespace(
        id="feedback-1",
        text="Feedback outcome: REJECTED. Too noisy.",
        tags=["feedback_outcome"],
        context="feedback:PR-10:comment-1",
        metadata={
            "pr_id": "PR-10",
            "comment_id": "comment-1",
            "outcome": "REJECTED",
            "category": "style",
        },
    )

    fake_hs.list_memories.side_effect = lambda **kwargs: (
        SimpleNamespace(items=[feedback_unit])
        if kwargs.get("tags") == ["feedback_outcome"]
        else SimpleNamespace(items=[])
    )

    svc = HindsightMemoryService(
        settings,
        client=fake_hs,
    )

    summary = svc.get_learned_summary()

    feedback = summary.by_type["feedback_outcome"]

    assert len(feedback) == 1
    assert feedback[0].metadata["outcome"] == "REJECTED"
    assert feedback[0].metadata["comment_id"] == "comment-1"


def test_graceful_degradation_when_hindsight_fails(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.create_bank.side_effect = ApiException(
        status=401,
        reason="Unauthorized",
    )
    fake_hs.recall.side_effect = ApiException(
        status=401,
        reason="Unauthorized",
    )

    mem_svc = HindsightMemoryService(
        settings,
        client=fake_hs,
    )

    mock_groq = MagicMock()
    mock_groq.generate_review.return_value = ReviewOutput(
        summary="Baseline fallback review.",
        comments=[
            ReviewComment(
                file="services/payments/refund.py",
                line=11,
                severity="high",
                category="security",
                comment="Raw SQL query.",
                suggested_fix="Parameterize query.",
                memory_basis="",
            )
        ],
        model_used="openai/gpt-oss-120b",
        memory_enabled=True,
    )

    reviewer = CodeReviewer(
        settings,
        groq_client=mock_groq,
        cache=ReviewCache(settings.review_cache_dir),
        memory_service=mem_svc,
    )

    out = reviewer.review_pr(_sample_pr(), use_memory=True)

    assert out.memory_status == "degraded"
    assert out.memory_enabled is False
    assert "memory_unavailable" in out.warnings
    assert len(out.comments) == 1
    assert out.comments[0].memory_basis == ""


def test_recurring_pattern_retained_after_original_comment_becomes_escalation(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fake_hs = MagicMock()

    fake_hs.retain.return_value = SimpleNamespace(
        success=True,
        items_count=1,
        var_async=False,
        operation_id=None,
    )

    fake_tracker = MagicMock()
    fake_tracker.settings = settings
    fake_tracker.load_state.return_value = SimpleNamespace(
    confirmed_pattern_prs={
        "payments::style": [
            "PR-08",
            "PR-09",
            "PR-10",
        ]
    }
)

    mem_svc = HindsightMemoryService(
        settings,
        client=fake_hs,
        sleep_fn=lambda _: None,
        learning_tracker=fake_tracker,
    )

    pr = _sample_pr()

    review = ReviewOutput(
        summary="Recurring issue detected in payments module.",
        comments=[
            ReviewComment(
                file="services/payments/refund.py",
                line=11,
                severity="medium",
                category="team_escalation",
                comment=(
                    "Recurring style pattern detected across three pull requests."
                ),
                suggested_fix="Review the recurring pattern.",
                memory_basis="",
            )
        ],
        model_used="openai/gpt-oss-120b",
        memory_enabled=True,
    )

    parsed = SimpleNamespace(
        languages=["python"],
        code_files=[],
    )

    result = mem_svc.post_process_and_retain(
        pr,
        parsed,
        review,
    )

    assert result is review

    fake_hs.retain.assert_called_once()

    retain_kwargs = fake_hs.retain.call_args.kwargs

    assert retain_kwargs["metadata"]["memory_type"] == "recurring_mistake"
    assert "recurring review patterns" in retain_kwargs["content"].lower()
    assert "payments::style" in retain_kwargs["content"]
    assert "PR-08" in retain_kwargs["content"]
    assert "PR-09" in retain_kwargs["content"]
    assert "PR-10" in retain_kwargs["content"]

    assert mem_svc.get_bank_version("payflow-orders-team") == 1
