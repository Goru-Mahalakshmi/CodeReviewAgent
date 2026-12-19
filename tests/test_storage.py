"""Tests for SQLite storage, the synthetic dataset and one replay step (no network)."""

import json
import sys
from pathlib import Path

from agent.diff_parser import parse_unified_diff
from agent.models import PRInput, ReviewComment, ReviewOutput
from storage.db import ReviewStore

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import run_demo  # noqa: E402

PRS = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "data" / "prs").glob("pr-*.json"))]


def _review(basis: str) -> ReviewOutput:
    comment = ReviewComment(file="payments/a.py", line=1, category="error-handling", comment="x", memory_basis=basis)
    return ReviewOutput(summary="s", comments=[comment], model_used="m", memory_status="active")


def test_metrics_come_from_stored_rows(tmp_path):
    store = ReviewStore(tmp_path / "t.db")
    for pr_id, basis in (("pr-01", ""), ("pr-02", "[MEM-1] seen")):
        store.save_review("run", PRInput(pr_id=pr_id, title="t"), _review(basis), use_memory=True)
    assert store.save_feedback("run", "pr-02", "pr-02-c1", True)
    assert not store.save_feedback("run", "pr-02", "missing", True)
    first, second = store.metrics("run")
    assert (first["memory_informed_ratio"], first["acceptance_rate"]) == (0.0, None)
    assert (second["memory_informed_ratio"], second["repeated_comment_rate"], second["acceptance_rate"]) == (
        1.0,
        1.0,
        1.0,
    )
    assert store.metrics("other") == []


def test_dataset_is_valid_and_has_repeating_mistakes():
    assert len(PRS) == 18
    for pr in PRS:
        parsed = parse_unified_diff(pr["diff"], max_chars=28000)
        assert [f.path for f in parsed.code_files] == pr["files_changed"]
    for category in ("input-validation", "error-handling", "testing", "naming"):
        assert sum(any(o["category"] == category for o in pr["outcomes"]) for pr in PRS) >= 4


def test_replay_one_stores_review_feedback_and_memory(tmp_path):
    calls = {"feedback": [], "retain": []}

    class Reviewer:
        def review_pr(self, pr, **kwargs):
            return _review("")

        def record_feedback(self, *args, **kwargs):
            calls["feedback"].append(args)
            return {"success": True}

    class Memory:
        def retain_memory(self, **kwargs):
            calls["retain"].append(kwargs)
            return {"success": True}

    store = ReviewStore(tmp_path / "t.db")
    data = next(p for p in PRS if p["pr_id"] == "pr-03")
    run_demo.replay_one(data, reviewer=Reviewer(), memory=Memory(), store=store, bank="b")
    assert len(calls["feedback"]) == 1 and len(calls["retain"]) == 1
    assert store.metrics("b")[0]["acceptance_rate"] == 1.0
