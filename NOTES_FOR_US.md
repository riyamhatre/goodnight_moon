# Notes for us (from Claude; not the design doc)

Working notes to help write DESIGN.md by hand. Nothing here is final.

## Repo state
- `legacy/` holds Riya's first version (Gemini + custom solver, single-file app). Kept for
  reference: prompts, the time-budget idea, the notes grid UI. Not imported by `app/`.
- New code lives in `app/`. Models: Gemini on Vertex AI through LiteLLM, via the OpenAI Agents SDK
  (model strings like `litellm/vertex_ai/gemini-3.5-flash`, set by MODEL_GENERATOR / _DETECTIVE / _JUDGE).

## Plan by stage
1. Scaffold, schemas (`app/schemas.py`), DSL (`app/dsl.py`), z3 solver (`app/solver.py`), tests.  <- done
2. `app/agents/` Case Architect + Clue Writer, `app/pipeline.py` revision loop with a RunContext,
   prompts in `app/prompts/*.md`, CLI `python -m app.generate --theme ... --require ...`.  <- done
3. Detective critic (k runs, "ambiguous" / "too easy" flags, one extra revision), input + output
   guardrails, Langfuse tracing (no-op without keys), per-agent token + cost log.
4. FastAPI: host form, SSE progress, preview with spoiler toggle + HITL actions, `/play/{id}`,
   storage (Firestore if configured, else local JSON).
5. `evals/`: prompts.jsonl (~30), run_evals.py, judge agent, golden_case.json, CSV + markdown.
6. Dockerfile, deploy.sh (Cloud Run, us-east1, Secret Manager), README.

## Design decisions so far (and why)
- **Facts are DSL strings, not nested JSON.** `either(...)` makes the JSON schema recursive,
  which Gemini structured output handles poorly. One-line strings are easy for an LLM to write,
  and the parser gives precise error messages we can feed back.
- **Name matching is case/space-insensitive but otherwise exact.** "aunt rosa" matches "Aunt Rosa";
  "Rosa" does not (it could be ambiguous). Errors list the valid names so the Clue Writer can fix them.
- **Crime location/time/weapon are unknowns in the z3 model too**, so `crime_*` clues carry real
  information instead of being assumed known.
- **Base rules are only the two from the spec**: the killer was at the crime scene at the crime time,
  and had access to the weapon. (No "killer was alone" rule: it would make `together` clues
  confusing to players.)
- **Check A is plain Python, not z3**: evaluating each fact against the ground truth gives a
  per-clue reason ("Rosa was actually in the Library at 10pm").
- **Unsat cores -> eliminations.** Each clue is guarded by a Boolean switch; when `killer = s` is
  unsat, z3 reports which switches it needed. We shrink that to a minimal set (try dropping each
  clue). Uses: the reveal page ("C3 + C5 clear Pippa"), feedback to the Clue Writer, and possibly a
  "too easy" signal (a suspect cleared by one clue).
- **Required elements are verified, not trusted**: the Architect's `element_usage` is self-reported,
  so the solver also checks every meaningful word of each element appears in the case text.

## Stage 2 decisions
- **Two feedback loops, both driven by deterministic checks.** Architect: `validate_ground_truth`
  + missing elements + exact suspect count are hard (must fix); `design_problems` are soft (asked to
  fix; accepted after ARCHITECT_TRIES). Clue Writer: `solver.check_case`, up to MAX_REVISIONS drafts.
- **Solvability of the truth itself is checked before any clue is written.** If an innocent was at
  the crime scene at the crime time AND could reach the weapon, no true clue can ever clear them.
  (Found while designing stage 2; the Architect is told about this rule and the checker enforces it.)
- **The solver is also a tool the Clue Writer can call** (`check_clues`, reads the truth from the
  RunContext). The outer loop is still the authority: the tool only lets the writer test drafts.
  `CLUE_WRITER_TOOL=0` turns it off, useful as an eval ablation.
- **Hint facts.** When suspects remain, feedback includes TRUE DSL facts that would clear them
  (`solver.hint_facts`). The writer still chooses what to use and writes the prose.
- **Fresh prompt per revision** (truth + previous draft + report), not a growing chat history:
  cheaper, and each iteration is self-contained in traces.
- **Best draft is kept** if revisions run out (fewest false/unparseable clues, then fewest suspects).
- **Retryable vs fatal errors**: bad model output (ModelBehaviorError, MaxTurnsExceeded) is recorded as a
  failed iteration and retried; auth/network/quota errors stop the run with status "failed".

## Observations from live runs (Dec 3, gemini-3.5-flash)
- 3 of 3 runs were valid on the first clue draft (40-85 s, ~20-40k tokens). One needed a second
  Architect attempt. Even with the tool off, the first draft was valid. Evals will tell us how often
  revisions are really needed; expect harder prompts to need them.
- **Prose drift risk**: the solver only checks `fact`. Prose sometimes claims MORE than the fact
  (e.g. "...as she was pouring champagne there alone" adds an unchecked claim about the speaker).
  Idea for stage 3: besides the Detective, have a cheap model translate each prose clue back to a
  DSL fact and compare it to the stored fact (Riya's legacy "Clue Reader" did this).
- **Giveaway clues**: e.g. `had_access(killer, weapon)` stated plainly. The Detective's "too easy"
  flag should catch these; the prompt already discourages them.

## Open questions for us
- Should the reveal show the *minimal* clue set per suspect (current) or every clue that touches them?
- Difficulty mapping (proposed): easy 8-9 clues / 1 red herring, medium 10-12 / 2, hard 12-14 / 3,
  and hard prefers `either`/`together` chains over direct `not_at`.
