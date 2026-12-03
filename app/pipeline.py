"""The generation pipeline: agents write, deterministic code checks, failures go back as feedback.

    request ──► Case Architect ──► validate_ground_truth / missing_elements / design_problems
                     ▲                         │ problems
                     └─────────────────────────┘ (up to ARCHITECT_TRIES)
            ──► Clue Writer (may call the solver tool itself) ──► solver.check_case
                     ▲                         │ report + hint facts
                     └─────────────────────────┘ (up to MAX_REVISIONS drafts)

Every pass is recorded as an Iteration in the CaseContext, so the UI and the evals can show how
many revisions a case needed (pass@1 = the first clue draft was already valid).
"""

from __future__ import annotations

import time
from typing import Callable

from agents import Agent, Runner
from agents.exceptions import MaxTurnsExceeded, ModelBehaviorError

from app import config, solver
from app.agents.architect import architect_input, make_architect
from app.agents.clue_writer import clue_writer_input, make_clue_writer
from app.context import CaseContext, CaseRequest, Iteration
from app.schemas import Clue, GroundTruth, SolverReport

# Errors that mean "this attempt produced unusable output": record it and try again.
# Anything else (auth, network, quota) stops the pipeline.
RETRYABLE = (ModelBehaviorError, MaxTurnsExceeded)


class GenerationError(RuntimeError):
    pass


async def run_agent(ctx: CaseContext, agent: Agent, text: str, max_turns: int = 8):
    """Run one agent with the shared context and record its token usage."""
    result = await Runner.run(agent, text, context=ctx, max_turns=max_turns)
    ctx.add_usage(agent.name, result.context_wrapper.usage)
    return result.final_output


# --------------------------------------------------------------------------------------------
# Stage A: the ground truth
# --------------------------------------------------------------------------------------------


async def design_case(ctx: CaseContext, previous: GroundTruth | None = None, host_notes: str = "") -> GroundTruth:
    """Ask the Case Architect for a truth until it passes the hard checks (and ideally the soft ones)."""
    architect = make_architect()
    req = ctx.request
    draft, problems = previous, []
    usable: tuple[GroundTruth, list[str]] | None = None  # (truth, soft problems) of the last case that passed the hard checks

    for n in range(1, config.ARCHITECT_TRIES + 1):
        ctx.emit("Case Architect", f"designing the case (attempt {n} of {config.ARCHITECT_TRIES})", stage="architect", iteration=n)
        start = time.time()
        try:
            truth: GroundTruth = await run_agent(ctx, architect, architect_input(req, draft, problems, host_notes))
        except RETRYABLE as e:
            problems = [f"Your previous answer could not be used ({type(e).__name__}). Return one complete case."]
            ctx.iterations.append(Iteration(stage="architect", number=n, ok=False, summary=problems[0], seconds=time.time() - start))
            continue

        hard = solver.validate_ground_truth(truth)
        if len(truth.suspects) != req.n_suspects:
            hard.append(f"The host asked for exactly {req.n_suspects} suspects; you wrote {len(truth.suspects)}.")
        hard += [f'Required element "{e}" does not appear in the case. Use its actual words.'
                 for e in solver.missing_elements(truth, req.required_elements)]
        soft = [] if hard else solver.design_problems(truth)
        ok = not hard and not soft
        ctx.iterations.append(Iteration(stage="architect", number=n, ok=ok, seconds=time.time() - start,
                                        summary="OK" if ok else "\n".join(hard + soft)))
        if not hard:
            usable = (truth, soft)
        if ok:
            ctx.emit("Checker", "the case's truth is consistent", stage="architect")
            break
        ctx.emit("Checker", f"sent the case back: {len(hard)} hard and {len(soft)} design problem(s)", stage="architect")
        draft, problems, host_notes = truth, hard + soft, ""  # host notes were applied on the first pass

    if usable is None:
        raise GenerationError("The Case Architect could not produce a consistent case. Try a simpler theme.")
    ctx.truth, ctx.warnings = usable
    return ctx.truth


