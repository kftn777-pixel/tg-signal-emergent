"""Which AI provider, model and key the backend uses.

Defaults keep the previous behaviour (Emergent universal key, each call site's
own model). To use your own provider set, on the service:
  LLM_API_KEY   key from that provider (OpenAI, Anthropic, Gemini)
  LLM_PROVIDER  openai | anthropic | gemini
  LLM_MODEL     model name, e.g. gpt-5.4-mini, claude-sonnet-4-5, gemini-2.5-flash
LLM_PROVIDER and LLM_MODEL must be set together; they replace the model at every
chat call site (text and vision). Voice transcription is OpenAI-only and uses
OPENAI_API_KEY when set, else LLM_API_KEY if LLM_PROVIDER is openai.
"""
import os


def llm_key() -> str:
    return os.environ.get("LLM_API_KEY") or os.environ["EMERGENT_LLM_KEY"]


def stt_key() -> str:
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    if os.environ.get("LLM_PROVIDER") == "openai" and os.environ.get("LLM_API_KEY"):
        return os.environ["LLM_API_KEY"]
    return os.environ["EMERGENT_LLM_KEY"]


def model_for(provider: str, model: str) -> tuple:
    p, m = os.environ.get("LLM_PROVIDER"), os.environ.get("LLM_MODEL")
    return (p, m) if p and m else (provider, model)
