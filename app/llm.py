"""Turns a model name from config into something the Agents SDK can run."""

from agents import ModelSettings, set_tracing_disabled
from agents.extensions.models.litellm_model import LitellmModel

from app import config

# The SDK uploads traces to OpenAI by default, which needs an OpenAI key we don't use.
# Stage 3 replaces this with Langfuse.
set_tracing_disabled(True)


def model(name: str):
    """'litellm/vertex_ai/gemini-3.5-flash' -> a LiteLLM model; anything else is an OpenAI model name."""
    if name.startswith("litellm/"):
        return LitellmModel(model=name.removeprefix("litellm/"))
    return name


def settings(name: str, **overrides) -> ModelSettings:
    """Model settings: always report token usage; on Vertex, say which project and region."""
    extra = {"timeout": config.CALL_TIMEOUT, "num_retries": 2}
    if "vertex_ai/" in name:
        extra["vertex_location"] = config.VERTEXAI_LOCATION
        if config.GOOGLE_CLOUD_PROJECT:
            extra["vertex_project"] = config.GOOGLE_CLOUD_PROJECT
    return ModelSettings(include_usage=True, extra_args=extra, **overrides)
