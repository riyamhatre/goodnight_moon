"""Command-line generator: python -m app.generate --theme "..." --require "a,b,c"

Prints progress, the case, the clues (prose + fact), the solver report and token usage.
"""

import argparse
import asyncio
import json
import textwrap
from pathlib import Path

from app.context import CaseContext, CaseRequest
from app.pipeline import generate


def print_event(e: dict) -> None:
    print(f"  [{e['t']:6.1f}s] {e['agent']:<15} {e['message']}", flush=True)


def show(ctx: CaseContext, spoilers: bool) -> None:
    wrap = lambda s, indent="    ": textwrap.fill(s, 100, initial_indent=indent, subsequent_indent=indent)
    t = ctx.truth
    if t:
        print(f"\n=== {t.title} ===")
        print(wrap(t.intro, ""))
        print(f"\nVictim: Moon, {t.victim.role}")
        print("Suspects:")
        for s in t.suspects:
            print(f"  - {s.name}: {s.description} Motive: {s.motive}")
        print(f"Locations: {', '.join(t.locations)}")
        print(f"Time slots: {', '.join(t.time_slots)}")
        print(f"Weapons: {', '.join(t.weapon_names)}")
        print("Required elements: " + "; ".join(f"{u.element} -> {u.used_as}" for u in t.element_usage))
    if ctx.clues:
        print("\nClues:")
        for c in ctx.clues:
            tag = " (red herring)" if c.red_herring else ""
            print(f"  {c.id}{tag}: {c.prose}")
            print(f"        fact: {c.fact}")
    if t and spoilers:
        print(f"\nSOLUTION: {t.killer} with the {t.weapon} in the {t.crime_location} at {t.crime_time}.")
        print(wrap(t.solution))
        if ctx.report:
            for e in ctx.report.eliminations:
                print(f"    {e.suspect} is cleared by {', '.join(e.clue_ids)}")
    if ctx.report:
        print("\nSolver report:\n" + textwrap.indent(ctx.report.summary(), "  "))
    if ctx.warnings:
        print("Design warnings: " + " | ".join(ctx.warnings))
    print("\nIterations:")
    for it in ctx.iterations:
        print(f"  {it.stage:<9} #{it.number}  {'ok ' if it.ok else 'NO '} {it.seconds:5.1f}s  "
              f"{it.n_clues or '':>3}  possible={it.possible_killers}")
    print(f"Solver tool calls by the Clue Writer: {ctx.tool_calls}")
    print("Token usage:")
    for agent, u in ctx.usage.items():
        print(f"  {agent:<15} {u['requests']:>3} requests  {u['input_tokens']:>7} in  {u['output_tokens']:>7} out")
    print(f"\nStatus: {ctx.status.upper()}" + (f" ({ctx.error})" if ctx.error else ""))


def main() -> None:
    p = argparse.ArgumentParser(description="Generate a Goodnight, Moon murder mystery.")
    p.add_argument("--theme", required=True)
    p.add_argument("--require", default="", help="comma-separated required elements")
    p.add_argument("--suspects", type=int, default=5, choices=[4, 5, 6])
    p.add_argument("--difficulty", default="medium", choices=["easy", "medium", "hard"])
    p.add_argument("--no-spoilers", action="store_true", help="hide the solution")
    p.add_argument("--out", type=Path, help="also save the full case as JSON here")
    a = p.parse_args()

    req = CaseRequest(theme=a.theme, required_elements=[x.strip() for x in a.require.split(",") if x.strip()],
                      n_suspects=a.suspects, difficulty=a.difficulty)
    print(f"Generating: {req.model_dump()}")
    ctx = asyncio.run(generate(req, on_event=print_event))
    show(ctx, spoilers=not a.no_spoilers)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(ctx.to_dict(), indent=2))
        print(f"Saved to {a.out}")


if __name__ == "__main__":
    main()
