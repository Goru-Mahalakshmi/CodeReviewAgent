"""Live Phase 2 verification script against real Hindsight + Groq keys on a fresh bank."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent.cache import ReviewCache
from agent.config import Settings
from agent.models import PRInput
from agent.reviewer import CodeReviewer
from memory.hindsight_client import HindsightMemoryService


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings = Settings.from_env(REPO_ROOT / ".env")
    if not settings.hindsight_api_key or not settings.groq_api_key:
        print("Error: HINDSIGHT_API_KEY and GROQ_API_KEY must be set in .env", file=sys.stderr)
        return 1

    mem_svc = HindsightMemoryService(settings, bank_mode="fresh")
    fresh_bank = mem_svc.create_fresh_bank(prefix=f"{settings.hindsight_bank_id}-livecheck")
    print(f"Created fresh Hindsight test bank: {fresh_bank}")

    # 1. Retain 3 distinct typed memories and measure recall-after-retain timing.
    t0 = time.monotonic()
    r1 = mem_svc.retain_memory(
        bank_id=fresh_bank,
        memory_type="past_decision",
        content=(
            "Team architectural decision PR-04: Never construct raw SQL strings with f-strings "
            "or string interpolation in services/payments; always use SQLAlchemy parameterized query builder."
        ),
        file_paths=["services/payments/refund.py"],
        languages=["python"],
        wait_searchable=True,
        searchable_probe="raw SQL strings SQLAlchemy query builder",
    )
    r2 = mem_svc.retain_memory(
        bank_id=fresh_bank,
        memory_type="team_convention",
        content=(
            "Team convention: All monetary amounts in services/payments must use Decimal, never float, "
            "and errors in payment gateways must be logged with structured context and re-raised, never swallowed."
        ),
        file_paths=["services/payments/refund.py"],
        languages=["python"],
        wait_searchable=True,
        searchable_probe="Decimal never float swallowed errors",
    )
    r3 = mem_svc.retain_memory(
        bank_id=fresh_bank,
        memory_type="recurring_mistake",
        content=(
            "Recurring mistake in services/payments (seen in 3 prior PRs by ananya.sharma): "
            "forgetting null check on order and refundable_amount before calling payment_gateway.refund."
        ),
        file_paths=["services/payments/refund.py"],
        languages=["python"],
        author="ananya.sharma",
        wait_searchable=True,
        searchable_probe="null check order refundable_amount payment_gateway",
    )
    retain_elapsed = time.monotonic() - t0
    print(
        f"Retained 3 memories in {retain_elapsed:.2f}s | searchable flags: "
        f"{[r1.get('searchable'), r2.get('searchable'), r3.get('searchable')]}"
    )

    # 2. Verify direct recall with tag filter.
    recalled = mem_svc.recall_memories(
        bank_id=fresh_bank,
        query="payments refund SQL Decimal null check",
        tags=["past_decision", "team_convention", "recurring_mistake"],
        tags_match="any_strict",
    )
    print(f"Direct recall returned {len(recalled)} items:")
    for item in recalled:
        print(f"  - [{item.memory_type}] {item.text[:140]}")

    # 3. Run one memory-ON review on data/sample.diff.
    diff_text = (REPO_ROOT / "data" / "sample.diff").read_text(encoding="utf-8")
    pr = PRInput(
        pr_id="LIVE-CHECK-01",
        title="Add partial refund handler for PayFlow orders",
        author="ananya.sharma",
        diff=diff_text,
    )
    cache = ReviewCache(REPO_ROOT / ".cache" / "live_memory_check")
    cache.clear()
    reviewer = CodeReviewer(settings, cache=cache, memory_service=mem_svc)
    review = reviewer.review_pr(
        pr,
        use_memory=True,
        force_refresh=True,
        bank_id=fresh_bank,
        wait_searchable=True,
    )
    print(
        f"\nMemory-ON review: model_used={review.model_used}, memory_status={review.memory_status}, "
        f"recalled_count={review.recalled_count}, comments={len(review.comments)}"
    )
    print(json.dumps(review.to_public_dict(), indent=2))

    # 4. Run reflect for "what the agent has learned".
    learned = reviewer.get_learned_summary(bank_id=fresh_bank)
    print(f"\nReflect status={learned.memory_status}, counts={learned.counts}")
    print("Reflect text:")
    print(learned.reflection_text)

    cache.clear()
    mem_svc.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
