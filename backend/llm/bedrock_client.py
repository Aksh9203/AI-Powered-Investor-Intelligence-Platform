import json
import logging
from typing import Any, Dict, List, Optional, Tuple
import boto3
from botocore.exceptions import BotoCoreError, ClientError

from backend.config.settings import get_settings

logger = logging.getLogger("backend.llm.bedrock")
settings = get_settings()

# Converse stopReason -> degraded_reason (None = a complete answer). Unlisted reasons map to "llm_error".
STOP_REASON_DEGRADATION = {
    "end_turn": None,
    "stop_sequence": None,
    "max_tokens": "llm_truncated",
    "model_context_window_exceeded": "llm_truncated",
    "guardrail_intervened": "guardrail",
    "content_filtered": "guardrail",
}


def read_converse(response: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Returns (text, degraded_reason) for a Converse response."""
    text = "".join(block["text"] for block in response["output"]["message"].get("content", []) if "text" in block)
    reason = STOP_REASON_DEGRADATION.get(response.get("stopReason"), "llm_error")
    return text, reason or (None if text else "empty_answer")


class BedrockClient:
    """
    AWS Bedrock integration for LLM text generation and embeddings.
    Adheres strictly to the project directive:
      - Text generation: anthropic.claude-3-haiku-20240307-v1:0
      - Embeddings: amazon.titan-embed-text-v1 (or v2:0)
    """

    def __init__(self):
        self.region = settings.AWS_REGION
        self.text_model_id = settings.BEDROCK_TEXT_MODEL_ID
        self.embedding_model_id = settings.BEDROCK_EMBEDDING_MODEL_ID
        self._client = None

    @property
    def client(self):
        if self._client is None:
            kwargs = {"region_name": self.region}
            if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
                kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
                kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
                if settings.AWS_SESSION_TOKEN:
                    kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN

            self._client = boto3.client("bedrock-runtime", **kwargs)
        return self._client

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0
    ) -> str:
        """
        Generates text using Claude 3 Haiku via Bedrock Converse API.
        """
        return self.complete(prompt, system_prompt, max_tokens, temperature)["text"]

    def complete(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0
    ) -> Dict[str, Any]:
        """
        Like generate_text, but returns {"text", "degraded_reason", "provider"} so callers can tell
        a complete answer from a truncated, blocked or empty one.
        """
        try:
            messages = [
                {
                    "role": "user",
                    "content": [{"text": prompt}]
                }
            ]

            kwargs = {
                "modelId": self.text_model_id,
                "messages": messages,
                "inferenceConfig": {
                    "maxTokens": max_tokens,
                    "temperature": temperature
                }
            }

            if system_prompt:
                kwargs["system"] = [{"text": system_prompt}]

            response = self.client.converse(**kwargs)
            text, reason = read_converse(response)
            return {"text": text, "degraded_reason": reason, "provider": f"bedrock:{self.text_model_id}"}

        except (BotoCoreError, ClientError) as exc:
            logger.error(f"Amazon Bedrock Converse error: {exc}")
            raise RuntimeError(f"Amazon Bedrock inference error: {exc}") from exc
        except Exception as exc:
            logger.error(f"Unexpected error in Bedrock complete: {exc}")
            raise

    def get_embedding(self, text: str) -> List[float]:
        """
        Generates dense vector embeddings using Amazon Titan Embeddings.
        """
        try:
            body = json.dumps({"inputText": text})
            response = self.client.invoke_model(
                modelId=self.embedding_model_id,
                body=body,
                contentType="application/json",
                accept="application/json"
            )
            response_body = json.loads(response["body"].read().decode("utf-8"))
            return response_body["embedding"]

        except (BotoCoreError, ClientError) as exc:
            logger.error(f"Amazon Bedrock Embedding error: {exc}")
            raise RuntimeError(f"Amazon Bedrock embedding error: {exc}") from exc
        except Exception as exc:
            logger.error(f"Unexpected error in Bedrock get_embedding: {exc}")
            raise


# Singleton instance
bedrock_client = BedrockClient()
