# Goodnight Moon

A murder mystery maker for party hosts. Every case is proven solvable before your friends see it.

You pick a setting, a difficulty, and up to five things the case has to include, like "a cello, twins, Aunt Rosa." From there, a team of AI agents builds a murder mystery for your party, and plain Python code checks their work at every step.

First, a Case Architect writes the story: the suspects, a map of which rooms connect, and the secret truth (where everyone was over four hours, who killed Moon, when, and where the weapon came from). The victim is always named Moon. The code makes sure that truth actually follows the rules. Then, a Gut Check agent reads just the story and makes sure the killer isn't obvious from the motives alone.

The clues are what determine the difficulty. Easy has 3 suspects in 3 rooms. Medium has 4 in 4, plus a red herring  (a true clue that makes an innocent person look guilty). Hard has 5 in 5, two red herrings, and one suspect who lies in everything they say. Clues never just hand over the answer. None of them says where the killer was at the time of the murder, medium and hard never say when it happened. No single clue solves the case on its own (on hard, no two do). On medium and hard, any clue the case doesn't need is cut, so every clue counts.

On easy and medium, a Clue Writer agent writes the clues. Each one is stored as a sentence guests read and as a fact the code can check. A constraint solver works out every answer the clues still allow and sends them back with notes until exactly one is left. Then a Clue Reader, running on a different model and seeing only the sentences, says what it thinks each clue means. Anything it reads differently goes back for a rewrite. If the writer runs out of tries, a safety net keeps the good clues and fills in plain ones, so every case is always solvable.

Hard is too big a puzzle for the writer to solve in time, so the code plans it instead. It picks the red herrings, the liar's lies and the other suspects' statements, then adds evidence until only one answer fits. It favors clues that make people think, like who moved, who was together, and who never went where. The Clue Writer just puts those facts into the story's voice without knowing who did it or who's lying, and the Clue Reader checks each one.

To measure how hard the case really is, six AI detectives (two each at low, medium and high reasoning effort) try to solve it at the same time. If none of them can, the writer gets one more try using their mistakes.
Finally, you see everything, including what it cost to make. You can approve it and get a link for your guests, or ask for changes. Your guests read the case file, take notes on a grid, accuse someone of murder at a certain hour, and find out the truth.

**Live app:** https://goodnight-moon-git-232498069989.europe-west1.run.app/

## Run it locally

```
gcloud auth application-default login
uv run mystery.py   # the solver's self-test, no model calls
uv run app.py       # then open http://localhost:8000
```

Each run has a 240-second budget (`BUDGET` in `app.py`), so a case is ready in under 5 minutes even when the models are slow. Deploy with a Cloud Run request timeout above that (e.g. `--timeout=600`), and with `--max-instances=1`: cases live in memory.

## Tasks for the grader

Written for: the graders following your README step by step.

A case takes about one to three minutes to write. The app always stops before four.

1. **Write and approve a case as the host.** Click **Continue if you dare**. Leave the setting and the must-include list as they are, pick **Medium**, and click **Write the case**.
   *You should see:* a waiting screen that narrates what each agent is doing ("The Architect is choosing who dies…", "A second reader… reads every clue…"), with a four-step progress bar. Open **The agents' whispers** for the raw log, including the "Gut Check", "Checker" and "Clue Reader" lines.
   When the case is ready, you land on the host's review page. It shows the case file exactly as guests will see it, including a cello, twins and Aunt Rosa. The answer stays hidden so you can play along. Click **Reveal the killer (spoiler)** to see the killer and the hour, the full timeline (with the murder outlined in red), each suspect's secret, and how the AI detectives did: pass@1, pass@k and pass^k for each reasoning effort. Open **Behind the curtain** for the Gut Check's odds, the rounds the clues went through, and the tokens and cost for each agent. Then click **Approve and get the guest link**.
   *You should see:* a link to copy, and **See it as a guest**.

2. **Play it as a guest.** Open the guest link in a private window and click **Continue if you dare**.
   *You should see:* the story told one scene at a time, each typed out with a **Next** button (Enter or → also works): the setting, what happened, the victim, a map of the rooms and doors, the suspects as silhouettes, and the rules. Guests never see the truth or any behind-the-scenes numbers.
   Click **Let's solve!**
   *You should see:* the case file with its clues (click a clue to cross it off), a notes grid (click a square to mark ✗ or ✓), and buttons to make an accusation. Pick an hour and accuse someone.
   *You should see:* the sunrise, whether you got the killer and the hour right, and the full truth. The AI detectives only appear on the host's page.

3. **Ask for changes.** Back on the host's review page, type "Make the tone campier and replace one suspect with a ghost hunter" under **Not quite right? Ask for changes**, then click **Revise the case**.
   *You should see:* the waiting screen again, then a new review page. It keeps your setting and must-include list, has a ghost hunter among the suspects, and has been checked again from scratch. Open **Behind the curtain** and click **Show the agents' minds (spoilers)** to see exactly what each agent was given, including any problems the solver sent back to the Clue Writer.

## Concepts

| Concept | Where |
|---|---|
| Generator/Critic | `app.py`: `write_clues`. The Clue Writer writes the clues, and two critics check them: the solver (`mystery.verify`) and the Clue Reader (`read_back`, `mystery.compare_reading`). `polish` sends the detectives' mistakes back for one more try. On hard, `mystery.plan` picks the facts and `word_clues` has the writer word them, with the Clue Reader checking each one. |
| Human-in-the-loop approval | `app.py`: nothing reaches guests until the host clicks approve (`/approve`, which creates the guest link). The host's change requests go back to the Case Architect through `/run?revise=`. |
| Structured output | `mystery.py`: `Blueprint`, `ClueSet`, `Reading`; `app.py`: `Hunch`, `Accusation`, `Wording` |
| Guardrails | `app.py`: `follows_the_rules`, an Agents SDK output guardrail on the Case Architect. It runs `mystery.check_blueprint` (the rules plus the must-include list) and sends a rejected case back with the reasons. Inputs are also limited in length and number (`_elements` and the limits in `run`). |
| Parallel fan-out | `app.py`: `investigate` runs six detectives at once with `asyncio.gather`, at most three at a time (`AT_ONCE`) to stay under Gemini's rate limit. |
| Dynamic reasoning effort | `app.py`: `interrogate` sends the same detective in at low, medium and high reasoning effort (`EFFORTS`). On flash-lite, effort really changes the result: low effort does no reasoning at all, so the measured difficulty mostly comes from medium and high. |
| pass@1, pass@k, pass^k | `app.py`: `score` |
| Inspecting reasoning tokens | `app.py`: `count` records each agent's reasoning tokens, shown in the **Reasoning** column of the host's cost table. This is how you can see that low effort uses none. |

## What it tracks

Every run writes one JSON line to the logs (`log_run` in `app.py`). It records:
- how long each stage took and how many rounds the clues went through
- how many clues came from the safety net, and whether the code planned the clues (hard)
- whether the Gut Check flagged the killer as too obvious
- the difficulty asked for vs. measured
- the tokens used and what it cost

Prices are Vertex AI's standard global prices as of December 2026. If they change, you can override them with `PRICE_GEMINI_3_5_FLASH_IN` and similar variables.

Two notes:
- The "Inspecting reasoning tokens" row now only claims the token counts, because Gemini's reasoning summaries never come through. Check the Reasoning column on a real run before you submit. If it shows 0 everywhere, drop the row.
- Once you've deployed, replace "one to three minutes" with real times from the live site.
