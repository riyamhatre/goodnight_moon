# Goodnight Moon: context for Claude

Riya's final project for her Columbia agents class: an agent deployed to Google Cloud Run, presented live on 12/10 (shark-tank style, 4 minutes), repo due 12/9 at 11:59pm. Graded on: README + submission.json, DESIGN.md, functionality (deployed, usable, does the user story), concepts (each one named must be used), creativity and risk, presentation.

## Hard rules
- **Never write or edit DESIGN.md.** It must be written by hand (the professor runs it through an AI detector) and stay under 1,000 words. You can discuss what goes in it.
- Graders wait at most 5 minutes per task. Keep a run under the 240-second `BUDGET` in app.py.
- Repo root must hold README.md, DESIGN.md and submission.json (`deploy_url`, `authors`).

## What it is
A murder mystery maker for party hosts. The host picks a setting, up to 5 must-include elements and a difficulty; agents write a case that code proves has exactly one answer; the host previews and approves; guests get a link, take notes, accuse someone of the murder at a certain hour, and see the truth.

## The logic (mystery.py, plain Python, no LLM)
- 4 hours; suspects x places are 3x3 / 4x4 / 5x5 for easy/medium/hard (`LEVELS` in mystery.py, which also sets doors, red herrings 0/1/2, `min_proof` 2/2/3, `max_at` 2/1/1, `murder_clues` (easy only), `liar` (hard only), `trim` (medium and hard) and clue counts). Each hour every suspect is in one place (places can be shared). The victim is always named Moon.
- Rules guests know: the murder happened in the crime room during one hour, and the killer was the only suspect there then. The weapon came from the weapon source (another room), so the killer was there at an earlier hour; the murder is never in the first hour. The map (`Case.doors`, written by the Architect per case): each hour a suspect stays put or goes through one door; the map must leave some rooms unjoined. Hard: one suspect who gives statements lies in all of them (`Truth.liar`); clues have a `speaker`.
- 14 clue kinds (at, not_at, at_either, together, apart, alone, empty, stayed, moved, visited, never_at, murder_not_at, murder_before, murder_after). Each clue is stored as prose plus a checkable fact.
- `answers()` is a constraint solver (AC-3 plus backtracking) over up to 20 variables, with the map as constraints; it returns every (killer, hour, liar) still possible, trying each speaker as the liar (their statements negated).
- `verify()`: every clue true (the liar's false), clue count fits the level, enough red herrings (`check_herrings`), `check_style` (no giveaway of the killer at the murder hour, `max_at`, no murder-time clues off easy, liar has 2+ statements and 3+ speakers), exactly one (killer, hour, liar), and no set of fewer than `min_proof` clues decides it.
- `trim()`: on medium and hard, drops clues the case doesn't need. `complete()`: the safety net; keeps the good clues and adds plain template clues until exactly one answer is left.
- `plan()` (hard only, `LEVELS[...]["plan"]`): code picks the facts (herrings, the liar's lies, other speakers' true statements, then evidence chosen greedily from samples until one answer is left, favoring `INTERESTING` kinds) and returns clues with `plain()` text that pass `verify()`. Typically 1-15 s, capped by `PLAN_SECONDS` in app.py; None falls back to the normal writer loop.
- The solver has a step budget (`SEARCH_STEPS`, raises `Tangled`): a few fact combinations made the backtracking explode (minutes). Callers skip the fact (plan), reject the clues (verify), stop (trim) or pin a fact (complete). The search also splits independent groups of variables (`_groups`).
- `check_blueprint()` on medium/hard rejects a truth whose timeline also fits another (killer, hour): with no murder-time clues it could never be solved.
- `check_blueprint()`: the Architect's truth follows the rules and includes the must-include elements (forgiving word matching).

## The agents (app.py, OpenAI Agents SDK + LiteLLM + Gemini on Vertex AI)
1. Case Architect (gemini-3.5-flash): story plus truth (`Blueprint`). Up to 3 tries. Dynamic instructions (`architect_instructions`) set the suspect count; an SDK output guardrail (`follows_the_rules`) runs `check_blueprint`.
2. Gut Check (gemini-3.5-flash-lite): reads only the story; if it bets at least 40% on the real killer, the Architect rebalances the motives once.
3. Clue Writer (flash): the generator. The checker plus the Clue Reader are its critics. Up to 3 rounds, then the safety net. On hard, `word_clues` instead: the writer (`clue_wordsmith`, output `Wording`) only words the planned facts, without the truth; misread clues go back, and any still misread keep their plain wording (`auto_clues`, tagged "plain wording" for the host).
4. Clue Reader (flash-lite, on purpose a different model): sees only the prose and returns the fact each clue states; mismatches go back to the writer.
5. Detectives (`DETECTIVE_MODEL`, default flash-lite, at low, medium and high reasoning effort, 2 attempts each, 3 at a time): pass@1, pass@k and pass^k give the measured difficulty: low or medium effort right every time = easy; medium sometimes or high every time = medium; only high sometimes = hard. Low effort does no reasoning and rarely solves map cases, so it only counts when perfect. Flash was tried first and solved every case at every effort, so it couldn't tell levels apart. Flash-lite at low effort does no reasoning at all (0 reasoning tokens).
- Gemini rate limits (429) can't be raised on this project: `run_agent` retries busy errors with growing, jittered waits inside the budget, then degrades (safety net / no answer) instead of crashing. If none solves it, `polish()` gives the writer one retry with their mistakes.
- Host approval (`/approve`) creates a separate guest_id; guests never see the run_id, which unlocks the context panel (`/context`).
- Token usage and cost are tracked per agent (`count`, `usage_summary`); each run logs one JSON line (`log_run`).

## Concepts claimed (README table)
Generator/Critic, Human-in-the-loop approval, Structured output, Guardrails, Parallel fan-out, Dynamic reasoning effort, pass@1/pass@k/pass^k, Inspecting reasoning tokens (only if Gemini returns reasoning summaries; drop it otherwise).

## Run
```
gcloud auth application-default login
uv lock && uv sync
uv run mystery.py   # self-test, no model calls
uv run app.py       # http://localhost:8000
```
If Vertex can't find the project, put `VERTEXAI_PROJECT=...` in .env. If flash-lite isn't available, set `SECOND_MODEL=vertex_ai/gemini-3.5-flash`.

## Status (Dec 3) and what's left
- Tested only against a fake model and in a headless browser. Not yet run on real Gemini: likely trouble spots are the nested structured output (`Blueprint`), `reasoning_effort` passing through LiteLLM, and reasoning summaries.
- To do: first real run; deploy to Cloud Run with continuous deployment from GitHub (`--timeout=600`, `--max-instances=1`, since cases live in memory); fill the two TODOs in README (URL, run time); submission.json; add the graders as collaborators (codeboi07, bhuvighosh3, nniishhh, x); Riya writes DESIGN.md; presentation.
- Known gaps: state is in memory only; the notes grid (12 columns) is cramped on phones; there's no offline eval script yet (would give real numbers for the Evaluation, Token cost and Risks sections); a demo mode with no AI calls was offered as a presentation backup.
