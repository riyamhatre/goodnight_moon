"""The mystery engine: plain Python, no LLM.

A case has 4 to 6 suspects (more on harder levels), 4 places and a 3-hour window. Every hour, each suspect was in one place
(two can share a place). The rules every guest knows:
  1. The murder happened in the crime room during one of the hours, and at that hour the killer
     was the only suspect in the crime room.
  2. The weapon came from another room, the weapon source, so the killer was there at some
     earlier hour. (So the murder can't be in the first hour.)

The Case Architect writes the truth. check_blueprint() makes sure it follows the rules. The Clue
Writer writes clues, each stored twice: as prose for the guests and as a fact this file checks.
solve() works out every (killer, hour) pair the facts still allow. A case is fair when exactly one
pair is left.

The solver: up to 18 variables (where each suspect was each hour), 4 values each. Clues can link hours
("stayed put") and suspects ("together"), so the hours can't be solved separately. For each
(killer, hour) candidate we ask: is there any timeline where every fact and rule holds? Arc
consistency prunes each variable's possible places, then a small backtracking search finishes the
job. Every answer is exact.
"""

import re
from itertools import combinations, product
from typing import Literal

from pydantic import BaseModel, Field

PLACES, HOURS = 4, 3
MAX_ELEMENTS, MAX_ELEMENT_CHARS = 5, 40
# What each difficulty asks for, all checked in code:
# - suspects: more suspects, more to rule out.
# - herrings: the fewest red herrings, true clues that put an innocent suspect where the murder
#   happened or where the weapon came from. They look like evidence and prove nothing.
# - min_proof: the fewest clues that may decide the case on their own (1 = no limit). Hard cases
#   need chains of three or more.
# - clues: how many clues, at least and at most.
LEVELS = {
    "easy": {"suspects": 4, "herrings": 0, "min_proof": 1, "clues": (5, 10)},
    "medium": {"suspects": 5, "herrings": 2, "min_proof": 2, "clues": (6, 13)},
    "hard": {"suspects": 6, "herrings": 3, "min_proof": 3, "clues": (8, 16)},
}


# --- What the Case Architect fills in (structured output) ---


class Suspect(BaseModel):
    name: str = Field(description="Full name, unique in the case.")
    description: str = Field(description="One sentence: who they are.")
    motive: str = Field(description="One sentence: why they might have wanted the victim dead.")
    secret: str = Field(description="One sentence: something they're hiding that isn't the murder. A red herring.")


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
    places: list[str] = Field(description="Exactly 4 places, short names. Includes the crime room and the weapon source.")
    hours: list[str] = Field(description="Exactly 3 consecutive hours, in order, e.g. ['9 PM', '10 PM', '11 PM'].")
    suspects: list[Suspect] = Field(description="Exactly as many suspects as the instructions ask for.")


class Whereabouts(BaseModel):
    suspect: str = Field(description="A suspect's full name.")
    places: list[str] = Field(description="Where they were each hour, in the same order as hours: 3 places.")


class Truth(BaseModel):
    """What really happened. Only the host and the Clue Writer see it."""

    killer: str = Field(description="One suspect's full name.")
    murder_hour: str = Field(description="One of the hours, but not the first: the killer fetched the weapon earlier.")
    timeline: list[Whereabouts] = Field(description="One entry per suspect.")
    how_it_happened: str = Field(description="Three or four sentences for the reveal: how and why the killer did it.")


class Blueprint(BaseModel):
    case: Case
    truth: Truth


def the(place: str) -> str:
    """'the Study', but not 'the The Study'."""
    return place if place.lower().startswith("the ") else f"the {place}"


def rules(case: Case) -> str:
    """The rules every guest and detective is told."""
    crime = the(case.crime_room)
    return (
        "Each hour, every suspect was in exactly one place; two suspects can share a place. "
        f"The murder happened in {crime} during one of the hours, and at that hour the killer "
        f"was the only suspect in {crime}. The {case.weapon} came from {the(case.weapon_source)}, "
        "so the killer was there at some earlier hour."
    )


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


