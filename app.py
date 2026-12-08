import asyncio
import json
import os
import random
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from agents import (
    Agent,
    GuardrailFunctionOutput,
    ItemHelpers,
    ModelSettings,
    OutputGuardrailTripwireTriggered,
    RunContextWrapper,
    Runner,
    output_guardrail,
    set_tracing_disabled,
)
from agents.extensions.models.litellm_model import LitellmModel
from agents.items import ReasoningItem
from dotenv import load_dotenv
from litellm.exceptions import InternalServerError, RateLimitError, ServiceUnavailableError
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from openai.types.shared import Reasoning
from pydantic import BaseModel, Field

import mystery
from context_panel import AgentContexts, PanelHooks, add_context_panel
from mystery import Blueprint, Clue, ClueSet, Reading

# Optional local settings come from a .env file next to this one.
load_dotenv(Path(__file__).parent / ".env")

# Traces upload to OpenAI by default, which needs an OpenAI key. We're on Gemini.
set_tracing_disabled(True)

# --- Models and prices ---

# LiteLLM routes the call to Gemini. api_key is unused: Vertex AI uses your gcloud credentials.
MAIN_MODEL = os.environ.get("MAIN_MODEL", "vertex_ai/gemini-3.5-flash")
# The Clue Reader and the Gut Check run on a different, smaller model, so they don't share the
# Clue Writer's blind spots: a clue the smaller model can't read reliably is too vague for guests.
SECOND_MODEL = os.environ.get("SECOND_MODEL", "vertex_ai/gemini-3.5-flash-lite")
# The detectives measure difficulty, so they should find hard cases hard. Gemini Flash solves every
# case, even at low effort; the smaller model, at three efforts, tells the levels apart.
DETECTIVE_MODEL = os.environ.get("DETECTIVE_MODEL", SECOND_MODEL)
# One model call may take this long. The whole run has its own budget, below.
SETTINGS = ModelSettings(extra_args={"vertex_location": "global", "timeout": 60, "num_retries": 1})

# USD per 1M tokens: (input, output). Vertex AI standard global prices, December 2026; output
# includes reasoning. Override with PRICE_<MODEL>_IN / _OUT if they change.
PRICES = {
    "vertex_ai/gemini-3.5-flash": (1.50, 9.00),
    "vertex_ai/gemini-3.5-flash-lite": (0.30, 2.50),
}


def price(model: str) -> tuple[float, float]:
    key = model.split("/")[-1].upper().replace("-", "_").replace(".", "_")
    default = PRICES.get(model, (0.0, 0.0))
    return (
        float(os.environ.get(f"PRICE_{key}_IN", default[0])),
        float(os.environ.get(f"PRICE_{key}_OUT", default[1])),
    )


# --- The time budget: graders wait at most 5 minutes ---

BUDGET = 240  # seconds for a whole run, from the host's click to the preview
CALL_LIMIT = 75  # one agent run, at most
DETECTIVE_LIMIT = 70  # the detectives run in parallel, so this is roughly what they take together
DETECTIVE_RESERVE = 80  # stop writing clues when less than this is left: the detectives need it
PLAN_SECONDS = 30  # hard: the most the code may spend picking the facts
POLISH_MIN = 110  # only retry clues for stuck detectives if this much time is left

MAX_CASE_TRIES = 3  # Case Architect: tries at a consistent case, including one gut-check fix
MAX_ROUNDS = 3  # Clue Writer: tries to pass the checker and the reader, before the safety net
EFFORTS = ["low", "medium", "high"]  # one detective per reasoning effort
ATTEMPTS = 2  # k: each detective works the case this many times, independently
AT_ONCE = 3  # detectives working at the same moment: six at once trips Gemini's rate limit
OBVIOUS = 40  # the Gut Check flags a killer it gives at least this % and ranks first
DIFFICULTIES = ("easy", "medium", "hard")
DEFAULT_THEME = "Valentine's Day at a snowed-in ski lodge"


class OutOfTime(Exception):
    pass


@dataclass
class Game:
    """One run's state, shared by every agent in it. The models never see it."""

    hooks: PanelHooks
    theme: str
    elements: list[str]
    difficulty: str
    started: float = field(default_factory=time.monotonic)
    blueprint: Blueprint | None = None
    gut: dict = field(default_factory=dict)  # the Gut Check's odds, and whether it forced a fix
    clues: list[Clue] = field(default_factory=list)
    auto_clues: list[int] = field(default_factory=list)  # clues the safety net added, or left in plain words
    planned: bool = False  # hard: code picked the facts, and the Clue Writer only worded them
    rounds: list[dict] = field(default_factory=list)  # what the checker and the reader said each round
    writer_history: list = field(default_factory=list)  # the Clue Writer's conversation, for a retry
    detectives: list[dict] = field(default_factory=list)
    measured: str = ""  # difficulty, measured from the detectives
    polished: str = ""  # what happened when the detectives were stuck, if they were
    usage: dict[str, dict] = field(default_factory=dict)  # tokens and cost per agent
    timings: list[tuple[str, float]] = field(default_factory=list)  # seconds per stage
    guest_id: str = ""  # set when the host approves: the only id guests ever see

    @property
    def killer(self) -> str:
        return self.blueprint.truth.killer

    @property
    def murder_hour(self) -> str:
        return self.blueprint.truth.murder_hour

    def remaining(self) -> float:
        return BUDGET - (time.monotonic() - self.started)

    def stage(self, name: str, since: float) -> None:
        self.timings.append((name, round(time.monotonic() - since, 1)))


class GameHooks(PanelHooks):
    """The context panel's hooks, but an agent's finish line doesn't print its output, which could
    name the killer. The activity list stays spoiler-free."""

    async def on_agent_end(self, context, agent, output):
        self.activity(agent.name, "finished")


# Gemini says "busy" (429 rate limit, 503) when many calls land at once, e.g. the six detectives.
# Wait and try again, a little longer each time, while the run's budget allows.
BUSY = (RateLimitError, ServiceUnavailableError, InternalServerError)
BUSY_WAITS = (3, 6, 12, 20)


