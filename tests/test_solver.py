"""Solver and DSL tests on handcrafted cases (see tests/cases.py)."""

import pytest

from app import dsl
from app.dsl import Atom, Either, FactError, Universe
from app.schemas import Whereabouts
from app.solver import check_case, missing_elements, validate_ground_truth
from tests.cases import AMBIGUOUS, CONTRADICTORY, UNIQUE, clues, ski_lodge

REQUIRED = ["a cello", "twins", "Aunt Rosa"]


# --- The three headline cases ---------------------------------------------------------------


def test_unique_case_is_valid():
    report = check_case(ski_lodge(), clues(*UNIQUE), REQUIRED)
    assert report.valid, report.summary()
    assert report.possible_killers == ["Aunt Rosa"]
    assert not report.contradicted_clues and not report.parse_errors


def test_two_possible_killers_is_not_valid():
    report = check_case(ski_lodge(), clues(*AMBIGUOUS), REQUIRED)
    assert not report.valid
    assert set(report.possible_killers) == {"Aunt Rosa", "Pippa"}
    assert "Pippa" in report.summary()  # the feedback names who is left


def test_contradictory_clue_is_caught():
    report = check_case(ski_lodge(), clues(*CONTRADICTORY), REQUIRED)
    assert not report.valid
    assert [p.clue_id for p in report.contradicted_clues] == ["C8"]
    assert "Library" in report.contradicted_clues[0].problem  # says where Rosa really was
    # The lie also wrongly clears the real killer.
    assert "Aunt Rosa" not in report.possible_killers


# --- Eliminations (minimal unsat cores) -----------------------------------------------------


def test_eliminations_are_minimal_clue_sets():
    report = check_case(ski_lodge(), clues(*UNIQUE), REQUIRED)
    why = {e.suspect: e.clue_ids for e in report.eliminations}
    assert why["Pip"] == ["C1", "C2", "C4"]          # elsewhere at the crime time
    assert why["Pippa"] == ["C3", "C5"]              # no access to the cello
    assert why["Chef Bruno"] == ["C1", "C2", "C3", "C6"]  # either branch clears him
    assert "Aunt Rosa" not in why
    assert "C7" not in sum(why.values(), [])          # the red herring eliminates nobody


def test_together_clue_eliminates_through_alibi():
    # Variant: Chef Bruno spent 10pm in the Ballroom with Pip, so they alibi each other.
    gt = ski_lodge()
    for w in gt.timeline:
        if w.person == "Chef Bruno" and w.time == "10pm":
            w.location = "Ballroom"
    facts = clues(
        'crime_location("Library")', 'crime_time("10pm")', 'crime_weapon("cello")',
        'together("Pip", "Chef Bruno", "10pm")',        # C4: they vouch for each other...
        'at("Chef Bruno", "Ballroom", "10pm")',         # C5: ...and they were in the Ballroom
        'no_access("Pippa", "cello")',                  # C6
    )
    report = check_case(gt, facts, REQUIRED)
    assert report.valid, report.summary()
    why = {e.suspect: e.clue_ids for e in report.eliminations}
    assert why["Pip"] == ["C1", "C2", "C4", "C5"]
    assert why["Chef Bruno"] == ["C1", "C2", "C5"]


def test_no_clues_means_everyone_is_possible():
    report = check_case(ski_lodge(), [], REQUIRED)
    assert not report.valid
    assert len(report.possible_killers) == 4


# --- Parse errors and required elements -----------------------------------------------------


def test_bad_facts_are_reported_not_crashed():
    facts = clues(*UNIQUE, 'at("Moon", "Library", "10pm")', 'sneaky("Pip")', 'at("Pip", "Library")')
    report = check_case(ski_lodge(), facts, REQUIRED)
    assert not report.valid
    assert [p.clue_id for p in report.parse_errors] == ["C8", "C9", "C10"]
    assert report.possible_killers == ["Aunt Rosa"]  # the good clues still count


def test_missing_required_element():
    assert missing_elements(ski_lodge(), REQUIRED) == []
    assert missing_elements(ski_lodge(), ["a tuba", "Twins"]) == ["a tuba"]
    report = check_case(ski_lodge(), clues(*UNIQUE), REQUIRED + ["a tuba"])
    assert not report.valid and report.missing_elements == ["a tuba"]


# --- Ground-truth validation ----------------------------------------------------------------