def resolve(case: Case, fact, kind: str) -> tuple[dict, list[str]]:
    """Turn a fact's names into indexes. Returns (indexes, problems)."""
    lookup = _lookup(case)
    idx, problems = {}, []
    for f in FIELDS[kind]:
        value = getattr(fact, f).strip()
        if value not in lookup[f]:
            problems.append(f"{f} {value!r} is not in the case. Use one of: {', '.join(lookup[f])}.")
        else:
            idx[f] = lookup[f].index(value)
    for f in lookup:
        if f not in FIELDS[kind] and getattr(fact, f).strip():
            problems.append(f"{kind} doesn't use {f}: leave it empty.")
    if kind in SYMMETRIC:
        a, b = SYMMETRIC[kind]
        if a in idx and b in idx and idx[a] == idx[b]:
            problems.append(f"{kind} needs two different {a}s.")
    return idx, problems


# --- Facts as constraints on the timeline ---
#
# The timeline is (suspects x HOURS) variables; variable s * HOURS + h is where suspect s was during
# hour h. A constraint is (scope, test): the variables it reads, and a test of their values.

Constraint = tuple[tuple[int, ...], object]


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


def candidate(killer: int, hour: int, crime: int, source: int, n: int) -> list[Constraint] | None:
    """The rules, for one (killer, murder hour) guess. None if the guess breaks them outright."""
    if hour == 0:  # the killer needs an earlier hour to fetch the weapon
        return None
    cons: list[Constraint] = [((_var(killer, hour),), lambda x: x[0] == crime)]
    cons += [((_var(s, hour),), lambda x: x[0] != crime) for s in range(n) if s != killer]
    cons.append((tuple(_var(killer, t) for t in range(hour)), lambda x: source in x))
    return cons


# --- The solver ---


def satisfiable(cons: list[Constraint], n: int) -> bool:
    """Is there any timeline for n suspects that meets every constraint?"""
    domains = [tuple(range(PLACES)) for _ in range(n * HOURS)]
    rest = []
    for scope, test in cons:  # one-variable constraints just narrow that variable's places
        if len(scope) == 1:
            domains[scope[0]] = tuple(v for v in domains[scope[0]] if test((v,)))
            if not domains[scope[0]]:
                return False
        else:
            rest.append((scope, test))
    return _search(domains, rest)


def _search(domains: list[tuple], cons: list[Constraint]) -> bool:
    domains = list(domains)
    if not _propagate(domains, cons):
        return False
    open_ = [v for v, d in enumerate(domains) if len(d) > 1]
    if not open_:
        return True  # every variable has one value, and propagation checked every constraint
    v = min(open_, key=lambda v: len(domains[v]))
    for value in domains[v]:
        trial = list(domains)
        trial[v] = (value,)
        if _search(trial, cons):
            return True
    return False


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


Checked = list[tuple[str, dict]]  # facts as (kind, indexes)


def solve(crime: int, source: int, facts: Checked, n: int) -> set[tuple[int, int]]:
    """Every (killer, murder hour) pair the facts and the rules allow, with n suspects."""
    base = [c for kind, i in facts for c in constraints(kind, i, n)]
    hours = [m for m in range(HOURS) if all(holds_murder(k, i, m) for k, i in facts if k in MURDER_KINDS)]
    pairs = set()
    for m in hours:
        for k in range(n):
            rules_ = candidate(k, m, crime, source, n)
            if rules_ is not None and satisfiable(base + rules_, n):
                pairs.add((k, m))
    return pairs


def pins(crime: int, source: int, facts: Checked, truth: tuple[int, int], n: int) -> bool:
    """Do these facts rule out every pair but the truth? Faster than solve(): stops at the first
    other pair that still fits."""
    base = [c for kind, i in facts for c in constraints(kind, i, n)]
    for m in range(HOURS):
        if not all(holds_murder(k, i, m) for k, i in facts if k in MURDER_KINDS):
            continue
        for k in range(n):
            if (k, m) == truth:
                continue
            rules_ = candidate(k, m, crime, source, n)
            if rules_ is not None and satisfiable(base + rules_, n):
                return False
    return True


# --- The truth ---


def world(bp: Blueprint) -> tuple[list[int], int, int]:
    """The truth as indexes: (every timeline variable's place, murder hour, killer). Assumes
    check_blueprint passed."""
    case, truth = bp.case, bp.truth
    where = {w.suspect.strip(): w.places for w in truth.timeline}
    values = [case.places.index(where[s.name][h].strip()) for s in case.suspects for h in range(HOURS)]
    return values, case.hours.index(truth.murder_hour.strip()), [s.name for s in case.suspects].index(truth.killer.strip())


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
    problems = []
    for label, items, n in [("suspects", names, LEVELS[difficulty]["suspects"]), ("places", case.places, PLACES), ("hours", case.hours, HOURS)]:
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


