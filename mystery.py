"""The mystery engine: plain Python, no LLM.

A case has 3 to 5 suspects and as many places (more on harder levels), and a 4-hour window. Every
hour, each suspect was in one place (two can share a place). The rules every guest knows:
  1. The murder happened in the crime room during one of the hours, and at that hour the killer
     was the only suspect in the crime room.
  2. The weapon came from another room, the weapon source, so the killer was there at some
     earlier hour. (So the murder can't be in the first hour.)
  3. The map: rooms are joined by doors. Each hour a suspect either stayed put or went through one
     door. Two rooms with no door between them are too far apart to cross in an hour.
  4. Hard only: one suspect who gives statements is lying, and everything they say is false.
     Every other statement, and all evidence, is true.

The Case Architect writes the truth and the map. check_blueprint() makes sure it follows the
rules. The Clue Writer writes clues, each stored twice: as prose for the guests and as a fact this
file checks. A clue can be a suspect's statement. solve() works out every (killer, hour, liar) the
facts still allow. A case is fair when exactly one is left.

The solver: up to 20 variables (where each suspect was each hour), up to 5 values each. Clues and
the map link hours and suspects, so the hours can't be solved separately. For each (killer, hour,
liar) candidate we ask: is there any timeline where every fact and rule holds? Arc consistency
prunes each variable's possible places, then a small backtracking search finishes the job. Every
answer is exact.
"""

import random
import re
import time
from dataclasses import dataclass
from itertools import combinations, product
from typing import Literal

from pydantic import BaseModel, Field

HOURS = 4
MAX_ELEMENTS, MAX_ELEMENT_CHARS = 5, 40
# What each difficulty asks for, all checked in code. Each level is harder in every way at once:
# - suspects, places: more people and more rooms, so more to rule out.
# - doors: how many doors the map may have, at least and at most. Fewer doors than every pair of
#   rooms, so the map rules out some moves: it works as a clue.
# - herrings: the fewest red herrings, true clues that put an innocent suspect where the murder
#   happened or where the weapon came from. They look like evidence and prove nothing.
# - min_proof: the fewest clues that may decide the case on their own. 2 means no single clue
#   gives it away; 3 means guests must chain at least three.
# - max_at: the most clues that place a suspect outright ("Bo was in the Hall at 10"), not
#   counting red herrings. Everything else must be inferred.
# - murder_clues: whether clues may say when the murder happened. Without them, the hour has to be
#   worked out from where everyone was.
# - liar: one suspect lies in every statement.
# - trim: drop clues the case doesn't need. Easy keeps a few spare clues; harder levels give the
#   least information that still solves it.
# - plan: code picks the facts (plan()) and the Clue Writer only words them. Hard only: a 5x5 case
#   with a liar is too big a logic puzzle for the writer to solve in the time.
# - clues: how many clues, at least and at most.
LEVELS = {
    "easy": {"suspects": 3, "places": 3, "doors": (2, 2), "herrings": 0, "min_proof": 2, "max_at": 2,
             "murder_clues": True, "liar": False, "trim": False, "plan": False, "clues": (4, 9)},
    "medium": {"suspects": 4, "places": 4, "doors": (3, 4), "herrings": 1, "min_proof": 2, "max_at": 1,
               "murder_clues": False, "liar": False, "trim": True, "plan": False, "clues": (5, 12)},
    "hard": {"suspects": 5, "places": 5, "doors": (4, 6), "herrings": 2, "min_proof": 3, "max_at": 1,
             "murder_clues": False, "liar": True, "trim": True, "plan": True, "clues": (7, 16)},
}  # fmt: skip
LIAR_STATEMENTS = 2  # on hard, the liar makes at least this many statements
SPEAKERS = 3  # on hard, at least this many suspects give statements, so the liar doesn't stand out


# --- What the Case Architect fills in (structured output) ---


class Suspect(BaseModel):
    name: str = Field(description="Full name, unique in the case.")
    description: str = Field(description="One sentence: who they are.")
    motive: str = Field(description="One sentence: why they might have wanted the victim dead.")
    secret: str = Field(description="One sentence: something they're hiding that isn't the murder. A red herring.")


class Door(BaseModel):
    place: str = Field(description="One of places, spelled the same.")
    place2: str = Field(description="Another of places, joined to the first by a door or path.")


class Case(BaseModel):
    """Everything the guests see."""

    title: str
    setting: str = Field(description="One sentence: where and when.")
    intro: str = Field(description="Three or four sentences that open the case. Don't hint at the killer.")
    victim: str = Field(description="The victim, always someone named Moon (first name, last name or nickname), and one detail about them.")
    method: str = Field(description="How the victim died, in a few words, e.g. 'struck with a bronze bookend'.")
    weapon: str = Field(description="The weapon, two or three words, e.g. 'bronze bookend'.")
    weapon_source: str = Field(
        description="Where the weapon came from: one of places, not the crime room. The killer was there at an earlier hour."
    )
    crime_room: str = Field(description="Where the body was found: one of places, spelled the same.")
    places: list[str] = Field(description="Exactly as many places as the instructions ask for, short names. Includes the crime room and the weapon source.")
    doors: list[Door] = Field(
        description="The map: which pairs of places are joined directly. Each hour a suspect stays put or goes through one door. "
        "Leave some pairs unjoined, as the instructions say."
    )
    hours: list[str] = Field(description="Exactly 4 consecutive hours, in order, e.g. ['9 PM', '10 PM', '11 PM', '12 AM'].")
    suspects: list[Suspect] = Field(description="Exactly as many suspects as the instructions ask for.")


class Whereabouts(BaseModel):
    suspect: str = Field(description="A suspect's full name.")
    places: list[str] = Field(description="Where they were each hour, in the same order as hours: 4 places.")


class Truth(BaseModel):
    """What really happened. Only the host and the Clue Writer see it."""

    killer: str = Field(description="One suspect's full name.")
    murder_hour: str = Field(description="One of the hours, but not the first: the killer fetched the weapon earlier.")
    liar: str = Field(
        default="",
        description="Hard only: the suspect who lies in every statement they make. Can be the killer, or an innocent "
        "hiding their secret. Empty on easy and medium.",
    )
    timeline: list[Whereabouts] = Field(
        description="One entry per suspect. Between two hours, a suspect stays put or moves through one door on the map."
    )
    how_it_happened: str = Field(description="Three or four sentences for the reveal: how and why the killer did it.")


class Blueprint(BaseModel):
    case: Case
    truth: Truth


def the(place: str) -> str:
    """'the Study', but not 'the The Study'."""
    return place if place.lower().startswith("the ") else f"the {place}"


def map_text(case: Case) -> str:
    """'the Hall and the Study; the Study and the Cellar'"""
    return "; ".join(f"{the(d.place)} and {the(d.place2)}" for d in case.doors)


def rules(case: Case, difficulty: str) -> str:
    """The rules every guest and detective is told."""
    crime = the(case.crime_room)
    text = (
        "Each hour, every suspect was in exactly one place; two suspects can share a place. "
        f"The murder happened in {crime} during one of the hours, and at that hour the killer "
        f"was the only suspect in {crime}. The {case.weapon} came from {the(case.weapon_source)}, "
        "so the killer was there at some earlier hour. "
        f"The map: doors join {map_text(case)}. From one hour to the next, each suspect either stayed "
        "put or went through one door. Rooms with no door between them are too far apart to cross in an hour."
    )
    if LEVELS[difficulty]["liar"]:
        text += (
            " One of the suspects who gives a statement is lying: everything they say is false. Every other "
            "statement, and all the evidence, is true."
        )
    return text


# --- Clues: each one is a fact this file can check, plus the prose the guests read ---

CLUE_KINDS = (
    # one hour
    "at",  # suspect was at place during hour
    "not_at",  # suspect was not at place during hour
    "at_either",  # suspect was at place or place2 during hour
    "together",  # suspect and suspect2 were in the same place during hour
    "apart",  # suspect and suspect2 were in different places during hour
    "alone",  # no other suspect was where suspect was during hour
    "empty",  # no suspect was at place during hour
    # across hours
    "stayed",  # suspect was in the same place during hour and hour2
    "moved",  # suspect was in different places during hour and hour2
    "visited",  # suspect was at place during at least one hour
    "never_at",  # suspect was not at place during any hour
    # the murder
    "murder_not_at",  # the murder didn't happen during hour
    "murder_before",  # the murder happened before hour
    "murder_after",  # the murder happened after hour
)
ClueKind = Literal[CLUE_KINDS]
ReadKind = Literal[CLUE_KINDS + ("unclear",)]

