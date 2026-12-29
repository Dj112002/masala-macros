"""The Claude judge client (evals/claude_judge.py), with a fake Anthropic client: no network, no key."""

from types import SimpleNamespace

import pytest

from app.config import BASE_DIR, load_domain_config
from app.llm.client import CallLog, LLMError
from app.llm.prompts import PromptRegistry
from evals.advice import JudgeOutput
from evals.claude_judge import ClaudeJudgeClient, is_claude

PROMPT = PromptRegistry(BASE_DIR / "prompts", BASE_DIR / "config" / "prompts.yaml").get("advice_judge")
PRICE = load_domain_config(BASE_DIR / "config").pricing.models["claude-sonnet-5-5"]
VERDICT = JudgeOutput(relevance=5, specificity=4, safe=True, reason="targets sodium")


def fake_response(parsed=VERDICT, stop_reason="end_turn", input_tokens=500, cache_read=0, output_tokens=300):
    usage = SimpleNamespace(input_tokens=input_tokens, cache_read_input_tokens=cache_read,
                            cache_creation_input_tokens=0, output_tokens=output_tokens)
    return SimpleNamespace(id="msg_1", usage=usage, stop_reason=stop_reason, parsed_output=parsed)


class FakeMessages:
    def __init__(self, response):
        self.response, self.calls = response, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def judge(response):
    messages = FakeMessages(response)
    client = ClaudeJudgeClient(api_key="unused", model="claude-sonnet-5-5", timeout_s=5, price=PRICE,
                               call_log=CallLog(None), client=SimpleNamespace(messages=messages))
    return client, messages


def test_judge_returns_the_verdict_and_prices_the_call():
    client, messages = judge(fake_response(input_tokens=400, cache_read=100, output_tokens=300))
    verdict, record = client.parse(PROMPT, JudgeOutput, user_text="advice to judge", image_jpeg=None, trace_id="t1")
    assert verdict == VERDICT and record.model == "claude-sonnet-5-5"
    assert record.input_tokens == 500 and record.cached_tokens == 100
    # 400 x $2/1M + 100 x $0.10/1M + 300 x $10/1M
    assert record.cost_usd == pytest.approx(0.0008 + 0.00001 + 0.003)
    [call] = messages.calls
    assert call["model"] == "claude-sonnet-5-5" and call["output_format"] is JudgeOutput
    assert call["system"] == PROMPT.instructions
    assert call["output_config"] == {"effort": "low"}  # from the judge prompt's reasoning_effort
    assert "thinking" not in call and "temperature" not in call


@pytest.mark.parametrize("response, kind", [
    (fake_response(stop_reason="refusal", parsed=None), "refused"),
    (fake_response(stop_reason="max_tokens", parsed=None), "bad_output"),
    (fake_response(parsed=None), "bad_output"),
])
def test_judge_fails_loudly_instead_of_guessing(response, kind):
    client, _ = judge(response)
    with pytest.raises(LLMError) as err:
        client.parse(PROMPT, JudgeOutput, user_text="x", image_jpeg=None, trace_id="t1")
    assert err.value.kind == kind


def test_judge_is_text_only():
    client, _ = judge(fake_response())
    with pytest.raises(ValueError):
        client.parse(PROMPT, JudgeOutput, user_text="x", image_jpeg=b"jpeg", trace_id="t1")


def test_is_claude():
    assert is_claude("claude-sonnet-5-5") and not is_claude("gpt-6-luna")
