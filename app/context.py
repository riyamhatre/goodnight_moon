"""The shared state of one case generation: the Agents SDK "RunContext".

One CaseContext is created per case and passed to every Runner.run(...) as `context=`. Agents never
see it (it isn't sent to the model), but their tools do, via RunContextWrapper.context. The
pipeline records everything here: the request, the current truth and clues, every revision
iteration, progress events for the UI, and token usage per agent.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from pydantic import BaseModel, Field

from app.schemas import Clue, Difficulty, GroundTruth, SolverReport


class CaseRequest(BaseModel):
    """What the host asks for."""

    theme: str
    required_elements: list[str] = Field(default_factory=list)
    n_suspects: int = Field(default=5, ge=4, le=6)
    difficulty: Difficulty = "medium"


class Iteration(BaseModel):
    """One pass of an agent, followed by the deterministic check of its output."""

    stage: str            # "architect" or "clues"
    number: int           # 1, 2, ... within the stage
    ok: bool
    summary: str          # what the checker said (the feedback for the next pass)
    possible_killers: list[str] = Field(default_factory=list)
    n_clues: int = 0
    seconds: float = 0.0


@dataclass
class CaseContext:
    request: CaseRequest
    case_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    truth: GroundTruth | None = None
    clues: list[Clue] = field(default_factory=list)
    report: SolverReport | None = None
    warnings: list[str] = field(default_factory=list)       # soft design problems we accepted
    iterations: list[Iteration] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)        # progress log (shown live in the web UI)
    usage: dict[str, dict] = field(default_factory=dict)    # agent name -> token counts
    tool_calls: int = 0                                     # times the Clue Writer called the solver tool
    status: str = "pending"                                 # pending | running | ready | failed
    error: str = ""
    on_event: Callable[[dict], None] | None = None          # e.g. print, or push to an SSE queue
    started: float = field(default_factory=time.time)

    def emit(self, agent: str, message: str, **extra) -> None:
        """Record a progress event and forward it to whoever is listening."""
        event = {"t": round(time.time() - self.started, 1), "agent": agent, "message": message, **extra}
        self.events.append(event)
        if self.on_event:
            self.on_event(event)

    def add_usage(self, agent: str, usage) -> None:
        """Accumulate one run's token usage (an agents.Usage) under the agent's name."""
        row = self.usage.setdefault(agent, {"requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
        row["requests"] += usage.requests
        row["input_tokens"] += usage.input_tokens
        row["output_tokens"] += usage.output_tokens
        row["total_tokens"] += usage.total_tokens

    def to_dict(self) -> dict:
        """Everything worth saving (JSON-safe). The web app and the evals store this."""
        return {
            "case_id": self.case_id,
            "status": self.status,
            "error": self.error,
            "request": self.request.model_dump(),
            "truth": self.truth.model_dump() if self.truth else None,
            "clues": [c.model_dump() for c in self.clues],
            "report": self.report.model_dump() if self.report else None,
            "warnings": self.warnings,
            "iterations": [it.model_dump() for it in self.iterations],
            "events": self.events,
            "usage": self.usage,
            "tool_calls": self.tool_calls,
            "seconds": round(time.time() - self.started, 1),
        }
