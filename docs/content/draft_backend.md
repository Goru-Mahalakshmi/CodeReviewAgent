# Draft: article, post and video (backend)

How to use this: replace every [BRACKET] with something true that you saw yourself. Delete any sentence that is
not true for you. Write about your own part; every member submits their own version.

## Article

**Our AI code reviewer kept forgetting what we decided. So we gave it memory.**

Every AI code reviewer I have used repeats itself. It flags the same style nit on every pull request and has no idea that
the team decided last month to never use raw SQL. We built CodeReviewAgent to fix that: a reviewer backed by Hindsight
memory that also works inside a Band AI room.

**What I built (backend).** One `ReviewService` that both the dashboard and the Band room call, so a review behaves the
same wherever it is requested. It runs the review on Groq with three models in order (`openai/gpt-oss-120b`,
`qwen/qwen3.8-27b`, `openai/gpt-oss-20b`), retries with backoff, repairs malformed JSON, and keeps going with memory off if
Hindsight is unreachable.

**A decision I want to explain.** Every comment's `memory_basis` is checked against what was actually recalled from
Hindsight. If the model cites a memory that does not exist, the field is cleared. I did this because a memory demo that
can invent its own "memories" proves nothing. [Add your own reason if different.]

**What was hard.** [PICK ONE THAT REALLY HAPPENED, for example: Memory OFF and ON reviews share comment ids, so feedback
could land on the wrong review. We now attach feedback only to the memory-ON review and a test covers both orders.]

**Before and after.** [SCREENSHOT: the same PR with Memory OFF on the left and ON on the right. Describe what is
different, and only what the screenshot shows.]

**The learning curve.** [PASTE the real table printed by `python scripts/run_demo.py`. Say what it shows, even if it is
modest. The numbers come from stored review rows, not from a script that makes them up.]

**What's next.** [ONE realistic improvement, for example a lint-rule suggestion generated from a repeated pattern.]

## Social post

We built a code reviewer that remembers our team's decisions. [ONE REAL RESULT from your table]. I built the backend:
one service shared by the dashboard and a Band room, model fallback, and checks so the agent can't invent memories.
Built with Hindsight and Band at #HackWithHyderabad. [REPO LINK]

## Video script (60 to 90 seconds)

| Time | Show | Say |
|---|---|---|
| 0-10 s | Title slide | "AI reviewers forget what your team decided." |
| 10-40 s | Dashboard, same PR, Memory OFF vs ON | "Left has no memory. Right recalls our team's history and says which memory it used." |
| 40-55 s | Band room: `review pr-05` | "The same service answers inside a Band room." |
| 55-75 s | Your code, one short file | "My part: [one sentence about your own work]." |
