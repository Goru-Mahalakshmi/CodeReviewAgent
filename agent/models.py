"""Pydantic and dataclass models for PR inputs, diffs, and review outputs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SeverityLevel = Literal["critical", "high", "medium", "low", "nit"]


class PRInput(BaseModel):
    """Input payload for reviewing a pull request."""

    pr_id: str | None = Field(default=None, description="Optional PR identifier")
    title: str = Field(..., min_length=1, description="Pull request title")
    author: str = Field(default="unknown", description="Author handle or name")
    files_changed: list[str] = Field(default_factory=list, description="Explicit list of changed file paths")
    diff: str = Field(default="", description="Unified diff text")
    description: str = Field(default="", description="Optional PR description")
    repo: str = Field(default="payflow-orders", description="Repository name")


class ReviewComment(BaseModel):
    """Single structured review comment produced by CodeReviewAgent."""

    file: str = Field(..., description="File path relative to repo root")
    line: int | None = Field(default=None, description="1-based line number in new file")
    severity: SeverityLevel = Field(default="medium")
    category: str = Field(default="maintainability")
    comment: str = Field(..., min_length=1)
    suggested_fix: str = Field(default="")
    memory_basis: str = Field(default="")

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> str:
        if not isinstance(value, str):
            return "medium"
        normalized = value.strip().lower()
        aliases = {
            "blocker": "critical",
            "error": "high",
            "warning": "medium",
            "warn": "medium",
            "info": "low",
            "suggestion": "low",
            "minor": "low",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized not in {"critical", "high", "medium", "low", "nit"}:
            return "medium"
        return normalized


class ReviewOutput(BaseModel):
    """Structured PR review output plus execution metadata."""

    summary: str
    comments: list[ReviewComment] = Field(default_factory=list)
    model_used: str = Field(default="")
    memory_enabled: bool = Field(default=False)
    memory_status: str = Field(default="disabled")
    recalled_count: int = Field(default=0)
    cached: bool = Field(default=False)
    warnings: list[str] = Field(default_factory=list)
    suppressed_count: int = Field(default=0)
    escalations: list[str] = Field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        """Return the strict Phase 1 output contract: {summary, comments: [...]}."""
        return {
            "summary": self.summary,
            "comments": [
                {
                    "file": c.file,
                    "line": c.line,
                    "severity": c.severity,
                    "category": c.category,
                    "comment": c.comment,
                    "suggested_fix": c.suggested_fix,
                    "memory_basis": c.memory_basis,
                }
                for c in self.comments
            ],
        }


@dataclass
class DiffHunk:
    """Single hunk inside a unified diff file."""

    header: str
    old_start: int
    new_start: int
    lines: list[str] = field(default_factory=list)


@dataclass
class DiffFile:
    """Parsed file entry from a unified diff."""

    path: str
    language: str
    is_binary: bool = False
    is_non_code: bool = False
    hunks: list[DiffHunk] = field(default_factory=list)
    raw_text: str = ""
    added_lines: int = 0
    removed_lines: int = 0


@dataclass
class ParsedDiff:
    """Parsed representation of an entire unified diff."""

    files: list[DiffFile] = field(default_factory=list)
    code_files: list[DiffFile] = field(default_factory=list)
    skipped_files: list[DiffFile] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    detected_patterns: list[str] = field(default_factory=list)
    rendered_code_diff: str = ""
    is_empty: bool = False
    was_truncated: bool = False
    total_chars: int = 0
