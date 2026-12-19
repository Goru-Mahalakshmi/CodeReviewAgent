"""CLI entry point to run CodeReviewAgent on a unified diff file."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.models import PRInput
from agent.reviewer import CodeReviewer


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run CodeReviewAgent on a PR diff.")
    parser.add_argument("--title", required=True, help="Pull request title")
    parser.add_argument("--author", default="unknown", help="Pull request author")
    parser.add_argument("--diff-file", type=Path, required=True, help="Path to unified diff file")
    parser.add_argument("--pr-id", default=None, help="Optional PR identifier")
    parser.add_argument("--use-memory", action="store_true", help="Enable Hindsight memory")
    parser.add_argument("--refresh", action="store_true", help="Bypass review cache")
    args = parser.parse_args(argv)

    diff_text = args.diff_file.read_text(encoding="utf-8")
    pr = PRInput(pr_id=args.pr_id, title=args.title, author=args.author, diff=diff_text)
    reviewer = CodeReviewer()
    result = reviewer.review_pr(pr, use_memory=args.use_memory, force_refresh=args.refresh)
    print(json.dumps(result.to_public_dict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
