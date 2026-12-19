"""Replay the synthetic PRs one at a time so the agent learns as it goes.

For each PR: review with memory, store it, apply the team's accept/reject outcomes, then
retain the human reviewer comments. Human comments are retained AFTER the review, so a PR
never sees its own answers.

    python scripts/run_demo.py                 # all PRs, new empty bank
    python scripts/run_demo.py --limit 5       # first 5 only
    python scripts/run_demo.py --resume --start 8   # continue after an interruption
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

from demo_common import HindsightMemoryService, load_prs, new_empty_bank, saved_bank, setup

from agent.models import PRInput
from agent.reviewer import CodeReviewer
from storage.db import ReviewStore

# Maps a dataset outcome category to words found in the agent's own category names.
CATEGORY_WORDS = {
    "input-validation": ("valid", "input", "null", "amount"),
    "error-handling": ("error", "exception"),
    "testing": ("test",),
    "naming": ("naming",),
    "style": ("style", "format", "readab"),
    "docstring": ("doc",),
    "security": ("security", "injection", "sql"),
    "reliability": ("reliab", "idempot", "timeout"),
}


def matches(outcome_category: str, comment_category: str) -> bool:
    words = CATEGORY_WORDS.get(outcome_category, (outcome_category,))
    return any(word in comment_category.lower() for word in words)


def replay_one(data: dict[str, Any], *, reviewer: Any, memory: Any, store: ReviewStore, bank: str) -> None:
    """Review one PR and feed its outcomes back. Raises if memory fails."""
    pr = PRInput(
        pr_id=data["pr_id"],
        title=data["title"],
        author=data["author"],
        files_changed=data["files_changed"],
        diff=data["diff"],
    )
    review = reviewer.review_pr(pr, use_memory=True, bank_id=bank, force_refresh=True)
    if review.memory_status != "active":
        raise RuntimeError(f"memory_status is '{review.memory_status}', expected 'active'")
    comments = store.save_review(bank, pr, review, use_memory=True)

    # Team alerts are produced by the learning layer, so they are printed once and not counted as model comments.
    real = [c for c in comments if c["category"] != "team_escalation"]
    informed = sum(bool(c["memory_basis"]) for c in real)
    print(f"\n{pr.pr_id} | {pr.title} | {review.model_used}")
    print(
        f"  comments={len(real)} from_memory={informed} alerts={len(review.escalations)} "
        f"suppressed={review.suppressed_count}"
    )
    for c in real:
        print(f"  - [{c['severity']}/{c['category']}] {c['comment'][:110]}")
        if c["memory_basis"]:
            print(f"      memory: {c['memory_basis'][:110]}")
    for alert in review.escalations:
        print(f"  ALERT: {alert}")

    for comment in comments:
        outcome = next((o for o in data["outcomes"] if matches(o["category"], comment["category"])), None)
        if outcome is None:
            continue  # the team gave no verdict on this kind of comment; do not invent one
        result = reviewer.record_feedback(
            pr.pr_id,
            comment["id"],
            outcome["accepted"],
            outcome["reason"],
            category=comment["category"],
            file_path=comment["file"],
            comment_text=comment["comment"],
            author=pr.author,
            bank_id=bank,
            wait_searchable=False,
        )
        if not result.get("success"):
            raise RuntimeError("feedback was not saved to Hindsight")
        store.save_feedback(bank, pr.pr_id, comment["id"], outcome["accepted"], outcome["reason"])
        print(f"  {'ACCEPTED' if outcome['accepted'] else 'REJECTED'} {comment['id']}")

    if data["human_review_comments"]:
        lines = "\n".join(f"- {h['file']}:{h['line']} {h['comment']}" for h in data["human_review_comments"])
        result = memory.retain_memory(
            bank_id=bank,
            memory_type="team_convention",
            content=f"Human review of {pr.pr_id} by author {pr.author}:\n{lines}",
            file_paths=data["files_changed"],
            languages=["python"],
            author=pr.author,
            document_id=f"human-{pr.pr_id}",
            wait_searchable=True,
        )
        if not result.get("success"):
            raise RuntimeError("human comments were not saved to Hindsight")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", type=int, default=1, help="first PR number")
    parser.add_argument("--limit", type=int, help="how many PRs to replay")
    parser.add_argument("--resume", action="store_true", help="reuse the current demo bank")
    parser.add_argument("--delay", type=float, default=15.0, help="pause between PRs (rate limits)")
    args = parser.parse_args()

    settings = setup()
    prs = load_prs()[args.start - 1 :][: args.limit]
    store = ReviewStore()
    with HindsightMemoryService(settings) as memory:
        bank = saved_bank() if args.resume else new_empty_bank(memory, settings)
        print(f"Bank: {bank}")
        reviewer = CodeReviewer(settings, memory_service=memory)
        for index, data in enumerate(prs):
            try:
                replay_one(data, reviewer=reviewer, memory=memory, store=store, bank=bank)
            except Exception as exc:
                number = args.start + index
                print(f"\nSTOPPED at {data['pr_id']}: {exc}")
                print(f"To continue: python scripts/run_demo.py --resume --start {number}")
                return 1
            if index < len(prs) - 1:
                time.sleep(args.delay)

    print("\nPR      from_memory  repeated  low_nits  accepted")
    for row in store.metrics(bank):
        cells = [
            "n/a" if row[k] is None else f"{row[k]:.0%}"
            for k in ("memory_informed_ratio", "repeated_comment_rate", "low_severity_share", "acceptance_rate")
        ]
        print(f"{row['pr_id']:<8}{cells[0]:>11}{cells[1]:>10}{cells[2]:>10}{cells[3]:>10}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
