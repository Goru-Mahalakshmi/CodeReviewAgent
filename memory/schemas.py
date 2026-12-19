"""Schemas and tagging helpers for Hindsight memory operations."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

MemoryType = Literal[
    "team_convention",
    "recurring_mistake",
    "feedback_outcome",
    "past_decision",
]

ALL_MEMORY_TYPES: tuple[MemoryType, ...] = (
    "team_convention",
    "recurring_mistake",
    "feedback_outcome",
    "past_decision",
)

BankMode = Literal["demo", "dev", "fresh"]


def _slug(value: str) -> str:
    """Normalize a string into a safe lowercase Hindsight tag token."""
    cleaned = re.sub(r"[^a-zA-Z0-9._/-]+", "-", value.strip().lower())
    return cleaned.strip("-") or "unknown"


def extract_module_from_path(file_path: str) -> str:
    """Extract top-level/service module name from a file path."""
    parts = [p for p in PurePosixPath(file_path.replace("\\", "/")).parts if p not in {".", ""}]
    if len(parts) >= 2 and parts[0] in {"services", "src", "app", "tests"}:
        return _slug(parts[1])
    if parts:
        return _slug(PurePosixPath(parts[0]).stem)
    return "general"


def build_memory_tags(
    memory_type: MemoryType,
    *,
    file_paths: list[str] | None = None,
    modules: list[str] | None = None,
    languages: list[str] | None = None,
    author: str | None = None,
    category: str | None = None,
    pattern_key: str | None = None,
) -> list[str]:
    """Build normalized Hindsight tags for a memory item."""
    tags: list[str] = [memory_type, f"type:{memory_type}"]

    for path in file_paths or []:
        norm_path = path.replace("\\", "/").strip().lower()
        if norm_path:
            tags.append(f"file:{norm_path}")
            mod = extract_module_from_path(norm_path)
            if mod:
                tags.append(f"module:{mod}")

    for mod in modules or []:
        if mod.strip():
            tags.append(f"module:{_slug(mod)}")

    for lang in languages or []:
        if lang.strip() and lang.strip().lower() != "text":
            tags.append(f"lang:{_slug(lang)}")

    if author and author.strip() and author.strip().lower() != "unknown":
        tags.append(f"author:{_slug(author)}")

    if category and category.strip():
        tags.append(f"category:{_slug(category)}")

    if pattern_key and pattern_key.strip():
        tags.append(f"pattern:{_slug(pattern_key)}")

    # Preserve order while deduplicating.
    seen: set[str] = set()
    unique: list[str] = []
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            unique.append(tag)
    return unique


@dataclass
class RecalledMemory:
    """Single memory item retrieved from Hindsight."""

    memory_id: str
    text: str
    memory_type: str
    tags: list[str] = field(default_factory=list)
    context: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    score: float | None = None
    ref_label: str = ""


@dataclass
class RecallBundle:
    """Prepared recall payload injected into the PR review prompt."""

    bank_id: str
    items: list[RecalledMemory] = field(default_factory=list)
    prompt_context: str = ""
    fingerprint: str = ""
    memory_status: str = "active"
    error_message: str | None = None
    suppressed_categories: list[str] = field(default_factory=list)
    escalations: list[str] = field(default_factory=list)


@dataclass
class LearnedSummary:
    """Structured summary of what the agent has learned in a bank."""

    bank_id: str
    reflection_text: str
    by_type: dict[str, list[RecalledMemory]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    memory_status: str = "active"
    error_message: str | None = None
