"""Tests for baseline CodeReviewer behavior and review caching."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from agent.cache import ReviewCache
from agent.config import Settings
from agent.models import PRInput, ReviewComment, ReviewOutput
from agent.reviewer import CodeReviewer


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        groq_api_key="test-key",
        groq_model="openai/gpt-oss-120b",
        groq_fallback_model="qwen/qwen3.8-27b",
        groq_last_resort_model="openai/gpt-oss-20b",
        groq_max_tokens=8192,
        hindsight_api_key="",
        hindsight_base_url="https://api.hindsight.vectorize.io",
        hindsight_bank_id="test-bank",
        hindsight_bank_mode="demo",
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


def test_empty_diff_short_circuits_without_llm_call(tmp_path: Path) -> None:
    mock_groq = MagicMock()
    reviewer = CodeReviewer(_make_settings(tmp_path), groq_client=mock_groq)

    out = reviewer.review_pr(PRInput(title="Empty PR", author="ananya", diff=""))
    assert out.comments == []
    assert "empty_diff" in out.warnings
    mock_groq.generate_review.assert_not_called()


def test_non_code_only_diff_short_circuits(tmp_path: Path) -> None:
    mock_groq = MagicMock()
    reviewer = CodeReviewer(_make_settings(tmp_path), groq_client=mock_groq)

    diff = "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n"
    out = reviewer.review_pr(PRInput(title="Update logo", author="rohan", diff=diff))
    assert out.comments == []
    assert "non_code_only" in out.warnings
    mock_groq.generate_review.assert_not_called()


def test_duplicate_run_uses_cache_per_mode(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    mock_groq = MagicMock()
    mock_groq.generate_review.return_value = ReviewOutput(
        summary="Found 1 issue.",
        comments=[
            ReviewComment(
                file="payments/refund.py",
                line=24,
                severity="high",
                category="bug",
                comment="Missing None check on refund_amount",
                suggested_fix="Validate refund_amount > 0 before gateway call",
                memory_basis="",
            )
        ],
        model_used="openai/gpt-oss-120b",
        memory_enabled=False,
    )

    reviewer = CodeReviewer(
        settings,
        groq_client=mock_groq,
        cache=ReviewCache(settings.review_cache_dir),
    )
    pr = PRInput(
        pr_id="PR-01",
        title="Add refund helper",
        author="ananya",
        diff="diff --git a/payments/refund.py b/payments/refund.py\n--- a/payments/refund.py\n+++ b/payments/refund.py\n@@ -20,1 +20,3 @@\n+def refund(amt):\n+    return amt * 100\n",
    )

    first = reviewer.review_pr(pr, use_memory=False)
    second = reviewer.review_pr(pr, use_memory=False)
    assert first.cached is False
    assert second.cached is True
    assert mock_groq.generate_review.call_count == 1

    # Different memory mode should miss cache and execute a separate call.
    third = reviewer.review_pr(pr, use_memory=True)
    assert third.cached is False
    assert mock_groq.generate_review.call_count == 2
    assert set(first.to_public_dict().keys()) == {"summary", "comments"}
