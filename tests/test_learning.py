
"""Tests for Phase 3 learning behaviors: suppression, severity safeguard,
escalation, metrics, and duplicate feedback handling.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from agent.cache import ReviewCache
from agent.config import Settings
from agent.learning import LearningEngine, compute_learning_metrics
from agent.models import PRInput, ReviewComment, ReviewOutput
from agent.reviewer import CodeReviewer
from memory.hindsight_client import HindsightMemoryService

# ---------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------


def _make_settings(
    tmp_path: Path,
    *,
    suppress_threshold: int = 2,
    escalate_threshold: int = 3,
) -> Settings:
    return Settings(
        groq_api_key="test-key",
        groq_model="openai/gpt-oss-120b",
        groq_fallback_model="qwen/qwen3.8-27b",
        groq_last_resort_model="openai/gpt-oss-20b",
        groq_max_tokens=8192,
        hindsight_api_key="test-hs-key",
        hindsight_base_url="https://api.hindsight.vectorize.io",
        hindsight_bank_id="payflow-orders-team",
        hindsight_bank_mode="demo",
        band_agent_id="",
        band_api_key="",
        band_rest_url="https://app.band.ai",
        band_ws_url="wss://app.band.ai/api/v1/socket/websocket",
        review_cache_dir=tmp_path / "cache",
        max_diff_chars=28000,
        max_retries=2,
        base_backoff_seconds=0.1,
        rejection_suppress_threshold=suppress_threshold,
        recurring_escalate_threshold=escalate_threshold,
        log_level="INFO",
    )


def _pr(pr_id: str, author: str = "ananya.sharma") -> PRInput:
    return PRInput(
        pr_id=pr_id,
        title=f"Change {pr_id}",
        author=author,
        diff=(
            "diff --git a/services/payments/charge.py b/services/payments/charge.py\n"
            "--- a/services/payments/charge.py\n"
            "+++ b/services/payments/charge.py\n"
            "@@ -1,1 +1,3 @@\n"
            "+def charge(x):\n"
            "+    return x\n"
        ),
    )


def _setup_mock_reviewer(
    tmp_path: Path,
    *,
    suppress_threshold: int = 2,
    escalate_threshold: int = 3,
) -> tuple[CodeReviewer, MagicMock, str]:
    settings = _make_settings(
        tmp_path,
        suppress_threshold=suppress_threshold,
        escalate_threshold=escalate_threshold,
    )

    fake_hs = MagicMock()
    fake_hs.retain.return_value = SimpleNamespace(
        success=True,
        items_count=1,
        var_async=False,
        operation_id=None,
    )
    fake_hs.recall.return_value = SimpleNamespace(results=[])

    learning = LearningEngine(settings)

    mem_svc = HindsightMemoryService(
        settings,
        client=fake_hs,
        sleep_fn=lambda _: None,
        learning_tracker=learning,
    )

    mock_groq = MagicMock()

    reviewer = CodeReviewer(
        settings,
        groq_client=mock_groq,
        cache=ReviewCache(settings.review_cache_dir),
        memory_service=mem_svc,
        learning_engine=learning,
    )

    return reviewer, mock_groq, "test-bank"


def _apply(
    tmp_path: Path,
    comments: list[ReviewComment],
    suppressed: list[str],
) -> ReviewOutput:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    review = ReviewOutput(
        summary="s",
        comments=comments,
        model_used="m",
        memory_status="active",
    )

    return engine.apply_to_review(
        bank_id="b",
        pr=_pr("pr-9"),
        parsed=SimpleNamespace(),
        review=review,
        recalled_items=[],
        suppressed_categories=suppressed,
        escalations=[],
    )


# ---------------------------------------------------------------------
# Original Phase 3 tests
# ---------------------------------------------------------------------


def test_rejection_suppression_only_suppresses_low_style_not_high_or_security(
    tmp_path: Path,
) -> None:
    reviewer, mock_groq, bank_id = _setup_mock_reviewer(
        tmp_path,
        suppress_threshold=2,
    )

    reviewer.record_feedback(
        "PR-01",
        "c1",
        False,
        "Too pedantic",
        category="style",
        bank_id=bank_id,
        wait_searchable=False,
    )
    reviewer.record_feedback(
        "PR-02",
        "c2",
        False,
        "Team prefers short lines",
        category="style",
        bank_id=bank_id,
        wait_searchable=False,
    )

    for idx in range(3):
        reviewer.record_feedback(
            f"PR-0{idx + 1}",
            f"s{idx}",
            False,
            "Ignore security",
            category="security",
            bank_id=bank_id,
            wait_searchable=False,
        )
        reviewer.record_feedback(
            f"PR-0{idx + 1}",
            f"b{idx}",
            False,
            "Ignore bug",
            category="bug",
            bank_id=bank_id,
            wait_searchable=False,
        )

    mock_groq.generate_review.return_value = ReviewOutput(
        summary="Review with mixed severities.",
        comments=[
            ReviewComment(
                file="services/payments/charge.py",
                line=2,
                severity="nit",
                category="style",
                comment="Rename parameter x to amount",
                suggested_fix="Rename x",
            ),
            ReviewComment(
                file="services/payments/charge.py",
                line=2,
                severity="low",
                category="security",
                comment="Missing signature verification",
                suggested_fix="Verify HMAC signature",
            ),
            ReviewComment(
                file="services/payments/charge.py",
                line=2,
                severity="high",
                category="bug",
                comment="Missing null check on charge amount",
                suggested_fix="Guard None amount",
            ),
        ],
        model_used="openai/gpt-oss-120b",
        memory_enabled=True,
    )

    out = reviewer.review_pr(
        _pr("PR-04"),
        use_memory=True,
        bank_id=bank_id,
    )

    assert out.suppressed_count == 1

    remaining_categories = [c.category for c in out.comments]

    assert "style" not in remaining_categories
    assert "security" in remaining_categories
    assert "bug" in remaining_categories


def test_recurring_pattern_escalates_once_and_stops_repeating_nit(
    tmp_path: Path,
) -> None:
    reviewer, mock_groq, bank_id = _setup_mock_reviewer(
        tmp_path,
        escalate_threshold=3,
    )

    def _nit_output() -> ReviewOutput:
        return ReviewOutput(
            summary="Naming nit.",
            comments=[
                ReviewComment(
                    file="services/payments/charge.py",
                    line=2,
                    severity="low",
                    category="naming",
                    comment="Use descriptive variable name instead of x",
                    suggested_fix="Rename x -> order_total",
                )
            ],
            model_used="openai/gpt-oss-120b",
            memory_enabled=True,
        )

    mock_groq.generate_review.side_effect = [
        _nit_output(),
        _nit_output(),
        _nit_output(),
        _nit_output(),
    ]

    r1 = reviewer.review_pr(_pr("PR-01"), use_memory=True, bank_id=bank_id)
    r2 = reviewer.review_pr(_pr("PR-02"), use_memory=True, bank_id=bank_id)
    r3 = reviewer.review_pr(_pr("PR-03"), use_memory=True, bank_id=bank_id)
    r4 = reviewer.review_pr(_pr("PR-04"), use_memory=True, bank_id=bank_id)

    assert len(r1.escalations) == 0
    assert len(r2.escalations) == 0
    assert len(r3.escalations) == 1
    assert "3 PRs" in r3.escalations[0]
    assert any(c.category == "team_escalation" for c in r3.comments)
    assert not any(c.category == "naming" for c in r3.comments)

    assert not any(c.category == "team_escalation" for c in r4.comments)
    assert not any(c.category == "naming" for c in r4.comments)
    assert r4.suppressed_count == 1


def test_compute_learning_metrics_from_real_stored_reviews(
    tmp_path: Path,
) -> None:
    reviewer, mock_groq, bank_id = _setup_mock_reviewer(tmp_path)
    settings = reviewer.settings

    mock_groq.generate_review.side_effect = [
        ReviewOutput(
            summary="PR 1 generic",
            comments=[
                ReviewComment(
                    file="services/payments/charge.py",
                    line=2,
                    severity="high",
                    category="null_check",
                    comment="Missing null check",
                    memory_basis="",
                ),
                ReviewComment(
                    file="services/payments/charge.py",
                    line=3,
                    severity="low",
                    category="style",
                    comment="Style nit",
                    memory_basis="",
                ),
            ],
            model_used="openai/gpt-oss-120b",
            memory_enabled=True,
        ),
        ReviewOutput(
            summary="PR 2 personalized",
            comments=[
                ReviewComment(
                    file="services/payments/charge.py",
                    line=2,
                    severity="high",
                    category="null_check",
                    comment="Missing null check",
                    memory_basis="[MEM-1] Missing null check flagged in PR-01",
                ),
            ],
            model_used="openai/gpt-oss-120b",
            memory_enabled=True,
        ),
    ]

    reviewer.memory_service._client.recall.side_effect = [
        SimpleNamespace(results=[]),
        SimpleNamespace(results=[]),
        SimpleNamespace(results=[]),
        SimpleNamespace(results=[]),
        SimpleNamespace(
            results=[
                SimpleNamespace(
                    id="m1",
                    text="Missing null check flagged in PR-01",
                    type="world",
                    tags=["recurring_mistake"],
                    context="",
                    metadata={},
                )
            ]
        ),
        SimpleNamespace(results=[]),
        SimpleNamespace(results=[]),
        SimpleNamespace(results=[]),
    ]

    reviewer.review_pr(_pr("PR-01"), use_memory=True, bank_id=bank_id)

    reviewer.record_feedback(
        "PR-01",
        "c1",
        True,
        category="null_check",
        bank_id=bank_id,
        wait_searchable=False,
    )
    reviewer.record_feedback(
        "PR-01",
        "c2",
        False,
        category="style",
        bank_id=bank_id,
        wait_searchable=False,
    )

    reviewer.review_pr(_pr("PR-02"), use_memory=True, bank_id=bank_id)

    reviewer.record_feedback(
        "PR-02",
        "c1",
        True,
        category="null_check",
        bank_id=bank_id,
        wait_searchable=False,
    )

    metrics = compute_learning_metrics(bank_id, settings=settings)

    assert metrics["total_prs"] == 2

    s1, s2 = metrics["series"]

    assert s1["memory_informed_comment_ratio"] == 0.0
    assert s1["repeated_comment_rate"] == 0.0
    assert s1["acceptance_rate"] == 0.5

    assert s2["memory_informed_comment_ratio"] == 1.0
    assert s2["repeated_comment_rate"] == 1.0
    assert s2["acceptance_rate"] == 1.0
    assert s2["cumulative_acceptance_rate"] == 0.6667


# ---------------------------------------------------------------------
# Suppression regression tests
# ---------------------------------------------------------------------


def test_rejected_style_category_does_not_hide_high_severity(
    tmp_path: Path,
) -> None:
    comments = [
        ReviewComment(
            file="services/payments/charge.py",
            line=1,
            severity="high",
            category="naming_convention",
            comment="camelCase name",
        )
    ]

    result = _apply(tmp_path, comments, ["naming"])

    assert len(result.comments) == 1
    assert result.suppressed_count == 0


def test_rejecting_style_never_hides_real_defects(
    tmp_path: Path,
) -> None:
    comments = [
        ReviewComment(
            file="services/payments/charge.py",
            line=1,
            severity="critical",
            category="missing_imports",
            comment="db is not imported",
        ),
        ReviewComment(
            file="services/payments/charge.py",
            line=2,
            severity="high",
            category="security",
            comment="no auth",
        ),
        ReviewComment(
            file="services/payments/charge.py",
            line=3,
            severity="high",
            category="validation",
            comment="no check",
        ),
    ]

    result = _apply(
        tmp_path,
        comments,
        ["naming", "style", "import", "formatting"],
    )

    assert [c.category for c in result.comments] == [
        "missing_imports",
        "security",
        "validation",
    ]
    assert result.suppressed_count == 0


def test_rejected_naming_remark_filed_under_another_category_is_still_suppressed(
    tmp_path: Path,
) -> None:
    comments = [
        ReviewComment(
            file="services/orders/refunds.py",
            line=1,
            severity="low",
            category="conventions",
            comment=(
                "Function name `loadRefunds` and parameter `customerId` "
                "use camelCase."
            ),
        ),
        ReviewComment(
            file="services/orders/refunds.py",
            line=2,
            severity="critical",
            category="missing_imports",
            comment="db is not imported",
        ),
    ]

    result = _apply(tmp_path, comments, ["naming"])

    assert [c.category for c in result.comments] == ["missing_imports"]
    assert result.suppressed_count == 1


def test_naming_text_is_kept_when_naming_was_not_rejected(
    tmp_path: Path,
) -> None:
    comments = [
        ReviewComment(
            file="services/orders/refunds.py",
            line=1,
            severity="medium",
            category="conventions",
            comment="Parameter uses camelCase.",
        )
    ]

    result = _apply(tmp_path, comments, ["documentation"])

    assert len(result.comments) == 1
    assert result.suppressed_count == 0


# ---------------------------------------------------------------------
# Duplicate feedback regression tests
# ---------------------------------------------------------------------


def test_duplicate_rejection_is_counted_once(tmp_path: Path) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    for _ in range(2):
        engine.record_feedback_event(
            bank_id="test-bank",
            pr_id="PR-01",
            comment_id="comment-1",
            accepted=False,
            category="style",
            reason="Too many style comments",
        )

    state = engine.load_state("test-bank")

    assert state.rejection_counts["style"] == 1
    assert len(state.feedback) == 1


def test_rejected_feedback_changed_to_accepted_reverses_count(
    tmp_path: Path,
) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    kwargs = {
        "bank_id": "test-bank",
        "pr_id": "PR-01",
        "comment_id": "comment-1",
        "category": "style",
    }

    engine.record_feedback_event(**kwargs, accepted=False)
    engine.record_feedback_event(**kwargs, accepted=True)

    state = engine.load_state("test-bank")

    assert "style" not in state.rejection_counts
    assert len(state.feedback) == 1
    assert state.feedback[0]["accepted"] is True


def test_accepted_feedback_changed_to_rejected_increments_once(
    tmp_path: Path,
) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    kwargs = {
        "bank_id": "test-bank",
        "pr_id": "PR-01",
        "comment_id": "comment-1",
        "category": "style",
    }

    engine.record_feedback_event(**kwargs, accepted=True)
    engine.record_feedback_event(**kwargs, accepted=False)
    engine.record_feedback_event(**kwargs, accepted=False)

    state = engine.load_state("test-bank")

    assert state.rejection_counts["style"] == 1
    assert len(state.feedback) == 1


def test_feedback_persists_after_engine_restart(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    settings = _make_settings(tmp_path)

    first_engine = LearningEngine(settings, state_dir=state_dir)

    first_engine.record_feedback_event(
        bank_id="test-bank",
        pr_id="PR-01",
        comment_id="comment-1",
        accepted=False,
        category="style",
    )

    second_engine = LearningEngine(settings, state_dir=state_dir)
    state = second_engine.load_state("test-bank")

    assert state.rejection_counts["style"] == 1
    assert len(state.feedback) == 1


# ---------------------------------------------------------------------
# Human-confirmed recurrence regression tests
# ---------------------------------------------------------------------


def test_accepted_feedback_tracks_confirmed_pattern_across_prs(
    tmp_path: Path,
) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    for pr_id in ("PR-01", "PR-02", "PR-03"):
        engine.record_feedback_event(
            bank_id="test-bank",
            pr_id=pr_id,
            comment_id=f"comment-{pr_id}",
            accepted=True,
            category="style",
            file_path="services/orders/refunds.py",
        )

    state = engine.load_state("test-bank")

    expected_key = "orders::style"

    assert expected_key in state.confirmed_pattern_prs
    assert state.confirmed_pattern_prs[expected_key] == [
        "PR-01",
        "PR-02",
        "PR-03",
    ]


def test_duplicate_accepted_feedback_does_not_duplicate_confirmed_pr(
    tmp_path: Path,
) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    kwargs = {
        "bank_id": "test-bank",
        "pr_id": "PR-01",
        "comment_id": "comment-1",
        "accepted": True,
        "category": "style",
        "file_path": "services/orders/refunds.py",
    }

    engine.record_feedback_event(**kwargs)
    engine.record_feedback_event(**kwargs)

    state = engine.load_state("test-bank")

    expected_key = "orders::style"

    assert state.confirmed_pattern_prs[expected_key] == ["PR-01"]


def test_changing_accepted_feedback_to_rejected_removes_confirmation(
    tmp_path: Path,
) -> None:
    engine = LearningEngine(
        _make_settings(tmp_path),
        state_dir=tmp_path / "state",
    )

    kwargs = {
        "bank_id": "test-bank",
        "pr_id": "PR-01",
        "comment_id": "comment-1",
        "category": "style",
        "file_path": "services/orders/refunds.py",
    }

    engine.record_feedback_event(**kwargs, accepted=True)

    state = engine.load_state("test-bank")
    assert state.confirmed_pattern_prs == {
        "orders::style": ["PR-01"]
    }

    engine.record_feedback_event(**kwargs, accepted=False)

    state = engine.load_state("test-bank")
    assert state.confirmed_pattern_prs == {}