async def run_agent(game: Game, agent: Agent, prompt, model: str, limit: float = CALL_LIMIT):
    """Run one agent inside the time budget, count its tokens, and retry when Gemini is busy."""
    for wait in BUSY_WAITS + (None,):
        try:
            return await _run_once(game, agent, prompt, model, limit)
        except BUSY as e:
            wait = wait and wait * random.uniform(0.8, 1.3)  # jitter: parallel callers don't retry in lockstep
            if wait is None or game.remaining() < wait + 15:
                raise OutOfTime(f"Gemini stayed busy for {agent.name} ({type(e).__name__})") from e
            game.hooks.activity(agent.name, f"Gemini is busy, trying again in {wait:.0f}s")
            await asyncio.sleep(wait)


async def _run_once(game: Game, agent: Agent, prompt, model: str, limit: float):
    timeout = min(limit, game.remaining())
    if timeout < 5:
        raise OutOfTime(f"no time left for {agent.name}")
    try:
        result = await asyncio.wait_for(
            Runner.run(agent, prompt, context=game, hooks=game.hooks, max_turns=3), timeout=timeout
        )
    except asyncio.TimeoutError:
        raise OutOfTime(f"{agent.name} took longer than {timeout:.0f}s")
    except OutputGuardrailTripwireTriggered as e:
        if e.run_data:  # a rejected answer still cost tokens
            count(game, agent.name.split(" #")[0], model, e.run_data)
        raise
    count(game, agent.name.split(" #")[0], model, result)
    return result


def count(game: Game, role: str, model: str, result) -> None:
    """Add one run's token usage, and its cost, to the agent's row."""
    u = getattr(getattr(result, "context_wrapper", None), "usage", None)
    if u is None:
        return
    row = game.usage.setdefault(role, {"model": model, "requests": 0, "input": 0, "output": 0, "reasoning": 0, "cost": 0.0})
    details = getattr(u, "output_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", 0) or 0
    row["requests"] += getattr(u, "requests", 0) or 0
    row["input"] += getattr(u, "input_tokens", 0) or 0
    row["output"] += getattr(u, "output_tokens", 0) or 0
    row["reasoning"] += reasoning
    p_in, p_out = price(model)
    row["cost"] = (row["input"] * p_in + row["output"] * p_out) / 1_000_000


# --- 1. The Case Architect: the story and the truth ---


@output_guardrail(name="Follows the rules")
async def follows_the_rules(ctx: RunContextWrapper[Game], agent: Agent, bp: Blueprint) -> GuardrailFunctionOutput:
    """Output guardrail: the Architect's truth must follow the game's rules and include every
    must-include element. Plain code, no model. A tripped wire sends the problems back."""
    problems = mystery.check_blueprint(bp, ctx.context.elements, ctx.context.difficulty)
    return GuardrailFunctionOutput(output_info=problems, tripwire_triggered=bool(problems))

def architect_instructions(ctx: RunContextWrapper[Game], agent: Agent) -> str:
    """Dynamic instructions: the number of suspects and rooms, the map and the liar depend on the
    difficulty the host picked."""
    difficulty = ctx.context.difficulty
    level = mystery.LEVELS[difficulty]
    n, p = level["suspects"], level["places"]
    lo, hi = level["doors"]
    doors = f"exactly {lo}" if lo == hi else f"{lo} to {hi}"
    liar = (
        """

This is a hard case, so one suspect is a liar: everything they say to the guests will be false.
Name them in liar. It can be the killer, or an innocent lying to hide their secret (that's more
devious). Everyone else tells the truth."""
        if level["liar"]
        else "\n\nLeave liar empty: on this level nobody lies."
    )
    return f"""\
You design a murder mystery for a party host to play with friends. You write the case the guests
see, and the truth only the host sees.

The victim is always a person named Moon (a first name, last name or nickname, e.g. "Luna
Moon", "Moon Castellane", "old Mr. Moon"): the game is called Goodnight Moon. No suspect is named
Moon.

The case: exactly {n} suspects, exactly {p} places and {mystery.HOURS} consecutive hours. Give
suspects names that are easy to tell apart. Every suspect gets a believable motive and a secret:
something embarrassing they're hiding that isn't the murder. Atmospheric and a little eerie, but
no gore.

The map: list the doors, the pairs of places joined directly ({doors} doors). Every place must be
reachable, but not every pair joined: the map is a clue, because a suspect can only stay put or
go through one door each hour. Shape it to the setting (a corridor of rooms in a line, a ring
around a courtyard, a hub with rooms off it). Design the map before the timeline.

The rules the guests are told, which your truth must follow:
- Each hour, every suspect was in exactly one place; two suspects can share a place.
- Between one hour and the next, a suspect stays put or moves through one door. Check every step
  of every timeline against your doors.
- The murder happened in the crime room during one of the hours, and at that hour the killer was
  the only suspect in the crime room.
- The weapon came from the weapon source, a different place, so the killer was there at some
  earlier hour. So the murder is never in the first hour.

Make it a real puzzle: the innocent should visit the crime room and the weapon source at other
hours, and pass through the same doors as the killer, so being somewhere once isn't proof. Don't
make the killer the suspect with the most obvious motive: give at least two others motives that
are just as strong.{liar}

The host may name things the case must include. Use each one somewhere in the case: a suspect, a
place, the weapon, or the story. If one is a twin, the twin is a character like any other: never
use mistaken identity."""


