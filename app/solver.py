"""The deterministic referee: proves (or disproves) that a case has exactly one solution.

No LLM is involved here. Given the Case Architect's ground truth and the Clue Writer's clues:

  0. validate_ground_truth: the hidden truth must itself be well formed (the killer was at the
     crime scene at the crime time and could reach the weapon, every suspect is somewhere at every
     time, the victim is Moon, ...).
  1. Parse every clue's fact with the DSL (app/dsl.py).
  2. Check A: every fact must be TRUE in the ground truth. Clues may mislead, never lie.
  3. Check B: model the case in z3 with everything unknown:
        loc[s][t]   where suspect s was at time t       (Int, one of the locations)
        acc[s][w]   whether suspect s could reach w     (Bool)
        killer, crime_location, crime_time, crime_weapon (Int)
     Base rules every player knows:
        the killer was at the crime location at the crime time, and had access to the weapon.
     Then for each suspect s we ask z3: is (base rules AND all clues AND killer = s) satisfiable?
     The case is VALID only if exactly one suspect survives and it is the true killer.
  4. For every eliminated suspect, z3's unsat core tells us WHICH clues rule them out. We shrink
     it to a minimal set; the reveal page shows it and the Clue Writer gets precise feedback.
"""

from __future__ import annotations

import json
import re

import z3

from app import dsl
from app.dsl import Atom, Either, Fact, FactError, Universe
from app.schemas import (
    VICTIM_NAME,
    Clue,
    ClueProblem,
    Elimination,
    GroundTruth,
    SolverReport,
    norm,
    same,
)

# Size limits from the spec. Tests may pass their own.
LIMITS = {"suspects": (4, 6), "locations": (4, 6), "time_slots": (2, 3), "weapons": (3, 5)}


# --------------------------------------------------------------------------------------------
# Step 0: is the ground truth itself well formed?
# --------------------------------------------------------------------------------------------


