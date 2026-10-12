from .bedrock_client import BedrockClient, bedrock_client
from .gemini_client import GeminiClient, gemini_client
from backend.config.settings import get_settings


def get_llm_client():
    """
    Returns the active LLM client based on LLM_PROVIDER setting.
    Defaults to Gemini ('gemini') or falls back to Bedrock ('bedrock').
    """
    settings = get_settings()
    if settings.LLM_PROVIDER.lower() == "gemini":
        return gemini_client
    return bedrock_client


__all__ = ["BedrockClient", "bedrock_client", "GeminiClient", "gemini_client", "get_llm_client"]
