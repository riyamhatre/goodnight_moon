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
   prompts in `app/prompts/*.md`, CLI `python -m app.generate --theme ... --require ...`.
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

## Open questions for us
- Should the reveal show the *minimal* clue set per suspect (current) or every clue that touches them?
- Difficulty mapping (proposed): easy 8-9 clues / 1 red herring, medium 10-12 / 2, hard 12-14 / 3,
  and hard prefers `either`/`together` chains over direct `not_at`.
