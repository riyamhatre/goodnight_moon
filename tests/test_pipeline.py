"""Revision-loop tests with scripted fake agents (no LLM calls)."""

import asyncio

import pytest

from app import config, pipeline
from app.context import CaseRequest
from app.schemas import ClueSet
from tests.cases import AMBIGUOUS, CONTRADICTORY, UNIQUE, clues, ski_lodge

REQ = CaseRequest(theme="ski lodge", required_elements=["a cello", "twins", "Aunt Rosa"], n_suspects=4)


def script(monkeypatch, architect_outputs, writer_outputs):
    """Replace run_agent: each agent returns its next scripted output, and we record its inputs."""
    queues = {"Case Architect": list(architect_outputs), "Clue Writer": list(writer_outputs)}
    seen = {"Case Architect": [], "Clue Writer": []}

    async def fake_run_agent(ctx, agent, text, max_turns=8):
        seen[agent.name].append(text)
        return queues[agent.name].pop(0)

    monkeypatch.setattr(pipeline, "run_agent", fake_run_agent)
    return seen


def test_revision_loop_reaches_a_valid_case(monkeypatch):
    bad_truth = ski_lodge(crime_location="Cellar")  # killer isn't at the crime scene
    seen = script(monkeypatch, [bad_truth, ski_lodge()],
                  [ClueSet(clues=clues(*AMBIGUOUS)), ClueSet(clues=clues(*UNIQUE))])
    ctx = asyncio.run(pipeline.generate(REQ))

    assert ctx.status == "ready", ctx.error
    assert [(i.stage, i.number, i.ok) for i in ctx.iterations] == [
        ("architect", 1, False), ("architect", 2, True), ("clues", 1, False), ("clues", 2, True)]
    # The checker's problems and the solver's report were fed back to the agents.
    assert "must be in Cellar" in seen["Case Architect"][1]
    assert "Pippa" in seen["Clue Writer"][1] and 'no_access("Pippa", "cello")' in seen["Clue Writer"][1]


def test_out_of_revisions_keeps_best_draft(monkeypatch):
    monkeypatch.setattr(config, "MAX_REVISIONS", 2)
    script(monkeypatch, [ski_lodge()], [ClueSet(clues=clues(*CONTRADICTORY)), ClueSet(clues=clues(*AMBIGUOUS))])
    ctx = asyncio.run(pipeline.generate(REQ))

    assert ctx.status == "failed" and "revisions" in ctx.error
    assert len([i for i in ctx.iterations if i.stage == "clues"]) == 2
    assert not ctx.report.contradicted_clues  # the ambiguous draft beats the lying one


def test_architect_never_consistent_fails_cleanly(monkeypatch):
    monkeypatch.setattr(config, "ARCHITECT_TRIES", 2)
    bad = ski_lodge(killer="Nobody")
    script(monkeypatch, [bad, bad], [])
    ctx = asyncio.run(pipeline.generate(REQ))
    assert ctx.status == "failed" and "Case Architect" in ctx.error


def test_wrong_suspect_count_is_sent_back(monkeypatch):
    req = REQ.model_copy(update={"n_suspects": 5})
    seen = script(monkeypatch, [ski_lodge(), ski_lodge()], [])
    monkeypatch.setattr(config, "ARCHITECT_TRIES", 2)
    ctx = asyncio.run(pipeline.generate(req))
    assert "exactly 5 suspects; you wrote 4" in seen["Case Architect"][1]
    assert ctx.status == "failed"