# --------------------------------------------------------------------------------------------
# Stage B: the clues, with the solver in the loop
# --------------------------------------------------------------------------------------------


def _badness(report: SolverReport) -> tuple:
    """Lower is better. Used to keep the best draft if we run out of revisions."""
    errors = len(report.parse_errors) + len(report.contradicted_clues)
    killer_ok = report.true_killer in report.possible_killers
    return (errors, 0 if killer_ok else 1, len(report.possible_killers))


def renumber(clues: list[Clue]) -> list[Clue]:
    return [c.model_copy(update={"id": f"C{i}"}) for i, c in enumerate(clues, 1)]


async def write_clues(ctx: CaseContext, extra_feedback: str = "") -> list[Clue]:
    """Clue Writer drafts, the solver checks, the report goes back, up to MAX_REVISIONS drafts.

    With extra_feedback (e.g. from the Detective or the host), the current clues are revised
    instead of written from scratch.
    """
    if ctx.truth is None:
        raise GenerationError("write_clues needs a ground truth first")
    writer = make_clue_writer()
    req = ctx.request
    previous, report = (ctx.clues, ctx.report) if extra_feedback else (None, None)
    best: tuple[list[Clue], SolverReport] | None = None
    done = sum(1 for it in ctx.iterations if it.stage == "clues")

    for n in range(done + 1, done + config.MAX_REVISIONS + 1):
        verb = "writing" if previous is None else "revising"
        ctx.emit("Clue Writer", f"{verb} clues (draft {n})", stage="clues", iteration=n)
        start = time.time()
        text = clue_writer_input(ctx.truth, req.difficulty, previous, report, extra_feedback)
        try:
            clues = renumber((await run_agent(ctx, writer, text)).clues)
        except RETRYABLE as e:
            ctx.iterations.append(Iteration(stage="clues", number=n, ok=False, seconds=time.time() - start,
                                            summary=f"unusable output ({type(e).__name__})"))
            continue

        report = solver.check_case(ctx.truth, clues, req.required_elements)
        ctx.iterations.append(Iteration(stage="clues", number=n, ok=report.valid, summary=report.summary(),
                                        possible_killers=report.possible_killers, n_clues=len(clues),
                                        seconds=time.time() - start))
        if best is None or _badness(report) < _badness(best[1]):
            best = (clues, report)
        if report.valid:
            ctx.emit("Solver", f"draft {n} is valid: exactly one suspect fits", stage="clues", iteration=n)
            break
        ctx.emit("Solver", f"draft {n} rejected: {len(report.possible_killers)} possible killer(s), "
                           f"{len(report.contradicted_clues)} false clue(s), {len(report.parse_errors)} unreadable",
                 stage="clues", iteration=n)
        previous, extra_feedback = clues, ""  # extra feedback was applied in the first revision

    if best is None:
        raise GenerationError("The Clue Writer did not produce any usable clues.")
    ctx.clues, ctx.report = best
    return ctx.clues


# --------------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------------


async def generate(request: CaseRequest, on_event: Callable[[dict], None] | None = None) -> CaseContext:
    """Generate one case end to end. Never raises: failures end up in ctx.status / ctx.error."""
    ctx = CaseContext(request=request, on_event=on_event, status="running")
    try:
        await design_case(ctx)
        await write_clues(ctx)
        ctx.status = "ready" if ctx.report and ctx.report.valid else "failed"
        if ctx.status == "failed":
            ctx.error = "Ran out of revisions before the clues pinned down exactly one killer."
    except GenerationError as e:
        ctx.status, ctx.error = "failed", str(e)
    except Exception as e:  # network, auth, quota: report it rather than crash the caller
        ctx.status, ctx.error = "failed", f"{type(e).__name__}: {e}"
    ctx.emit("Pipeline", f"done: {ctx.status}" + (f" ({ctx.error})" if ctx.error else ""))
    return ctx