def validate_ground_truth(truth: GroundTruth, limits: dict = LIMITS) -> list[str]:
    """Return a list of human-readable problems (empty = OK). Fed back to the Case Architect."""
    problems: list[str] = []

    if truth.victim.name.strip() != VICTIM_NAME:
        problems.append(f'The victim must be named exactly "{VICTIM_NAME}", not {truth.victim.name!r}.')

    lists = {
        "suspects": truth.suspect_names,
        "locations": truth.locations,
        "time_slots": truth.time_slots,
        "weapons": truth.weapon_names,
    }
    for label, names in lists.items():
        lo, hi = limits[label]
        if not lo <= len(names) <= hi:
            problems.append(f"There must be {lo} to {hi} {label}; found {len(names)}.")
        if len({norm(n) for n in names}) != len(names):
            problems.append(f"The {label} must have unique names.")
    if any(same(n, VICTIM_NAME) for n in truth.suspect_names):
        problems.append("Moon is the victim and cannot also be a suspect.")

    def member(value: str, label: str) -> bool:
        return any(same(value, n) for n in lists[label])

    if not member(truth.killer, "suspects"):
        problems.append(f"The killer {truth.killer!r} is not one of the suspects.")
    if not member(truth.weapon, "weapons"):
        problems.append(f"The weapon {truth.weapon!r} is not one of the weapons.")
    if not member(truth.crime_location, "locations"):
        problems.append(f"The crime location {truth.crime_location!r} is not one of the locations.")
    if not member(truth.crime_time, "time_slots"):
        problems.append(f"The crime time {truth.crime_time!r} is not one of the time slots.")

    # Timeline: exactly one valid location per (suspect, time slot).
    seen: dict[tuple[str, str], int] = {}
    for w in truth.timeline:
        if not member(w.person, "suspects") or not member(w.time, "time_slots"):
            problems.append(f"Timeline entry ({w.person}, {w.time}) names an unknown suspect or time.")
            continue
        if not member(w.location, "locations"):
            problems.append(f"Timeline: {w.person} at {w.time} is in unknown location {w.location!r}.")
        key = (norm(w.person), norm(w.time))
        seen[key] = seen.get(key, 0) + 1
    for s in truth.suspect_names:
        for t in truth.time_slots:
            n = seen.get((norm(s), norm(t)), 0)
            if n != 1:
                problems.append(f"Timeline must place {s} at {t} exactly once (found {n}).")

    # Weapon access: one entry per weapon, naming only real suspects.
    access_weapons = [norm(wa.weapon) for wa in truth.weapon_access]
    for w in truth.weapon_names:
        if access_weapons.count(norm(w)) != 1:
            problems.append(f"weapon_access must list {w!r} exactly once.")
    for wa in truth.weapon_access:
        for p in wa.people:
            if not member(p, "suspects"):
                problems.append(f"weapon_access for {wa.weapon!r} names unknown suspect {p!r}.")

    # The base rules must hold for the real killer, or no clue set can ever be consistent.
    if member(truth.killer, "suspects") and member(truth.crime_time, "time_slots"):
        where = truth.location_of(truth.killer, truth.crime_time)
        if where is not None and not same(where, truth.crime_location):
            problems.append(
                f"The killer {truth.killer} must be in {truth.crime_location} at {truth.crime_time}, "
                f"but the timeline puts them in {where}."
            )
    if member(truth.killer, "suspects") and member(truth.weapon, "weapons"):
        if not truth.has_access(truth.killer, truth.weapon):
            problems.append(f"The killer {truth.killer} must have access to the weapon {truth.weapon}.")

    # Solvable at all? An innocent who was at the crime scene at the crime time AND could reach the
    # weapon fits the base rules exactly like the killer does, so no TRUE clue can ever clear them.
    if not problems:
        for s in innocents(truth):
            if fits_base_rules(truth, s):
                problems.append(
                    f"{s} was also in {truth.crime_location} at {truth.crime_time} and could reach the "
                    f"{truth.weapon}, so no true clue can clear them. Move them elsewhere at "
                    f"{truth.crime_time} or take away their access to the {truth.weapon}."
                )

    return problems


def innocents(truth: GroundTruth) -> list[str]:
    return [s for s in truth.suspect_names if not same(s, truth.killer)]


def fits_base_rules(truth: GroundTruth, person: str) -> bool:
    where = truth.location_of(person, truth.crime_time)
    return where is not None and same(where, truth.crime_location) and truth.has_access(person, truth.weapon)


def design_problems(truth: GroundTruth) -> list[str]:
    """Softer rules that make a case interesting, so suspects are cleared by a MIX of location,
    timing and weapon access rather than one kind of clue. Assumes validate_ground_truth passed.
    The Architect is asked to fix these, but a case that only fails these can still be used."""
    problems = []
    others = innocents(truth)
    if not any(truth.has_access(s, truth.weapon) for s in others):
        problems.append(
            f"Only the killer could reach the {truth.weapon}, so weapon access alone solves the case. "
            f"Give at least one innocent access to it too (they'll be cleared by where they were)."
        )
    visited = [s for s in others if any(same(truth.location_of(s, t) or "", truth.crime_location) for t in truth.time_slots)]
    if not visited:
        problems.append(
            f"No innocent is ever in {truth.crime_location}, so the timeline is too easy. Put at least one "
            f"innocent there at some time slot (at a different time, or without access to the {truth.weapon})."
        )
    return problems


def hint_facts(truth: GroundTruth, suspect: str) -> list[str]:
    """True DSL facts that, together with the crime facts, would clear `suspect`.
    Given to the Clue Writer when it can't eliminate someone; it still decides what to use."""
    t, loc, weapon = truth.crime_time, truth.crime_location, truth.weapon
    facts = []
    where = truth.location_of(suspect, t)
    if where and not same(where, loc):
        facts.append(f'at("{suspect}", "{where}", "{t}")')
        facts.append(f'not_at("{suspect}", "{loc}", "{t}")')
        for other in truth.suspect_names:
            if not same(other, suspect) and same(truth.location_of(other, t) or "", where):
                facts.append(f'together("{suspect}", "{other}", "{t}")  (then place {other} too)')
    if not truth.has_access(suspect, weapon):
        facts.append(f'no_access("{suspect}", "{weapon}")')
    return facts


