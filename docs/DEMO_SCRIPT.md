# 60-second demo

**Story:** "Imagine you lead a payments team. Every week the AI reviewer tells you the same things, and it never remembers what you decided. Watch this one get smarter."

## Before you present (do this once, about 15 minutes earlier)

1. `python scripts/reset_demo_bank.py` (new EMPTY bank, so the first PR is truly generic)
2. `python scripts/run_demo.py` (replays 18 PRs; keep the printed table, it is your backup slide)
3. `python -m uvicorn api.main:app --port 8000` and open http://localhost:8000
4. If you will show Band: `python -m integrations.band.adapter` and open your room
5. Do one full rehearsal. If a live call is slow, switch to the printed replay table.

## On stage

| Time | Do | Say (only what the screen shows) |
|---|---|---|
| 0-10 s | Show the problem slide | "AI reviewers forget what your team decided and repeat the same comments." |
| 10-25 s | Show PR 1 from the replay output | "On the first PR the agent knows nothing, so the review is generic." |
| 25-45 s | Pick PR 15, click **Review OFF vs ON** | "Same PR. Left has no memory. Right recalls our team's decisions and says which memory it used." Point at a `Memory:` line. |
| 45-55 s | Click **Reject** on a style note, then **Refresh** under "What the agent has learned" | "A rejection is stored, so it will not nag us about that again." |
| 55-60 s | Show the learning curve (or send `review pr-15` in Band) | "Comments informed by memory go up, and the trivial nits the team does not want go away." |

## Rules for the presenter

- Only claim what is on screen. If a number is not visible, do not say it.
- Memory OFF has no feedback buttons on purpose, because OFF reviews do not use memory.
- If Hindsight is slow, say so and show the replay table. Never fake a result.
- Mention the stack once: Hindsight for memory, Band for the agent room, Groq for the models.
