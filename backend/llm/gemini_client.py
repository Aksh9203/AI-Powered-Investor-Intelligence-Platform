import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from backend.config.settings import get_settings

logger = logging.getLogger("backend.llm.gemini")
settings = get_settings()

# Candidate finish_reason name -> degraded_reason. Unlisted reasons (e.g. STOP) mean a complete answer.
FINISH_REASON_DEGRADATION = {
    "MAX_TOKENS": "llm_truncated",
    "SAFETY": "guardrail",
    "PROHIBITED_CONTENT": "guardrail",
    "BLOCKLIST": "guardrail",
    "SPII": "guardrail",
    "RECITATION": "guardrail",
}


def read_gemini(response: Any) -> Tuple[str, Optional[str]]:
    """Returns (text, degraded_reason) for a generate_content response."""
    text = response.text or ""
    candidates = getattr(response, "candidates", None) or []
    finish = getattr(candidates[0].finish_reason, "name", None) if candidates else None
    blocked = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
    reason = "guardrail" if blocked else FINISH_REASON_DEGRADATION.get(finish)
    return text, reason or (None if text else "empty_answer")


class GeminiClient:
    """
    Google Gemini integration using the official google-genai SDK.
    Optimized for Gemini 2.5 Flash (gemini-2.5-flash) free tier in Google AI Studio.
    """

    def __init__(self):
        self.model_id = settings.GEMINI_MODEL_ID
        self.embedding_model_id = settings.GEMINI_EMBEDDING_MODEL_ID
        self._client = None

    @property
    def client(self):
        if self._client is None:
            api_key = settings.GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY")
            if not api_key:
                logger.warning("GEMINI_API_KEY not configured. Set GEMINI_API_KEY in .env to enable live Gemini inference.")
                return None
            try:
                from google import genai
                self._client = genai.Client(api_key=api_key)
            except Exception as exc:
                logger.error(f"Failed to initialize google-genai client: {exc}")
                return None
        return self._client

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0
    ) -> str:
        """
        Generates text using Gemini 2.5 Flash via google-genai SDK.
        """
        return self.complete(prompt, system_prompt, max_tokens, temperature)["text"]

    def complete(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        thinking_budget: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Like generate_text, but returns {"text", "degraded_reason", "provider"} so callers can tell
        a complete answer from a truncated, blocked or empty one. On 2.5 models thinking tokens count
        against max_tokens; thinking_budget caps them (None leaves the model's dynamic default).
        """
        client = self.client
        if client is None:
            raise RuntimeError("GEMINI_API_KEY not set. Please add GEMINI_API_KEY=... to your .env file.")

        try:
            from google.genai import types

            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens,
            )
            if system_prompt:
                config.system_instruction = system_prompt
            if thinking_budget is not None:
                config.thinking_config = types.ThinkingConfig(thinking_budget=thinking_budget)

            response = client.models.generate_content(
                model=self.model_id,
                contents=prompt,
                config=config
            )
            text, reason = read_gemini(response)
            return {"text": text, "degraded_reason": reason, "provider": f"gemini:{self.model_id}"}

        except Exception as exc:
            logger.error(f"Google Gemini complete error: {exc}")
            raise RuntimeError(f"Google Gemini inference error: {exc}") from exc

    def get_embedding(self, text: str) -> List[float]:
        """
        Generates dense vector embeddings using Google GenAI embed_content.
        Ensures vector dimension matches PostgreSQL schema vector(1536).
        """
        client = self.client
        if client is None:
            raise RuntimeError("GEMINI_API_KEY not set. Please add GEMINI_API_KEY=... to your .env file.")

        try:
            from google.genai import types

            # Request 1536 dimensions if supported, otherwise adapt dimensionality
            try:
                response = client.models.embed_content(
                    model=self.embedding_model_id,
                    contents=text,
                    config=types.EmbedContentConfig(output_dimensionality=1536)
                )
            except Exception:
                response = client.models.embed_content(
                    model=self.embedding_model_id,
                    contents=text
                )

            # Extract embedding vector
            if hasattr(response, "embedding") and response.embedding:
                values = list(response.embedding.values)
            elif hasattr(response, "embeddings") and response.embeddings:
                values = list(response.embeddings[0].values)
            else:
                raise ValueError("Could not extract embedding values from Gemini response")

            # Pad or slice to exactly 1536 dimensions for pgvector schema compatibility
            target_dim = 1536
            if len(values) < target_dim:
                values = values + [0.0] * (target_dim - len(values))
            elif len(values) > target_dim:
                values = values[:target_dim]

            return values

        except Exception as exc:
            logger.error(f"Google Gemini embedding error: {exc}")
            raise RuntimeError(f"Google Gemini embedding error: {exc}") from exc


gemini_client = GeminiClient()
