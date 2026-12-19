# Content templates

The hackathon requires **every team member** to submit their own article, social post and video.
Check the official content guide for the exact challenge wording, then adapt these. Write about **your own part**.

## Article (about 600 words)

1. **Problem** (2 sentences): AI code reviewers forget what a team decided.
2. **What we built**: CodeReviewAgent, a reviewer with Hindsight memory that works inside a Band room.
3. **My part**: pick your role below and explain one decision you made and why.
4. **Before and after**: one real screenshot of Memory OFF vs ON on the same PR.
5. **What was hard**: one honest problem and how you solved it (rate limits, recall timing, bad JSON, and so on).
6. **What's next**: one realistic improvement.

## Social post

> We built a code reviewer that remembers our team's decisions. [your one real result, for example "by PR 15 most comments cite team history"]. My part: [your role]. Built with Hindsight and Band at #HackWithHyderabad. [repo link]

## Video (60 to 90 seconds)

- 10 s: the problem
- 30 s: Memory OFF vs ON on one PR, with your screen visible
- 10 s: the Band room
- 10 s: your part, in your own words

## Role prompts (pick yours)

| Role | Good thing to write about |
|---|---|
| Backend | One service for the dashboard and Band; fallback models; why `memory_basis` is validated |
| Hindsight and ML | What is retained and recalled, recall timing after retain, never suppressing security findings |
| Database admin | Fresh empty demo banks, storing reviews, metrics computed from real rows |
| Dataset | Planting realistic repeating mistakes and team decisions across 18 PRs |
| Frontend | Memory OFF vs ON view, feedback buttons, the learning curve |
| Integration and testing | The Band adapter, reconnecting, edge cases and the offline test suite |

Only describe what you actually did and what the screen actually shows.
