"""The Case Architect: theme + required elements -> the hidden ground truth."""

from agents import Agent

from app import config, llm, prompts
from app.context import CaseContext, CaseRequest
from app.schemas import GroundTruth


def make_architect(model_name: str = config.MODEL_GENERATOR) -> Agent[CaseContext]:
    return Agent[CaseContext](
        name="Case Architect",
        instructions=prompts.load("case_architect"),
        model=llm.model(model_name),
        model_settings=llm.settings(model_name),
        output_type=GroundTruth,  # structured output: the SDK validates the JSON into a GroundTruth
    )


def architect_input(req: CaseRequest, previous: GroundTruth | None = None,
                    problems: list[str] | None = None, host_notes: str = "") -> str:
    """The user message for one Architect run: the request, plus a previous draft to fix if any."""
    elements = "\n".join(f"- {e}" for e in req.required_elements) or "- (none)"
    text = (
        f"Theme: {req.theme}\n"
        f"Required elements (use every one, and record each in element_usage):\n{elements}\n"
        f"Number of suspects: exactly {req.n_suspects}\n"
        f"Difficulty: {req.difficulty}\n"
    )
    if previous is not None:
        text += f"\nHere is your previous draft:\n{previous.model_dump_json(indent=1)}\n"
        if problems:
            text += "\nA checker found these problems. Fix ALL of them and return the whole corrected case:\n"
            text += "\n".join(f"- {p}" for p in problems) + "\n"
        if host_notes:
            text += f"\nThe host asked for these changes (keep everything else the same):\n{host_notes}\n"
    return text