# Which fields each kind uses. Everything else must be empty.
FIELDS: dict[str, tuple[str, ...]] = {
    "at": ("suspect", "place", "hour"),
    "not_at": ("suspect", "place", "hour"),
    "at_either": ("suspect", "place", "place2", "hour"),
    "together": ("suspect", "suspect2", "hour"),
    "apart": ("suspect", "suspect2", "hour"),
    "alone": ("suspect", "hour"),
    "empty": ("place", "hour"),
    "stayed": ("suspect", "hour", "hour2"),
    "moved": ("suspect", "hour", "hour2"),
    "visited": ("suspect", "place"),
    "never_at": ("suspect", "place"),
    "murder_not_at": ("hour",),
    "murder_before": ("hour",),
    "murder_after": ("hour",),
}
MURDER_KINDS = ("murder_not_at", "murder_before", "murder_after")
# Pairs of fields whose order doesn't matter: "Ada and Bo were together" = "Bo and Ada were together"
SYMMETRIC = {
    "together": ("suspect", "suspect2"),
    "apart": ("suspect", "suspect2"),
    "at_either": ("place", "place2"),
    "stayed": ("hour", "hour2"),
    "moved": ("hour", "hour2"),
}


class Fact(BaseModel):
    """A fact's fields. Clue and ReadFact put kind first: a model fills fields in order, and should
    pick the kind of fact before the names in it."""

    suspect: str = Field(default="", description="A suspect's full name, or empty if the kind has none.")
    suspect2: str = Field(default="", description="A second suspect, only for together and apart. Otherwise empty.")
    place: str = Field(default="", description="A place, or empty if the kind has none.")
    place2: str = Field(default="", description="A second place, only for at_either. Otherwise empty.")
    hour: str = Field(default="", description="One of the hours, spelled the same, or empty if the kind has none.")
    hour2: str = Field(default="", description="A second hour, only for stayed and moved. Otherwise empty.")


class Clue(BaseModel):
    kind: ClueKind
    speaker: str = Field(
        default="",
        description="If the clue is a suspect's own statement ('Bo swears he...'), that suspect's full name. Empty for "
        "evidence, and for witnesses who aren't suspects: those are always true.",
    )
    suspect: str = Fact.model_fields["suspect"]
    suspect2: str = Fact.model_fields["suspect2"]
    place: str = Fact.model_fields["place"]
    place2: str = Fact.model_fields["place2"]
    hour: str = Fact.model_fields["hour"]
    hour2: str = Fact.model_fields["hour2"]
    herring: bool = Field(
        default=False,
        description="True if this clue is a red herring: a true fact that puts an innocent suspect in the crime room "
        "or the weapon source (kind at, visited or at_either). Never shown to guests.",
    )
    text: str = Field(description="The clue as the guests read it: one or two sentences, in the story's voice.")


class ClueSet(BaseModel):
    clues: list[Clue]


class ReadFact(BaseModel):
    kind: ReadKind = Field(description="The fact the clue states, or 'unclear' if it doesn't state one fact for certain.")
    speaker: str = Field(
        default="",
        description="If the clue is a suspect's own statement ('Bo swears he...'), that suspect's full name. Empty for "
        "evidence, and for witnesses who aren't suspects: those are always true.",
    )
    suspect: str = Fact.model_fields["suspect"]
    suspect2: str = Fact.model_fields["suspect2"]
    place: str = Fact.model_fields["place"]
    place2: str = Fact.model_fields["place2"]
    hour: str = Fact.model_fields["hour"]
    hour2: str = Fact.model_fields["hour2"]


class Reading(BaseModel):
    facts: list[ReadFact] = Field(description="One fact per clue, in the same order.")


# --- Names to indexes ---


def _lookup(case: Case) -> dict[str, list[str]]:
    names = [s.name for s in case.suspects]
    return {
        "suspect": names,
        "suspect2": names,
        "place": case.places,
        "place2": case.places,
        "hour": case.hours,
        "hour2": case.hours,
    }


def norm(name: str) -> str:
    """Forgiving name matching: 'Barnaby "Buster" Finch' = "barnaby 'buster' finch", 'The Stage' = 'Stage'."""
    name = re.sub(r"[\"'“”‘’`]", "", name.lower())
    name = re.sub(r"\s+", " ", name).strip()
    return name[4:] if name.startswith("the ") else name


def _find(options: list[str], value: str) -> int:
    """The index of value in options, forgivingly, or -1."""
    if value in options:
        return options.index(value)
    wanted = [i for i, o in enumerate(options) if norm(o) == norm(value)]
    return wanted[0] if len(wanted) == 1 else -1


def resolve(case: Case, fact, kind: str, strict: bool = True) -> tuple[dict, list[str]]:
    """Turn a fact's names into indexes. Returns (indexes, problems). strict also reports fields
    the kind doesn't use."""
    lookup = _lookup(case)
    idx, problems = {}, []
    for f in FIELDS[kind]:
        value = getattr(fact, f).strip()
        i = _find(lookup[f], value)
        if i < 0:
            problems.append(f"{f} {value!r} is not in the case. Use one of: {', '.join(lookup[f])}.")
        else:
            idx[f] = i
    for f in lookup:
        if strict and f not in FIELDS[kind] and getattr(fact, f).strip():
            problems.append(f"{kind} doesn't use {f}: leave it empty.")
    if kind in SYMMETRIC:
        a, b = SYMMETRIC[kind]
        if a in idx and b in idx and idx[a] == idx[b]:
            problems.append(f"{kind} needs two different {a}s.")
    return idx, problems


def resolve_speaker(case: Case, fact, kind: str) -> tuple[int, list[str]]:
    """The speaker's index, or -1 for evidence. Returns (index, problems)."""
    name = getattr(fact, "speaker", "").strip()
    if not name:
        return -1, []
    names = [s.name for s in case.suspects]
    i = _find(names, name)
    if i < 0:
        return -1, [f"speaker {name!r} is not a suspect. Use one of: {', '.join(names)}, or leave it empty for evidence."]
    if kind in MURDER_KINDS:
        return -1, ["When the murder happened comes from evidence (the coroner, a stopped clock), not a suspect: leave speaker empty."]
    return i, []


# --- Facts as constraints on the timeline ---
#
# The timeline is (suspects x HOURS) variables; variable s * HOURS + h is where suspect s was during
# hour h. A constraint is (scope, test): the variables it reads, and a test of their values.

Constraint = tuple[tuple[int, ...], object]
Checked = list[tuple[str, dict, int]]  # facts as (kind, indexes, speaker), speaker -1 for evidence


@dataclass(frozen=True)
class Setup:
    """What the solver needs to know about a case, as indexes."""

    n: int  # suspects
    p: int  # places
    crime: int
    source: int
    doors: frozenset  # pairs (a, b) with a < b
    liar: bool  # hard: one speaker lies in every statement


def setup(bp: "Blueprint", difficulty: str) -> Setup:
    """Assumes check_blueprint passed."""
    case = bp.case
    pi = case.places.index
    doors = frozenset(tuple(sorted((pi(d.place.strip()), pi(d.place2.strip())))) for d in case.doors)
    return Setup(len(case.suspects), len(case.places), pi(case.crime_room), pi(case.weapon_source), doors, LEVELS[difficulty]["liar"])


def _var(s: int, h: int) -> int:
    return s * HOURS + h


def constraints(kind: str, i: dict, n: int) -> list[Constraint]:
    """A timeline fact as constraints, in a case with n suspects. Murder-time facts have none: they
    limit the hour instead."""
    if kind in MURDER_KINDS:
        return []
    s, h = i.get("suspect"), i.get("hour")
    if kind == "at":
        return [((_var(s, h),), lambda x, p=i["place"]: x[0] == p)]
    if kind == "not_at":
        return [((_var(s, h),), lambda x, p=i["place"]: x[0] != p)]
    if kind == "at_either":
        return [((_var(s, h),), lambda x, ps=(i["place"], i["place2"]): x[0] in ps)]
    if kind == "together":
        return [((_var(s, h), _var(i["suspect2"], h)), lambda x: x[0] == x[1])]
    if kind == "apart":
        return [((_var(s, h), _var(i["suspect2"], h)), lambda x: x[0] != x[1])]
    if kind == "alone":
        return [(tuple(_var(t, h) for t in range(n)), lambda x, s=s: x.count(x[s]) == 1)]
    if kind == "empty":
        return [(tuple(_var(t, h) for t in range(n)), lambda x, p=i["place"]: p not in x)]
    if kind == "stayed":
        return [((_var(s, h), _var(s, i["hour2"])), lambda x: x[0] == x[1])]
    if kind == "moved":
        return [((_var(s, h), _var(s, i["hour2"])), lambda x: x[0] != x[1])]
    if kind == "visited":
        return [(tuple(_var(s, t) for t in range(HOURS)), lambda x, p=i["place"]: p in x)]
    if kind == "never_at":
        return [(tuple(_var(s, t) for t in range(HOURS)), lambda x, p=i["place"]: p not in x)]
    raise ValueError(kind)


def holds_murder(kind: str, i: dict, murder_hour: int) -> bool:
    if kind == "murder_not_at":
        return murder_hour != i["hour"]
    if kind == "murder_before":
        return murder_hour < i["hour"]
    if kind == "murder_after":
        return murder_hour > i["hour"]
    raise ValueError(kind)


