"""All settings, read once from environment variables (and a local .env file, if present)."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


# --- Models ---------------------------------------------------------------------------------
# "litellm/<provider>/<model>" routes through LiteLLM (we use Gemini on Vertex AI); a plain name
# such as "gpt-5-mini" goes to the OpenAI API (needs OPENAI_API_KEY).
MODEL_GENERATOR = env("MODEL_GENERATOR", "litellm/vertex_ai/gemini-3.5-flash")
MODEL_DETECTIVE = env("MODEL_DETECTIVE", "litellm/vertex_ai/gemini-3.5-flash-lite")
MODEL_JUDGE = env("MODEL_JUDGE", "litellm/vertex_ai/gemini-3.5-flash")

GOOGLE_CLOUD_PROJECT = env("GOOGLE_CLOUD_PROJECT")
VERTEXAI_LOCATION = env("VERTEXAI_LOCATION", "global")
CALL_TIMEOUT = float(env("CALL_TIMEOUT", "120"))  # seconds per model call

# --- Pipeline -------------------------------------------------------------------------------
MAX_REVISIONS = int(env("MAX_REVISIONS", "4"))      # Clue Writer drafts per case (first draft included)
ARCHITECT_TRIES = int(env("ARCHITECT_TRIES", "3"))  # Case Architect attempts at a well-formed truth
DETECTIVE_RUNS = int(env("DETECTIVE_RUNS", "3"))    # k independent Detective runs (stage 3)
# Give the Clue Writer the solver as a tool so it can test drafts itself. Set to 0 to compare
# (ablation): then only the outer revision loop catches mistakes.
CLUE_WRITER_TOOL = env("CLUE_WRITER_TOOL", "1") == "1"

# Difficulty -> how many clues and red herrings the Clue Writer aims for, plus a style hint.
DIFFICULTY = {
    "easy": {"clues": (8, 9), "red_herrings": (1, 1),
             "style": "Mostly direct clues (at, not_at, no_access). Few or no either() clues."},
    "medium": {"clues": (10, 12), "red_herrings": (2, 2),
               "style": "A mix: some direct clues, some together() alibis, at most two either() clues."},
    "hard": {"clues": (12, 14), "red_herrings": (3, 3),
             "style": "Prefer indirect reasoning: together() alibi chains and either() clues. "
                      "Each innocent should need two or more clues to clear."},
}
