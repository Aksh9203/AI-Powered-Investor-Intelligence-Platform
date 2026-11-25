from .gemini_client import GeminiClient, gemini_client


def get_llm_client():
    """Returns the Gemini client, the only LLM."""
    return gemini_client


__all__ = ["GeminiClient", "gemini_client", "get_llm_client"]
