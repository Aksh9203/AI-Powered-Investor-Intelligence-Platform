"""Offline stand-ins for the Gemini client."""
import json
from types import SimpleNamespace

import httpx
from google import genai
from google.genai import types


def fake_gemini(text, finish_reason=None):
    response = SimpleNamespace(text=text, candidates=[SimpleNamespace(finish_reason=finish_reason)])
    return SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kwargs: response))


def failing_gemini(exc):
    def generate_content(**kwargs):
        raise exc
    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


def gemini_reply(*parts, finish="STOP"):
    """A generateContent response body as the Gemini REST API returns it."""
    return {"candidates": [{"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}]}


def function_call(name, args):
    return {"functionCall": {"name": name, "args": args}}


class ScriptedGemini:
    """A real google-genai client whose HTTP requests get scripted replies; the last one repeats.
    The SDK's own automatic function calling and JSON serialization run; nothing leaves the process.
    `requests` holds every request body the SDK sent. A reply that is an int is sent as that HTTP error status."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        transport = httpx.MockTransport(self._handle)
        self.client = genai.Client(api_key="test", http_options=types.HttpOptions(httpx_client=httpx.Client(transport=transport)))

    def _handle(self, request):
        self.requests.append(json.loads(request.content))
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": {"code": reply, "message": "scripted error", "status": "UNAVAILABLE"}})
        return httpx.Response(200, json=reply)

    def function_responses(self, request_index):
        """The functionResponse parts the SDK sent back to the model in one request."""
        return [part["functionResponse"] for content in self.requests[request_index]["contents"]
                for part in content.get("parts", []) if "functionResponse" in part]
