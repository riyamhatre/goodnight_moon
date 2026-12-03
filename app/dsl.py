"""The clue fact DSL: parse, resolve names, and evaluate against the ground truth.

A clue's `fact` is a string like

    at("Aunt Rosa", "Wine Cellar", "10pm")
    either(no_access("Twin Pip", "cello"), not_at("Twin Pip", "Ballroom", "11pm"))

Grammar (deliberately tiny so the solver stays simple):

    fact := NAME "(" arg ("," arg)* ")"
    arg  := quoted string | bare words | fact          (facts only inside either)

Fact kinds and their argument types:

    at(person, location, time)          person was at location during time
    not_at(person, location, time)      person was NOT at location during time
    together(person, person, time)      both were in the same location during time
    had_access(person, weapon)          person could get to weapon
    no_access(person, weapon)           person could not get to weapon
    crime_location(location)            Moon was killed here
    crime_time(time)                    Moon was killed during this time slot
    crime_weapon(weapon)                Moon was killed with this
    either(fact, fact)                  at least one of the two is true

We store facts as strings (not nested JSON) because LLMs write one-line expressions far more
reliably than recursive JSON schemas, and because "is every fact parseable?" becomes a real check.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union

from app.schemas import GroundTruth, norm

# kind -> argument types, in order. "fact" means a nested fact (only either uses it).
SIGNATURES: dict[str, tuple[str, ...]] = {
    "at": ("person", "location", "time"),
    "not_at": ("person", "location", "time"),
    "together": ("person", "person", "time"),
    "had_access": ("person", "weapon"),
    "no_access": ("person", "weapon"),
    "crime_location": ("location",),
    "crime_time": ("time",),
    "crime_weapon": ("weapon",),
    "either": ("fact", "fact"),
}


class FactError(ValueError):
    """A fact that can't be parsed or refers to names that aren't in the case."""


# --------------------------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Atom:
    """Any non-either fact: a kind plus its (string) arguments."""

    kind: str
    args: tuple[str, ...]

    def __str__(self) -> str:
        return f"{self.kind}(" + ", ".join(f'"{a}"' for a in self.args) + ")"


@dataclass(frozen=True)
class Either:
    left: "Fact"
    right: "Fact"

    @property
    def kind(self) -> str:
        return "either"

    def __str__(self) -> str:
        return f"either({self.left}, {self.right})"


Fact = Union[Atom, Either]


# --------------------------------------------------------------------------------------------
# Parsing (string -> AST)
# --------------------------------------------------------------------------------------------


class _Parser:
    """Recursive-descent parser over a single fact string."""

    def __init__(self, text: str):
        self.s = text.strip()
        self.i = 0

    def parse(self) -> Fact:
        if not self.s:
            raise FactError("empty fact")
        fact = self._fact()
        self._ws()
        if self.i != len(self.s):
            raise FactError(f"unexpected text after the fact: {self.s[self.i:]!r}")
        return fact

    def _ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def _peek(self) -> str:
        self._ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def _expect(self, ch: str) -> None:
        if self._peek() != ch:
            got = self.s[self.i:self.i + 10] or "end of text"
            raise FactError(f"expected {ch!r} but found {got!r}")
        self.i += 1

    def _name(self) -> str:
        self._ws()
        start = self.i
        while self.i < len(self.s) and (self.s[self.i].isalnum() or self.s[self.i] == "_"):
            self.i += 1
        return self.s[start:self.i].lower()

    def _fact(self) -> Fact:
        kind = self._name()
        if kind not in SIGNATURES:
            raise FactError(f"unknown fact kind {kind!r}; use one of: {', '.join(SIGNATURES)}")
        self._expect("(")
        types = SIGNATURES[kind]
        args: list = []
        for n, t in enumerate(types):
            if n:
                self._expect(",")
            args.append(self._fact() if t == "fact" else self._string())
        if self._peek() == ",":
            raise FactError(f"{kind} takes {len(types)} arguments")
        self._expect(")")
        if kind == "either":
            return Either(args[0], args[1])
        return Atom(kind, tuple(args))

    def _string(self) -> str:
        """A quoted string ("..." or '...'), or bare words up to the next comma/paren."""
        q = self._peek()
        if q in ('"', "'"):
            self.i += 1
            end = self.s.find(q, self.i)
            if end < 0:
                raise FactError("unclosed quote")
            value, self.i = self.s[self.i:end], end + 1
        else:
            start = self.i
            while self.i < len(self.s) and self.s[self.i] not in ",()":
                self.i += 1
            value = self.s[start:self.i]
        value = " ".join(value.split())
        if not value:
            raise FactError("empty argument")
        return value


def parse(text: str) -> Fact:
    """Parse one fact string. Raises FactError with a readable message."""
    return _Parser(text).parse()


# --------------------------------------------------------------------------------------------
# Resolving names (AST with free text -> AST with the case's exact spellings)
# --------------------------------------------------------------------------------------------


class Universe:
    """The names a fact may refer to, taken from the ground truth."""

    def __init__(self, persons: list[str], locations: list[str], times: list[str], weapons: list[str]):
        self.lists = {"person": persons, "location": locations, "time": times, "weapon": weapons}
        self._index = {t: {norm(n): n for n in names} for t, names in self.lists.items()}

    @classmethod
    def of(cls, truth: GroundTruth) -> "Universe":
        return cls(truth.suspect_names, truth.locations, truth.time_slots, truth.weapon_names)

    def canonical(self, kind: str, value: str) -> str:
        found = self._index[kind].get(norm(value))
        if found is None:
            raise FactError(f"{value!r} is not a {kind} in this case; valid: {', '.join(self.lists[kind])}")
        return found


def resolve(fact: Fact, universe: Universe) -> Fact:
    """Replace every argument with the case's exact spelling, or raise FactError."""
    if isinstance(fact, Either):
        return Either(resolve(fact.left, universe), resolve(fact.right, universe))
    types = SIGNATURES[fact.kind]
    args = tuple(universe.canonical(t, a) for t, a in zip(types, fact.args))
    if fact.kind == "together" and args[0] == args[1]:
        raise FactError("together needs two different people")
    return Atom(fact.kind, args)


