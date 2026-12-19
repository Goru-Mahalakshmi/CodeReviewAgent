
"""Regression and edge-case tests for the service, API validation and Band adapter (no network)."""

import hashlib
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agent.models import ReviewComment, ReviewOutput
from agent.service import ReviewService
from api import main
from integrations.band.adapter import HELP, format_review, handle_text

DIFF = (
    "diff --git a/payments/a.py b/payments/a.py\n"
    "--- a/payments/a.py\n"
    "+++ b/payments/a.py\n"
    "@@ -1 +1 @@\n"
    "+x = 1\n"
)


class Reviewer:
    """Fake reviewer: different text for memory ON and OFF, remembers feedback."""

    def __init__(self):
        self.feedback_texts = []

    def review_pr(self, pr, use_memory=True, **kwargs):
        text = "ON comment" if use_memory else "OFF comment"

        comment = ReviewComment(
            file="payments/a.py",
            line=1,
            category="testing",
            comment=text,
            memory_basis="[MEM-1] seen before" if use_memory else "",
        )

        return ReviewOutput(
            summary="s",
            comments=[comment],
            model_used="m",
            memory_status="active" if use_memory else "off",
            escalations=["pattern seen in 3 PRs"] if use_memory else [],
        )

    def record_feedback(self, pr_id, comment_id, accepted, reason, **kwargs):
        self.feedback_texts.append(kwargs["comment_text"])
        return {"success": True}


@pytest.fixture
def service(tmp_path):
    instance = ReviewService(
        Reviewer(),
        tmp_path / "t.db",
        bank="bank",
    )
    yield instance
    instance.close()


@pytest.mark.parametrize(
    "order",
    [(False, True), (True, False)],
    ids=["off-then-on", "on-then-off"],
)
def test_feedback_targets_the_memory_on_review_whatever_the_order(
    service, tmp_path, order
):
    """Feedback must target the memory-enabled review."""

    for use_memory in order:
        service.review(use_memory, pr_id="pr-01")

    assert service.feedback("pr-01", "pr-01-c1", False, "noisy")

    assert service.reviewer.feedback_texts == ["ON comment"]

    rows = (
        sqlite3.connect(tmp_path / "t.db")
        .execute(
            "SELECT r.use_memory, c.accepted "
            "FROM comments c JOIN reviews r ON r.id = c.review_id"
        )
        .fetchall()
    )

    assert sorted(rows) == [(0, None), (1, 0)]


def test_feedback_for_unknown_comment_raises_key_error(service):
    service.review(True, pr_id="pr-01")

    with pytest.raises(KeyError):
        service.feedback("pr-01", "pr-01-c9", True)


def test_custom_diff_gets_a_stable_id(service):
    first = service.review(True, diff=DIFF)["pr_id"]
    second = service.review(True, diff=DIFF)["pr_id"]

    expected = "custom-" + hashlib.sha1(
        DIFF.encode("utf-8")
    ).hexdigest()[:8]

    assert first == second == expected


def test_api_rejects_bad_review_requests(service, monkeypatch):
    monkeypatch.setattr(main, "service", lambda: service)

    client = TestClient(main.app)

    assert client.post("/review", json={}).status_code == 422
    assert client.post("/review", json={"diff": "   "}).status_code == 422

    assert client.post(
        "/review",
        json={"diff": "x" * (main.MAX_DIFF_CHARS + 1)},
    ).status_code == 422

    assert client.post(
        "/review",
        json={"diff": DIFF, "use_memory": False},
    ).status_code == 200

    body = {
        "pr_id": "pr-01",
        "comment_id": "nope",
        "accepted": True,
    }

    assert client.post("/feedback", json=body).status_code == 404


def test_api_hides_internal_errors(monkeypatch):
    class Broken:
        def review(self, *args, **kwargs):
            raise RuntimeError("secret internal detail")

    monkeypatch.setattr(main, "service", lambda: Broken())

    response = TestClient(main.app).post(
        "/review",
        json={"pr_id": "pr-01"},
    )

    assert response.status_code == 502
    assert "secret" not in response.text