architect = Agent(
    name="Case Architect",
    instructions=architect_instructions,
    model=LitellmModel(model=MAIN_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=Blueprint,
    output_guardrails=[follows_the_rules],
)


# --- 2. The Gut Check: would guests guess the killer from the story alone? ---


class Odds(BaseModel):
    suspect: str
    percent: int = Field(description="0 to 100. All of them add up to 100.")


class Hunch(BaseModel):
    odds: list[Odds] = Field(description="One entry per suspect.")
    reason: str = Field(description="One sentence: what points you to your top pick.")


gut_check = Agent(
    name="Gut Check",
    instructions="""\
You're a guest at a murder mystery party who has only heard the setup: no clues yet. Based on the
story, the descriptions and the motives alone, how likely is each suspect to be the killer? Answer
like a typical guest would, going on who seems most suspicious.""",
    model=LitellmModel(model=SECOND_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=Hunch,
)


# --- 3. The Clue Writer: the generator. The checker and the Clue Reader are its critics. ---

clue_writer = Agent(
    name="Clue Writer",
    instructions=f"""\
You write the clues for a murder mystery. You know the truth; the guests only get your clues, the
map and the case's rules. Your job is to give them as little as possible that still lets a careful
guest work out exactly one answer: each fact should unlock others that you never state.

Each clue states one fact, in one of these kinds. Fill in only the fields the kind uses, spelled
exactly as in the case, and leave the rest empty:
- at (suspect, place, hour): the suspect was at the place during that hour.
- not_at (suspect, place, hour): the suspect was not at the place during that hour.
- at_either (suspect, place, place2, hour): the suspect was at one of the two places.
- together (suspect, suspect2, hour): the two were in the same place during that hour.
- apart (suspect, suspect2, hour): the two were in different places during that hour.
- alone (suspect, hour): no other suspect was where this suspect was during that hour.
- empty (place, hour): no suspect was at the place during that hour.
- stayed (suspect, hour, hour2): the suspect was in the same place at both hours.
- moved (suspect, hour, hour2): the suspect was in different places at the two hours.
- visited (suspect, place): the suspect was at the place during at least one hour.
- never_at (suspect, place): the suspect was never at the place, at any hour.
- murder_not_at (hour): the murder didn't happen during that hour.
- murder_before (hour) / murder_after (hour): the murder happened before or after that hour.

speaker: a clue is either evidence and witnesses who aren't suspects (speaker empty, always true),
or a suspect's own statement (speaker = that suspect: "Bo swears he never left the cellar"). The
text must make clear who is speaking. Murder-time clues are always evidence.

text is what the guests read: one or two sentences in the story's voice. Prefer clues guests must
think about: "Rosa's boots were bone dry when she came in from the storm at ten" rather than "Rosa
was inside at ten". But a careful reader must reach exactly your fact and nothing more. A second
reader, who sees only the text, will check that.

Make the guests deduce. Good clues lean on each other and on the map:
- The map: a suspect seen in the Cellar at 9 and the Attic at 11, with only the Hall between
  them, was in the Hall at 10. Nobody says so: the guests work it out.
- The weapon rule: a suspect who never visited the weapon source before the murder can't be the
  killer. That makes never_at, visited and stayed powerful.
- Chains: "Ada and Bo were together at 10" plus "Bo never left the library" places Ada.

Rules a checker enforces:
- Every clue is true, except the liar's statements (hard only), which are all false.
- No clue says outright where the killer was at the murder hour.
- The number of clues, red herrings and clues of kind at stays within the difficulty's limits
  (you'll be told), and on medium and hard there are no murder-time clues.
- Together, the clues and the map rule out every (killer, murder hour) pair but the true one.
- No clue decides the case on its own; on hard, no two do either.
- After checking, clues the case doesn't need are dropped, so don't pad.

Red herrings: a red herring is a true clue that makes an innocent suspect look guilty. It puts them
in the crime room or the weapon source at some hour (kind at, visited or at_either), so guests
suspect them, but it proves nothing. Mark it herring=true. Never about the killer, never said by
the liar. Write it like any other clue: the text must not hint that it's a red herring.

The liar (hard only): you'll be told who it is. Give them at least {mystery.LIAR_STATEMENTS} statements,
each one false, and give at least {mystery.SPEAKERS} suspects statements in all, so the liar doesn't stand
out. Their lies must be catchable: include evidence (no speaker) that contradicts at least one of
them, so a careful guest can work out who's lying and then ignore everything they said. Lies
should sound as confident as the truth.""",
    model=LitellmModel(model=MAIN_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=ClueSet,
)


# --- 3b. Hard: code picks the facts (mystery.plan), and the Clue Writer only words them ---


class Wording(BaseModel):
    texts: list[str] = Field(description="One clue text per fact, in the same order as the facts.")


clue_wordsmith = Agent(
    name="Clue Writer",
    instructions="""\
You write the clues for a murder mystery. The facts are already chosen: your job is the words. You
get the story and a numbered list of facts. Write one clue per fact, in the same order.

- Say exactly that fact: nothing more, nothing less. No extra places, hours or people, and leave
  nothing out. A second reader, who sees only your text, must get back the same fact.
- Write in the story's voice: one or two sentences, with a source that fits the setting (a witness
  who isn't a suspect, a footprint, a receipt, a ruined pair of shoes, snow on someone's coat).
  Prefer clues guests must think about over flat statements, as long as the fact stays certain.
- A fact marked "statement by X" is X's own claim: write it as X saying it ("Bo swears he never
  left the cellar"), so it's clear who is speaking. Facts marked "evidence" are not anyone's claim.
- Some statements are lies. Never hint which, and never say or hint whether a fact is true, false
  or important. Never hint at who the killer is.
- Spell every name, place and hour exactly as given.""",
    model=LitellmModel(model=MAIN_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=Wording,
)


# --- 4. The Clue Reader: sees only the prose, and says what fact each clue states ---

reader = Agent(
    name="Clue Reader",
    instructions="""\
You check a murder mystery's clues for clarity. For each clue, say which single fact it states,
using the kinds and fields in the list you're given. Use only what the text says, or what a careful
reader would certainly infer from it. Be strict: if a clue could reasonably mean two different
things, or states nothing for certain, use kind 'unclear'. Spell names, places and hours exactly
as given.

If the clue is a suspect's own claim ("Bo swears he never left the cellar"), put that suspect in
speaker and the fact they claim in the fields. If it's evidence or a witness who isn't a suspect,
leave speaker empty.""",
    model=LitellmModel(model=SECOND_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=Reading,
)


# --- 5. The detectives: the same agent at three reasoning efforts ---


class Accusation(BaseModel):
    culprit: str = Field(description="The killer's full name, exactly as in the suspect list.")
    hour: str = Field(description="The murder hour, exactly as in the case.")
    reasoning: str = Field(description="How you got there, in at most four sentences.")
    key_clue: int = Field(description="The number of the clue that cracked it.")


detective = Agent(
    name="Detective",
    instructions="""\
You're a detective. Solve the case using only the case file's rules, map and clues: motives are not
evidence. Work out who did it and when, by elimination. Use the map: a suspect can only stay put
or go through one door each hour. If the rules say someone is lying, work out who first: their
statements are all false. Spell the name and hour exactly as the case file does.""",
    model=LitellmModel(model=DETECTIVE_MODEL, api_key="unused"),
    model_settings=SETTINGS,
    output_type=Accusation,
)


# --- Prompts ---


def case_file(bp: Blueprint, clues: list[Clue], difficulty: str) -> str:
    """Everything the guests and the detectives get. No secrets."""
    case = bp.case
    suspects = "\n".join(f"- {s.name}: {s.description} Motive: {s.motive}" for s in case.suspects)
    numbered = "\n".join(f"{n}. {c.text}" for n, c in enumerate(clues, 1))
    return f"""\
# {case.title}
{case.setting}

{case.intro}

The victim: {case.victim}
Found in the {case.crime_room}: {case.method}. It happened at {", ".join(case.hours[:-1])} or {case.hours[-1]}.

## Rules
{mystery.rules(case, difficulty)}

## Suspects
{suspects}

## Places
{", ".join(case.places)}

## Map (doors)
{chr(10).join(f"- {d.place} <-> {d.place2}" for d in case.doors)}

## Clues
{numbered}"""


def story_only(bp: Blueprint) -> str:
    """What a guest knows before the clues: for the Gut Check."""
    case = bp.case
    suspects = "\n".join(f"- {s.name}: {s.description} Motive: {s.motive}" for s in case.suspects)
    return f"# {case.title}\n{case.setting}\n\n{case.intro}\n\nThe victim: {case.victim}, {case.method}.\n\n## Suspects\n{suspects}"


def reader_prompt(bp: Blueprint, clues: list[Clue]) -> str:
    case = bp.case
    kinds = "\n".join(f"- {k} ({', '.join(f)})" for k, f in mystery.FIELDS.items())
    numbered = "\n".join(f"{n}. {c.text}" for n, c in enumerate(clues, 1))
    return (
        "Fill speaker only for a suspect's own claim.\n"
        f"Suspects: {', '.join(s.name for s in case.suspects)}\nPlaces: {', '.join(case.places)}\n"
        f"Hours: {', '.join(case.hours)}\n\nFact kinds (fields):\n{kinds}\n\nClues:\n{numbered}"
    )


# --- The pipeline ---


async def design_case(game: Game, previous: Blueprint | None, notes: str) -> Blueprint:
    """The Case Architect writes the case and the truth. Code checks the truth follows the rules;
    the Gut Check checks the killer isn't obvious from the story. One gut-check fix at most."""
    since = time.monotonic()
    prompt = f"Theme: {game.theme}\nMust include: {', '.join(game.elements) or 'nothing in particular'}"
    if previous:
        prompt += (
            f"\n\nRevise this case. The host asked: {notes}\n"
            f"Change what the host asked for and keep the rest.\n\n{previous.model_dump_json(indent=2)}"
        )
    usable: Blueprint | None = None  # the last case that followed the rules, before a gut-check fix
    stopped = ""  # why the Architect stopped early, if it did
    fixed_once = False
    for _ in range(MAX_CASE_TRIES):
        if usable and game.remaining() < DETECTIVE_RESERVE + 60:
            break  # a usable case now beats a better one with no time left for clues
        try:
            result = await run_agent(game, architect, prompt, MAIN_MODEL, limit=60)
            history = result.to_input_list()
            problems: list[str] = []
        except OutOfTime as e:
            stopped = str(e)
            break
        except OutputGuardrailTripwireTriggered as e:  # the guardrail rejected the truth
            problems = e.guardrail_result.output.output_info
            game.hooks.activity("Guardrail", f"case rejected: {'; '.join(problems)}")
            history = (
                ItemHelpers.input_to_new_input_list(e.run_data.input) + [i.to_input_item() for i in e.run_data.new_items]
                if e.run_data
                else ItemHelpers.input_to_new_input_list(prompt)
            )
        if not problems:
            bp: Blueprint = result.final_output
            usable = bp
            # Skip the gut check if we already fixed once, or time is short: clues and detectives come first
            if fixed_once or game.remaining() < 2 * DETECTIVE_RESERVE:
                break
            problems = await gut_feeling(game, bp)
            if not problems:
                break
            fixed_once = True
        prompt = history + [
            {"role": "user", "content": "Fix these problems and send the whole case again:\n- " + "\n- ".join(problems)}
        ]
    game.stage("case", since)
    if usable is None:
        if stopped:
            raise RuntimeError(f"The Case Architect couldn't finish: {stopped}. Try again in a minute.")
        raise RuntimeError("The Case Architect couldn't write a case that follows the rules. Try again, or a simpler setting.")
    return usable


async def gut_feeling(game: Game, bp: Blueprint) -> list[str]:
    """Ask a fresh model who did it from the story alone. A problem if it's the real killer, clearly."""
    try:
        hunch: Hunch = (await run_agent(game, gut_check, story_only(bp), SECOND_MODEL, limit=30)).final_output
    except Exception as e:  # a failed gut check shouldn't sink the case
        game.hooks.activity("Gut Check", f"skipped ({type(e).__name__})")
        return []
    odds = sorted(hunch.odds, key=lambda o: -o.percent)
    game.gut = {"odds": [o.model_dump() for o in odds], "reason": hunch.reason, "flagged": False}
    if odds and odds[0].suspect.strip().lower() == game_killer(bp).lower() and odds[0].percent >= OBVIOUS:
        game.gut["flagged"] = True
        game.hooks.activity("Gut Check", f"the killer is too obvious from the story alone ({odds[0].percent}%)")
        return [
            f"A guest who read only the story would guess the killer ({odds[0].percent}%): {hunch.reason} "
            "Rebalance the descriptions and motives so at least one other suspect looks as guilty. "
            "Keep the timeline, the killer, the murder hour and everything else the same."
        ]
    game.hooks.activity("Gut Check", "no suspect stands out too much")
    return []


def game_killer(bp: Blueprint) -> str:
    return bp.truth.killer.strip()


def level_brief(difficulty: str) -> str:
    level = mystery.LEVELS[difficulty]
    lo, hi = level["clues"]
    lines = [
        f"Write {lo} to {hi} clues, including at least {level['herrings']} red herrings.",
        f"At most {level['max_at']} clue(s) of kind at, not counting red herrings"
        + (" or statements." if level["liar"] else "."),
        "No single clue may decide the case." if level["min_proof"] == 2 else "No one or two clues may decide the case: it takes chains of three or more.",
    ]
    if not level["murder_clues"]:
        lines.append("No murder-time clues: guests must work out the hour from where everyone was.")
    return " ".join(lines)


async def write_clues(game: Game) -> list[Clue]:
    """The generator/critic loop. The Clue Writer drafts. The checker proves (or disproves) that
    exactly one answer fits. The Clue Reader, on a different model and seeing only the prose, says
    what each clue means; any clue it reads differently goes back. Out of rounds or time, the
    safety net keeps the good clues and finishes the case with plain ones."""
    since = time.monotonic()
    bp = game.blueprint
    if mystery.LEVELS[game.difficulty]["plan"]:
        planned = await asyncio.to_thread(mystery.plan, bp, game.difficulty, None, 8, PLAN_SECONDS)
        if planned:
            return await word_clues(game, planned, since)
        game.hooks.activity("Checker", "couldn't plan the clues for this case: the Clue Writer works them out")
    secret = "\n".join(f"- {line}" for line in mystery.describe(bp))
    liar = f"\nThe liar: {bp.truth.liar}. Every statement they make must be false." if bp.truth.liar.strip() else ""
    prompt = (
        f"{bp.case.model_dump_json(indent=2)}\n\nRules the guests know: {mystery.rules(bp.case, game.difficulty)}\n\n"
        f"The truth (secret):\n{secret}\n"
        f"The killer: {game.killer}, at {game.murder_hour}.{liar}\n\n"
        f"Difficulty: {game.difficulty}. {level_brief(game.difficulty)}"
    )
    last: list[Clue] = []
    last_misread: set[int] = set()
    for round_ in range(1, MAX_ROUNDS + 1):
        if round_ > 1 and game.remaining() < DETECTIVE_RESERVE + 40:
            game.hooks.activity("Checker", "short on time: finishing the case with the safety net")
            break
        # The writer may think as long as the budget allows: a hard case with a liar takes a while
        limit = max(CALL_LIMIT, game.remaining() - DETECTIVE_RESERVE - 10)
        try:
            result = await run_agent(game, clue_writer, prompt, MAIN_MODEL, limit=limit)
        except OutOfTime as e:
            game.hooks.activity("Clue Writer", f"round {round_}: {e}")
            continue  # the next round checks whether there's still time
        clues = result.final_output.clues
        report = mystery.verify(bp, clues, game.difficulty)
        misread: dict[int, str] = {}
        if report["valid"]:
            misread = await read_back(game, bp, clues)
        game.rounds.append({"round": round_, "clues": len(clues), "problems": report["problems"] + list(misread.values())})
        game.writer_history = result.to_input_list()
        last, last_misread = clues, set(misread)

        if report["valid"] and not misread:
            game.hooks.activity("Checker", f"round {round_}: one answer fits, and every clue reads as intended")
            clues = trimmed(game, clues)
            game.stage("clues", since)
            return clues
        if not report["valid"]:
            game.hooks.activity(
                "Checker",
                f"round {round_}: rejected ({len(report['problems'])} problems, {len(report['still_possible'])} answers still possible)",
            )
        else:
            game.hooks.activity("Clue Reader", f"round {round_}: misread {len(misread)} clue(s), sending them back")
        prompt = game.writer_history + [{"role": "user", "content": mystery.feedback(report["problems"] + list(misread.values()))}]

    # The safety net: drop clues the reader misread, keep the true ones, add plain clues until one answer is left
    keep = [c for n, c in enumerate(last, 1) if n not in last_misread]
    clues, added = mystery.complete(bp, keep, game.difficulty)
    extra = [clues[n - 1] for n in added]
    clues = trimmed(game, clues)
    added = [n for n, c in enumerate(clues, 1) if any(c is x for x in extra)]
    game.auto_clues = added
    game.rounds.append({"round": len(game.rounds) + 1, "clues": len(clues), "problems": [], "safety_net": len(added)})
    game.hooks.activity("Checker", f"kept {len(clues) - len(added)} good clues and added {len(added)} plain ones: exactly one answer fits")
    game.stage("clues", since)
    return clues


def wording_prompt(bp: Blueprint, clues: list[Clue], numbers: list[int]) -> str:
    """The story and the facts to word. No truth: the writer doesn't need to know who did it, or
    which statements are lies, to word them."""
    case = bp.case
    suspects = "\n".join(f"- {x.name}: {x.description}" for x in case.suspects)
    facts = "\n".join(
        f"{j}. {'statement by ' + clues[n - 1].speaker if clues[n - 1].speaker else 'evidence'}: "
        f"{mystery.fact_text(case, clues[n - 1])}"
        for j, n in enumerate(numbers, 1)
    )
    return (
        f"# {case.title}\n{case.setting}\n\n{case.intro}\n\nThe victim: {case.victim}\n\n## Suspects\n{suspects}\n\n"
        f"## Places\n{', '.join(case.places)}\n\n## Hours\n{', '.join(case.hours)}\n\n"
        f"## Facts to word ({len(numbers)})\n{facts}"
    )


async def word_clues(game: Game, clues: list[Clue], since: float) -> list[Clue]:
    """Hard: the facts are proven already, so only the words can go wrong. The Clue Writer words
    them; the Clue Reader checks each one; misread ones go back. Any still misread at the end keep
    their plain wording, so the case is never wrong, only plainer."""
    bp = game.blueprint
    game.planned = True
    game.hooks.activity("Checker", f"planned {len(clues)} facts: one answer fits. The Clue Writer words them")
    todo = list(range(1, len(clues) + 1))
    prompt = wording_prompt(bp, clues, todo)
    for round_ in range(1, MAX_ROUNDS + 1):
        if game.remaining() < DETECTIVE_RESERVE + 20:
            game.hooks.activity("Checker", "short on time: keeping the plain wording for the rest")
            break
        try:
            result = await run_agent(game, clue_wordsmith, prompt, MAIN_MODEL, limit=min(CALL_LIMIT, game.remaining() - DETECTIVE_RESERVE))
        except OutOfTime as e:
            game.hooks.activity("Clue Writer", f"round {round_}: {e}")
            continue
        texts = [t.strip() for t in result.final_output.texts]
        game.writer_history = result.to_input_list()
        if len(texts) != len(todo) or not all(texts):
            problem = f"Send exactly {len(todo)} texts, one per fact, in order (you sent {len(texts)})."
            game.rounds.append({"round": round_, "clues": len(clues), "problems": [problem]})
            prompt = game.writer_history + [{"role": "user", "content": problem}]
            continue
        trial = list(clues)
        for n, text in zip(todo, texts):
            trial[n - 1] = trial[n - 1].model_copy(update={"text": text})
        misread = {n: p for n, p in (await read_back(game, bp, trial)).items() if n in todo}
        for n in todo:
            if n not in misread:
                clues[n - 1] = trial[n - 1]
        game.rounds.append({"round": round_, "clues": len(clues), "problems": list(misread.values())})
        todo = sorted(misread)
        if not todo:
            game.hooks.activity("Checker", f"round {round_}: one answer fits, and every clue reads as intended")
            break
        game.hooks.activity("Clue Reader", f"round {round_}: misread {len(todo)} clue(s), sending them back")
        prompt = game.writer_history + [{"role": "user", "content": (
            "A reader who saw only your text understood these differently:\n"
            + "\n".join(f"- {misread[n]}" for n in todo)
            + f"\n\nRewrite just these {len(todo)}, in this order, so each states exactly its fact:\n"
            + wording_prompt(bp, clues, todo).split("## Facts to word")[1]
        )}]  # fmt: skip
    game.auto_clues = todo
    if todo:
        game.hooks.activity("Checker", f"kept the plain wording for {len(todo)} clue(s): exactly one answer fits")
    game.stage("clues", since)
    return clues


def trimmed(game: Game, clues: list[Clue]) -> list[Clue]:
    """Drop the clues the case doesn't need: guests get the least that still solves it."""
    out = mystery.trim(game.blueprint, clues, game.difficulty)
    if len(out) < len(clues):
        game.hooks.activity("Checker", f"dropped {len(clues) - len(out)} clue(s) the case didn't need")
    return out


async def read_back(game: Game, bp: Blueprint, clues: list[Clue]) -> dict[int, str]:
    """The Clue Reader's verdict: {clue number: what it misread}. Empty if all clear, or if the
    reader couldn't run (the logic is already proven; the reader only checks wording)."""
    try:
        reading = (await run_agent(game, reader, reader_prompt(bp, clues), SECOND_MODEL, limit=40)).final_output
    except Exception as e:
        game.hooks.activity("Clue Reader", f"skipped ({type(e).__name__})")
        return {}
    problems = mystery.compare_reading(bp.case, clues, reading)
    out = {}
    for p in problems:
        n = int(p.split(":")[0].split()[-1]) if p.startswith("Clue ") else 0
        out[n] = p
    return out


def thoughts(result) -> str:
    """The detective's reasoning summary, if the model returned one."""
    parts = []
    for item in getattr(result, "new_items", []):
        if isinstance(item, ReasoningItem):
            for summary in getattr(item.raw_item, "summary", None) or []:
                parts.append(getattr(summary, "text", "") or "")
    return "\n".join(p for p in parts if p).strip()


async def interrogate(game: Game, effort: str, attempt: int, file: str) -> dict:
    """One detective, one independent attempt. Errors and timeouts count as wrong, not a crash."""
    agent = detective.clone(
        name=f"Detective {effort} #{attempt}",
        model_settings=SETTINGS.resolve(ModelSettings(reasoning=Reasoning(effort=effort))),  # Gemini returns its thoughts on its own
    )
    record = {"effort": effort, "attempt": attempt, "thoughts": ""}
    try:
        result = await run_agent(game, agent, file, DETECTIVE_MODEL, limit=DETECTIVE_LIMIT)
        record.update(result.final_output.model_dump())
        record["thoughts"] = thoughts(result)
    except OutOfTime:
        record.update(culprit="", hour="", reasoning="(ran out of time)", key_clue=0)
    except Exception as e:
        record.update(culprit="", hour="", reasoning=f"(failed: {type(e).__name__}: {str(e)[:200]})", key_clue=0)
    record["correct"] = (
        record["culprit"].strip().lower() == game.killer.lower() and record["hour"].strip().lower() == game.murder_hour.lower()
    )
    return record


async def investigate(game: Game) -> None:
    """Six detectives work the case: three efforts, ATTEMPTS each, AT_ONCE at a time."""
    since = time.monotonic()
    file = case_file(game.blueprint, game.clues, game.difficulty)
    game.hooks.activity("Detectives", f"{len(EFFORTS) * ATTEMPTS} detectives are working the case")
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(effort: str, attempt: int) -> dict:
        async with gate:
            return await interrogate(game, effort, attempt, file)

    # Fan out in parallel, at most AT_ONCE at a time; attempt 1 of every effort goes first
    jobs = [one(e, a) for a in range(1, ATTEMPTS + 1) for e in EFFORTS]
    by_order = await asyncio.gather(*jobs)
    game.detectives = sorted(by_order, key=lambda d: (EFFORTS.index(d["effort"]), d["attempt"]))
    _, game.measured = score(game.detectives)
    game.stage("detectives", since)


def score(detectives: list[dict]) -> tuple[list[dict], str]:
    """pass@1, pass@k and pass^k per effort, and the difficulty they add up to."""
    summary = []
    for effort in EFFORTS:
        runs = [d for d in detectives if d["effort"] == effort]
        right = sum(d["correct"] for d in runs)
        summary.append(
            {
                "effort": effort,
                "right": right,
                "k": len(runs),
                "pass@1": right / len(runs) if runs else 0.0,  # the chance one attempt is right
                "pass@k": right > 0,  # right at least once
                "pass^k": bool(runs) and right == len(runs),  # right every time
            }
        )
    by = {s["effort"]: s for s in summary}
    # How little thinking still solves it. Low effort does no reasoning at all, and with the map
    # that rarely solves anything, so it only counts when it's right every time.
    if by["low"]["pass^k"] or by["medium"]["pass^k"]:
        difficulty = "easy"  # some thought cracks it, every time
    elif by["medium"]["pass@k"] or by["high"]["pass^k"]:
        difficulty = "medium"  # some thought cracks it sometimes; real thought always does
    elif by["high"]["pass@k"]:
        difficulty = "hard"  # only the most thought cracks it, and not always
    else:
        difficulty = "unsolved"  # provably solvable, but no detective got it
    return summary, difficulty


async def polish(game: Game) -> None:
    """No detective solved it, though the logic is proven. Show the Clue Writer where they went
    wrong, take one more round, and send the detectives back in, if there's time."""
    since = time.monotonic()
    answers = "\n".join(
        f"- {d['effort']} effort: {d['culprit'] or 'no answer'} at {d['hour'] or '?'}. {d['reasoning']}" for d in game.detectives
    )
    note = (
        "Six detectives read only the prose and none solved the case. What they concluded:\n"
        f"{answers}\n\nFind the clues they misunderstood and make them clearer. Keep every fact true. "
        "Send the full set of clues."
    )
    if game.planned:  # the facts are proven: only the wording can be what tripped them up
        note += f" Same facts, same order: send all {len(game.clues)} texts."
        note = note.replace(" Keep every fact true. Send the full set of clues.", "")
    try:
        writer = clue_wordsmith if game.planned else clue_writer
        result = await run_agent(game, writer, game.writer_history + [{"role": "user", "content": note}], MAIN_MODEL)
    except OutOfTime:
        game.polished = "skipped: out of time"
        return
    if game.planned:
        texts = [t.strip() for t in result.final_output.texts]
        if len(texts) != len(game.clues) or not all(texts):
            game.polished = "tried once more, but the new wording didn't fit: kept the originals"
            game.stage("retry", since)
            return
        clues = [c.model_copy(update={"text": t}) for c, t in zip(game.clues, texts)]
    else:
        clues = result.final_output.clues
    report = mystery.verify(game.blueprint, clues, game.difficulty)
    misread = await read_back(game, game.blueprint, clues) if report["valid"] else {}
    game.rounds.append({"round": len(game.rounds) + 1, "clues": len(clues), "problems": report["problems"] + list(misread.values()), "retry": True})
    clues = trimmed(game, clues) if report["valid"] and not misread and not game.planned else clues
    if not report["valid"] or misread:
        game.polished = "tried once more, but the new clues didn't pass: kept the originals"
        game.stage("retry", since)
        return
    before, game.clues, game.auto_clues = game.measured, clues, []
    game.stage("retry", since)
    await investigate(game)
    game.polished = f"rewrote the clues the detectives misread: {before} → {game.measured}"


def story_event(bp: Blueprint) -> dict:
    """The story so far, for the page to tell while the clues are written. Only what the guests will
    see anyway: no truth, no secrets, no clues."""
    c = bp.case
    return {
        "type": "story",
        "title": c.title,
        "setting": c.setting,
        "intro": c.intro,
        "victim": c.victim,
        "method": c.method,
        "weapon": c.weapon,
        "crime_room": c.crime_room,
        "weapon_source": c.weapon_source,
        "places": c.places,
        "doors": [[d.place, d.place2] for d in c.doors],
        "suspects": [{"name": x.name, "description": x.description} for x in c.suspects],
    }


async def make_mystery(game: Game, previous: Blueprint | None = None, notes: str = "") -> None:
    # 1. The case and the truth: consistent, and the killer not obvious from the story
    game.blueprint = await design_case(game, previous, notes)
    game.hooks.emit(story_event(game.blueprint))  # the page tells the story while the clues are written
    # 2. Clues, until one answer fits and every clue reads as intended (or the safety net finishes it)
    game.clues = await write_clues(game)
    # 3. Six detectives measure how hard it is
    await investigate(game)
    # 4. Nobody solved it? One more round of clues, if there's time
    if game.measured == "unsolved":
        if not game.writer_history:
            game.polished = "skipped: the safety net wrote every clue"
        elif game.remaining() < POLISH_MIN:
            game.polished = "skipped: not enough time left"
        else:
            game.hooks.activity("Clue Writer", "no detective solved it: clarifying the clues")
            await polish(game)
    log_run(game)


def usage_summary(game: Game) -> dict:
    rows = [{"agent": role, **row} for role, row in game.usage.items()]
    return {
        "rows": rows,
        "input": sum(r["input"] for r in rows),
        "output": sum(r["output"] for r in rows),
        "cost": round(sum(r["cost"] for r in rows), 4),
        "seconds": round(time.monotonic() - game.started, 1),
        "timings": game.timings,
    }


def log_run(game: Game) -> None:
    """One JSON line per case, for Cloud Run's logs: the numbers to track at scale."""
    u = usage_summary(game)
    print(
        json.dumps(
            {
                "event": "case_written",
                "seconds": u["seconds"],
                "timings": dict(game.timings),
                "difficulty_asked": game.difficulty,
                "difficulty_measured": game.measured,
                "rounds": len(game.rounds),
                "safety_net_clues": len(game.auto_clues),
                "planned": game.planned,
                "gut_flagged": game.gut.get("flagged", False),
                "polished": game.polished,
                "tokens_in": u["input"],
                "tokens_out": u["output"],
                "cost_usd": u["cost"],
            }
        ),
        flush=True,
    )


# --- What each audience sees ---


def public_case(game: Game) -> dict:
    """What the guests see."""
    case = game.blueprint.case
    return {
        "title": case.title,
        "setting": case.setting,
        "intro": case.intro,
        "victim": case.victim,
        "method": case.method,
        "weapon": case.weapon,
        "weapon_source": case.weapon_source,
        "crime_room": case.crime_room,
        "places": case.places,
        "doors": [[d.place, d.place2] for d in case.doors],
        "hours": case.hours,
        "difficulty": game.difficulty,
        "suspects": [s.model_dump(exclude={"secret"}) for s in case.suspects],
        "clues": [c.text for c in game.clues],
        "rules": mystery.rules(case, game.difficulty),
    }


def solution(game: Game, host: bool) -> dict:
    """The truth: for the host's preview, or for guests after they accuse. Only the host gets the
    behind-the-scenes numbers."""
    bp = game.blueprint
    summary, measured = score(game.detectives)
    where = {w.suspect: w.places for w in bp.truth.timeline}
    out = {
        "killer": game.killer,
        "murder_hour": game.murder_hour,
        "liar": bp.truth.liar.strip(),
        "how_it_happened": bp.truth.how_it_happened,
        "timeline": [{"suspect": s.name, "places": where[s.name]} for s in bp.case.suspects],
        "secrets": [{"suspect": s.name, "secret": s.secret} for s in bp.case.suspects],
    }
    if host:  # the AI detectives and the behind-the-scenes numbers are for the host only
        out |= {
            "measured": measured,
            "summary": summary,
            "detectives": game.detectives,
            "difficulty": game.difficulty,
            "rounds": game.rounds,
            "auto_clues": game.auto_clues,
            "planned": game.planned,
            "gut": game.gut,
            "polished": game.polished,
            "usage": usage_summary(game),
        }
    return out


# --- FastAPI App ---

HERE = Path(__file__).parent

# run_id -> every agent's context, in order. The context panel reads it. Only the host's page
# knows a run_id: guests get a separate guest_id, so they can't open a case's contexts.
sessions: dict[str, AgentContexts] = {}
# run_id -> the finished game, and guest_id -> the same game once the host approves it.
# In memory, one process: run Cloud Run with max instances = 1.
games: dict[str, Game] = {}
guests: dict[str, Game] = {}

app = FastAPI()
add_context_panel(app, sessions)


@app.get("/")
def index():
    # no-cache: browsers otherwise keep serving an old page after a redeploy
    return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-cache"})


def _elements(raw: str) -> list[str]:
    """Guardrail: at most MAX_ELEMENTS required elements, each short."""
    items = [e.strip()[: mystery.MAX_ELEMENT_CHARS] for e in raw.split(",") if e.strip()]
    if len(items) > mystery.MAX_ELEMENTS:
        raise HTTPException(400, f"At most {mystery.MAX_ELEMENTS} must-include elements.")
    return items


@app.get("/run")
async def run(theme: str = "", elements: str = "", difficulty: str = "medium", revise: str = "", notes: str = ""):
    """Make a mystery, or revise one with the host's notes, and stream what happens."""
    previous = None
    if revise:  # a revision keeps the theme, elements and difficulty of the case it revises
        old = games.get(revise)
        if not old:
            raise HTTPException(404, "No case with that id to revise.")
        theme, items, difficulty, previous = old.theme, old.elements, old.difficulty, old.blueprint
        notes = notes.strip()[:300] or "Make it better."
    else:
        theme = theme.strip()[:200] or DEFAULT_THEME  # guardrail: a bounded prompt
        items = _elements(elements)
    if difficulty not in DIFFICULTIES:
        raise HTTPException(400, f"difficulty must be one of {', '.join(DIFFICULTIES)}")

    run_id = str(uuid.uuid4())
    sessions[run_id] = AgentContexts()
    queue: asyncio.Queue = asyncio.Queue()
    game = Game(hooks=GameHooks(sessions[run_id], queue.put_nowait), theme=theme, elements=items, difficulty=difficulty)

    async def work():
        try:
            await make_mystery(game, previous, notes)
            games[run_id] = game
            # The host sees everything: the case, the truth, how the detectives did, and what it cost
            queue.put_nowait({"type": "done", "case": public_case(game), "solution": solution(game, host=True)})
        except Exception as e:
            # Auth, quota, a model that won't stop: show it on the page, not as a dropped stream.
            queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {str(e)[:500]}"})

    task = asyncio.create_task(work())

    async def events():
        try:
            yield f"data: {json.dumps({'type': 'start', 'run_id': run_id})}\n\n"
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event, default=str)}\n\n"
                if event["type"] in ("done", "error"):
                    break
        finally:
            task.cancel()  # the page closed the stream: stop spending tokens

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/approve")
def approve(run_id: str):
    """Human-in-the-loop: nothing reaches the guests until the host approves it. Approving makes a
    guest id, separate from the run id, so the guest link can't open the agents' contexts."""
    game = games.get(run_id)
    if not game:
        raise HTTPException(404, "No finished case with that id.")
    if not game.guest_id:
        game.guest_id = uuid.uuid4().hex
        guests[game.guest_id] = game
    return {"guest_id": game.guest_id}


def _guest_game(guest_id: str) -> Game:
    game = guests.get(guest_id)
    if not game:
        raise HTTPException(404, "This case doesn't exist, or the host hasn't approved it yet.")
    return game


@app.get("/case")
def case(id: str):
    """The case file for guests. No truth in it."""
    return public_case(_guest_game(id))


@app.get("/accuse")
def accuse(id: str, suspect: str, hour: str):
    """Check a guest's accusation, then reveal the truth."""
    game = _guest_game(id)
    who = suspect.strip().lower() == game.killer.lower()
    when = hour.strip().lower() == game.murder_hour.lower()
    return {"who": who, "when": when, **solution(game, host=False)}


if __name__ == "__main__":
    # Cloud Run tells the app which port to listen on. Locally: http://localhost:8000
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
