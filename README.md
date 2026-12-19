# CodeReviewAgent

A pull request reviewer with persistent **Hindsight** memory that works inside a **Band AI** room.
Generic AI reviewers repeat the same comments forever. CodeReviewAgent remembers your team's
conventions, recurring mistakes, past decisions and which of its own suggestions you accepted or
rejected, so its reviews get measurably better with every pull request.

Built for Hack with Hyderabad 4.0 (AI Agents That Learn Using Hindsight).

## What you can see in the demo

- **Memory OFF vs ON** on the same PR, side by side. OFF is the generic baseline.
- **Accept / Reject** on every memory-ON comment. That feedback is stored in Hindsight and changes later reviews.
- **What the agent has learned**: conventions, recurring mistakes, rejected patterns and decisions, from Hindsight `reflect`.
- **Learning curve** across the PR replay, computed from stored review rows (never hardcoded): comments informed by memory, the share of low-severity nits, repeated comments, and acceptance rate.
- **Band room**: send `review pr-05` to the agent, then `accept` or `reject` its comments.

## Quick start (Windows, PowerShell)

```powershell
cd C:\Users\Admin\CodeReviewAgent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # then add your keys; never commit .env
pytest                           # 54 offline tests, no network needed
python scripts/preflight.py      # checks keys, Groq models, dataset and demo bank
```

Keys you need in `.env`: `GROQ_API_KEY`, `HINDSIGHT_API_KEY` (promo code MEMHACK1218 in the Hindsight billing page), and for Band `BAND_AGENT_ID` + `BAND_API_KEY`.
Check that the Groq model ids are still listed with `python scripts/list_models.py`.

## Run the demo

```powershell
python scripts/reset_demo_bank.py          # new EMPTY Hindsight bank, so PR #1 is truly generic
python scripts/run_demo.py                 # replay the 18 PRs one at a time (about 15 s apart, for rate limits)
python -m uvicorn api.main:app --port 8000 # dashboard at http://localhost:8000
python -m integrations.band.adapter        # optional: join the Band room
```

`run_demo.py` options: `--limit 5` (first five PRs), `--start 8 --resume` (continue after an interruption), `--delay 5`.
`scripts/seed_memory.py` optionally loads only the four team decisions; skip it if you want a completely generic PR #1.
`scripts/live_memory_check.py` and `scripts/live_learning_check.py` run small end to end checks against the real services.
`live_learning_check.py` ends with a controlled suppression test: it rejects a real naming nit twice, reviews similar code, and prints PASS, FAIL or INCONCLUSIVE (the model is not deterministic, so INCONCLUSIVE means run it again).
`docs/SUBMISSION_CHECKLIST.md` lists everything left to tick before you submit.

## How it works

```text
Dashboard / Band room -> ReviewService -> CodeReviewer -> Groq (primary, fallback, last resort)
                                              |
                                              +-> Hindsight (recall before, retain after)
                         ReviewService -> SQLite (reviews, comments, accept/reject, metrics)
```

See `docs/architecture.md` for the per-review flow and the failure behaviour.

## How Hindsight Memory Is Used