def crime_facts(truth: GroundTruth) -> list[str]:
    return [f'crime_location("{truth.crime_location}")', f'crime_time("{truth.crime_time}")',
            f'crime_weapon("{truth.weapon}")']


# --------------------------------------------------------------------------------------------
# Required elements
# --------------------------------------------------------------------------------------------

_STOP = {"a", "an", "the", "of", "and", "some", "with"}


def _stems(text: str) -> set[str]:
    """Lowercase word stems, crude plural stripping: 'twins' -> 'twin'."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in _STOP}


def missing_elements(truth: GroundTruth, required: list[str]) -> list[str]:
    """Required elements that don't actually appear in the case.

    The Architect self-reports element_usage, but we don't trust it: every meaningful word of each
    element must appear somewhere in the case itself (element_usage excluded).
    """
    body = truth.model_dump(exclude={"element_usage"})
    case_words = _stems(json.dumps(body))
    missing = []
    for element in required:
        needed = _stems(element)
        if needed and not needed <= case_words:
            missing.append(element)
    return missing


# --------------------------------------------------------------------------------------------
# z3 model
# --------------------------------------------------------------------------------------------


class CaseModel:
    """z3 variables for one case, plus the base rules every player knows."""

    def __init__(self, truth: GroundTruth):
        self.persons = truth.suspect_names
        self.locations = truth.locations
        self.times = truth.time_slots
        self.weapons = truth.weapon_names
        P, L, T, W = map(len, (self.persons, self.locations, self.times, self.weapons))

        self.loc = [[z3.Int(f"loc[{p}][{t}]") for t in range(T)] for p in range(P)]
        self.acc = [[z3.Bool(f"acc[{p}][{w}]") for w in range(W)] for p in range(P)]
        self.killer = z3.Int("killer")
        self.crime_loc = z3.Int("crime_location")
        self.crime_time = z3.Int("crime_time")
        self.crime_weapon = z3.Int("crime_weapon")

        rules = []
        for row in self.loc:
            rules += [z3.And(0 <= v, v < L) for v in row]
        rules += [z3.And(0 <= self.killer, self.killer < P),
                  z3.And(0 <= self.crime_loc, self.crime_loc < L),
                  z3.And(0 <= self.crime_time, self.crime_time < T),
                  z3.And(0 <= self.crime_weapon, self.crime_weapon < W)]
        # Base rule 1: the killer was at the crime location at the crime time.
        for p in range(P):
            for t in range(T):
                rules.append(z3.Implies(z3.And(self.killer == p, self.crime_time == t),
                                        self.loc[p][t] == self.crime_loc))
        # Base rule 2: the killer had access to the weapon.
        for p in range(P):
            for w in range(W):
                rules.append(z3.Implies(z3.And(self.killer == p, self.crime_weapon == w), self.acc[p][w]))
        self.base_rules = rules

    def encode(self, fact: Fact) -> z3.BoolRef:
        """Translate a resolved DSL fact into a z3 formula."""
        if isinstance(fact, Either):
            return z3.Or(self.encode(fact.left), self.encode(fact.right))
        a = fact.args
        P, L, T, W = self.persons.index, self.locations.index, self.times.index, self.weapons.index
        match fact.kind:
            case "at":
                return self.loc[P(a[0])][T(a[2])] == L(a[1])
            case "not_at":
                return self.loc[P(a[0])][T(a[2])] != L(a[1])
            case "together":
                return self.loc[P(a[0])][T(a[2])] == self.loc[P(a[1])][T(a[2])]
            case "had_access":
                return self.acc[P(a[0])][W(a[1])]
            case "no_access":
                return z3.Not(self.acc[P(a[0])][W(a[1])])
            case "crime_location":
                return self.crime_loc == L(a[0])
            case "crime_time":
                return self.crime_time == T(a[0])
            case "crime_weapon":
                return self.crime_weapon == W(a[0])
        raise FactError(f"unknown kind {fact.kind}")


def _minimize(solver: z3.Solver, fixed: list, core: list) -> list:
    """Deletion-based shrink of an unsat core: drop each clue if the rest is still unsat."""
    needed = list(core)
    for lit in list(needed):
        trial = [x for x in needed if not x.eq(lit)]
        if solver.check(*fixed, *trial) == z3.unsat:
            needed = trial
    return needed


def possible_killers(truth: GroundTruth, facts: dict[str, Fact]) -> tuple[list[str], list[Elimination]]:
    """Check B. Returns (suspects consistent with the clues, why each other suspect is ruled out)."""
    model = CaseModel(truth)
    solver = z3.Solver()
    solver.add(*model.base_rules)

    # Each clue is guarded by its own Boolean switch, so z3 can tell us which clues it used.
    switches = {cid: z3.Bool(f"clue:{cid}") for cid in facts}
    for cid, fact in facts.items():
        solver.add(z3.Implies(switches[cid], model.encode(fact)))
    all_clues = list(switches.values())
    by_switch = {str(v): cid for cid, v in switches.items()}

    possible, eliminations = [], []
    for p, person in enumerate(model.persons):
        guess = z3.Bool(f"guess:{person}")
        solver.add(z3.Implies(guess, model.killer == p))
        if solver.check(guess, *all_clues) == z3.sat:
            possible.append(person)
        else:
            core = [c for c in solver.unsat_core() if not c.eq(guess)]
            core = _minimize(solver, [guess], core)
            eliminations.append(Elimination(suspect=person, clue_ids=sorted((by_switch[str(c)] for c in core), key=_clue_order)))
    return possible, eliminations


def _clue_order(cid: str):
    m = re.search(r"\d+", cid)
    return (int(m.group()) if m else 0, cid)


# --------------------------------------------------------------------------------------------
# The full check
# --------------------------------------------------------------------------------------------


def check_case(truth: GroundTruth, clues: list[Clue], required_elements: list[str] = (),
               limits: dict = LIMITS) -> SolverReport:
    """Run every deterministic check and return one structured report."""
    gt_problems = validate_ground_truth(truth, limits)
    universe = Universe.of(truth)

    parse_errors, contradicted = [], []
    facts: dict[str, Fact] = {}
    ids = [c.id for c in clues]
    for clue in clues:
        if ids.count(clue.id) > 1:
            parse_errors.append(ClueProblem(clue_id=clue.id, problem="duplicate clue id"))
            continue
        try:
            fact = dsl.parse_and_resolve(clue.fact, universe)
        except FactError as e:
            parse_errors.append(ClueProblem(clue_id=clue.id, problem=str(e)))
            continue
        facts[clue.id] = fact
        # Check A: the clue must be true in the ground truth.
        if not dsl.holds(fact, truth):
            contradicted.append(ClueProblem(clue_id=clue.id, problem=f"{fact} is false: {dsl.explain_false(fact, truth)}"))

    possible, eliminations = possible_killers(truth, facts)
    missing = missing_elements(truth, list(required_elements))

    valid = (not gt_problems and not parse_errors and not contradicted and not missing
             and len(possible) == 1 and same(possible[0], truth.killer))
    return SolverReport(
        valid=valid,
        true_killer=truth.killer,
        possible_killers=possible,
        parse_errors=parse_errors,
        contradicted_clues=contradicted,
        missing_elements=missing,
        ground_truth_problems=gt_problems,
        eliminations=eliminations,
    )
