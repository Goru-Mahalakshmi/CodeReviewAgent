"""Prompt builders and JSON Schema definitions for PR code review."""

from __future__ import annotations

import json
from typing import Any

from agent.models import ParsedDiff, PRInput

REVIEW_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "comments"],
    "properties": {
        "summary": {
            "type": "string",
            "description": "Concise 1-3 sentence overall PR review summary.",
        },
        "comments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "file",
                    "line",
                    "severity",
                    "category",
                    "comment",
                    "suggested_fix",
                    "memory_basis",
                ],
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": ["integer", "null"]},
                    "severity": {
                        "type": "string",
                        "enum": ["critical", "high", "medium", "low", "nit"],
                    },
                    "category": {"type": "string"},
                    "comment": {"type": "string"},
                    "suggested_fix": {"type": "string"},
                    "memory_basis": {"type": "string"},
                },
            },
        },
    },
}


def build_system_prompt(*, use_memory: bool) -> str:
    """Build system instructions for baseline or memory-augmented PR review."""
    memory_rule = (
        "Team memory is ENABLED. Ground comments in the provided Team Memory Context whenever applicable, "
        "respecting team conventions, recurring mistake history, rejected suggestion types, "
        "and past architectural decisions. "
        "Each memory item in Team Memory Context is prefixed with `[MEM-k]`. "
        "For every comment directly influenced by a recalled memory, cite its `[MEM-k]` ID and reference or quote "
        'that real memory in `memory_basis` (e.g., "[MEM-1] Team decision: use query builder instead of raw SQL"). '
        "NEVER invent a memory or cite an ID not listed in Team Memory Context. "
        'If a comment is a general finding not backed by any listed `[MEM-k]` item, set `memory_basis` to "".'
        if use_memory
        else 'Team memory is DISABLED (baseline generic review). Set `memory_basis` to "" on every comment.'
    )

    return (
        "You are CodeReviewAgent, a senior staff engineer performing a focused, high-signal pull request code review.\n"
        "Return ONLY valid JSON matching the exact schema:\n"
        f"{json.dumps(REVIEW_JSON_SCHEMA)}\n\n"
        "Rules:\n"
        "- Only comment on concrete issues visible in the added/changed lines of the diff "
        "(bugs, security, error handling, missing tests, architecture, conventions).\n"
        "- Keep comments actionable, concise, and include a concrete `suggested_fix`.\n"
        "- Use exact file paths and 1-based new-file line numbers from the diff hunks.\n"
        f"- {memory_rule}\n"
        "- Do not wrap output in markdown fences or add commentary outside the JSON object."
    )


def build_user_prompt(
    pr: PRInput,
    parsed: ParsedDiff,
    *,
    memory_context: str = "",
) -> str:
    """Build the user message containing PR metadata, optional memory context, and diff."""
    files_list = pr.files_changed or [f.path for f in parsed.code_files]
    skipped_note = (
        f"\nSkipped non-code/binary files: {', '.join(f.path for f in parsed.skipped_files)}"
        if parsed.skipped_files
        else ""
    )
    trunc_note = (
        "\nNote: Diff was truncated to fit context limits; focus on visible hunks." if parsed.was_truncated else ""
    )
    memory_block = f"\n### Team Memory Context\n{memory_context.strip()}\n" if memory_context.strip() else ""

    return (
        f"### Pull Request Metadata\n"
        f"- Title: {pr.title}\n"
        f"- Author: {pr.author}\n"
        f"- Repo: {pr.repo}\n"
        f"- Files Changed: {', '.join(files_list) if files_list else 'none'}\n"
        f"- Description: {pr.description or 'N/A'}"
        f"{skipped_note}{trunc_note}\n"
        f"{memory_block}\n"
        f"### Unified Diff\n"
        f"```diff\n{parsed.rendered_code_diff}\n```"
    )