def test_valid_ground_truth_has_no_problems():
    assert validate_ground_truth(ski_lodge()) == []


def test_victim_must_be_moon():
    gt = ski_lodge()
    gt.victim.name = "Luna"
    assert any("Moon" in p for p in validate_ground_truth(gt))


def test_killer_must_be_at_crime_scene():
    gt = ski_lodge(crime_location="Cellar")
    assert any("must be in Cellar" in p for p in validate_ground_truth(gt))


def test_timeline_must_be_complete():
    gt = ski_lodge()
    gt.timeline = [w for w in gt.timeline if not (w.person == "Pip" and w.time == "11pm")]
    gt.timeline.append(Whereabouts(person="Pip", time="9pm", location="Cellar"))  # duplicate 9pm
    problems = validate_ground_truth(gt)
    assert any("Pip at 11pm exactly once (found 0)" in p for p in problems)
    assert any("Pip at 9pm exactly once (found 2)" in p for p in problems)


def test_too_many_time_slots():
    gt = ski_lodge(time_slots=["8pm", "9pm", "10pm", "11pm"])
    assert any("2 to 3 time_slots" in p for p in validate_ground_truth(gt))


# --- DSL parser -----------------------------------------------------------------------------

U = Universe(["Aunt Rosa", "Pip"], ["Library", "Wine Cellar"], ["9pm", "10pm"], ["cello"])


def test_parse_nested_either():
    f = dsl.parse('either(at("Pip", "Library", "9pm"), no_access("Pip", "cello"))')
    assert f == Either(Atom("at", ("Pip", "Library", "9pm")), Atom("no_access", ("Pip", "cello")))


def test_parse_is_lenient_about_quotes_case_and_spacing():
    f = dsl.parse_and_resolve("AT( aunt  rosa , 'wine cellar', 10PM )", U)
    assert f == Atom("at", ("Aunt Rosa", "Wine Cellar", "10pm"))


@pytest.mark.parametrize("text, message", [
    ("", "empty"),
    ('hid("Pip")', "unknown fact kind"),
    ('at("Pip", "Library")', "expected ','"),
    ('at("Pip", "Library", "9pm", "x")', "takes 3 arguments"),
    ('at("Pip", "Library", "9pm") extra', "unexpected text"),
    ('at("Bob", "Library", "9pm")', "not a person"),
    ('together("Pip", "pip", "9pm")', "two different people"),
    ('at("Pip, "Library", "9pm")', None),  # mismatched quotes: any FactError is fine
])
def test_parse_errors(text, message):
    with pytest.raises(FactError, match=message):
        dsl.parse_and_resolve(text, U)


def test_holds_matches_ground_truth():
    gt = ski_lodge()
    u = Universe.of(gt)
    true_facts = UNIQUE + ['together("Aunt Rosa", "Pippa", "10pm")', 'not_at("Pip", "Library", "9pm")']
    for text in true_facts:
        assert dsl.holds(dsl.parse_and_resolve(text, u), gt), text
    for text in ['at("Pip", "Library", "10pm")', 'crime_weapon("candlestick")', 'had_access("Pippa", "cello")']:
        assert not dsl.holds(dsl.parse_and_resolve(text, u), gt), text


# --- Solvability of the truth itself, design rules, hints -----------------------------------


def test_innocent_who_fits_base_rules_makes_case_unsolvable():
    gt = ski_lodge()
    gt.weapon_access[0].people.append("Pippa")  # Pippa was in the Library at 10pm; now she can reach the cello
    problems = validate_ground_truth(gt)
    assert any("Pippa" in p and "no true clue can clear them" in p for p in problems)


def test_design_problems():
    from app.solver import design_problems
    assert design_problems(ski_lodge()) == []  # Pip can reach the cello; Pippa visits the Library
    gt = ski_lodge()
    gt.weapon_access[0].people = ["Aunt Rosa"]
    assert any("weapon access alone" in p for p in design_problems(gt))


def test_hint_facts_are_true_and_clear_the_suspect():
    from app.solver import crime_facts, hint_facts
    gt = ski_lodge()
    for s in ["Pip", "Pippa", "Chef Bruno"]:
        hints = [h.split("  (")[0] for h in hint_facts(gt, s)]
        assert hints, s
        report = check_case(gt, clues(*crime_facts(gt), *hints))
        assert not report.contradicted_clues
        assert s not in report.possible_killers
