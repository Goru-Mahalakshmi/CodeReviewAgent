"""Regression tests: author tags and the learning-curve order."""

from agent.models import PRInput, ReviewOutput
from memory.schemas import build_memory_tags
from storage.db import ReviewStore


def test_author_tag_is_slugged():
    tags = build_memory_tags("team_convention", author="Ravi Kumar")
    assert "author:ravi-kumar" in tags


def test_re_review_keeps_curve_order_and_skips_custom(tmp_path):
    store = ReviewStore(tmp_path / "t.db")
    for pr_id in ("pr-01", "pr-02", "custom-ab", "pr-01"):
        out = ReviewOutput(summary="s", comments=[], model_used="m", memory_status="active")
        store.save_review("run", PRInput(pr_id=pr_id, title="t"), out, use_memory=True)
    assert [row["pr_id"] for row in store.metrics("run")] == ["pr-01", "pr-02"]


def test_ratings_on_a_newer_review_still_count_for_the_curve(tmp_path):
    """The curve uses the first review of a PR, but feedback lands on the newest memory-ON review."""
    from agent.models import ReviewComment

    store = ReviewStore(tmp_path / "t.db")
    comment = ReviewComment(file="payments/a.py", line=1, category="testing", comment="add a test")
    for _ in range(2):  # the replay review, then a re-review from the dashboard
        out = ReviewOutput(summary="s", comments=[comment], model_used="m", memory_status="active")
        store.save_review("run", PRInput(pr_id="pr-01", title="t"), out, use_memory=True)
    assert store.save_feedback("run", "pr-01", "pr-01-c1", True, None)
    assert store.metrics("run")[0]["acceptance_rate"] == 1.0


def _review(*comments):
    from agent.models import ReviewComment

    return ReviewOutput(
        summary="s",
        model_used="m",
        memory_status="active",
        comments=[
            ReviewComment(file=f, line=1, category=cat, comment="c", memory_basis=basis) for f, cat, basis in comments
        ],
    )


def test_team_alerts_do_not_inflate_the_memory_ratio(tmp_path):
    """An alert always carries a memory note, so counting it would make the curve look better than it is."""
    store = ReviewStore(tmp_path / "t.db")
    store.save_review(
        "run",
        PRInput(pr_id="pr-01", title="t"),
        _review(
            ("payments/a.py", "testing", "[MEM-1] seen"),
            ("payments/a.py", "style", ""),
            ("payments/a.py", "team_escalation", "Pattern observed across 3 PRs"),
        ),
        use_memory=True,
    )
    store.save_review(
        "run",
        PRInput(pr_id="pr-02", title="t"),
        _review(("payments/b.py", "testing", ""), ("payments/b.py", "team_escalation", "Pattern observed")),
        use_memory=True,
    )
    first, second = store.metrics("run")
    assert (first["total_comments"], first["team_alerts"]) == (2, 1)
    assert first["memory_informed_ratio"] == 0.5  # 1 of 2 model comments, not 2 of 3
    assert second["repeated_comment_rate"] == 1.0  # the one real comment repeats; the alert is not in the base


def test_learning_metrics_function_ignores_team_alerts(tmp_path):
    from agent.learning import BankLearningState, LearningEngine, compute_learning_metrics

    engine = LearningEngine(state_dir=tmp_path)
    state = BankLearningState(bank_id="b")
    state.reviews = [
        {
            "pr_id": "pr-01",
            "memory_enabled": True,
            "comments": [
                {"file": "payments/a.py", "category": "testing", "memory_basis": "[MEM-1] x"},
                {"file": "payments/a.py", "category": "style", "memory_basis": ""},
                {"file": "payments/a.py", "category": "team_escalation", "memory_basis": "Pattern observed"},
            ],
        }
    ]
    engine.save_state(state)
    result = compute_learning_metrics("b", state_dir=tmp_path)["series"][0]
    assert result["total_comments"] == 2 and result["memory_informed_comment_ratio"] == 0.5


def test_low_severity_share_counts_only_model_comments(tmp_path):
    from agent.models import ReviewComment

    store = ReviewStore(tmp_path / "t.db")
    comments = [
        ReviewComment(file="payments/a.py", line=1, severity=sev, category=cat, comment="c")
        for sev, cat in (("low", "docs"), ("nit", "style"), ("high", "security"), ("medium", "team_escalation"))
    ]
    store.save_review(
        "run",
        PRInput(pr_id="pr-01", title="t"),
        ReviewOutput(summary="s", comments=comments, model_used="m", memory_status="active"),
        use_memory=True,
    )
    row = store.metrics("run")[0]
    assert row["low_severity_share"] == round(2 / 3, 4) or abs(row["low_severity_share"] - 2 / 3) < 1e-6


def test_todo_and_typing_nits_can_be_silenced_but_never_medium_or_security():
    from agent.learning import is_suppressible_comment
    from agent.models import ReviewComment

    def comment(severity, category):
        return ReviewComment(file="a.py", line=1, severity=severity, category=category, comment="c")

    assert is_suppressible_comment(comment("nit", "todo"))
    assert is_suppressible_comment(comment("low", "typing"))
    assert not is_suppressible_comment(comment("medium", "todo"))  # severity gate
    assert not is_suppressible_comment(comment("low", "security"))  # security is never silenced
    assert not is_suppressible_comment(comment("high", "validation"))


def test_controlled_suppression_verdicts():
    import importlib
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    script = importlib.import_module("live_learning_check")
    assert script.suppression_verdict(0, 0).startswith("INCONCLUSIVE")
    assert script.suppression_verdict(1, 0).startswith("PASS")
    assert script.suppression_verdict(1, 2).startswith("FAIL")
    diff = script.BASELINE_DIFFS[0]
    assert diff.startswith("diff --git a/services/orders/export.py") and "+def exportOrders(customerId):" in diff


def test_verdict_does_not_pass_when_a_rejected_nit_comes_back_as_high():
    import importlib
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    script = importlib.import_module("live_learning_check")
    verdict = script.suppression_verdict(1, 1, rerated_higher=1)
    assert verdict.startswith("FAIL") and "re-rated" in verdict
    assert "from app.db import db" in script.BASELINE_DIFFS[0]  # the test code has real imports


def test_baseline_picks_a_naming_remark_even_when_rated_medium():
    import importlib
    import sys
    from pathlib import Path

    from agent.models import ReviewComment

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    script = importlib.import_module("live_learning_check")
    comments = [
        ReviewComment(file="a.py", line=1, severity="medium", category="type_hints", comment="no type hints"),
        ReviewComment(
            file="a.py",
            line=2,
            severity="medium",
            category="conventions",
            comment="Function name `loadRefunds` uses camelCase.",
        ),
    ]
    index, comment, category = script.pick_rejectable(comments)
    assert (index, category) == (2, "naming")
    assert script.pick_rejectable(comments[:1]) is None