def check_clues(bp: Blueprint, clues: list[Clue]) -> tuple[list[str], Checked, list[int]]:
    """Each clue on its own: well formed and true. Returns (problems, good facts, their clue numbers)."""
    values, murder_hour, _ = world(bp)
    problems, good, numbers = [], [], []
    for n, clue in enumerate(clues, 1):
        idx, bad = resolve(bp.case, clue, clue.kind)
        if bad:
            problems += [f"Clue {n}: {b}" for b in bad]
        elif not is_true(clue.kind, idx, values, murder_hour):
            problems.append(f"Clue {n} is false: it contradicts what really happened. Rewrite or drop it.")
        else:
            good.append((clue.kind, idx))
            numbers.append(n)
    return problems, good, numbers


def implicates(kind: str, i: dict, crime: int, source: int) -> bool:
    """Does this fact put its suspect in the crime room or the weapon source?"""
    if kind in ("at", "visited"):
        return i["place"] in (crime, source)
    if kind == "at_either":
        return i["place"] in (crime, source) or i["place2"] in (crime, source)
    return False


def check_herrings(bp: Blueprint, clues: list[Clue], facts: Checked, numbers: list[int], need: int) -> tuple[list[str], list[int]]:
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
        kind, i = checked[n]
        if i.get("suspect") == killer:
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


def verify(bp: Blueprint, clues: list[Clue], difficulty: str) -> dict:
    """Check clues against the truth. The verdict, and feedback a model can act on.

    valid: every clue is well formed and true, the number of clues fits the difficulty, there are
    enough red herrings, exactly one (killer, hour) pair fits, and no set of fewer than the
    difficulty's min_proof clues decides the case on its own.
    """
    case = bp.case
    level = LEVELS[difficulty]
    n = len(case.suspects)
    _, murder_hour, killer = world(bp)
    truth = (killer, murder_hour)
    crime, source = case.places.index(case.crime_room), case.places.index(case.weapon_source)
    problems: list[str] = []
    lo, hi = level["clues"]
    if not lo <= len(clues) <= hi:
        problems.append(f"Write between {lo} and {hi} clues, not {len(clues)}.")

    bad, facts, numbers = check_clues(bp, clues)
    problems += bad
    bad, herrings = check_herrings(bp, clues, facts, numbers, level["herrings"])
    problems += bad

    pairs = solve(crime, source, facts, n)
    still = [f"{case.suspects[s].name} at {case.hours[h]}" for s, h in sorted(pairs, key=lambda p: (p[1], p[0]))]
    if len(pairs) > 1:
        problems.append(
            "The clues don't decide it. Still possible (killer at murder hour): " + "; ".join(still) + ". "
            "Add or tighten clues to rule out all but the truth."
        )

    shortest = None  # the fewest clues that decide it, if fewer than the difficulty allows
    if len(pairs) == 1:
        for size in range(1, level["min_proof"]):
            for combo in combinations(range(len(facts)), size):
                if pins(crime, source, [facts[j] for j in combo], truth, n):
                    shortest = [numbers[j] for j in combo]
                    break
            if shortest:
                break
    if shortest:
        which = f"Clue {shortest[0]} alone decides" if len(shortest) == 1 else "Clues " + " and ".join(map(str, shortest)) + " alone decide"
        problems.append(f"{which} the case: too direct for {difficulty}. Make one of them less direct, or replace it.")

    redundant = []
    if len(pairs) == 1:
        redundant = [numbers[j] for j in range(len(facts)) if pins(crime, source, facts[:j] + facts[j + 1 :], truth, n)]

    return {"valid": not problems, "problems": problems, "still_possible": still, "redundant_clues": redundant, "herrings": herrings}


