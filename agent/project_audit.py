from pathlib import Path
import re
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules",
    ".cache", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "dist", "build", ".idea", ".vscode",
}
SKIP_NAMES = {"reviews.db", "demo_bank.txt"}
ALLOWED_EXTENSIONS = {
    ".py", ".html", ".css", ".js", ".ts", ".tsx", ".jsx",
    ".md", ".toml", ".txt", ".yml", ".yaml",
}
CODE_EXTENSIONS = {".py", ".html", ".css", ".js", ".ts", ".tsx", ".jsx"}
MAX_FILES = 300
MAX_FILE_BYTES = 256_000


def _safe_source_files(root: Path) -> list[Path]:
    found = []
    for path in root.rglob("*"):
        if len(found) >= MAX_FILES:
            break
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if any(part in SKIP_DIRS for part in relative.parts):
            continue
        name = path.name.lower()
        if name in SKIP_NAMES or name.startswith(".env"):
            continue
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        found.append(path)
    return sorted(found)


def audit_project(root: Path | str | None = None) -> dict[str, Any]:
    project = Path(root).resolve() if root else PROJECT_ROOT
    if not project.is_dir():
        raise ValueError("Project directory does not exist.")

    files = _safe_source_files(project)
    relative_files = [p.relative_to(project).as_posix() for p in files]
    file_set = set(relative_files)

    def exists(path):
        return path in file_set

    checks = {
        "Review engine": exists("agent/reviewer.py"),
        "Review service": exists("agent/service.py"),
        "API": exists("api/main.py"),
        "Band integration": exists("integrations/band/adapter.py"),
        "Hindsight integration": exists("memory/hindsight_client.py"),
        "Persistent storage": exists("storage/db.py"),
        "Dashboard": exists("dashboard/index.html"),
        "Automated tests": any(p.startswith("tests/") for p in relative_files),
        "Documentation": any(p.startswith("docs/") for p in relative_files)
        or exists("README.md"),
    }

    test_files = [p for p in relative_files if p.startswith("tests/") and p.endswith(".py")]
    docs_files = [p for p in relative_files if p.startswith("docs/") or p == "README.md"]

    working = [f"{name}: source file present" for name, ok in checks.items() if ok]
    missing = [f"{name}: expected source file not found" for name, ok in checks.items() if not ok]

    # Read bounded source files only. Secret and environment files are excluded above.
    source_text = {}
    for path in files:
        if path.suffix.lower() not in CODE_EXTENSIONS:
            continue
        try:
            source_text[path.relative_to(project).as_posix()] = path.read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue

    security_findings = []
    code_findings = []
    all_code = "\n".join(source_text.values())

    patterns = [
        (r"\beval\s*\(", "Use of eval() can execute untrusted input."),
        (r"\bexec\s*\(", "Use of exec() can execute dynamically supplied code."),
        (r"shell\s*=\s*True", "Subprocess shell execution requires careful input validation."),
        (r"\bpickle\.loads?\s*\(", "Pickle deserialization can execute malicious payloads."),
        (r"verify\s*=\s*False", "TLS certificate verification appears disabled."),
    ]

    for pattern, description in patterns:
        matches = []
        for filename, content in source_text.items():
            if filename.endswith(".py"):
                for line_number, line in enumerate(content.splitlines(), 1):
                    if re.search(pattern, line):
                        matches.append(f"{filename}:{line_number}")
        if matches:
            security_findings.append(
                f"P1 - {description} Evidence: {', '.join(matches[:5])}"
            )

    todo_matches = []
    for filename, content in source_text.items():
        for line_number, line in enumerate(content.splitlines(), 1):
            if re.search(r"\b(TODO|FIXME|XXX)\b", line, re.I):
                todo_matches.append(f"{filename}:{line_number}")
    if todo_matches:
        code_findings.append(
            f"P2 - Unfinished-work markers found: {', '.join(todo_matches[:10])}"
        )

    if not security_findings:
        security_findings.append(
            "No configured high-risk code patterns detected. This is not proof of security."
        )

    hindsight_text = "\n".join(
        content for name, content in source_text.items()
        if name.startswith("memory/") or name.startswith("agent/")
    ).lower()

    hindsight_signals = [
        term for term in ("retain", "recall", "reflect", "retrieve", "memory", "feedback")
        if term in hindsight_text
    ]
    hindsight = (
        "Hindsight-related implementation signals found: " + ", ".join(hindsight_signals)
        if hindsight_signals else
        "Hindsight source exists, but expected memory-operation signals were not detected."
    )

    band_text = "\n".join(
        content for name, content in source_text.items()
        if name.startswith("integrations/band/")
    ).lower()
    band_signals = [
        term for term in ("review", "accept", "reject", "audit", "async", "exception")
        if term in band_text
    ]
    band = (
        "Band source signals found: " + ", ".join(band_signals)
        if band_signals else "Band source exists, but command-handling signals were not detected."
    )

    dashboard = source_text.get("dashboard/index.html", "")
    palette = {
        "Cream": "#F7F3ED",
        "Deep Plum": "#34243B",
        "Ivory": "#FFFCF7",
        "Sage": "#8FA995",
        "Soft Lilac": "#C7B8D9",
        "Clay Rose": "#C98578",
        "Gold": "#D6B36A",
    }
    palette_found = [name for name, value in palette.items() if value.lower() in dashboard.lower()]
    ui = (
        "Dashboard source exists. Palette color references found: " + ", ".join(palette_found)
        if palette_found else
        "Dashboard source exists, but configured TrustVault palette references were not detected."
    )

    risks = security_findings + code_findings
    risks.append(
        "P1 - Static inspection cannot verify live external-service connectivity or runtime behavior."
    )
    risks.append(
        "P2 - Pattern checks can produce false positives and cannot replace manual security review."
    )
    if not test_files:
        risks.insert(0, "P1 - No Python test files found.")

    return {
        "project": project.name,
        "files_inspected": len(files),
        "working_features": working,
        "missing_features": missing or ["No missing core source modules detected."],
        "risks": risks,
        "security_findings": security_findings,
        "code_findings": code_findings or ["No TODO/FIXME/XXX markers detected."],
        "hindsight": hindsight,
        "band": band,
        "ui": ui,
        "files_to_change": [
            "Review the evidence locations above and approve fixes individually."
        ],
        "roadmap": [
            "Validate every static finding manually.",
            "Run automated tests and integration checks in a safe environment.",
            "Review Hindsight retrieval, retention, reflection and feedback behavior.",
            "Verify Band runtime connectivity and dashboard behavior.",
            "Resolve confirmed P0/P1/P2 issues before submission.",
        ],
        "hackathon_readiness": (
            "Not certified. Static checks alone cannot establish hackathon readiness; "
            "functional demonstrations and verified integration evidence are required."
        ),
        "test_files": len(test_files),
        "documentation_files": len(docs_files),
        "inspection_limit": (
            f"Read-only scan; maximum {MAX_FILES} files and "
            f"{MAX_FILE_BYTES} bytes per file. Environment secrets excluded."
        ),
    }


def format_audit_report(report: dict[str, Any]) -> str:
    sections = [
        f"PROJECT AUDIT - {report['project']}",
        "READ-ONLY STATIC INSPECTION",
        "",
        "A. WORKING FEATURES",
        *[f"- {item}" for item in report["working_features"]],
        "",
        "B. MISSING / INCOMPLETE FEATURES",
        *[f"- {item}" for item in report["missing_features"]],
        "",
        "C. RISKS AND SECURITY FINDINGS",
        *[f"- {item}" for item in report["risks"]],
        "",
        "D. HINDSIGHT ANALYSIS",
        report["hindsight"],
        "",
        "E. BAND INTEGRATION",
        report["band"],
        "",
        "F. UI / UX",
        report["ui"],
        "",
        "G. FILES TO CHANGE",
        *[f"- {item}" for item in report["files_to_change"]],
        "",
        "H. ROADMAP",
        *[f"- {item}" for item in report["roadmap"]],
        "",
        "I. HACKATHON READINESS",
        report["hackathon_readiness"],
        "",
        f"Files inspected: {report['files_inspected']}",
        f"Test files found: {report['test_files']}",
        f"Documentation files found: {report['documentation_files']}",
        report["inspection_limit"],
    ]
    return "\n".join(sections)
