"""Offline stand-ins for the Bedrock and Gemini clients."""
from types import SimpleNamespace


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