def complete(bp: Blueprint, clues: list[Clue]) -> tuple[list[Clue], list[int]]:
    """The safety net: keep the clues that are well formed and true, then add plain clues until
    exactly one answer is left. Always succeeds, because each added clue is true and rules out at
    least one wrong (killer, hour) pair. Returns (clues, the numbers of the added ones)."""
    case = bp.case
    values, m, k = world(bp)
    crime, source = case.places.index(case.crime_room), case.places.index(case.weapon_source)
    _, facts, numbers = check_clues(bp, clues)
    kept = [clues[n - 1] for n in numbers]
    names, hours, places = [s.name for s in case.suspects], case.hours, case.places
    added = []
    while True:
        wrong = sorted(solve(crime, source, facts, len(names)) - {(k, m)}, key=lambda p: (p[1] != m, p))
        if not wrong:
            break
        s, h = wrong[0]
        if s != k and source not in [values[_var(s, t)] for t in range(HOURS)]:
            clue = Clue(kind="never_at", suspect=names[s], place=places[source],
                        text=f"{names[s]} never set foot in the {places[source]} all evening.")  # fmt: skip
        elif values[_var(s, h)] != crime:
            clue = Clue(kind="not_at", suspect=names[s], place=places[crime], hour=hours[h],
                        text=f"A witness swears {names[s]} was nowhere near the {places[crime]} at {hours[h]}.")  # fmt: skip
        else:  # s really was alone in the crime room at h, but h isn't the murder hour
            clue = Clue(kind="murder_not_at", hour=hours[h], text=f"The coroner rules out {hours[h]} as the time of death.")
        idx, _ = resolve(case, clue, clue.kind)
        facts.append((clue.kind, idx))
        kept.append(clue)
        added.append(len(kept))
    return kept, added


# --- The Clue Reader's view ---


def _key(case: Case, fact, kind: str) -> tuple | None:
    """A fact in comparable form: symmetric pairs sorted, names stripped. None if malformed."""
    if kind == "unclear":
        return None
    idx, bad = resolve(case, fact, kind)
    if bad:
        return None
    if kind in SYMMETRIC:
        a, b = SYMMETRIC[kind]
        idx[a], idx[b] = sorted((idx[a], idx[b]))
    return (kind, tuple(sorted(idx.items())))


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
    return f"{kind}(" + ", ".join(getattr(fact, f) for f in FIELDS.get(kind, ())) + ")"


def feedback(problems: list[str]) -> str:
    lines = ["The checker rejected these clues:"] + [f"- {p}" for p in problems]
    lines.append("Send the full corrected set of clues, not just the changes.")
    return "\n".join(lines)


def sample_blueprint() -> Blueprint:
    """A small, valid case for tests: Aunt Rosa did it at 10 PM in the Study, with a cello string
    from the Music Room."""
    names = ["Ada Moss", "Bo Reyes", "Cy Lin", "Aunt Rosa"]
    case = Case(
        title="Test", setting="A ski lodge.", intro="Snow.", victim="Victor Moon.", method="strangled with a cello string",
        weapon="cello string", weapon_source="Music Room", crime_room="Study",
        places=["Hall", "Study", "Music Room", "Cellar"], hours=["9 PM", "10 PM", "11 PM"],
        suspects=[Suspect(name=n, description="", motive="", secret="") for n in names],
    )  # fmt: skip
    timeline = {
        "Ada Moss": ["Study", "Hall", "Hall"],  # in the Study at 9: a red herring
        "Bo Reyes": ["Music Room", "Hall", "Cellar"],  # had access to the strings too
        "Cy Lin": ["Cellar", "Music Room", "Study"],
        "Aunt Rosa": ["Music Room", "Study", "Cellar"],
    }
    truth = Truth(
        killer="Aunt Rosa", murder_hour="10 PM", how_it_happened="",
        timeline=[Whereabouts(suspect=n, places=p) for n, p in timeline.items()],
    )  # fmt: skip
    return Blueprint(case=case, truth=truth)


