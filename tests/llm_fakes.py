"""Offline stand-ins for the Gemini client."""
import json
from types import SimpleNamespace

import httpx
from google import genai
from google.genai import types


def converse_response(stop_reason, *blocks):
    return {"stopReason": stop_reason,
            "output": {"message": {"role": "assistant", "content": list(blocks)}},
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "metrics": {"latencyMs": 1}}


def tool_use(name, tool_input, tool_use_id="t1"):
    return {"toolUse": {"toolUseId": tool_use_id, "name": name, "input": tool_input}}


class FakeConverse:
    """Bedrock runtime client that replays scripted converse responses; the last one repeats."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def converse(self, **kwargs):
        self.calls += 1
        response = self.responses[min(self.calls, len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response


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
