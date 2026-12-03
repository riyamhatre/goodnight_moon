"""The Clue Writer: ground truth -> clues (prose + formal fact), with the solver as a tool."""

from agents import Agent, RunContextWrapper, function_tool
from pydantic import BaseModel

from app import config, llm, prompts, solver
from app.context import CaseContext
from app.schemas import Clue, ClueSet, GroundTruth, SolverReport


class DraftFact(BaseModel):
    id: str
    fact: str


@function_tool
def check_clues(ctx: RunContextWrapper[CaseContext], clues: list[DraftFact]) -> str:
    """Run the real solver on a draft. Pass every clue's id and fact. Returns whether exactly one
    killer is left, which facts are false or unparseable, and which suspects are still possible."""
    case = ctx.context  # our CaseContext: the tool reads the truth from shared state
    case.tool_calls += 1
    draft = [Clue(id=c.id, prose="", fact=c.fact) for c in clues]
    report = solver.check_case(case.truth, draft, case.request.required_elements)
    case.emit("Solver tool", f"Clue Writer tested a draft: {'valid' if report.valid else 'not valid yet'} "
                             f"({len(report.possible_killers)} possible killers)")
    return feedback(case.truth, report)


def make_clue_writer(model_name: str = config.MODEL_GENERATOR, use_tool: bool | None = None) -> Agent[CaseContext]:
    use_tool = config.CLUE_WRITER_TOOL if use_tool is None else use_tool
    instructions = prompts.load("clue_writer")
    if not use_tool:  # drop the paragraph about the tool when it isn't offered
        instructions = instructions.split("## Checking your work")[0]
    return Agent[CaseContext](
        name="Clue Writer",
        instructions=instructions,
        model=llm.model(model_name),
        model_settings=llm.settings(model_name),
        tools=[check_clues] if use_tool else [],
        output_type=ClueSet,
    )


# --- Building the Clue Writer's input --------------------------------------------------------


def brief(truth: GroundTruth) -> str:
    """The truth, laid out for the Clue Writer: public names, then the secret answer."""
    lines = [
        f"Title: {truth.title}",
        f"Setting: {truth.setting}",
        f"Victim: Moon, {truth.victim.role}",
        "Suspects: " + "; ".join(f'"{s.name}" ({s.description} Motive: {s.motive})' for s in truth.suspects),
        "Locations: " + ", ".join(f'"{l}"' for l in truth.locations),
        "Time slots: " + ", ".join(f'"{t}"' for t in truth.time_slots),
        "Weapons: " + ", ".join(f'"{w.name}"' for w in truth.weapons),
        "",
        "SECRET TRUTH:",
        f'Killer: "{truth.killer}". Weapon: "{truth.weapon}". Crime location: "{truth.crime_location}". '
        f'Crime time: "{truth.crime_time}".',
        "Where everyone was:",
    ]
    for s in truth.suspect_names:
        row = ", ".join(f"{t}: {truth.location_of(s, t)}" for t in truth.time_slots)
        lines.append(f"  {s}: {row}")
    lines.append("Who could reach each weapon:")
    for wa in truth.weapon_access:
        lines.append(f"  {wa.weapon}: {', '.join(wa.people) or 'nobody'}")
    lines.append(f"How it happened: {truth.solution}")
    return "\n".join(lines)


def feedback(truth: GroundTruth, report: SolverReport) -> str:
    """Solver report + concrete true facts that could clear each suspect still standing."""
    text = report.summary()
    if report.eliminations:
        text += "\nAlready ruled out: " + "; ".join(
            f"{e.suspect} (by {', '.join(e.clue_ids)})" for e in report.eliminations)
    stuck = [s for s in report.possible_killers if s != truth.killer]
    if stuck:
        text += "\nTrue facts you could use to clear them (players must also be able to deduce: "
        text += ", ".join(solver.crime_facts(truth)) + "):"
        for s in stuck:
            text += f"\n  {s}: " + " | ".join(solver.hint_facts(truth, s))
    return text


def clue_writer_input(truth: GroundTruth, difficulty: str, previous: list[Clue] | None = None,
                      report: SolverReport | None = None, extra_feedback: str = "") -> str:
    d = config.DIFFICULTY[difficulty]
    text = (
        f"{brief(truth)}\n\n"
        f"Difficulty: {difficulty}. Write {d['clues'][0]} to {d['clues'][1]} clues, including "
        f"{d['red_herrings'][0]} red herring(s). Style: {d['style']}\n"
    )
    if previous:
        text += "\nYour previous draft:\n" + "\n".join(
            f"{c.id}: {c.fact}  |  {c.prose}" + ("  [red herring]" if c.red_herring else "") for c in previous)
        if report is not None:
            text += f"\n\nThe solver's report on it:\n{feedback(truth, report)}"
        if extra_feedback:
            text += f"\n\nMore feedback:\n{extra_feedback}"
        text += "\n\nReturn the FULL corrected clue list."
    return text
