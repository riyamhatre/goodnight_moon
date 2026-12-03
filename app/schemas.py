"""Pydantic schemas shared by the agents, the solver, the web app and the evals.

Two layers, kept strictly apart:
  * TRUTH: `GroundTruth`, written by the Case Architect. Only the host, the Clue Writer and the
    solver ever see it.
  * STORYTELLING: `Clue.prose`, what players read. Each clue also carries `Clue.fact`, a formal
    statement in the small DSL in `app/dsl.py`, which is what the solver reasons about.

These models double as the agents' structured-output types (`output_type=` in the Agents SDK), so
every Field description below is also an instruction the model reads.
"""

from typing import Literal

from pydantic import BaseModel, Field

VICTIM_NAME = "Moon"
Difficulty = Literal["easy", "medium", "hard"]


# --------------------------------------------------------------------------------------------
# Ground truth (Case Architect output)
# --------------------------------------------------------------------------------------------


class Victim(BaseModel):
    name: str = Field(description='Always exactly "Moon".')
    role: str = Field(description="Who Moon is in this setting, e.g. 'the lodge's ski instructor'.")
    backstory: str = Field(description="Two or three cozy sentences about Moon.")


class Suspect(BaseModel):
    name: str = Field(description="Unique name within the case.")
    description: str = Field(description="One sentence: who they are.")
    motive: str = Field(description="One sentence: why they might have wanted Moon gone.")


class Weapon(BaseModel):
    name: str = Field(description="Short unique name, e.g. 'frozen baguette'. Cartoonish, never gory.")
    description: str = Field(description="One sentence about the object and where it is kept.")


class Whereabouts(BaseModel):
    """Where one suspect was during one time slot."""

    person: str = Field(description="A suspect's name, spelled exactly as in suspects.")
    time: str = Field(description="One of time_slots, spelled exactly.")
    location: str = Field(description="One of locations, spelled exactly.")


class WeaponAccess(BaseModel):
    weapon: str = Field(description="One of weapons, spelled exactly.")
    people: list[str] = Field(description="Every suspect who could get to this weapon. Everyone else could not.")


class ElementUsage(BaseModel):
    element: str = Field(description="One required element, copied exactly from the host's list.")
    used_as: str = Field(description="Where and how it appears, e.g. 'suspect: Aunt Rosa' or 'weapon: a cello string'.")


class GroundTruth(BaseModel):
    title: str = Field(description="A playful case title.")
    theme: str = Field(description="The host's theme, restated.")
    setting: str = Field(description="One or two sentences: where and when.")
    intro: str = Field(description="A short cozy opening for players. Must not hint at the killer.")
    victim: Victim
    suspects: list[Suspect] = Field(description="4 to 6 suspects. Moon is not a suspect.")
    locations: list[str] = Field(description="4 to 6 short location names.")
    time_slots: list[str] = Field(description="2 or 3 time slots in order, e.g. ['9pm', '10pm', '11pm'].")
    weapons: list[Weapon] = Field(description="3 to 5 possible weapons or methods.")
    killer: str = Field(description="The guilty suspect's name.")
    weapon: str = Field(description="The weapon actually used: one of weapons.")
    crime_location: str = Field(description="Where Moon was found: one of locations.")
    crime_time: str = Field(description="When it happened: one of time_slots.")
    timeline: list[Whereabouts] = Field(description="Exactly one entry per (suspect, time slot) pair.")
    weapon_access: list[WeaponAccess] = Field(description="One entry per weapon.")
    element_usage: list[ElementUsage] = Field(description="One entry per required element.")
    solution: str = Field(description="Three or four sentences for the reveal: how and why it happened.")

    # Convenience lookups used by the solver and the UI ------------------------------------

    @property
    def suspect_names(self) -> list[str]:
        return [s.name for s in self.suspects]

    @property
    def weapon_names(self) -> list[str]:
        return [w.name for w in self.weapons]

    def location_of(self, person: str, time: str) -> str | None:
        for w in self.timeline:
            if same(w.person, person) and same(w.time, time):
                return w.location
        return None

    def has_access(self, person: str, weapon: str) -> bool:
        for wa in self.weapon_access:
            if same(wa.weapon, weapon):
                return any(same(p, person) for p in wa.people)
        return False


def same(a: str, b: str) -> bool:
    """Names are matched case- and whitespace-insensitively everywhere."""
    return norm(a) == norm(b)


def norm(s: str) -> str:
    return " ".join(s.lower().split())


# --------------------------------------------------------------------------------------------
# Clues (Clue Writer output)
# --------------------------------------------------------------------------------------------


class Clue(BaseModel):
    id: str = Field(description="Short unique id: C1, C2, ...")
    prose: str = Field(description="What players read: one or two sentences in the story's voice.")
    fact: str = Field(
        description='The same information as ONE formal fact in the clue DSL, e.g. at("Aunt Rosa", "Wine Cellar", "10pm").'
    )
    red_herring: bool = Field(default=False, description="True if this clue is true but meant to mislead.")


class ClueSet(BaseModel):
    clues: list[Clue]


# --------------------------------------------------------------------------------------------
# Solver report (pure Python, no LLM)
# --------------------------------------------------------------------------------------------


class ClueProblem(BaseModel):
    clue_id: str
    problem: str


class Elimination(BaseModel):
    """Why a suspect can't be the killer: a minimal set of clues that together rule them out."""

    suspect: str
    clue_ids: list[str]


class SolverReport(BaseModel):
    valid: bool
    true_killer: str
    possible_killers: list[str] = Field(description="Suspects still consistent with all clues.")
    parse_errors: list[ClueProblem] = Field(default_factory=list)
    contradicted_clues: list[ClueProblem] = Field(default_factory=list, description="Clues false in the ground truth.")
    missing_elements: list[str] = Field(default_factory=list)
    ground_truth_problems: list[str] = Field(default_factory=list)
    eliminations: list[Elimination] = Field(default_factory=list)

    def summary(self) -> str:
        """Plain-text feedback, suitable for sending back to the Clue Writer."""
        if self.valid:
            return f"VALID: only {self.true_killer} is consistent with the clues."
        lines = ["NOT VALID."]
        for p in self.ground_truth_problems:
            lines.append(f"- Ground truth problem: {p}")
        for e in self.missing_elements:
            lines.append(f"- Required element missing: {e}")
        for p in self.parse_errors:
            lines.append(f"- {p.clue_id}: fact can't be parsed: {p.problem}")
        for p in self.contradicted_clues:
            lines.append(f"- {p.clue_id}: contradicts the ground truth: {p.problem}")
        others = [s for s in self.possible_killers if not same(s, self.true_killer)]
        if others:
            lines.append(f"- Still possible killers besides {self.true_killer}: {', '.join(others)}. "
                         "Add or tighten clues that rule them out.")
        if not any(same(s, self.true_killer) for s in self.possible_killers) and not self.contradicted_clues:
            lines.append(f"- The true killer {self.true_killer} is ruled out by the clues.")
        return "\n".join(lines)