def map_constraints(st: Setup) -> list[Constraint]:
    """From one hour to the next, each suspect stays put or goes through one door."""
    ok = lambda x, d=st.doors: x[0] == x[1] or (min(x), max(x)) in d  # noqa: E731
    return [((_var(s, h), _var(s, h + 1)), ok) for s in range(st.n) for h in range(HOURS - 1)]


def candidate(killer: int, hour: int, st: Setup) -> list[Constraint] | None:
    """The rules, for one (killer, murder hour) guess. None if the guess breaks them outright."""
    if hour == 0:  # the killer needs an earlier hour to fetch the weapon
        return None
    crime, source = st.crime, st.source
    cons: list[Constraint] = [((_var(killer, hour),), lambda x: x[0] == crime)]
    cons += [((_var(s, hour),), lambda x: x[0] != crime) for s in range(st.n) if s != killer]
    cons.append((tuple(_var(killer, t) for t in range(hour)), lambda x: source in x))
    return cons


# --- The solver ---


class Tangled(Exception):
    """The search ran past its step budget: too many possibilities to settle quickly."""


SEARCH_STEPS = 5000  # the most search steps one satisfiable() call may take (a normal one takes a few dozen)


def satisfiable(cons: list[Constraint], st: Setup, steps: int = SEARCH_STEPS) -> bool:
    """Is there any timeline that meets every constraint? Raises Tangled past `steps` search steps."""
    domains = [tuple(range(st.p)) for _ in range(st.n * HOURS)]
    rest = []
    for scope, test in cons:  # one-variable constraints just narrow that variable's places
        if len(scope) == 1:
            domains[scope[0]] = tuple(v for v in domains[scope[0]] if test((v,)))
            if not domains[scope[0]]:
                return False
        else:
            rest.append((scope, test))
    return _search(domains, rest, None, [steps])


def _search(domains: list[tuple], cons: list[Constraint], group: set[int] | None, budget: list[int]) -> bool:
    """Backtracking over the open variables (in group, if given), with propagation at each step."""
    budget[0] -= 1
    if budget[0] < 0:
        raise Tangled
    domains = list(domains)
    if not _propagate(domains, cons):
        return False
    open_ = [v for v, d in enumerate(domains) if len(d) > 1 and (group is None or v in group)]
    if not open_:
        return True  # every variable has one value, and propagation checked every constraint
    groups = _groups(open_, cons, domains)
    if len(groups) > 1:  # independent parts: solve each on its own, not every combination of them
        return all(_search(domains, [c for c in cons if g.intersection(c[0])], g, budget) for g in groups)
    v = min(open_, key=lambda v: len(domains[v]))
    for value in domains[v]:
        trial = list(domains)
        trial[v] = (value,)
        if _search(trial, cons, group, budget):
            return True
    return False


def _groups(open_: list[int], cons: list[Constraint], domains: list[tuple]) -> list[set[int]]:
    """Split the open variables into groups no constraint links: what one group picks can't
    affect another."""
    parent = {v: v for v in open_}

    def root(v: int) -> int:
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for scope, _ in cons:
        live = [v for v in scope if v in parent]
        for v in live[1:]:
            parent[root(v)] = root(live[0])
    out: dict[int, set[int]] = {}
    for v in open_:
        out.setdefault(root(v), set()).add(v)
    return list(out.values())


def _propagate(domains: list[tuple], cons: list[Constraint]) -> bool:
    """Arc consistency (AC-3): drop every value with no support in a constraint. False if a variable
    runs out of values."""
    watching: dict[int, list[int]] = {}
    for c, (scope, _) in enumerate(cons):
        for v in scope:
            watching.setdefault(v, []).append(c)
    queue = list(range(len(cons)))
    queued = set(queue)
    while queue:
        c = queue.pop()
        queued.discard(c)
        scope, test = cons[c]
        for pos, v in enumerate(scope):
            others = [domains[u] for u in scope]
            keep = []
            for value in domains[v]:
                others[pos] = (value,)
                if any(test(combo) for combo in product(*others)):
                    keep.append(value)
            if len(keep) < len(domains[v]):
                if not keep:
                    return False
                domains[v] = tuple(keep)
                for other in watching[v]:
                    if other != c and other not in queued:
                        queue.append(other)
                        queued.add(other)
    return True


def suspects_lying(st: Setup, facts: Checked, full: bool) -> list[int]:
    """Who might be the liar: -1 means no one. On hard, the guests know the liar is one of the
    speakers. A handful of clues (full=False) might not include the liar's statements at all."""
    if not st.liar:
        return [-1]
    speakers = sorted({sp for _, _, sp in facts if sp >= 0})
    return speakers if full else speakers + [-1]


def _world(st: Setup, facts: Checked, liar: int) -> tuple[list[Constraint], list[int]]:
    """If `liar` is the liar: the constraints, and the hours the murder could be at."""
    cons = map_constraints(st)
    for kind, i, sp in facts:
        for scope, test in constraints(kind, i, st.n):
            if liar >= 0 and sp == liar:  # everything the liar says is false
                test = lambda x, t=test: not t(x)  # noqa: E731
            cons.append((scope, test))
    murder = [(k, i) for k, i, _ in facts if k in MURDER_KINDS]  # never a statement, so always true
    hours = [m for m in range(HOURS) if all(holds_murder(k, i, m) for k, i in murder)]
    return cons, hours


def answers(st: Setup, facts: Checked, full: bool = True, among: set | None = None) -> set[tuple[int, int, int]]:
    """Every (killer, murder hour, liar) the facts and the rules allow. liar is -1 off hard. among:
    only test these (adding a fact can only rule answers out, so the planner rechecks just those)."""
    out = set()
    for liar in suspects_lying(st, facts, full):
        if among is not None and not any(a[2] == liar for a in among):
            continue
        cons, hours = _world(st, facts, liar)
        for m in hours:
            for k in range(st.n):
                if among is not None and (k, m, liar) not in among:
                    continue
                rules_ = candidate(k, m, st)
                if rules_ is not None and satisfiable(cons + rules_, st):
                    out.add((k, m, liar))
    return out


def pins(st: Setup, facts: Checked, truth: tuple[int, int, int], full: bool = True) -> bool:
    """Do these facts rule out everything but the truth? With full=False (a handful of clues), only
    the killer and hour count. Faster than answers(): stops at the first other answer that fits."""
    lying = suspects_lying(st, facts, full)
    if full and truth[2] not in lying:
        return False  # the liar never spoke: nobody can tell they lied
    for liar in lying:
        cons, hours = _world(st, facts, liar)
        for m in hours:
            for k in range(st.n):
                if (k, m) == truth[:2] and (not full or liar == truth[2]):
                    continue
                rules_ = candidate(k, m, st)
                if rules_ is not None and satisfiable(cons + rules_, st):
                    return False
    return True


# --- The truth ---


def world(bp: "Blueprint") -> tuple[list[int], int, int]:
    """The truth as indexes: (every timeline variable's place, murder hour, killer). Assumes
    check_blueprint passed."""
    case, truth = bp.case, bp.truth
    where = {w.suspect.strip(): w.places for w in truth.timeline}
    values = [case.places.index(where[s.name][h].strip()) for s in case.suspects for h in range(HOURS)]
    return values, case.hours.index(truth.murder_hour.strip()), [s.name for s in case.suspects].index(truth.killer.strip())


def liar_index(bp: "Blueprint", difficulty: str) -> int:
    if not LEVELS[difficulty]["liar"]:
        return -1
    return [s.name for s in bp.case.suspects].index(bp.truth.liar.strip())


