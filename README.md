# Goodnight Moon

A murder mystery maker for party hosts. Every case is proven solvable before your friends see it.

The host picks a setting, up to five things the case must include ("a cello, twins, Aunt Rosa") and a difficulty. A Case Architect agent writes the story, a map of which rooms connect, and the truth: where each suspect was in each of four hours, when the murder happened, who did it, and where the weapon came from. The victim is always named Moon. Code checks that the truth follows the rules (every move between hours goes through a door on the map), and a Gut Check agent makes sure the killer isn't obvious from the story alone. Difficulty is real, and checked in code: easy has 3 suspects in 3 rooms, medium 4 in 4 with a red herring, hard 5 in 5 with 2 red herrings and a suspect who lies in every statement. Clues never hand the answer over: no clue says where the killer was at the murder hour, few clues place anyone outright, medium and hard have no time-of-death clues, no single clue decides the case (no two on hard), and on medium and hard code drops every clue the case doesn't need. A red herring is a true clue that puts an innocent suspect where the murder happened or where the weapon came from. A Clue Writer agent writes clues, each stored twice: as prose for the guests, and as a fact the code can check, with who said it. A constraint solver works out every (killer, hour, liar) the facts and the map still allow and sends the clues back, with reasons, until exactly one is left. A Clue Reader agent, on a different model and seeing only the prose, says what each clue means; any clue it reads differently goes back too. If the writer runs out of rounds, a safety net keeps the good clues and adds plain ones, so every case ends solvable. On hard, a 5x5 case with a liar is too big a puzzle for the writer to solve in the time, so code plans it instead: the solver picks the red herrings, the liar's lies, other suspects' statements and then evidence until exactly one answer is left, favoring facts that make guests think (who moved, who was together, who never went where). The Clue Writer only words those facts in the story's voice, without knowing who did it or which statements are lies, and the Clue Reader checks each one; a clue still misread at the end keeps its plain wording. Six AI detectives (low, medium and high reasoning effort, two attempts each) work the case in parallel to measure its difficulty; if none solves it, the writer gets one more round with their mistakes. The host previews everything, including token use and cost, then approves the case and gets a guest link, or asks for changes. Guests read the case file, take notes on a grid, accuse someone of the murder at a certain hour, and see the truth.

**Live app:** https://goodnight-moon-git-232498069989.europe-west1.run.app/

## Run it locally

```
gcloud auth application-default login
uv run mystery.py   # the solver's self-test, no model calls
uv run app.py       # then open http://localhost:8000
```

Each run has a 240-second budget (`BUDGET` in `app.py`), so a case is ready in under 5 minutes even when the models are slow. Deploy with a Cloud Run request timeout above that (e.g. `--timeout=600`), and with `--max-instances=1`: cases live in memory.

## Tasks for the grader

A case takes a couple of minutes to write (confirm after deploying; the hard limit is 4).

1. **Write and approve a case as the host.** Click **Continue if you dare**. Leave the setting and must-include list as they are, choose **Medium**, and click **Write the case**. *You should see:* a waiting screen that narrates each agent's step ("The Architect is choosing who dies…", "A second reader… reads every clue…") with a four-step progress bar. Open **The agents' whispers** for the raw log, including "Gut Check", "Checker" and "Clue Reader" lines. When the case is ready you land on the host's review page: the killer and the hour, an "asked / measured" difficulty badge, the case file as guests will see it (it includes a cello, twins and Aunt Rosa), the truth with a timeline (the murder outlined in red), each suspect's secret, and the detectives' answers with pass@1, pass@k and pass^k per effort. Open **Behind the curtain** for the Gut Check's odds, the rounds the clues went through, and tokens and cost per agent. Click **Approve and get the guest link**. *You should see:* a link to copy, and **See it as a guest**.
2. **Play it as a guest.** Open the guest link in a private window and click **Continue if you dare**. *You should see:* the story, one scene at a time, typed out with a **Next** button after each (Enter or → also works): the setting, what happened, the victim, the map of the rooms and their doors, the suspects as silhouettes, and the rules. No truth and no behind-the-scenes numbers. Click **Let's solve!** *You should see:* the case file and clues (click a clue to cross it off), a notes grid (click squares to mark ✗ or ✓) and accuse buttons. Pick an hour and accuse someone. *You should see:* the sunrise, whether you got the killer and the hour, and the full truth. The AI detectives stay on the host's page.
3. **Ask for changes.** Back on the host's review page, type "Make the tone campier and replace one suspect with a ghost hunter" under **Not quite right? Ask for changes** and click **Revise the case**. *You should see:* the waiting screen again, then a review page that keeps the setting and must-include list, with a ghost hunter among the suspects, checked again from scratch. Open **Behind the curtain** and click **Show the agents' minds (spoilers)** to see each agent's context, including the solver's rejections reaching the Clue Writer.

## Concepts

| Concept | Where |
|---|---|
| Generator/Critic | `app.py`: `write_clues`. The Clue Writer generates; `mystery.verify` and the Clue Reader (`read_back`, `mystery.compare_reading`) critique; `polish` feeds the detectives' mistakes back. On hard, `mystery.plan` picks the facts and `word_clues` loops the writer (wording only) against the Clue Reader |
| Human-in-the-loop approval | `app.py`: `/approve` creates the guest link; `/run?revise=` sends the host's notes to the Case Architect |
| Structured output | `mystery.py`: `Blueprint`, `ClueSet`, `Reading`; `app.py`: `Hunch`, `Accusation`, `Wording` |
| Guardrails | `app.py`: `follows_the_rules`, an Agents SDK output guardrail on the Case Architect that runs `mystery.check_blueprint` (rules plus must-include elements) and sends a rejected case back with the problems; also `_elements` and the bounded inputs in `run` |
| Parallel fan-out | `app.py`: `investigate`, six `interrogate` calls in one `asyncio.gather`, at most `AT_ONCE` (3) at a time to stay under Gemini's rate limit |
| Dynamic reasoning effort | `app.py`: `interrogate`, one detective per effort in `EFFORTS` (on flash-lite, where effort changes the result: low effort does no reasoning, so the measured level rests on medium and high) |
| pass@1, pass@k, pass^k | `app.py`: `score` |
| Inspecting reasoning tokens | `app.py`: `thoughts`, shown under each detective's answer (if the model returns summaries); reasoning token counts in `count` |

## What it tracks

Every run prints one JSON line to the logs (`log_run` in `app.py`): seconds per stage, rounds, safety-net clues, whether the Gut Check fired, difficulty asked vs. measured, tokens and cost. Prices are Vertex AI's standard global prices (December 2026); override them with `PRICE_GEMINI_3_5_FLASH_IN` and similar variables.
