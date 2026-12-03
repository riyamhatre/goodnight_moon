"""Handcrafted cases for the solver tests. No LLM involved.

The ski-lodge case, truth at a glance:

            9pm        10pm       11pm       cello  baguette  candlestick
  Rosa      Kitchen    LIBRARY    Ballroom   yes    no        yes
  Pip       Ballroom   Ballroom   Ballroom   yes    no        yes
  Pippa     Cellar     Library    Kitchen    no     yes       yes
  Bruno     Kitchen    Kitchen    Cellar     no     yes       yes

Killer: Aunt Rosa, with the cello, in the Library, at 10pm. Pippa was ALSO in the Library at 10pm,
so location/time alone can't solve it: weapon access has to do some of the work.
"""

from app.schemas import (
    Clue, ElementUsage, GroundTruth, Suspect, Victim, Weapon, WeaponAccess, Whereabouts,
)

TIMES = ["9pm", "10pm", "11pm"]
WHERE = {
    "Aunt Rosa": ["Kitchen", "Library", "Ballroom"],
    "Pip": ["Ballroom", "Ballroom", "Ballroom"],
    "Pippa": ["Cellar", "Library", "Kitchen"],
    "Chef Bruno": ["Kitchen", "Kitchen", "Cellar"],
}


def ski_lodge(**overrides) -> GroundTruth:
    data = dict(
        title="The Last Run",
        theme="Valentine's Day at a ski lodge",
        setting="A snowed-in ski lodge on Valentine's night.",
        intro="Goodnight, Moon... the lodge's ski instructor never made it to dessert.",
        victim=Victim(name="Moon", role="the lodge's ski instructor", backstory="Beloved, if a bit of a show-off."),
        suspects=[
            Suspect(name="Aunt Rosa", description="The lodge owner.", motive="Moon wanted to buy the lodge."),
            Suspect(name="Pip", description="One of the twins, a cellist.", motive="Moon mocked Pip's recital."),
            Suspect(name="Pippa", description="The other twin, a pastry chef.", motive="Moon stole her recipe."),
            Suspect(name="Chef Bruno", description="The head chef.", motive="Moon left a one-star review."),
        ],
        locations=["Kitchen", "Ballroom", "Library", "Cellar"],
        time_slots=TIMES,
        weapons=[
            Weapon(name="cello", description="Pip's cello, kept in the music room."),
            Weapon(name="frozen baguette", description="Rock hard, from the freezer."),
            Weapon(name="candlestick", description="Brass, on every table."),
        ],
        killer="Aunt Rosa",
        weapon="cello",
        crime_location="Library",
        crime_time="10pm",
        timeline=[Whereabouts(person=p, time=t, location=locs[i]) for p, locs in WHERE.items() for i, t in enumerate(TIMES)],
        weapon_access=[
            WeaponAccess(weapon="cello", people=["Aunt Rosa", "Pip"]),
            WeaponAccess(weapon="frozen baguette", people=["Pippa", "Chef Bruno"]),
            WeaponAccess(weapon="candlestick", people=list(WHERE)),
        ],
        element_usage=[
            ElementUsage(element="a cello", used_as="weapon: cello"),
            ElementUsage(element="twins", used_as="suspects Pip and Pippa"),
            ElementUsage(element="Aunt Rosa", used_as="suspect and killer"),
        ],
        solution="Aunt Rosa borrowed Pip's cello and met Moon in the library at 10pm.",
    )
    data.update(overrides)
    return GroundTruth(**data)


def clues(*facts: str) -> list[Clue]:
    return [Clue(id=f"C{i}", prose=f"(prose for {f})", fact=f) for i, f in enumerate(facts, 1)]


# Exactly one killer: Aunt Rosa.
UNIQUE = [
    'crime_location("Library")',                                          # C1
    'crime_time("10pm")',                                                 # C2
    'crime_weapon("cello")',                                              # C3
    'at("Pip", "Ballroom", "10pm")',                                      # C4: Pip is elsewhere
    'no_access("Pippa", "cello")',                                        # C5: Pippa was there, but no cello
    'either(at("Chef Bruno", "Kitchen", "10pm"), no_access("Chef Bruno", "cello"))',  # C6
    'had_access("Pippa", "frozen baguette")',                             # C7: red herring (true, irrelevant)
]
# Drop C5: Pippa can no longer be ruled out -> two possible killers.
AMBIGUOUS = [f for f in UNIQUE if "no_access(\"Pippa\"" not in f]
# Add a lie: Rosa was in the Library at 10pm, not the Kitchen.
CONTRADICTORY = UNIQUE + ['at("Aunt Rosa", "Kitchen", "10pm")']