def is_true(kind: str, i: dict, values: list[int], murder_hour: int) -> bool:
    if kind in MURDER_KINDS:
        return holds_murder(kind, i, murder_hour)
    return all(test(tuple(values[v] for v in scope)) for scope, test in constraints(kind, i, len(values) // HOURS))


def _words(text: str) -> list[str]:
    """Lowercase words, possessives and simple plurals stripped: "Rosa's" -> rosa, "twins" -> twin."""
    words = re.findall(r"[a-z0-9]+", text.lower().replace("'s", " ").replace("’s", " "))
    out = []
    for w in words:
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def missing_elements(case: Case, elements: list[str]) -> list[str]:
    """The must-include elements the case doesn't mention. Forgiving: "a cello" is found in "his
    cello", "twins" in "twin", "Aunt Rosa" in "Rosa, the aunt"."""
    have = set(_words(case.model_dump_json()))
    stop = {"a", "an", "the", "of", "and", "with"}
    return [e for e in elements if not all(w in have for w in _words(e) if w not in stop)]


def check_blueprint(bp: Blueprint, elements: list[str], difficulty: str) -> list[str]:
    """Problems with the Case Architect's case and truth. Empty means it's usable."""
    case, truth = bp.case, bp.truth
    names = [s.name for s in case.suspects]
    level = LEVELS[difficulty]
    problems = []
    for label, items, n in [("suspects", names, level["suspects"]), ("places", case.places, level["places"]), ("hours", case.hours, HOURS)]:
        if len(items) != n:
            problems.append(f"Need exactly {n} {label}, got {len(items)}.")
        if len({i.strip().lower() for i in items}) != len(items):
            problems.append(f"Two {label} have the same name.")
    if case.crime_room not in case.places:
        problems.append(f"crime_room {case.crime_room!r} is not one of the places.")
    if case.weapon_source not in case.places:
        problems.append(f"weapon_source {case.weapon_source!r} is not one of the places.")
    elif case.weapon_source == case.crime_room:
        problems.append("weapon_source must be a different place from the crime room.")
    if truth.killer not in names:
        problems.append(f"killer {truth.killer!r} is not one of the suspects.")
    if truth.murder_hour not in case.hours:
        problems.append(f"murder_hour {truth.murder_hour!r} is not one of the hours.")
    elif case.hours and truth.murder_hour == case.hours[0]:
        problems.append("The murder can't be in the first hour: the killer had to fetch the weapon at an earlier hour.")

    if sorted(w.suspect for w in truth.timeline) != sorted(names):
        problems.append(f"The timeline needs exactly one entry per suspect: {', '.join(names)}.")
    for w in truth.timeline:
        if len(w.places) != HOURS:
            problems.append(f"{w.suspect}'s timeline needs {HOURS} places, one per hour.")
        for p in w.places:
            if p not in case.places:
                problems.append(f"{w.suspect}'s timeline has {p!r}, which is not one of the places.")

    problems += check_map(case, difficulty)
    if level["liar"]:
        if truth.liar.strip() not in names:
            problems.append(f"On hard, liar must be one of the suspects (it can be the killer), not {truth.liar!r}.")
    elif truth.liar.strip():
        problems.append(f"Only hard cases have a liar: leave liar empty on {difficulty}.")

    if not re.search(r"\bmoon\b", case.victim, re.I):
        problems.append("The victim must be a person named Moon (first name, last name or nickname): that's why it's called Goodnight Moon.")
    if any(re.search(r"\bmoon\b", n, re.I) for n in names):
        problems.append("No suspect may be named Moon: Moon is the victim.")

    missing = missing_elements(case, elements)
    if missing:
        problems.append(f"The host asked for these and they're missing from the case: {', '.join(missing)}.")

    if not problems:  # the timeline is well formed: now check it follows the rules
        values, m, k = world(bp)
        crime, source = case.places.index(case.crime_room), case.places.index(case.weapon_source)
        at = lambda s, h: values[_var(s, h)]  # noqa: E731
        if at(k, m) != crime:
            problems.append(f"At {case.hours[m]}, the killer must be in the {case.crime_room}, but the timeline puts them elsewhere.")
        elif [at(s, m) for s in range(len(names))].count(crime) != 1:
            problems.append(f"At {case.hours[m]}, the killer must be alone in the {case.crime_room}: move the other suspects.")
        if source not in [at(k, h) for h in range(m)]:
            problems.append(f"The killer must be in the {case.weapon_source} at some hour before {case.hours[m]}, to get the {case.weapon}.")
        st = setup(bp, difficulty)
        if not level["murder_clues"] and not problems:  # only where everyone was can tell the hours apart
            for s2, h2 in product(range(len(names)), range(1, HOURS)):
                if (s2, h2) != (k, m) and at(s2, h2) == crime and [at(t, h2) for t in range(len(names))].count(crime) == 1 \
                        and source in [at(s2, t) for t in range(h2)]:  # fmt: skip
                    problems.append(
                        f"{names[s2]} was alone in the {case.crime_room} at {case.hours[h2]}, after being in the "
                        f"{case.weapon_source}: the murder could just as well have happened then, and on {difficulty} no "
                        f"clue can say when it happened. Change the timeline so only {names[k]} at {case.hours[m]} fits."
                    )
        for s in range(len(names)):
            for h in range(HOURS - 1):
                a, b = at(s, h), at(s, h + 1)
                if a != b and (min(a, b), max(a, b)) not in st.doors:
                    problems.append(
                        f"{names[s]} goes from {the(case.places[a])} at {case.hours[h]} to {the(case.places[b])} at "
                        f"{case.hours[h + 1]}, but no door joins them. Change the timeline or the map."
                    )
    return problems


def check_map(case: Case, difficulty: str) -> list[str]:
    """The doors join real places, every room can be reached, and some pairs aren't joined, so the
    map rules out some moves."""
    lo, hi = LEVELS[difficulty]["doors"]
    problems, pairs = [], set()
    for d in case.doors:
        a, b = d.place.strip(), d.place2.strip()
        if a not in case.places or b not in case.places:
            problems.append(f"The door {a!r}–{b!r} must join two of the places, spelled the same.")
        elif a == b:
            problems.append(f"A door must join two different places, not {a!r} to itself.")
        else:
            pairs.add(frozenset((a, b)))
    if problems:
        return problems
    if len(pairs) != len(case.doors):
        problems.append("The same door is listed twice.")
    if not lo <= len(pairs) <= hi:
        want = f"exactly {lo}" if lo == hi else f"{lo} to {hi}"
        problems.append(
            f"The map needs {want} doors for {len(case.places)} places on {difficulty}, not {len(pairs)}: "
            "every room reachable, but not every room joined to every other."
        )
    reached, todo = set(), [case.places[0]] if case.places else []
    while todo:  # every room can be reached from the first
        here = todo.pop()
        if here not in reached:
            reached.add(here)
            todo += [p for pair in pairs if here in pair for p in pair]
    if case.places and len(reached) != len(set(case.places)):
        problems.append("Every room must be reachable through the doors: " + ", ".join(p for p in case.places if p not in reached) + " can't be reached.")
    return problems


def describe(bp: Blueprint) -> list[str]:
    """'Rosa Vane: 9 PM Cellar, 10 PM Kitchen, 11 PM Library' for each suspect."""
    case = bp.case
    values, _, _ = world(bp)
    return [
        f"{s.name}: " + ", ".join(f"{case.hours[h]} {case.places[values[_var(i, h)]]}" for h in range(HOURS))
        for i, s in enumerate(case.suspects)
    ]


# --- Checking clues ---


def check_clues(bp: Blueprint, clues: list[Clue], difficulty: str) -> tuple[list[str], Checked, list[int]]:
    """Each clue on its own: well formed, and true (or false, if the liar says it). Returns
    (problems, good facts, their clue numbers)."""
    values, murder_hour, _ = world(bp)
    liar = liar_index(bp, difficulty)
    names = [s.name for s in bp.case.suspects]
    problems, good, numbers = [], [], []
    for n, clue in enumerate(clues, 1):
        idx, bad = resolve(bp.case, clue, clue.kind)
        speaker, bad2 = resolve_speaker(bp.case, clue, clue.kind)
        bad += bad2
        if bad:
            problems += [f"Clue {n}: {b}" for b in bad]
            continue
        true = is_true(clue.kind, idx, values, murder_hour)
        if speaker >= 0 and speaker == liar:
            if true:
                problems.append(f"Clue {n} is {names[liar]}'s statement, and {names[liar]} is the liar: it must be false. Make it a lie, or give it to someone else.")
                continue
        elif not true:
            problems.append(f"Clue {n} is false: it contradicts what really happened. Rewrite or drop it.")
            continue
        good.append((clue.kind, idx, speaker))
        numbers.append(n)
    return problems, good, numbers


def implicates(kind: str, i: dict, crime: int, source: int) -> bool:
    """Does this fact put its suspect in the crime room or the weapon source?"""
    if kind in ("at", "visited"):
        return i["place"] in (crime, source)
    if kind == "at_either":
        return i["place"] in (crime, source) or i["place2"] in (crime, source)
    return False


def check_herrings(bp: Blueprint, clues: list[Clue], facts: Checked, numbers: list[int], need: int, liar: int) -> tuple[list[str], list[int]]:
    """The clues marked as red herrings: each must be true, about an innocent suspect, and put them
    in the crime room or the weapon source. Returns (problems, the good herrings' clue numbers)."""
    case = bp.case
    _, _, killer = world(bp)
    crime, source = case.places.index(case.crime_room), case.places.index(case.weapon_source)
    checked = dict(zip(numbers, facts))
    problems, good = [], []
    for n, clue in enumerate(clues, 1):
        if not clue.herring or n not in checked:  # a false or malformed clue is reported already
            continue
        kind, i, speaker = checked[n]
        if speaker >= 0 and speaker == liar:
            problems.append(f"Clue {n} is marked a red herring, but the liar says it, so it's false. A red herring is true.")
        elif i.get("suspect") == killer:
            problems.append(f"Clue {n} is marked a red herring, but it's about the killer. A red herring points at an innocent suspect.")
        elif not implicates(kind, i, crime, source):
            problems.append(
                f"Clue {n} is marked a red herring, but it doesn't put anyone in the {case.crime_room} or the "
                f"{case.weapon_source}. Use at, visited or at_either with one of those places."
            )
        else:
            good.append(n)
    if len(good) < need:
        problems.append(
            f"Include at least {need} red herrings (you have {len(good)}): true clues, marked herring, that put an "
            f"innocent suspect in the {case.crime_room} or the {case.weapon_source} at some hour."
        )
    return problems, good


def check_style(bp: Blueprint, clues: list[Clue], difficulty: str) -> list[str]:
    """Nothing handed over outright: the level's limits on direct clues, murder-time clues and the
    liar's statements."""
    case, level = bp.case, LEVELS[difficulty]
    _, m, k = world(bp)
    names = [s.name for s in case.suspects]
    problems = []
    # On hard, a statement might be the liar's, so only evidence counts as handing a place over
    direct = [n for n, c in enumerate(clues, 1) if c.kind == "at" and not c.herring and not (level["liar"] and c.speaker.strip())]
    if len(direct) > level["max_at"]:
        problems.append(
            f"Clues {', '.join(map(str, direct))} place a suspect outright (kind at). On {difficulty}, at most "
            f"{level['max_at']} may: let guests infer the rest from together, apart, stayed, moved, never_at and the map."
        )
    for n, c in enumerate(clues, 1):
        if c.suspect.strip() == names[k] and c.hour.strip() == case.hours[m] and (
            (c.kind == "at" and c.place.strip() == case.crime_room) or c.kind == "alone"
        ):
            problems.append(f"Clue {n} says outright where the killer was at the murder hour. Let guests work that out.")
    if not level["murder_clues"]:
        timed = [n for n, c in enumerate(clues, 1) if c.kind in MURDER_KINDS]
        if timed:
            problems.append(
                f"Clues {', '.join(map(str, timed))} say when the murder happened. On {difficulty}, guests must work out "
                "the hour from where everyone was: drop them."
            )
    if level["liar"]:
        liar = bp.truth.liar.strip()
        said = [c for c in clues if norm(c.speaker) == norm(liar)]
        speakers = {norm(c.speaker) for c in clues if c.speaker.strip()}
        if len(said) < LIAR_STATEMENTS:
            problems.append(f"{liar}, the liar, needs at least {LIAR_STATEMENTS} statements (speaker = {liar}), each one false.")
        if len(speakers) < SPEAKERS:
            problems.append(f"At least {SPEAKERS} different suspects must give statements, so the liar doesn't stand out (now {len(speakers)}).")
    return problems


def verify(bp: Blueprint, clues: list[Clue], difficulty: str) -> dict:
    """Check clues against the truth: see _verify. Clues too loose to settle quickly fail."""
    try:
        return _verify(bp, clues, difficulty)
    except Tangled:
        problem = (
            "The checker couldn't settle these clues quickly: they leave too many loose possibilities. Use more "
            "clues that pin people down (stayed, moved, never_at, together) and fewer alone, empty and at_either."
        )
        return {"valid": False, "problems": [problem], "still_possible": [], "redundant_clues": [], "herrings": []}


def _verify(bp: Blueprint, clues: list[Clue], difficulty: str) -> dict:
    """Check clues against the truth. The verdict, and feedback a model can act on.

    valid: every clue is well formed and true (the liar's false), the number and style of clues fit
    the difficulty, there are enough red herrings, exactly one (killer, hour, liar) fits, and no set
    of fewer than the difficulty's min_proof clues decides the killer and the hour on its own.
    """
    case = bp.case
    level = LEVELS[difficulty]
    st = setup(bp, difficulty)
    _, murder_hour, killer = world(bp)
    liar = liar_index(bp, difficulty)
    truth = (killer, murder_hour, liar)
    names = [x.name for x in case.suspects]
    problems: list[str] = []
    lo, hi = level["clues"]
    if not lo <= len(clues) <= hi:
        problems.append(f"Write between {lo} and {hi} clues, not {len(clues)}.")

    bad, facts, numbers = check_clues(bp, clues, difficulty)
    problems += bad
    bad, herrings = check_herrings(bp, clues, facts, numbers, level["herrings"], liar)
    problems += bad
    problems += check_style(bp, clues, difficulty)

    found = answers(st, facts)
    pairs = sorted({(k, m) for k, m, _ in found}, key=lambda p: (p[1], p[0]))
    still = [f"{names[s]} at {case.hours[h]}" for s, h in pairs]
    if len(pairs) > 1:
        problems.append(
            "The clues don't decide it. Still possible (killer at murder hour): " + "; ".join(still) + ". "
            "Add or tighten clues to rule out all but the truth."
        )
    liars = sorted({x for _, _, x in found if x >= 0})
    if len(pairs) == 1 and len(liars) > 1:
        problems.append(
            "Guests can't tell who's lying: " + " or ".join(names[x] for x in liars) + " could be the liar. "
            f"Add evidence (no speaker) that contradicts one of {names[liar]}'s statements."
        )
    decided = len(pairs) == 1 and len(liars) <= 1 and found == {truth}

    shortest = None  # the fewest clues that decide it, if fewer than the difficulty allows
    if decided:
        for size in range(1, level["min_proof"]):
            for combo in combinations(range(len(facts)), size):
                if pins(st, [facts[j] for j in combo], truth, full=False):
                    shortest = [numbers[j] for j in combo]
                    break
            if shortest:
                break
    if shortest:
        which = f"Clue {shortest[0]} alone decides" if len(shortest) == 1 else "Clues " + " and ".join(map(str, shortest)) + " alone decide"
        problems.append(f"{which} the case: too direct for {difficulty}. Make one of them less direct, or replace it.")

    redundant = []
    if decided:
        redundant = [numbers[j] for j in range(len(facts)) if pins(st, facts[:j] + facts[j + 1 :], truth)]

    return {"valid": not problems, "problems": problems, "still_possible": still, "redundant_clues": redundant, "herrings": herrings}


def trim(bp: Blueprint, clues: list[Clue], difficulty: str, keep: set[int] = frozenset()) -> list[Clue]:
    """Less is more: drop clues the case doesn't need, one at a time, while exactly one answer still
    fits. Red herrings, the liar's statements and the clue numbers in keep stay. Guests get the
    least information that still solves it."""
    if not LEVELS[difficulty]["trim"]:
        return clues
    st = setup(bp, difficulty)
    _, m, k = world(bp)
    truth = (k, m, liar_index(bp, difficulty))
    lo = LEVELS[difficulty]["clues"][0]
    bad, facts, numbers = check_clues(bp, clues, difficulty)
    try:
        if bad or not pins(st, facts, truth):
            return clues  # only trim a case that's already decided
    except Tangled:
        return clues
    liar_name = bp.truth.liar.strip()
    out = list(zip(clues, facts))
    for j in range(len(out) - 1, -1, -1):  # from the last clue back: the writer's first clues are its core
        clue = out[j][0]
        if len(out) <= lo or clue.herring or (liar_name and norm(clue.speaker) == norm(liar_name)) or (j + 1) in keep:
            continue
        rest = out[:j] + out[j + 1 :]
        try:
            if pins(st, [f for _, f in rest], truth):
                out = rest
        except Tangled:  # too loose without it to tell quickly: keep it
            pass
    if LEVELS[difficulty]["liar"] and check_style(bp, [c for c, _ in out], difficulty):
        return clues  # trimming cost the hard case its spread of speakers: keep it whole
    return [c for c, _ in out]


def complete(bp: Blueprint, clues: list[Clue], difficulty: str) -> tuple[list[Clue], list[int]]:
    """The safety net: keep the clues that are well formed and true (the liar's false), then add
    plain clues until exactly one answer is left. Always succeeds: each added clue is true and rules
    out at least one wrong answer. Returns (clues, the numbers of the added ones)."""
    case = bp.case
    st = setup(bp, difficulty)
    values, m, k = world(bp)
    liar = liar_index(bp, difficulty)
    truth = (k, m, liar)
    _, facts, numbers = check_clues(bp, clues, difficulty)
    kept = [clues[n - 1] for n in numbers]
    names, hours, places = [s.name for s in case.suspects], case.hours, case.places
    added = []

    def add(clue: Clue) -> None:
        idx, _ = resolve(case, clue, clue.kind)
        speaker, _ = resolve_speaker(case, clue, clue.kind)
        facts.append((clue.kind, idx, speaker))
        kept.append(clue)
        added.append(len(kept))

    if liar >= 0 and not any(sp == liar for _, _, sp in facts):  # the liar must say something
        h = 0
        wrong = next(p for p in range(st.p) if p != values[_var(liar, h)])
        add(Clue(kind="at", speaker=names[liar], suspect=names[liar], place=places[wrong], hour=hours[h],
                 text=f"{names[liar]} insists they spent {hours[h]} in {the(places[wrong])}."))  # fmt: skip
    while True:
        try:
            wrong = sorted(answers(st, facts) - {truth}, key=lambda a: (a[2] != liar, a[1] != m, a))
        except Tangled:  # too loose to settle quickly: say where someone was, then look again
            pinned = {_var(i["suspect"], i["hour"]) for kind, i, sp in facts if kind == "at" and sp < 0}
            v = next(v for v in range(st.n * HOURS) if v not in pinned and v != _var(k, m))
            t, hh = divmod(v, HOURS)
            add(Clue(kind="at", suspect=names[t], place=places[values[v]], hour=hours[hh],
                     text=f"A servant swears {names[t]} was in {the(places[values[v]])} at {hours[hh]}."))  # fmt: skip
            continue
        if not wrong:
            break
        s, h, who = wrong[0]
        if who != liar:  # someone else as the liar still fits: pin down what one of the liar's statements is about
            said = [(kind, i) for kind, i, sp in facts if sp == liar and kind not in MURDER_KINDS]
            kind, i = min(said, key=lambda f: len(constraints(f[0], f[1], st.n)[0][0]))
            for v in constraints(kind, i, st.n)[0][0]:
                t, hh = divmod(v, HOURS)
                add(Clue(kind="at", suspect=names[t], place=places[values[v]], hour=hours[hh],
                         text=f"A servant swears {names[t]} was in {the(places[values[v]])} at {hours[hh]}."))  # fmt: skip
        elif s != k and source_unvisited(values, s, st):
            add(Clue(kind="never_at", suspect=names[s], place=places[st.source],
                     text=f"{names[s]} never set foot in {the(places[st.source])} all evening."))  # fmt: skip
        elif values[_var(s, h)] != st.crime:
            add(Clue(kind="not_at", suspect=names[s], place=places[st.crime], hour=hours[h],
                     text=f"A witness swears {names[s]} was nowhere near {the(places[st.crime])} at {hours[h]}."))  # fmt: skip
        else:  # s really was alone in the crime room at h, but h isn't the murder hour
            add(Clue(kind="murder_not_at", hour=hours[h], text=f"The coroner rules out {hours[h]} as the time of death."))
    return kept, added


def source_unvisited(values: list[int], s: int, st: Setup) -> bool:
    return st.source not in [values[_var(s, t)] for t in range(HOURS)]


# --- The plan (hard): code picks the facts, the Clue Writer only words them ---
#
# On hard, writing clues means solving a 5x5 logic puzzle with a liar, and the writer often runs out
# of time. The solver can do that part in a few seconds: it picks red herrings, the liar's lies,
# other suspects' true statements, then evidence until exactly one answer is left, favoring facts
# that make guests think (who moved, who was together, who never went where) over plain sightings.

# How much plan() likes each kind of evidence: higher means more often picked
INTERESTING = {
    "moved": 3, "stayed": 3, "together": 3, "never_at": 3, "apart": 2, "visited": 2, "empty": 2,
    "alone": 2, "not_at": 1, "at_either": 1, "at": 0.5,
}  # fmt: skip
SAMPLE = 12  # evidence facts tried at each step of the plan


def every_fact(st: Setup) -> list[tuple[str, dict]]:
    """Every timeline fact the case could state, true or false, as (kind, indexes)."""
    out: list[tuple[str, dict]] = []
    hours = range(HOURS)
    for s in range(st.n):
        for h in hours:
            for q in range(st.p):
                out += [("at", {"suspect": s, "place": q, "hour": h}), ("not_at", {"suspect": s, "place": q, "hour": h})]
                out += [("at_either", {"suspect": s, "place": q, "place2": q2, "hour": h}) for q2 in range(q + 1, st.p)]
            out.append(("alone", {"suspect": s, "hour": h}))
            for t in range(s + 1, st.n):
                out += [("together", {"suspect": s, "suspect2": t, "hour": h}), ("apart", {"suspect": s, "suspect2": t, "hour": h})]
        for h, h2 in combinations(hours, 2):
            out += [("stayed", {"suspect": s, "hour": h, "hour2": h2}), ("moved", {"suspect": s, "hour": h, "hour2": h2})]
        for q in range(st.p):
            out += [("visited", {"suspect": s, "place": q}), ("never_at", {"suspect": s, "place": q})]
    out += [("empty", {"place": q, "hour": h}) for q in range(st.p) for h in hours]
    return out


def plain(case: Case, kind: str, i: dict, speaker: int = -1) -> str:
    """A fact in plain words: the clue's text until the Clue Writer words it, and if it can't."""
    names, places, hours = [s.name for s in case.suspects], case.places, case.hours
    S, S2 = names[i["suspect"]] if "suspect" in i else "", names[i["suspect2"]] if "suspect2" in i else ""
    P, P2 = the(places[i["place"]]) if "place" in i else "", the(places[i["place2"]]) if "place2" in i else ""
    H, H2 = hours[i["hour"]] if "hour" in i else "", hours[i["hour2"]] if "hour2" in i else ""
    text = {
        "at": f"{S} was in {P} at {H}.",
        "not_at": f"{S} was not in {P} at {H}.",
        "at_either": f"At {H}, {S} was either in {P} or in {P2}.",
        "together": f"{S} and {S2} were in the same room at {H}.",
        "apart": f"{S} and {S2} were in different rooms at {H}.",
        "alone": f"At {H}, no one else was in the room with {S}.",
        "empty": f"No one was in {P} at {H}.",
        "stayed": f"{S} was in the same room at {H} and at {H2}.",
        "moved": f"{S} was in a different room at {H2} than at {H}.",
        "visited": f"{S} was in {P} at some point in the evening.",
        "never_at": f"{S} never set foot in {P} all evening.",
        "murder_not_at": f"The coroner rules out {H} as the time of death.",
        "murder_before": f"The coroner says the murder happened before {H}.",
        "murder_after": f"The coroner says the murder happened after {H}.",
    }[kind]
    if speaker < 0:
        return text
    return f"{names[speaker]} insists: {text[0].lower() + text[1:] if text.startswith(('At ', 'No ')) else text}"


def fact_text(case: Case, clue: Clue) -> str:
    """A clue's fact in plain words, without who says it."""
    idx, _ = resolve(case, clue, clue.kind, strict=False)
    return plain(case, clue.kind, idx)


def as_clue(case: Case, kind: str, i: dict, speaker: int = -1, herring: bool = False) -> Clue:
    lookup = _lookup(case)
    fields = {f: lookup[f][v] for f, v in i.items()}
    sp = case.suspects[speaker].name if speaker >= 0 else ""
    return Clue(kind=kind, speaker=sp, herring=herring, text=plain(case, kind, i, speaker), **fields)


def plan(bp: Blueprint, difficulty: str, seed: int | None = None, tries: int = 8, seconds: float = 30) -> list[Clue] | None:
    """Clues that pass verify(), with plain text, picked by code. None if no try works out in the
    time (the case's truth may not allow it: too few red herrings, say)."""
    rng = random.Random(seed)
    deadline = time.monotonic() + seconds
    for _ in range(tries):
        if time.monotonic() > deadline:
            return None
        clues = _plan_once(bp, difficulty, rng, deadline)
        if clues and verify(bp, clues, difficulty)["valid"]:
            return clues
    return None


def _weighted(rng: random.Random, items: list, weight, k: int) -> list:
    """k items without repeats, each picked with chance proportional to weight(item)."""
    items, out = list(items), []
    while items and len(out) < k:
        pick = rng.choices(range(len(items)), [weight(x) for x in items])[0]
        out.append(items.pop(pick))
    return out


def _plan_once(bp: Blueprint, difficulty: str, rng: random.Random, deadline: float = float("inf")) -> list[Clue] | None:
    case, level = bp.case, LEVELS[difficulty]
    st = setup(bp, difficulty)
    values, m, k = world(bp)
    liar = liar_index(bp, difficulty)
    truth = (k, m, liar)
    every = every_fact(st)
    true_ = [f for f in every if is_true(f[0], f[1], values, m)]
    giveaway = lambda f: f[0] in ("at", "alone") and f[1]["suspect"] == k and f[1]["hour"] == m  # noqa: E731
    w = lambda f: INTERESTING[f[0]]  # noqa: E731
    chosen: list[tuple[str, dict, int, bool]] = []  # (kind, indexes, speaker, herring)

    # 1. Red herrings: an innocent suspect in the crime room or the weapon source
    pool = [f for f in true_ if f[0] in ("at", "visited") and f[1]["suspect"] != k and implicates(*f, st.crime, st.source)]
    rng.shuffle(pool)
    pool.sort(key=lambda f: f[0] != "visited")  # "was there at some point" reads better than an exact hour
    picked: list = []
    for f in pool:  # different suspects first
        if len(picked) < level["herrings"] and all(f[1]["suspect"] != g[1]["suspect"] for g in picked):
            picked.append(f)
    picked += [f for f in pool if f not in picked][: level["herrings"] - len(picked)]
    if len(picked) < level["herrings"]:
        return None
    chosen += [(kind, i, -1, True) for kind, i in picked]

    # 2. Statements: the liar's lies about themselves, and true statements from others
    if liar >= 0:
        own = lambda f, s: f[1].get("suspect") == s and f[0] not in ("not_at", "at_either", "empty")  # noqa: E731
        lies = [f for f in every if own(f, liar) and not is_true(f[0], f[1], values, m)]
        chosen += [(kind, i, liar, False) for kind, i in _weighted(rng, lies, w, LIAR_STATEMENTS)]
        others = rng.sample([s for s in range(st.n) if s != liar], SPEAKERS - 1)
        for s in others:
            says = [f for f in true_ if own(f, s) and not giveaway(f) and f[0] != "at"]
            chosen += [(kind, i, s, False) for kind, i in _weighted(rng, says, w, 1)]

    # 3. Evidence, until exactly one (killer, hour, liar) is left
    taken = {(kind, tuple(sorted(i.items()))) for kind, i, _, _ in chosen}
    evidence = [f for f in true_ if not giveaway(f) and (f[0], tuple(sorted(f[1].items()))) not in taken]
    facts: Checked = [(kind, i, sp) for kind, i, sp, _ in chosen]
    hi = level["clues"][1]
    try:
        found = answers(st, facts)
    except Tangled:
        return None
    misses = 0
    while found != {truth}:
        if len(facts) >= hi or misses > 3 or time.monotonic() > deadline:
            return None
        direct = sum(1 for kind, _, sp, herring in chosen if kind == "at" and sp < 0 and not herring)
        open_ = [f for f in evidence if f[0] != "at" or direct < level["max_at"]]
        scored = []
        sample = _weighted(rng, open_, w, SAMPLE)
        rest = [f for f in open_ if f not in sample]
        rng.shuffle(rest)
        for j, f in enumerate(sample + rest):  # the sample first; only if it has nothing useful, the rest
            if j >= len(sample) and len(scored) >= 3:
                break
            try:
                after = answers(st, facts + [(f[0], f[1], -1)], among=found)
            except Tangled:  # this fact leaves the search too loose: try others
                continue
            if len(after) < len(found):
                scored.append((len(found) - len(after), f, after))
        if not scored:
            misses += 1
            continue
        # Not always the strongest fact (strong facts make short proofs, and hard wants long chains),
        # but never a weak one: the case must fit in the level's clues
        scored.sort(key=lambda x: -x[0])
        _, f, found = rng.choice([x for x in scored[:3] if x[0] * 2 >= scored[0][0]])
        evidence.remove(f)
        chosen.append((f[0], f[1], -1, False))
        facts.append((f[0], f[1], -1))

    clues = [as_clue(case, kind, i, sp, herring) for kind, i, sp, herring in chosen]
    speakers = {n for n, c in enumerate(clues, 1) if c.speaker}
    clues = trim(bp, clues, difficulty, keep=speakers)
    rng.shuffle(clues)
    return clues


# --- The Clue Reader's view ---


def _key(case: Case, fact, kind: str) -> tuple | None:
    """A fact in comparable form: symmetric pairs sorted, names stripped. None if malformed."""
    if kind == "unclear":
        return None
    idx, bad = resolve(case, fact, kind, strict=False)  # the reader's stray extra fields don't matter
    speaker, bad2 = resolve_speaker(case, fact, kind)
    if bad or bad2:
        return None
    if kind in SYMMETRIC:
        a, b = SYMMETRIC[kind]
        idx[a], idx[b] = sorted((idx[a], idx[b]))
    return (kind, tuple(sorted(idx.items())), speaker)


def compare_reading(case: Case, clues: list[Clue], reading: Reading) -> list[str]:
    """Where the Clue Reader, who saw only the prose, understood a clue differently from its fact."""
    if len(reading.facts) != len(clues):
        return [f"The reader found {len(reading.facts)} facts in {len(clues)} clues: write one fact per clue."]
    problems = []
    for n, (clue, read) in enumerate(zip(clues, reading.facts), 1):
        if _key(case, clue, clue.kind) == _key(case, read, read.kind):
            continue
        heard = "nothing certain" if read.kind == "unclear" else _show(read, read.kind)
        problems.append(
            f"Clue {n}: you meant {_show(clue, clue.kind)}, but a reader who saw only the text understood "
            f"{heard}. Rewrite the text so it states exactly your fact."
        )
    return problems


def _show(fact, kind: str) -> str:
    said = f"{fact.speaker.strip()} says " if getattr(fact, "speaker", "").strip() else "evidence: "
    return said + f"{kind}(" + ", ".join(getattr(fact, f) for f in FIELDS.get(kind, ())) + ")"


def feedback(problems: list[str]) -> str:
    lines = ["The checker rejected these clues:"] + [f"- {p}" for p in problems]
    lines.append("Send the full corrected set of clues, not just the changes.")
    return "\n".join(lines)


def sample_blueprint() -> Blueprint:
    """A small, valid easy case for tests: Aunt Rosa did it at 11 PM in the Study, with a cello
    string from the Music Room. The map is a line, Study - Hall - Music Room, so whoever fetched
    the string had to pass through the Hall: the murder can't be at 10."""
    names = ["Ada Moss", "Bo Reyes", "Aunt Rosa"]
    case = Case(
        title="Test", setting="A ski lodge.", intro="Snow.", victim="Victor Moon.", method="strangled with a cello string",
        weapon="cello string", weapon_source="Music Room", crime_room="Study",
        places=["Hall", "Study", "Music Room"], hours=["9 PM", "10 PM", "11 PM", "12 AM"],
        doors=[Door(place="Hall", place2="Study"), Door(place="Hall", place2="Music Room")],
        suspects=[Suspect(name=n, description="", motive="", secret="") for n in names],
    )  # fmt: skip
    timeline = {
        "Ada Moss": ["Study", "Hall", "Hall", "Hall"],  # in the Study at 9: a red herring
        "Bo Reyes": ["Hall", "Music Room", "Music Room", "Music Room"],  # had access to the strings too
        "Aunt Rosa": ["Music Room", "Hall", "Study", "Hall"],
    }
    truth = Truth(
        killer="Aunt Rosa", murder_hour="11 PM", how_it_happened="",
        timeline=[Whereabouts(suspect=n, places=p) for n, p in timeline.items()],
    )  # fmt: skip
    return Blueprint(case=case, truth=truth)


def sample_hard() -> Blueprint:
    """A valid hard case for tests: five suspects, five rooms, and Cy Lin lies."""
    names = ["Ada Moss", "Bo Reyes", "Cy Lin", "Dee Park", "Aunt Rosa"]
    doors = [("Hall", "Study"), ("Hall", "Music Room"), ("Hall", "Cellar"), ("Cellar", "Garden"), ("Music Room", "Garden")]
    case = Case(
        title="Test", setting="", intro="", victim="Victor Moon.", method="", weapon="cello string",
        weapon_source="Music Room", crime_room="Study", places=["Hall", "Study", "Music Room", "Cellar", "Garden"],
        hours=["9 PM", "10 PM", "11 PM", "12 AM"], doors=[Door(place=a, place2=b) for a, b in doors],
        suspects=[Suspect(name=n, description="", motive="", secret="") for n in names],
    )  # fmt: skip
    timeline = {
        "Ada Moss": ["Study", "Hall", "Hall", "Hall"],
        "Bo Reyes": ["Music Room", "Garden", "Garden", "Garden"],
        "Cy Lin": ["Music Room", "Hall", "Cellar", "Cellar"],
        "Dee Park": ["Cellar", "Garden", "Music Room", "Music Room"],
        "Aunt Rosa": ["Music Room", "Hall", "Study", "Hall"],
    }
    truth = Truth(
        killer="Aunt Rosa", murder_hour="11 PM", liar="Cy Lin", how_it_happened="",
        timeline=[Whereabouts(suspect=n, places=p) for n, p in timeline.items()],
    )  # fmt: skip
    return Blueprint(case=case, truth=truth)


if __name__ == "__main__":
    # Self-check: uv run mystery.py

    start = time.time()
    bp = sample_blueprint()
    assert not check_blueprint(bp, ["a cello", "Aunt Rosa"], "easy"), check_blueprint(bp, ["a cello", "Aunt Rosa"], "easy")
    assert any("exactly 4 suspects" in p for p in check_blueprint(bp, [], "medium")), "medium has 4 suspects"
    assert any("exactly 4 places" in p for p in check_blueprint(bp, [], "medium")), "medium has 4 places"
    assert missing_elements(bp.case, ["twins"]) == ["twins"]
    bp2 = bp.model_copy(deep=True)
    bp2.case.intro = "Rosa's twin sister plays the cellos."
    assert missing_elements(bp2.case, ["twins", "a cello", "Aunt Rosa", "the Rosa"]) == [], "forgiving matching"

    broken = bp.model_copy(deep=True)
    broken.truth.timeline[0].places = ["Hall", "Hall", "Study", "Hall"]
    assert any("alone" in p for p in check_blueprint(broken, [], "easy")), "the killer must be alone"
    broken = bp.model_copy(deep=True)
    broken.truth.timeline[2].places = ["Hall", "Hall", "Study", "Hall"]
    assert any("before" in p for p in check_blueprint(broken, [], "easy")), "the killer must fetch the weapon first"

    # The map: moves go through doors, every room is reachable, and not every pair is joined
    broken = bp.model_copy(deep=True)
    broken.truth.timeline[0].places = ["Study", "Music Room", "Hall", "Hall"]
    assert any("no door joins" in p for p in check_blueprint(broken, [], "easy")), "a move needs a door"
    broken = bp.model_copy(deep=True)
    broken.case.doors.append(Door(place="Study", place2="Music Room"))
    assert any("exactly 2 doors" in p for p in check_blueprint(broken, [], "easy")), "a map with every door is no clue"
    broken.case.doors = [Door(place="Hall", place2="Study"), Door(place="Hall", place2="Study")]
    assert any("twice" in p for p in check_map(broken.case, "easy")) and any("reached" in p for p in check_map(broken.case, "easy"))
    assert "doors join the Hall and the Study; the Hall and the Music Room" in rules(bp.case, "easy")

    # No clues: the map rules out 10 PM (the Music Room is two doors from the Study), so anyone at 11 PM or midnight remains
    everyone = [f"{n} at {h}" for h in ("11 PM", "12 AM") for n in ("Ada Moss", "Bo Reyes", "Aunt Rosa")]
    assert verify(bp, [], "easy")["still_possible"] == everyone, verify(bp, [], "easy")["still_possible"]

    C = lambda kind, text="", **kw: Clue(kind=kind, text=text, **kw)  # noqa: E731
    clues = [
        C("stayed", suspect="Bo Reyes", hour="10 PM", hour2="11 PM"),  # the killer moved from the Hall to the Study: not Bo
        C("never_at", suspect="Ada Moss", place="Music Room"),  # never fetched the string: not Ada
        C("murder_before", hour="12 AM"),  # rules out midnight
    ]
    clues.append(C("moved", suspect="Aunt Rosa", hour="9 PM", hour2="10 PM"))  # true, and every killer did
    report = verify(bp, clues, "easy")
    assert report["valid"] and report["redundant_clues"] == [4], report
    assert trim(bp, clues, "easy") == clues, "easy keeps its spare clues"
    mb = bp.model_copy(deep=True)  # the same case, played on a level that trims
    longer = clues + [C("apart", suspect="Ada Moss", suspect2="Aunt Rosa", hour="9 PM")]
    LEVELS["test"] = LEVELS["easy"] | {"trim": True}
    assert trim(mb, longer, "test") == clues, "trim drops what isn't needed, down to the level's fewest clues"
    del LEVELS["test"]
    assert any("Clue 5 is false" in p for p in verify(bp, clues + [C("visited", suspect="Ada Moss", place="Music Room")], "easy")["problems"])
    assert verify(bp, clues[1:], "easy")["still_possible"] == ["Bo Reyes at 11 PM", "Aunt Rosa at 11 PM"]

    # Nothing outright: no clue gives away the killer at the murder hour, and no single clue decides
    direct = verify(bp, clues + [C("at", suspect="Aunt Rosa", place="Study", hour="11 PM")], "easy")
    assert any("Clue 5 says outright" in p for p in direct["problems"]), direct
    assert any("place a suspect outright" in p for p in verify(bp, clues + [C("at", suspect="Bo Reyes", place="Hall", hour="9 PM")] * 3, "easy")["problems"])

    # Red herrings: true, about an innocent, in the crime room or the weapon source
    H = lambda kind, **kw: C(kind, herring=True, **kw)  # noqa: E731
    assert verify(bp, clues + [H("at", suspect="Ada Moss", place="Study", hour="9 PM")], "easy")["herrings"] == [5]
    report = verify(bp, clues + [H("visited", suspect="Aunt Rosa", place="Music Room"), H("not_at", suspect="Bo Reyes", place="Hall", hour="10 PM")], "easy")
    assert any("about the killer" in p for p in report["problems"]) and any("Clue 6" in p and "doesn't put" in p for p in report["problems"]), report

    # Hard: five suspects, five rooms, no murder-time clues, and Cy Lin lies in everything he says
    hb = sample_hard()
    assert not check_blueprint(hb, [], "hard"), check_blueprint(hb, [], "hard")
    assert any("Only hard cases have a liar" in p for p in check_blueprint(hb, [], "medium"))
    hard = [
        H("visited", suspect="Bo Reyes", place="Music Room"),
        H("visited", suspect="Ada Moss", place="Study"),
        C("at", speaker="Cy Lin", suspect="Cy Lin", place="Garden", hour="10 PM"),  # a lie
        C("apart", speaker="Cy Lin", suspect="Aunt Rosa", suspect2="Ada Moss", hour="10 PM"),  # a lie
        C("stayed", speaker="Ada Moss", suspect="Ada Moss", hour="10 PM", hour2="11 PM"),
        C("never_at", suspect="Bo Reyes", place="Hall"),
        C("together", speaker="Dee Park", suspect="Dee Park", suspect2="Bo Reyes", hour="10 PM"),
        C("never_at", suspect="Cy Lin", place="Garden"),  # evidence that exposes the liar
        C("at", speaker="Ada Moss", suspect="Cy Lin", place="Cellar", hour="11 PM"),
        C("empty", place="Study", hour="12 AM"),  # nobody was killed at midnight
    ]
    report = verify(hb, hard, "hard")
    assert report["valid"], report
    exposed = hard[:7] + hard[8:]  # without the evidence, Ada might be the liar, and the killer
    report = verify(hb, exposed, "hard")
    assert not report["valid"] and "Ada Moss at 11 PM" in report["still_possible"], report
    truthful = hard[:2] + [C("at", speaker="Cy Lin", suspect="Cy Lin", place="Hall", hour="10 PM")] + hard[3:]
    assert any("is the liar: it must be false" in p for p in verify(hb, truthful, "hard")["problems"])
    assert any("say when the murder happened" in p for p in verify(hb, hard + [C("murder_after", hour="10 PM")], "hard")["problems"])
    quiet = [c for c in hard if c.speaker != "Cy Lin"]
    assert any("needs at least 2 statements" in p for p in verify(hb, quiet, "hard")["problems"])

    # The safety net: from too few clues (one false, one typo) to a case with exactly one answer
    fixed, added = complete(bp, [clues[0], C("never_at", suspect="Bo Reyes", place="Music Room"), C("at", suspect="Rosa", place="Hall", hour="9 PM")], "easy")
    assert added and verify(bp, fixed, "easy")["still_possible"] == ["Aunt Rosa at 11 PM"], fixed
    fixed, added = complete(hb, hard[:2], "hard")  # no statements at all: the net gives the liar one
    st = setup(hb, "hard")
    assert answers(st, check_clues(hb, fixed, "hard")[1]) == {(4, 2, 2)}, fixed
    fixed, added = complete(hb, exposed, "hard")  # two possible liars: the net exposes the real one
    assert answers(st, check_clues(hb, fixed, "hard")[1]) == {(4, 2, 2)}, fixed

    # The plan (hard): code picks facts that pass every check, and their plain wording reads right
    planned = plan(hb, "hard", seed=1)
    assert planned and verify(hb, planned, "hard")["valid"], planned
    assert sum(1 for c in planned if norm(c.speaker) == "cy lin") >= LIAR_STATEMENTS and sum(c.herring for c in planned) >= 2
    assert all(c.text == plain(hb.case, c.kind, resolve(hb.case, c, c.kind)[0], resolve_speaker(hb.case, c, c.kind)[0]) for c in planned)

    # A timeline that fits a second answer can't be solved without murder-time clues
    twice = hb.model_copy(deep=True)
    twice.truth.timeline[3].places = ["Music Room", "Hall", "Hall", "Study"]  # Dee: weapon, then alone in the Study at midnight
    assert any("could just as well have happened then" in p for p in check_blueprint(twice, [], "hard")), check_blueprint(twice, [], "hard")

    # The reader: same facts match (symmetric pairs in either order), a different reading doesn't
    same = Reading(facts=[ReadFact(**c.model_dump(exclude={"text", "herring"})) for c in hard])
    same.facts[3].suspect, same.facts[3].suspect2 = "Ada Moss", "Aunt Rosa"
    assert compare_reading(hb.case, hard, same) == []
    same.facts[4].speaker, same.facts[4].place = "ada moss", "Hall"  # case and a stray field don't matter
    assert compare_reading(hb.case, hard, same) == []
    other = same.model_copy(deep=True)
    other.facts[4] = ReadFact(kind="unclear")
    other.facts[2].speaker = ""  # read as evidence, not Cy's claim
    problems = compare_reading(hb.case, hard, other)
    assert len(problems) == 2 and problems[0].startswith("Clue 3") and "nothing certain" in problems[1], problems

    print(f"mystery.py: all checks passed in {time.time() - start:.2f}s.")
