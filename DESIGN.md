# Goodnight, Moon Design.md

Aarya Dharm (add2180), Riya Mhatre (rnm2134)

## User Story

As a social person who likes hosting people and developing fun games for them, I want a tool that can help bring my vision of a party game to life, so that my guests can experience a fun game as part of their night.

The Host won’t have any specific technical knowledge but will have a theme/constraints to communicate to the agent. They can check the final version/give feedback if needed (human-in-the-loop).

Without the agent, the Host has to cook the logic, clues, and story, leading to errors and constant story rereading and they’ll need another person to test it since they know the answers. The agents solve these issues because they can efficiently generate the logic and story and verification without knowledge of the answers.

## Design

### Read Interfaces (Input Data)

Host can input the setting, difficulty, and other required elements (up to 5) in the web API. After Host approves the game, guests have a separate interface to play on. The server memory holds the cases for when the guests play. The only file for the interface is index.html. The Host’s page sends the request to the /run web address and the guests load the content from /case and send their guesses to /accuse.

We’re using Gemini on Vertex AI through LiteLLM (requires google cloud credentials). As prompts build the case, the agents get more context (only sees the necessary information for it to complete its task). Each agent’s output becomes part of the next agent’s output.

### Write Interfaces (Output/Side Effects)

Finished cases are kept in the server’s memory. Guests will only access the case through a separate link created by /approve. Guests never see the inside the agents’ “minds” which spoils the puzzle. Cloud Run runs one copy of the server so the Host and guest reach the same memory and see the same case.

While waiting, the Host can see live progress updates streamed from /run as the agents work. At the end, the Host gets the completed case, the detectives’ results, and the token use + cost. The google cloud’s logs have a one-sentence summary about each case.

### Agent Architecture & Interaction

- 5 kinds of agents in this app → 10+ model calls per case
- Pipeline: one agent writes, Clue Reader + solver code verify Clue Writer’s work and return it to the writer agent with reasons (generator/critic)
- Steps are fixed and code decides retries so agents cannot autonomously pick their next action
- Everything runs <240 seconds
  - if Gemini’s busy, it pauses and retries, and then falls back rather than crashing

**Primary Router / Orchestrator:**

- Architect → Gut Check (agent only gets the story) → Clue Writer (only gets the prose) → Detectives (gets the same case files as guests; never the answer)
- make_mystery() in app.py decides when to retry, give up, and when time is running out

![](images/agents.png)

**mystery.py (tool)**

- Checks the Architect’s truth, proves that the clues have only one answer, removes unneeded clues, adds simpler clues if the writer fails
- No AI in this file!

**State & Memory Management:**

- Host creates the case → code creates an empty Game object populated with the work from each agent
- Agents never see the whole Game object since the code only shows them what’s needed to complete the task.
- When the Host wants to make changes, the old case goes back to the Architect, otherwise nothing carries between cases.
- Each new case gets its own new Game object.
- Completed cases stay in the short-term memory for guests to use; only wiped out when the server restarts (even old guest links)
- The Clue writer keeps its conversations across feedback rounds, so it remembers what it’s supposed to fix.

## Evaluation

Delivering a murder mystery game to the Host includes the following promises:

The mystery…

- Has exactly one answer
- Includes all elements required by Host
- Difficulty matches Host’s request
- Clues match meaning
- Host accepts story

We tested several inputs from different difficulty levels, amounts of required components, and types of components (fictional, real, etc.).

![][images/promise.png]

## Per-Task Token Cost

![][images/tokens.png]

## Metrics

![][images/metrics.png]

### Operational & Performance Metrics (Scale-Up)

Average time-per-case: ~152.9s → fits under the 5 minute limit.
This time restriction prevented us from asking the agent to create and incorporate even more complex logic into the story.

With our small usage, we haven’t hit the rate limit but we would track how many retries and 429’s each case hits, and how long it takes. We also would track how often a case falls back: plain-wording clues from the safety net, or detectives that return no answer

### Quality
![][images/quality.png]

Difficulty doesn’t match well with what Host asks because the detectives are too strong to distinguish puzzle difficulty. The evaluation method could be reconsidered: reduce the complexity of the detectives’ models or come up with an alternative. Difficulty is still discretely distinguished by the number of suspects, whether a suspect is lying, and complexity of the logic required to solve it.

No testing case resulted in an unsolvable puzzle (unsolved rate = 0%)

## 6. Risks

- Assuming AI can write complex logic puzzles with exactly one answer → confirmed it does (after 1-3 rounds) → checker catches problems, the solver proves exactly one answer, and the safety net ensures it finishes.
- used Gemini Flash at low/med/high reasoning effort to determine the difficulty level
  - Each detective solved the case at every effort level, labeling each case as "easy."
  - When we switched to the smaller flash-lite, the levels started to separate, which fixed the main problem, but with only 2 tries per effort, results can vary across the runs.
- Concerned about rate limit (since we cannot raise the quota) and whether the 6 detectives would finish within 240 seconds
- After implementing → most runs fit within the time limit but for the hard level, the safety net was used → Now, there are three detectives running at once → writer gets as much time as the budget can spare and tries again after a timeout
