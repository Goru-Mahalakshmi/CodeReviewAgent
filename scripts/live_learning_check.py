"""Live Phase 3 verification: Hindsight memory, suppression, escalation and metrics."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent.cache import ReviewCache
from agent.config import Settings
from agent.learning import (
    LearningEngine,
    compute_learning_metrics,
    is_naming_text_comment,
    is_style_only_comment,
    is_suppressible_comment,
)
from agent.models import (
    ParsedDiff,
    PRInput,
    ReviewComment,
    ReviewOutput,
)
from agent.reviewer import CodeReviewer
from memory.hindsight_client import HindsightMemoryService

STYLE_AND_NULL_DIFF_A = """diff --git a/services/orders/create.py b/services/orders/create.py
index 1111111..2222222 100644
--- a/services/orders/create.py
+++ b/services/orders/create.py
@@ -10,2 +10,6 @@ def create_order(payload):
+    amt = payload.get("amount")
+    # TODO: check this later
+    x = amt * 100
+    return {"cents": x}
"""

STYLE_AND_NULL_DIFF_B = """diff --git a/services/orders/update.py b/services/orders/update.py
index 3333333..4444444 100644
--- a/services/orders/update.py
+++ b/services/orders/update.py
@@ -20,2 +20,6 @@ def update_order(payload):
+    amt = payload.get("amount")
+    # TODO: clean variable name
+    x = amt * 100
+    return {"cents": x}
"""

STYLE_AND_NULL_DIFF_C = """diff --git a/services/orders/cancel.py b/services/orders/cancel.py
index 5555555..6666666 100644
--- a/services/orders/cancel.py
+++ b/services/orders/cancel.py
@@ -5,2 +5,6 @@ def cancel_order(payload):
+    amt = payload.get("refund_amount")
+    # TODO: check refund_amount
+    x = amt * 100
+    return {"refund_cents": x}
"""


def _camel_case_diff(path: str, function: str, argument: str) -> str:
    """Create a small example containing camelCase naming."""
    return (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1,6 @@\n"
        "+from app.db import db\n"
        "+from app.models import Order\n"
        f"+def {function}({argument}):\n"
        '+    """Return the rows for this account."""\n'
        f"+    rows = db.query(Order).filter_by(account_id={argument}).all()\n"
        "+    return [row.to_dict() for row in rows]\n"
    )


BASELINE_DIFFS = [
    _camel_case_diff("services/orders/export.py", "exportOrders", "customerId"),
    _camel_case_diff("services/orders/lookup.py", "findOrders", "accountId"),
    _camel_case_diff("services/orders/list.py", "listOrders", "buyerId"),
]

FOLLOWUP_DIFFS = [
    _camel_case_diff("services/orders/invoices.py", "listInvoices", "accountId"),
    _camel_case_diff("services/orders/refunds.py", "loadRefunds", "customerId"),
]


def suppression_verdict(
    baseline_nits: int,
    same_kind_after: int,
    suppressed_count: int | None = None,
    rerated_higher: int = 0,
) -> str:
    """Evaluate whether rejected naming/style comments were suppressed."""

    if baseline_nits == 0:
        return "INCONCLUSIVE: no baseline naming/style nit was found."

    if rerated_higher > 0:
        return f"FAIL: {rerated_higher} rejected comment(s) were re-rated to a higher severity."

    # Backward compatibility for the original two-argument tests.
    if suppressed_count is None:
        if same_kind_after > 0:
            return f"FAIL: {same_kind_after} rejected-kind comment(s) remain."
        return "PASS: no rejected-kind comments remained."

    # Strict verification for the actual live/deterministic check.
    if suppressed_count <= 0:
        return (
            "FAIL: the filter did not demonstrably remove any comments. "
            "A model omitting a comment is not proof of suppression."
        )

    if same_kind_after > 0:
        return f"FAIL: {same_kind_after} rejected-kind comment(s) remain; {rerated_higher} were above low severity."

    return f"PASS: the filter removed {suppressed_count} comment(s), and no rejected-kind comments remained."


def pick_rejectable(comments):
    """Find a low-risk style or naming comment to reject."""
    for index, comment in enumerate(comments, start=1):
        if is_suppressible_comment(comment) or is_style_only_comment(comment):
            return index, comment, comment.category

        if is_naming_text_comment(comment):
            return index, comment, "naming"

    return None


def deterministic_suppression_check(
    reviewer: CodeReviewer,
    mem_svc: HindsightMemoryService,
    learning: LearningEngine,
    bank: str,
) -> bool:
    """Verify suppression using an injected comment, not an LLM-generated one."""
    print("\n=== Deterministic suppression verification ===")

    pr = PRInput(
        pr_id="SUPPRESSION-VERIFY",
        title="Verify team naming preferences",
        author="test-reviewer",
        diff="",
    )

    # Record two rejected naming feedback events.
    for attempt in (1, 2):
        reviewer.record_feedback(
            pr_id=pr.pr_id,
            comment_id=f"naming-rejection-{attempt}",
            accepted=False,
            reason="The team does not want naming-style nits.",
            category="naming",
            file_path="services/orders/example.py",
            comment_text="Function name should use snake_case.",
            bank_id=bank,
            author="test-reviewer",
        )

    # Confirm that the local learning state reached its threshold.
    suppressed_categories = learning.get_suppressed_categories(
        bank_id=bank,
        recalled_items=[],
    )

    print(f"Suppressed categories: {suppressed_categories}")

    if "naming" not in suppressed_categories:
        print("FAIL: naming did not reach the suppression threshold.")
        return False

    # Retrieve the real review context from Hindsight service.
    bundle = mem_svc.prepare_review_context(
        pr,
        ParsedDiff(),
        bank_id=bank,
    )

    if bundle.memory_status != "active":
        print(f"FAIL: Hindsight status is {bundle.memory_status}.")
        return False

    if "naming" not in bundle.suppressed_categories:
        print("FAIL: prepare_review_context did not pass the naming suppression category.")
        return False

    # Inject a deliberately known naming nit.
    naming_comment = ReviewComment(
        file="services/orders/example.py",
        line=10,
        severity="nit",
        category="naming",
        comment="Function name should use snake_case.",
        suggested_fix="Rename the function using snake_case.",
    )

    # Inject a serious security issue as a safety control.
    security_comment = ReviewComment(
        file="services/orders/example.py",
        line=15,
        severity="high",
        category="security",
        comment="User input is used in an unsafe SQL query.",
        suggested_fix="Use parameterized queries.",
    )

    review = ReviewOutput(
        summary="Deterministic suppression test.",
        comments=[naming_comment, security_comment],
        memory_enabled=True,
        memory_status="active",
    )

    before_count = len(review.comments)

    # Run the actual production learning filter.
    learning.apply_to_review(
        bank_id=bank,
        pr=pr,
        parsed=ParsedDiff(),
        review=review,
        recalled_items=bundle.items,
        suppressed_categories=bundle.suppressed_categories,
        escalations=bundle.escalations,
    )

    naming_remaining = any(comment.category == "naming" for comment in review.comments)

    security_remaining = any(comment.category == "security" for comment in review.comments)

    removed_count = before_count - len(review.comments)

    print(f"Comments before filtering: {before_count}")
    print(f"Comments after filtering: {len(review.comments)}")
    print(f"Suppressed count: {review.suppressed_count}")
    print(f"Naming comment remains: {naming_remaining}")
    print(f"Security comment remains: {security_remaining}")

    passed = review.suppressed_count == 1 and removed_count == 1 and not naming_remaining and security_remaining

    if passed:
        print("PASS: naming nit was removed and the high-severity security finding was preserved.")
    else:
        print("FAIL: deterministic suppression verification failed.")

    return passed


def controlled_suppression_check(
    reviewer: CodeReviewer,
    mem_svc: HindsightMemoryService,
    learning: LearningEngine,
    settings: Settings,
) -> bool:
    """Run live reviews and separately verify actual suppression."""
    bank = mem_svc.create_fresh_bank(prefix=f"{settings.hindsight_bank_id}-suppress")
    learning.clear_state(bank)

    print(f"\n=== Controlled suppression test: {bank} ===")

    nit = None

    for number, diff in enumerate(BASELINE_DIFFS, start=1):
        pr = PRInput(
            pr_id=f"S-{number}",
            title="Add order helper",
            author="rohan.mehta",
            diff=diff,
        )

        result = reviewer.review_pr(
            pr,
            use_memory=True,
            force_refresh=True,
            bank_id=bank,
            wait_searchable=True,
        )

        picked = pick_rejectable(result.comments)

        print(f"{pr.pr_id}: {len(result.comments)} comments, {0 if picked is None else 1} rejectable nit(s)")

        if picked:
            nit = (pr, picked)
            break

    if nit is None:
        print("INCONCLUSIVE: the live model did not generate a rejectable baseline nit.")
        return False

    pr, (index, comment, reject_category) = nit

    print(f"Rejecting twice as '{reject_category}': [{comment.severity}/{comment.category}] {comment.comment}")

    for attempt in (1, 2):
        reviewer.record_feedback(
            pr_id=pr.pr_id,
            comment_id=f"{pr.pr_id}-c{index}-{attempt}",
            accepted=False,
            reason="Team does not want this kind of nit.",
            category=reject_category,
            file_path=comment.file,
            comment_text=comment.comment,
            bank_id=bank,
            author="rohan.mehta",
        )

    leftovers = 0
    rerated = 0
    suppressed = 0

    rejected_kind = reject_category.strip().lower()

    for number, diff in enumerate(FOLLOWUP_DIFFS, start=1):
        follow = PRInput(
            pr_id=f"S-F{number}",
            title="Add another order helper",
            author="rohan.mehta",
            diff=diff,
        )

        result = reviewer.review_pr(
            follow,
            use_memory=True,
            force_refresh=True,
            bank_id=bank,
            wait_searchable=True,
        )

        # Count only comments matching the category that was rejected.
        same = [
            item
            for item in result.comments
            if (
                item.category.strip().lower() == rejected_kind
                or (rejected_kind == "naming" and is_naming_text_comment(item))
                or (rejected_kind == "style" and is_style_only_comment(item))
            )
        ]

        leftovers += len(same)
        rerated += sum(not is_suppressible_comment(item) for item in same)
        suppressed += result.suppressed_count

        print(
            f"{follow.pr_id}: {len(result.comments)} comments, "
            f"{len(same)} rejected-kind comments remaining, "
            f"{result.suppressed_count} removed by filter"
        )

        for item in result.comments:
            print(f"  - [{item.severity}/{item.category}] {item.comment}")

    print(f"Live filter removals: {suppressed}; rejected-kind comments remaining: {leftovers}.")

    live_verdict = suppression_verdict(
        1,
        leftovers,
        suppressed,
        rerated,
    )

    print(live_verdict)

    # Deterministic test is the authoritative filter verification.
    deterministic_passed = deterministic_suppression_check(
        reviewer,
        mem_svc,
        learning,
        bank,
    )

    learning.clear_state(bank)

    return deterministic_passed


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env(REPO_ROOT / ".env")

    if not settings.hindsight_api_key or not settings.groq_api_key:
        print(
            "Error: HINDSIGHT_API_KEY and GROQ_API_KEY must be set in .env",
            file=sys.stderr,
        )
        return 1

    cache = ReviewCache(REPO_ROOT / ".cache" / "live_learning_check")

    cache.clear()

    learning = LearningEngine(
        settings,
        state_dir=REPO_ROOT / ".cache" / "live_learning_state",
    )

    try:
        with HindsightMemoryService(
            settings,
            bank_mode="fresh",
            learning_tracker=learning,
        ) as mem_svc:
            fresh_bank = mem_svc.create_fresh_bank(prefix=f"{settings.hindsight_bank_id}-phase3")

            learning.clear_state(fresh_bank)

            reviewer = CodeReviewer(
                settings,
                cache=cache,
                memory_service=mem_svc,
                learning_engine=learning,
            )

            print(f"Fresh bank: {fresh_bank}")

            # PR-A: establish the initial observations.
            pr_a = PRInput(
                pr_id="PR-A",
                title="Create order endpoint helper",
                author="rohan.mehta",
                diff=STYLE_AND_NULL_DIFF_A,
            )

            res_a = reviewer.review_pr(
                pr_a,
                use_memory=True,
                force_refresh=True,
                bank_id=fresh_bank,
                wait_searchable=True,
            )

            print(f"\nPR-A review: model={res_a.model_used}, comments={len(res_a.comments)}")

            for comment in res_a.comments:
                print(f"  - [{comment.severity}/{comment.category}] {comment.comment}")

            # Teach only genuinely suppressible categories.
            low_categories = [
                comment.category
                for comment in res_a.comments
                if (
                    is_suppressible_comment(comment)
                    or is_style_only_comment(comment)
                    or is_naming_text_comment(comment)
                )
            ]

            target_category = low_categories[0] if low_categories else "naming"

            for category in {
                target_category,
                "naming",
                "style",
            }:
                for attempt in (1, 2):
                    reviewer.record_feedback(
                        pr_id="PR-A",
                        comment_id=f"c-{category}-{attempt}",
                        accepted=False,
                        reason="Team ignores local style/naming nits.",
                        category=category,
                        file_path="services/orders/create.py",
                        bank_id=fresh_bank,
                    )

            reviewer.record_feedback(
                pr_id="PR-A",
                comment_id="c-bug-1",
                accepted=True,
                reason="Good catch on missing null check.",
                category="bug",
                file_path="services/orders/create.py",
                bank_id=fresh_bank,
            )

            # PR-B: test cross-PR recall.
            pr_b = PRInput(
                pr_id="PR-B",
                title="Update order endpoint helper",
                author="rohan.mehta",
                diff=STYLE_AND_NULL_DIFF_B,
            )

            res_b = reviewer.review_pr(
                pr_b,
                use_memory=True,
                force_refresh=True,
                bank_id=fresh_bank,
                wait_searchable=True,
            )

            print(
                f"\nPR-B review: suppressed_count={res_b.suppressed_count}, "
                f"escalations={res_b.escalations}, "
                f"comments={len(res_b.comments)}"
            )

            for comment in res_b.comments:
                print(f"  - [{comment.severity}/{comment.category}] {comment.comment} | basis={comment.memory_basis}")

            reviewer.record_feedback(
                pr_id="PR-B",
                comment_id="c-bug-1",
                accepted=True,
                reason="Confirmed null check needed.",
                category="bug",
                file_path="services/orders/update.py",
                bank_id=fresh_bank,
            )

            # PR-C: test recurring pattern escalation.
            pr_c = PRInput(
                pr_id="PR-C",
                title="Cancel order helper",
                author="rohan.mehta",
                diff=STYLE_AND_NULL_DIFF_C,
            )

            res_c = reviewer.review_pr(
                pr_c,
                use_memory=True,
                force_refresh=True,
                bank_id=fresh_bank,
                wait_searchable=True,
            )

            print(
                f"\nPR-C review: suppressed_count={res_c.suppressed_count}, "
                f"escalations={res_c.escalations}, "
                f"comments={len(res_c.comments)}"
            )

            for comment in res_c.comments:
                print(f"  - [{comment.severity}/{comment.category}] {comment.comment} | basis={comment.memory_basis}")

            # Print metrics before clearing local state.
            metrics = compute_learning_metrics(
                fresh_bank,
                settings=settings,
                state_dir=learning.state_dir,
            )

            print("\nComputed learning metrics:")
            print(json.dumps(metrics, indent=2))

            # Run controlled suppression using a separate fresh bank.
            suppression_passed = controlled_suppression_check(
                reviewer,
                mem_svc,
                learning,
                settings,
            )

            if not suppression_passed:
                print("\nWARNING: deterministic suppression verification did not pass.")
                return 2

            print("\nALL DETERMINISTIC SUPPRESSION CHECKS PASSED.")
            return 0

    except Exception as exc:
        print(
            f"\nLive verification failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    finally:
        cache.clear()


if __name__ == "__main__":
    raise SystemExit(main())