`CodeReviewAgent` wraps the official `hindsight-client` SDK (`memory/hindsight_client.py`) with one isolated memory bank per team/repository (`HINDSIGHT_BANK_ID`) and three bank modes (`demo`, `dev`, and `fresh` timestamped empty banks for clean PR #1 baselines).

### Official Hindsight Docs References
- Python SDK guide: `https://hindsight.ai/oss/sdks/python` (`https://hindsight.vectorize.io/sdks/python`)
- Bank management (`create_bank`): `https://hindsight.ai/oss/developer/api/memory-banks`
- Storing memories (`retain` / `retain_async`): `https://hindsight.ai/oss/developer/api/retain`
- Async operation polling (`operations.get_operation_status`): `https://hindsight.ai/oss/developer/api/operations`
- Multi-strategy retrieval (`recall` with `tags` and `tags_match`): `https://hindsight.ai/oss/developer/api/recall`
- Synthesis (`reflect` with `include_facts`): `https://hindsight.ai/oss/developer/api/reflect`
- Memory listing (`list_memories`): `https://hindsight.ai/oss/developer/api/memories`

### What Is Retained, Recalled, When, and Why

| Operation | When | What | Tags / Metadata | Why |
|---|---|---|---|---|
| `create_bank` | First access per bank or `create_fresh_bank()` | Bank mission (`reflect_mission`, `retain_mission`, `retain_extraction_mode="concise"`, `enable_observations=True`) | `bank_id` | Isolates team/repo memories and guides Hindsight's fact extraction. |
| `recall` | Before reviewing a PR (`use_memory=True`) | Multi-query retrieval across file paths, modules, languages, detected patterns, author, and memory types | `tags` + `tags_match="any"` / `"any_strict"` | Injects real team context (`[MEM-1]`, `[MEM-2]`, ...) into the review prompt so comments cite grounded history in `memory_basis`. |
| `retain` (review) | After a review completes | Summary of the PR review and its flagged findings | `recurring_mistake` or `team_convention`, `file:*`, `module:*`, `lang:*`, `author:*`, `category:*` | Builds longitudinal per-module and per-author mistake history across PRs. |
| `retain` (feedback) | When `record_feedback()` records `ACCEPTED` or `REJECTED` | Developer decision + optional reason and suggestion snippet | `feedback_outcome`, `file:*`, `author:*`, `category:*`, `pattern:*` | Feeds rejection suppression (low-severity style/nit only) and acceptance-rate metrics. |
| `reflect` + `list_memories` | On `get_learned_summary()` | Synthesized summary of conventions, recurring mistakes, architectural decisions, and feedback outcomes | Grouped across the 4 memory types | Powers the "What the agent has learned" view without hardcoded summaries. |

### Recall-After-Retain Timing & Graceful Degradation
- **Timing:** `client.retain(..., retain_async=False)` runs server-side extraction synchronously, while `retain_async=True` returns an `operation_id` polled via `client.operations.get_operation_status(...)`. Because search indexing can still lag briefly right after `retain`, `retain_memory(..., wait_searchable=True)` and `record_feedback(..., wait_searchable=True)` poll `client.recall(...)` with a configurable timeout (`wait_until_searchable`) until the retained memory is searchable. In live Hindsight Cloud verification, 3 consecutive `retain` + `wait_until_searchable` calls completed in ~21.2s total (`searchable=[True, True, True]`).
- **Cache invalidation:** Every `retain` increments a per-bank mutation version included in `ReviewCache.build_key()`, preventing stale memory-ON cache hits after new feedback or reviews are retained.
- **Validation & Degradation:** `validate_memory_basis()` clears any `memory_basis` string that does not match a real `[MEM-k]` recalled memory. If Hindsight is unreachable or returns HTTP 401/402/timeout, `CodeReviewer` logs a warning, degrades cleanly to memory-OFF (`memory_status="degraded"`), and still completes the PR review.

## Learning Behaviors

- **Rejection Suppression (`agent/learning.py`)**: Low-severity (`low`, `nit`) style/nit categories rejected `>= REJECTION_SUPPRESS_THRESHOLD` times (default `2`) are suppressed in subsequent reviews. High-severity (`critical`, `high`, `medium`) and all security categories are strictly protected and never suppressed.
- **Recurring-Pattern Alerts**: Tracks `(module, category)` across distinct PRs. At `>= RECURRING_ESCALATE_THRESHOLD` PRs (default `3`), emits one escalated team-level recommendation (`team_escalation`) suggesting a lint rule or team discussion, and stops repeating low-severity inline nits in later PRs.
- **Real Metrics (`compute_learning_metrics`)**: Computes per-PR and overall `memory_informed_comment_ratio`, `repeated_comment_rate`, and `acceptance_rate` strictly from stored review snapshots and feedback events.

## How Band AI Is Used

CodeReviewAgent runs as an external agent in a Band room (`python -m integrations.band.adapter`, credentials from `.env`).
The adapter is thin: it turns room messages into calls on the same `ReviewService` the dashboard uses, so the rest of the app works without Band.

| Message in the room | What happens |
|---|---|
| `review pr-05` | Reviews that stored PR with memory ON and posts the comments, memory references and any team alerts |
| paste a unified diff | Reviews the pasted diff |
| `accept pr-05-c1` | Saves the team's verdict to Hindsight and SQLite |
| `reject pr-05-c1 reason` | Same, with a reason the agent learns from |

If the connection drops, the adapter reconnects with exponential backoff (2 s up to 60 s).
Signatures were checked against `band-sdk==9.3.0` (https://docs.band.ai/quickstart).

## Models

Groq: `openai/gpt-oss-120b` (strict JSON schema), then `qwen/qwen3.8-27b`, then `openai/gpt-oss-20b` as a last resort.
Every review records which model produced it. Retries use exponential backoff, malformed JSON is repaired, and `max_tokens` is capped at 16,384.

## Project structure

```text
agent/               reviewer, diff parser, prompts, Groq client, cache, learning rules, shared ReviewService
memory/              Hindsight wrapper (bank, retain, recall, reflect) and typed memory schemas
storage/             SQLite store for reviews, comments, feedback and the learning-curve metrics
api/                 FastAPI endpoints: /review /prs /feedback /learned /metrics, and serves the dashboard
dashboard/           single-file web UI (no build step)
integrations/band/   Band AI adapter
data/prs/            18 synthetic PRs for a fictional payments backend (payflow-orders)
scripts/             reset_demo_bank, seed_memory, run_demo, live checks, list_models
tests/               offline tests (fake reviewer, mocked Hindsight and Groq)
docs/                architecture, demo script, content templates
```

## Testing and honesty notes

- The 54 tests run offline with fakes and mocks. Live Groq, Hindsight and Band behaviour is checked with the `scripts/live_*` scripts and your own keys; run them before presenting.
- The PR dataset is synthetic. Mistakes are planted on purpose so the learning curve is visible, and each is repeated in at least four PRs.
- Team alerts come from the learning layer, so they are shown once and counted separately. They are never counted as comments informed by memory, so the curve is not inflated.
- Memory OFF feedback is disabled in the UI because OFF reviews do not use memory, so feedback on them would teach the agent nothing.
- Learning never mutes high-severity or security findings; only low-severity style notes can be suppressed.

## Contributions

Fill this in with who built what before you submit. Example: `agent/`, `memory/`, `storage/`, `api/` by Mahalakshmi.
