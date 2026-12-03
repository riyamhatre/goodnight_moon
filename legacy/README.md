# Goodnight Moon

A murder mystery maker for party hosts. Every case is proven solvable before your friends see it.

The host picks a setting, up to five things the case must include ("a cello, twins, Aunt Rosa") and a difficulty. A Case Architect agent writes the story and the truth: where each of four suspects was in each of three hours, when the murder happened, who did it, and where the weapon came from. Code checks that the truth follows the rules, and a Gut Check agent makes sure the killer isn't obvious from the story alone. A Clue Writer agent writes clues, each stored twice: as prose for the guests, and as a fact the code can check. A constraint solver works out every (killer, hour) pair the facts still allow and sends the clues back, with reasons, until exactly one is left. A Clue Reader agent, on a different model and seeing only the prose, says what each clue means; any clue it reads differently goes back too. If the writer runs out of rounds, a safety net keeps the good clues and adds plain ones, so every case ends solvable. Six AI detectives (low, medium and high reasoning effort, two attempts each) work the case in parallel to measure its difficulty; if none solves it, the writer gets one more round with their mistakes. The host previews everything, including token use and cost, then approves the case and gets a guest link, or asks for changes. Guests read the case file, take notes on a grid, accuse someone of the murder at a certain hour, and see the truth.

**Live app:** TODO: add the Cloud Run URL

## Run it locally

```
gcloud auth application-default login
uv run mystery.py   # the solver's self-test, no model calls
uv run app.py       # then open http://localhost:8000
```

Each run has a 240-second budget (`BUDGET` in `app.py`), so a case is ready in under 5 minutes even when the models are slow. Deploy with a Cloud Run request timeout above that (e.g. `--timeout=600`), and with `--max-instances=1`: cases live in memory.

## Tasks for the grader

A case takes TODO minutes to write (confirm after deploying; the hard limit is 4).

1. **Write and approve a case as the host.** Leave the setting and must-include list as they are, choose Medium, and click **Write the case**. *You should see:* agent steps in the activity log, including "Gut Check", "Checker" and "Clue Reader" lines. Then the case file, and below it the truth (only the host sees it): a timeline of where everyone was each hour with the murder outlined in red, the detectives' answers with pass@1, pass@k and pass^k per effort, a "measured" difficulty badge, the Gut Check's odds, the rounds the clues went through, and a table of tokens and cost per agent. The case includes a cello, twins and Aunt Rosa. Click **Approve and get the guest link**. *You should see:* a link to copy.
2. **Play it as a guest.** Open the guest link in a new tab. *You should see:* the case file without the truth or any behind-the-scenes numbers, a notes grid (click squares to mark ✗ or ✓), and accuse buttons. Pick an hour and accuse someone. *You should see:* whether you got the killer and the hour, then the full truth and every detective's reasoning.
3. **Ask for changes.** Back in the host tab, type "Make the tone campier and replace one suspect with a ghost hunter" under **Or ask for changes** and click **Revise the case**. *You should see:* a new run that keeps the setting and must-include list, with a ghost hunter among the suspects, checked again from scratch. Click **Show the agents' minds (spoilers)** to see each agent's context, including the solver's rejections reaching the Clue Writer.

## Concepts

| Concept | Where |
|---|---|
| Generator/Critic | `app.py`: `write_clues`. The Clue Writer generates; `mystery.verify` and the Clue Reader (`read_back`, `mystery.compare_reading`) critique; `polish` feeds the detectives' mistakes back |
| Human-in-the-loop approval | `app.py`: `/approve` creates the guest link; `/run?revise=` sends the host's notes to the Case Architect |
| Structured output | `mystery.py`: `Blueprint`, `ClueSet`, `Reading`; `app.py`: `Hunch`, `Accusation` |
| Guardrails | `mystery.py`: `check_blueprint`, `verify`, `missing_elements`; `app.py`: `_elements`, the bounded inputs in `run`, the time budget in `run_agent` |
| Parallel fan-out | `app.py`: `investigate`, six `interrogate` calls in one `asyncio.gather` |
| Dynamic reasoning effort | `app.py`: `interrogate`, one detective per effort in `EFFORTS` |
| pass@1, pass@k, pass^k | `app.py`: `score` |
| Inspecting reasoning tokens | `app.py`: `thoughts`, shown under each detective's answer (if the model returns summaries); reasoning token counts in `count` |

## What it tracks

Every run prints one JSON line to the logs (`log_run` in `app.py`): seconds per stage, rounds, safety-net clues, whether the Gut Check fired, difficulty asked vs. measured, tokens and cost. Prices are Vertex AI's standard global prices (December 2026); override them with `PRICE_GEMINI_3_5_FLASH_IN` and similar variables.
