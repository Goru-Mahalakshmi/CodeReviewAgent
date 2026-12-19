# Architecture

```mermaid
flowchart LR
  UI[Dashboard] --> API[FastAPI] --> S[ReviewService]
  Band[Band room] --> A[Band adapter] --> S
  S --> R[CodeReviewer] --> G[Groq]
  R <--> H[Hindsight]
  S --> DB[(SQLite)]
```

`ReviewService` is the single entry point. The dashboard (through FastAPI) and the Band adapter both call it,
so a review behaves the same wherever it is requested. It runs all work on one worker thread, which keeps the
SQLite connection and the synchronous Hindsight client safe.

## One review, step by step

1. **Parse** the unified diff. Empty diffs, binary and non-code files are skipped and oversized diffs are budgeted across files.
2. **Recall** (memory ON only). Several Hindsight queries run using the changed paths, modules, languages, detected patterns and author. Results become numbered references `[MEM-1]`, `[MEM-2]`, ...
3. **Prompt and generate.** The recalled memories go into the prompt and Groq returns structured JSON. Primary model first, then fallback, then last resort, with retries and JSON repair.
4. **Validate.** Each comment's `memory_basis` must point at a real recalled `[MEM-k]`. Anything else is cleared, so the agent cannot invent a "memory".
5. **Learn.** Rejected low-severity style notes are suppressed. A pattern seen in several PRs becomes one team-level alert instead of repeated inline nits. High-severity and security findings are never suppressed.
6. **Retain** the review in Hindsight, then **store** it in SQLite.
7. **Feedback** (accept/reject) is stored in SQLite and retained in Hindsight, and shapes the next review.

## Memory types

| Type | Meaning |
|---|---|
| `team_convention` | Standards the team enforces, learned from human review comments |
| `recurring_mistake` | Mistakes seen again per module or author |
| `feedback_outcome` | Whether a suggestion was accepted or rejected, and why |
| `past_decision` | Architectural decisions, for example "no raw SQL" |

## Where the metrics come from

The learning curve is computed in `storage/db.py` from stored rows, never typed in:
- **memory-informed ratio**: model comments with a non-empty `memory_basis` divided by all model comments in the PR
- **low-severity share**: model comments rated low or nit divided by all model comments. It falls as the team rejects trivia.
- **repeated-comment rate**: comments whose (module, category) already appeared in an earlier PR of the same run. It rises when the dataset repeats real mistakes, which is correct behaviour, so do not present it as a nagging measure
- **acceptance rate**: accepted divided by rated comments (empty until someone rates a comment)

Team alerts (category `team_escalation`) come from the learning layer, not the model, so they are reported separately as `team_alerts` and are never counted in these ratios.

Only memory-ON reviews are counted, and a run is identified by its Hindsight bank id, so replays never mix.

## When something fails

| Failure | Behaviour |
|---|---|
| Hindsight down, 401, 402 or timeout | Review continues with memory off; `memory_status` is `degraded` and a warning is logged |
| Groq primary model fails | Falls back to the second model, then the last resort; `model_used` records which one answered |
| Malformed model JSON | Repaired (think-tags, code fences, trailing commas, truncation) before parsing |
| Band connection lost | Adapter reconnects with exponential backoff; the dashboard and API are unaffected |
| Bad API input | 422 (missing PR/diff, diff over 200,000 characters), 404 for unknown PR or comment; internal errors return 502 without details |
| Retain just happened | Recall can lag briefly; the wrapper polls until the new memory is searchable, and the review cache key includes a per-bank memory version so old cached results are not reused |
