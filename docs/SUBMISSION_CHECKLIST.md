# Submission checklist

Tick each box only after you have seen it work. `python scripts/preflight.py` checks the first block for you.

## 1. Setup (each teammate who runs the demo)
- [ ] `.env` has GROQ_API_KEY and HINDSIGHT_API_KEY (promo MEMHACK1218 applied in Hindsight billing)
- [ ] `python scripts/preflight.py` shows no FAIL
- [ ] Band Desktop installed and logged in (required by the hackathon, every participant)

## 2. Live checks (needs real keys)
- [ ] `python scripts/live_memory_check.py` passes (retain, recall, reflect on a fresh bank)
- [ ] `python scripts/live_learning_check.py` shows a rejection suppressing a later comment
- [ ] `python scripts/reset_demo_bank.py` then `python scripts/run_demo.py` finishes; the printed table shows from_memory rising and low_nits falling (repeated is expected to rise, because the dataset repeats real mistakes on purpose)
- [ ] Dashboard at http://localhost:8000: Memory OFF vs ON on pr-15 shows `Memory:` lines on the ON side
- [ ] Band: `python -m integrations.band.adapter`, then `review pr-05`, `accept pr-05-c1` work in your room

If the curve is flat, do not edit the numbers. Tell the team: the prompt or the PR data needs tuning.

## 3. Repository
- [ ] `pytest` passes
- [ ] `git status` shows no `.env`, `.cache/`, `data/reviews.db` or `data/demo_bank.txt`
- [ ] Pushed to GitHub, pull request merged by the team lead
- [ ] README "Contributions" section says who really built what
- [ ] README "How Hindsight Memory Is Used" matches what you saw in the live run

## 4. Hackathon deliverables
- [ ] Demo video recorded from the real dashboard (60 to 90 seconds)
- [ ] Live demo rehearsed twice (`docs/DEMO_SCRIPT.md`), with the replay table ready as a backup
- [ ] Official content guide link obtained from the organizers (it is not in the PDF)
- [ ] Article, social post and video from **every** team member, each about their own part

| Member | Role | Article | Post | Video |
|---|---|---|---|---|
| Mahalakshmi | Backend | [ ] | [ ] | [ ] |
| Nahin | Team lead, integration and testing | [ ] | [ ] | [ ] |
| Varun Teja | Hindsight and ML | [ ] | [ ] | [ ] |
| Tejaswini | Database admin | [ ] | [ ] | [ ] |
| Hemalatha | Datasets | [ ] | [ ] | [ ] |
| Shameer | Frontend | [ ] | [ ] | [ ] |