if __name__ == "__main__":
    # Self-check: uv run mystery.py
    import time

    start = time.time()
    bp = sample_blueprint()
    assert not check_blueprint(bp, ["a cello", "Aunt Rosa"], "easy"), check_blueprint(bp, ["a cello", "Aunt Rosa"], "easy")
    assert any("exactly 5 suspects" in p for p in check_blueprint(bp, [], "medium")), "medium has 5 suspects"
    assert missing_elements(bp.case, ["twins"]) == ["twins"]
    bp2 = bp.model_copy(deep=True)
    bp2.case.intro = "Rosa's twin sister plays the cellos."
    assert missing_elements(bp2.case, ["twins", "a cello", "Aunt Rosa", "the Rosa"]) == [], "forgiving matching"

    broken = bp.model_copy(deep=True)
    broken.truth.timeline[0].places[1] = "Study"
    assert any("alone" in p for p in check_blueprint(broken, [], "easy")), "the killer must be alone"
    broken = bp.model_copy(deep=True)
    broken.truth.timeline[3].places[0] = "Hall"
    assert any("before" in p for p in check_blueprint(broken, [], "easy")), "the killer must fetch the weapon first"

    # No clues: the rules alone rule out 9 PM, so 4 suspects x 2 hours remain
    assert len(verify(bp, [], "easy")["still_possible"]) == 8

    C = lambda kind, text="", **kw: Clue(kind=kind, text=text, **kw)  # noqa: E731
    clues = [
        C("murder_before", hour="11 PM"),  # it was 10 PM
        C("together", suspect="Ada Moss", suspect2="Bo Reyes", hour="10 PM"),  # neither alone in the Study
        C("not_at", suspect="Ada Moss", place="Study", hour="10 PM"),
        C("never_at", suspect="Cy Lin", place="Study"),  # false! Cy was in the Study at 11
    ]
    assert any("Clue 4 is false" in p for p in verify(bp, clues, "easy")["problems"])
    clues[3] = C("moved", suspect="Cy Lin", hour="9 PM", hour2="10 PM")  # true but doesn't clear Cy
    report = verify(bp, clues + [C("visited", suspect="Aunt Rosa", place="Cellar")], "easy")
    assert not report["valid"] and report["still_possible"] == ["Cy Lin at 10 PM", "Aunt Rosa at 10 PM"], report
    clues.append(C("at", suspect="Cy Lin", place="Music Room", hour="10 PM"))
    report = verify(bp, clues, "easy")
    assert report["valid"], report
    # Redundant: 3 (Ada with Bo at 10 already means she wasn't alone in the Study) and 4 (Cy moved)
    assert report["redundant_clues"] == [3, 4], report

    # Hard needs chains of 3+: no pair of these decides it, but "Rosa was in the Study at 10" plus clue 1 does
    assert not any("decide" in p for p in verify(bp, clues, "hard")["problems"])
    direct = verify(bp, clues + [C("at", suspect="Aunt Rosa", place="Study", hour="10 PM")], "hard")
    assert any(p.startswith("Clues 1 and 6 alone decide") for p in direct["problems"]), direct

    # Red herrings: true, about an innocent, in the crime room or the weapon source
    H = lambda kind, **kw: C(kind, herring=True, **kw)  # noqa: E731
    herrings = [
        H("at", suspect="Ada Moss", place="Study", hour="9 PM"),  # innocent, in the crime room at 9
        H("visited", suspect="Bo Reyes", place="Music Room"),  # innocent, at the weapon source
    ]
    report = verify(bp, clues + herrings, "medium")
    assert report["herrings"] == [6, 7] and not any("herring" in p for p in report["problems"]), report
    report = verify(bp, clues + herrings[:1], "medium")
    assert any("at least 2 red herrings (you have 1)" in p for p in report["problems"]), report
    report = verify(bp, clues + [H("visited", suspect="Aunt Rosa", place="Music Room"), H("not_at", suspect="Cy Lin", place="Hall", hour="9 PM")], "medium")
    assert any("about the killer" in p for p in report["problems"]) and any("Clue 7" in p and "doesn't put" in p for p in report["problems"]), report
    assert "herring" not in str(compare_reading(bp.case, herrings, Reading(facts=[ReadFact(**h.model_dump(exclude={"text", "herring"})) for h in herrings])))

    # The safety net: from too few clues (one false, one typo) to a case with exactly one answer
    fixed, added = complete(bp, [clues[0], C("never_at", suspect="Cy Lin", place="Study"), C("at", suspect="Rosa", place="Hall", hour="9 PM")])
    assert added and verify(bp, fixed, "easy")["still_possible"] == ["Aunt Rosa at 10 PM"], fixed

    # The reader: same facts match (symmetric pairs in either order), a different reading doesn't
    same = Reading(facts=[ReadFact(**c.model_dump(exclude={"text"})) for c in clues])
    same.facts[1].suspect, same.facts[1].suspect2 = "Bo Reyes", "Ada Moss"
    assert compare_reading(bp.case, clues, same) == []
    other = same.model_copy(deep=True)
    other.facts[4] = ReadFact(kind="unclear")
    other.facts[2] = ReadFact(kind="not_at", suspect="Ada Moss", place="Study", hour="9 PM")
    problems = compare_reading(bp.case, clues, other)
    assert len(problems) == 2 and problems[0].startswith("Clue 3") and "nothing certain" in problems[1], problems

    print(f"mystery.py: all checks passed in {time.time() - start:.2f}s.")
