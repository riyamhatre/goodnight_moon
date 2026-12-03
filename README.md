# Goodnight, Moon

An agentic murder-mystery generator. The victim is always Moon, and every case is proven solvable by
a z3 constraint solver before anyone plays it.

Work in progress (stage 1 of 6). Full setup, eval and deploy instructions come in stage 6.
The first prototype lives in `legacy/`.

## Quick start (stage 1: solver only, no LLM)

```
uv sync
uv run pytest
```
