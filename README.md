# Goodnight, Moon

An agentic murder-mystery generator. The victim is always Moon, and every case is proven solvable by
a z3 constraint solver before anyone plays it.

Work in progress (stage 2 of 6). Full setup, eval and deploy instructions come in stage 6.
The first prototype lives in `legacy/`.

## Quick start (stage 1: solver only, no LLM)

```
uv sync
uv run pytest
```

## Generate a case from the command line (stage 2)

Uses Gemini on Vertex AI, authenticated with your gcloud credentials:

```
gcloud auth application-default login
cp .env.example .env        # set GOOGLE_CLOUD_PROJECT
uv run python -m app.generate --theme "Valentine's Day at a ski lodge" --require "a cello, twins, Aunt Rosa"
# options: --suspects 4|5|6  --difficulty easy|medium|hard  --no-spoilers  --out data/cases/x.json
```
