"""Unified diff parser with edge-case handling for empty, huge, and non-code diffs."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from agent.models import DiffFile, DiffHunk, ParsedDiff

NON_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".svg",
        ".bmp",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".pyc",
        ".pyo",
        ".so",
        ".dll",
        ".exe",
        ".bin",
        ".lock",
        ".sum",
        ".map",
        ".csv",
        ".parquet",
    }
)

NON_CODE_FILENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
        "cargo.lock",
        "uv.lock",
        "pipfile.lock",
    }
)

LANGUAGE_BY_EXT: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".sql": "sql",
    ".go": "go",
    ".java": "java",
    ".rs": "rust",
    ".rb": "ruby",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".sh": "shell",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".md": "markdown",
    ".html": "html",
    ".css": "css",
}

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

_PATTERN_PROBES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("raw_sql_string", re.compile(r"(execute|query)\s*\(\s*f?[\"'].*(SELECT|INSERT|UPDATE|DELETE)\b", re.IGNORECASE)),
    ("broad_except", re.compile(r"except\s*(Exception|BaseException)?\s*:")),
    ("null_check_risk", re.compile(r"\.(get|pop|amount|customer_id|order_id)\b")),
    ("missing_test_endpoint", re.compile(r"@(router|app)\.(post|put|patch|delete|get)\(")),
    ("float_currency", re.compile(r"\bfloat\s*\(")),
    ("hardcoded_secret_or_key", re.compile(r"(api_key|secret|password|token)\s*=\s*[\"'][^\"']+[\"']", re.IGNORECASE)),
    ("logging_or_print", re.compile(r"\bprint\s*\(")),
)


def detect_language(path: str) -> str:
    """Infer programming language from file extension."""
    pure = PurePosixPath(path.replace("\\", "/"))
    return LANGUAGE_BY_EXT.get(pure.suffix.lower(), "text")


def is_non_code_file(path: str) -> bool:
    """Return True for binary assets, lockfiles, and minified/generated artifacts."""
    normalized = path.replace("\\", "/").strip()
    lower_name = PurePosixPath(normalized).name.lower()
    if lower_name in NON_CODE_FILENAMES:
        return True
    if lower_name.endswith((".min.js", ".min.css", ".bundle.js")):
        return True
    suffix = PurePosixPath(normalized).suffix.lower()
    return suffix in NON_CODE_EXTENSIONS


def _split_diff_sections(diff_text: str) -> list[tuple[str, list[str]]]:
    """Split unified diff into per-file sections."""
    lines = diff_text.splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_path: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        if current_path is not None:
            sections.append((current_path, current_lines))

    for line in lines:
        if line.startswith("diff --git "):
            _flush()
            parts = line.split(" ")
            raw_b = parts[-1] if len(parts) >= 4 else "unknown"
            current_path = raw_b[2:] if raw_b.startswith("b/") else raw_b
            current_lines = [line]
        elif (
            (line.startswith("--- a/") or line == "--- /dev/null")
            and (not current_lines or not current_lines[0].startswith("diff --git "))
        ):
            _flush()
            current_path = None
            current_lines = [line]
        elif line.startswith("+++ ") and current_path is None:
            raw_b = line[4:].strip()
            current_path = raw_b[2:] if raw_b.startswith("b/") else raw_b
            current_lines.append(line)
        else:
            if current_path is None:
                if line.startswith("--- "):
                    current_lines = [line]
                continue
            if line.startswith("+++ ") and current_lines and current_lines[0].startswith("--- "):
                raw_b = line[4:].strip()
                if raw_b != "/dev/null":
                    current_path = raw_b[2:] if raw_b.startswith("b/") else raw_b
            current_lines.append(line)

    _flush()
    return sections


def _detect_patterns(added_code: str) -> list[str]:
    """Extract lightweight pattern labels from added diff lines for memory recall."""
    found: list[str] = []
    for name, regex in _PATTERN_PROBES:
        if regex.search(added_code):
            found.append(name)
    return found


def parse_unified_diff(diff_text: str, max_chars: int = 28000) -> ParsedDiff:
    """Parse a unified diff into structured files/hunks and apply size/non-code guards."""
    cleaned = (diff_text or "").strip()
    if not cleaned:
        return ParsedDiff(is_empty=True, total_chars=0)

    sections = _split_diff_sections(cleaned)
    if not sections:
        # Fallback for raw patch snippet without `diff --git` or `+++` headers.
        sections = [("unknown_file", cleaned.splitlines())]

    files: list[DiffFile] = []
    code_files: list[DiffFile] = []
    skipped_files: list[DiffFile] = []
    languages_seen: list[str] = []
    added_corpus: list[str] = []

    for path, sec_lines in sections:
        raw_sec = "\n".join(sec_lines)
        binary = any(
            line.startswith("Binary files ") or line.startswith("GIT binary patch")
            for line in sec_lines
        )
        non_code = binary or is_non_code_file(path)
        lang = detect_language(path)

        hunks: list[DiffHunk] = []
        current_hunk: DiffHunk | None = None
        added_count = 0
        removed_count = 0

        for line in sec_lines:
            match = _HUNK_RE.match(line)
            if match:
                if current_hunk is not None:
                    hunks.append(current_hunk)
                current_hunk = DiffHunk(
                    header=line,
                    old_start=int(match.group(1)),
                    new_start=int(match.group(2)),
                    lines=[line],
                )
            elif current_hunk is not None:
                current_hunk.lines.append(line)
                if line.startswith("+") and not line.startswith("+++"):
                    added_count += 1
                    added_corpus.append(line[1:])
                elif line.startswith("-") and not line.startswith("---"):
                    removed_count += 1

        if current_hunk is not None:
            hunks.append(current_hunk)

        df = DiffFile(
            path=path,
            language=lang,
            is_binary=binary,
            is_non_code=non_code,
            hunks=hunks,
            raw_text=raw_sec,
            added_lines=added_count,
            removed_lines=removed_count,
        )
        files.append(df)
        if non_code:
            skipped_files.append(df)
        else:
            code_files.append(df)
            if lang not in languages_seen:
                languages_seen.append(lang)

    rendered, was_truncated = _render_budgeted_diff(code_files, max_chars=max_chars)
    patterns = _detect_patterns("\n".join(added_corpus))

    return ParsedDiff(
        files=files,
        code_files=code_files,
        skipped_files=skipped_files,
        languages=languages_seen,
        detected_patterns=patterns,
        rendered_code_diff=rendered,
        is_empty=False,
        was_truncated=was_truncated,
        total_chars=len(cleaned),
    )


def _render_budgeted_diff(code_files: list[DiffFile], max_chars: int) -> tuple[str, bool]:
    """Render code file diffs within `max_chars`, preserving representation per file."""
    if not code_files:
        return "", False

    full = "\n\n".join(df.raw_text for df in code_files)
    if len(full) <= max_chars:
        return full, False

    per_file_budget = max(800, max_chars // len(code_files))
    chunks: list[str] = []
    for df in code_files:
        text = df.raw_text
        if len(text) <= per_file_budget:
            chunks.append(text)
        else:
            omitted = len(text) - per_file_budget
            chunks.append(
                f"{text[:per_file_budget]}\n... [truncated {omitted} chars from {df.path}] ..."
            )

    combined = "\n\n".join(chunks)
    if len(combined) > max_chars:
        combined = f"{combined[:max_chars]}\n... [diff truncated at {max_chars} chars] ..."
    return combined, True