def parse_and_resolve(text: str, universe: Universe) -> Fact:
    return resolve(parse(text), universe)


# --------------------------------------------------------------------------------------------
# Evaluating a resolved fact against the ground truth (used for Check A)
# --------------------------------------------------------------------------------------------


def holds(fact: Fact, truth: GroundTruth) -> bool:
    """Is this (resolved) fact true in the ground truth?"""
    if isinstance(fact, Either):
        return holds(fact.left, truth) or holds(fact.right, truth)
    a = fact.args
    match fact.kind:
        case "at":
            return truth.location_of(a[0], a[2]) == a[1]
        case "not_at":
            return truth.location_of(a[0], a[2]) != a[1]
        case "together":
            la, lb = truth.location_of(a[0], a[2]), truth.location_of(a[1], a[2])
            return la is not None and la == lb
        case "had_access":
            return truth.has_access(a[0], a[1])
        case "no_access":
            return not truth.has_access(a[0], a[1])
        case "crime_location":
            return norm(truth.crime_location) == norm(a[0])
        case "crime_time":
            return norm(truth.crime_time) == norm(a[0])
        case "crime_weapon":
            return norm(truth.weapon) == norm(a[0])
    raise FactError(f"unknown kind {fact.kind}")


def explain_false(fact: Fact, truth: GroundTruth) -> str:
    """A one-line reason a fact is false in the ground truth, for the Clue Writer's feedback."""
    if isinstance(fact, Either):
        return f"neither part is true ({explain_false(fact.left, truth)}; {explain_false(fact.right, truth)})"
    a = fact.args
    match fact.kind:
        case "at" | "not_at":
            return f"{a[0]} was actually in {truth.location_of(a[0], a[2])} at {a[2]}"
        case "together":
            return (f"at {a[2]}, {a[0]} was in {truth.location_of(a[0], a[2])} "
                    f"and {a[1]} was in {truth.location_of(a[1], a[2])}")
        case "had_access" | "no_access":
            return f"{a[0]} {'had' if truth.has_access(a[0], a[1]) else 'did not have'} access to {a[1]}"
        case "crime_location":
            return f"the crime was in {truth.crime_location}"
        case "crime_time":
            return f"the crime was at {truth.crime_time}"
        case "crime_weapon":
            return f"the weapon was {truth.weapon}"
    return "false in the ground truth"
