"""Optional: load only the team decisions into the current demo bank.

Skip this when you want PR #1 to be completely generic.
"""

import sys

from demo_common import HindsightMemoryService, saved_bank, setup

DECISIONS = [
    "No raw SQL strings in payflow-orders. Always use the SQLAlchemy query builder.",
    "Every payment POST route must require an Idempotency-Key header.",
    "Money is always Decimal, never float.",
    "Outbound gateway calls must set an explicit timeout.",
]

if __name__ == "__main__":
    settings = setup()
    bank = saved_bank()
    with HindsightMemoryService(settings) as memory:
        for number, text in enumerate(DECISIONS, start=1):
            result = memory.retain_memory(
                bank_id=bank,
                memory_type="past_decision",
                content=f"Team decision: {text}",
                languages=["python"],
                document_id=f"decision-{number}",
                wait_searchable=True,
            )
            if not result.get("success"):
                sys.exit(f"Error: decision {number} was not saved. Check the warning above.")
            print(f"Saved decision {number}/{len(DECISIONS)}")
