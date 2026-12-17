# CodeReviewAgent

A pull request code review agent with persistent **Hindsight** memory and **Band AI** multi-agent room collaboration. Generic AI reviewers repeat the same comments forever; `CodeReviewAgent` learns a team's coding conventions, recurring mistakes, past architectural decisions, and accepted/rejected feedback so reviews improve measurably across pull requests.

## Project Structure

```text
CodeReviewAgent/
  agent/              # Review logic, diff parser, prompts, Groq client (retry/fallback/repair), cache
  memory/             # Hindsight memory wrapper (retain, recall, reflect) & typed schemas (Phase 2)
  dashboard/          # FastAPI backend & lightweight web UI (Phase 5)
  integrations/band/  # Band AI SimpleAdapter room integration (Phase 4)
  data/prs/           # Synthetic PR history (Phase 6)
  scripts/            # seed_memory.py, run_demo.py (Phase 6)
  tests/              # Unit tests
  docs/               # Architecture, demo script, content templates
  .env.example
  README.md
```

## Windows Setup

1. Clone the repository and open PowerShell in the project root:
   ```powershell
   cd C:\Users\Admin\CodeReviewAgent
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
2. Create `.env` from `.env.example` and add your keys (never commit `.env`):
   ```powershell
   Copy-Item .env.example .env
   ```
3. Run the unit tests:
   ```powershell
   pytest
   ```

## Phase 1: Baseline Reviewer (No Memory)

- **Diff parsing (`agent/diff_parser.py`)**: Parses unified diffs, short-circuits empty diffs, skips binary/non-code files (images, lockfiles, minified bundles), and budgets oversized diffs across files.
- **Groq LLM Client (`agent/groq_client.py`)**: Uses `openai/gpt-oss-120b` (strict `json_schema` structured outputs per Groq docs) as primary, `qwen/qwen3.8-27b` as fallback (`json_object` mode with `<think>` tag stripping and JSON repair), and `openai/gpt-oss-20b` as a last-resort third model if both primary and fallback fail. Caps `max_tokens` at `<= 16,384` (default `8192`) and handles rate limits, transient API errors, and `failed_generation` errors with exponential backoff.
- **Review Cache (`agent/cache.py`)**: Caches reviews per PR/diff and memory mode (`use_memory` ON/OFF) in `.cache/reviews/` to avoid duplicate LLM calls and rate limits.
- **Output contract**:
  ```json
  {
    "summary": "...",
    "comments": [
      {
        "file": "...",
        "line": 12,
        "severity": "high",
        "category": "bug",
        "comment": "...",
        "suggested_fix": "...",
        "memory_basis": ""
      }
    ]
  }
  ```

## How Hindsight Memory Is Used
*(To be completed in Phase 2–3)*

## How Band AI Is Used
*(To be completed in Phase 4)*