def test_band_formats_review_with_memory_and_alerts(service):
    reply = format_review(
        service.review(True, pr_id="pr-01")
    )

    assert "Review of pr-01 (memory: active, model: m)" in reply
    assert "pr-01-c1" in reply
    assert "memory: [MEM-1] seen before" in reply
    assert "ALERT: pattern seen in 3 PRs" in reply


def test_band_accepts_a_pasted_diff_and_strips_mentions(service):
    reply = handle_text(
        service,
        "@CodeReviewAgent please look:\n```\n" + DIFF + "```",
    )

    assert reply.startswith("Review of custom-")


def test_band_reports_errors_without_leaking_details(service):
    assert handle_text(
        service, "review pr-does-not-exist"
    ).startswith("Could not complete that (KeyError)")

    assert handle_text(
        service, "accept pr-01-c1"
    ).startswith("Could not complete that")

    assert handle_text(service, "") == HELP
    assert handle_text(service, "accept") == HELP


def test_dashboard_keeps_the_elements_its_script_needs():
    """Check dashboard IDs and safe text rendering."""

    page = (
        Path(__file__).resolve().parent.parent
        / "dashboard"
        / "index.html"
    ).read_text(encoding="utf-8")

    for element_id in (
        "pr",
        "run",
        "diff",
        "status",
        "off",
        "on",
        "learn",
        "learned",
        "legend",
        "chart",
    ):
        assert f'id="{element_id}"' in page, element_id

    assert not re.search(
        r"\.innerHTML\b|insertAdjacentHTML|document\.write",
        page,
    )


def test_band_prints_an_alert_once_and_offers_no_accept_id_for_it():
    res = {
        "pr_id": "pr-05",
        "memory_status": "active",
        "model_used": "m",
        "summary": "s",
        "escalations": [
            "security has appeared in 3 PRs"
        ],
        "comments": [
            {
                "id": "pr-05-c1",
                "severity": "high",
                "file": "a.py",
                "line": 1,
                "comment": "real",
                "category": "security",
                "memory_basis": "",
            },
            {
                "id": "pr-05-c2",
                "severity": "medium",
                "file": "a.py",
                "line": 1,
                "comment": "security has appeared in 3 PRs",
                "category": "team_escalation",
                "memory_basis": "Pattern observed",
            },
        ],
    }

    reply = format_review(res)

    assert reply.count(
        "security has appeared in 3 PRs"
    ) == 1

    assert "pr-05-c2" not in reply
    assert "pr-05-c1" in reply


# NEW REGRESSION TESTS


def test_learned_classifies_rejected_feedback_using_metadata(
    service, monkeypatch
):
    """Accepted feedback must not be classified as rejected."""

    memories = {
        "feedback_outcome": [
            SimpleNamespace(
                text="Feedback was rejected.",
                metadata={"outcome": "REJECTED"},
            ),
            SimpleNamespace(
                text=(
                    "Accepted because the suggested fix was not needed; "
                    "reject the alternative."
                ),
                metadata={"outcome": "ACCEPTED"},
            ),
        ]
    }

    monkeypatch.setattr(
        service.reviewer,
        "get_learned_summary",
        lambda **kwargs: SimpleNamespace(
            by_type=memories,
            reflection_text="Learning summary",
            memory_status="active",
        ),
        raising=False,
    )

    result = service.learned()

    assert result["rejected_patterns"] == [
        "Feedback was rejected."
    ]


def test_learned_supports_legacy_rejected_feedback(
    service, monkeypatch
):
    """Older feedback without metadata should remain supported."""

    memories = {
        "feedback_outcome": [
            SimpleNamespace(
                text=(
                    "Feedback outcome for PR pr-01 "
                    "comment c1: REJECTED."
                ),
                metadata={},
            ),
            SimpleNamespace(
                text=(
                    "Feedback outcome for PR pr-02 "
                    "comment c2: ACCEPTED."
                ),
                metadata={},
            ),
        ]
    }

    monkeypatch.setattr(
        service.reviewer,
        "get_learned_summary",
        lambda **kwargs: SimpleNamespace(
            by_type=memories,
            reflection_text="Learning summary",
            memory_status="active",
        ),
        raising=False,
    )

    result = service.learned()

    assert len(result["rejected_patterns"]) == 1
    assert "pr-01" in result["rejected_patterns"][0]
