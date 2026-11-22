"""Tests for the OpenAI client wrapper, with the network call replaced (no real API calls)."""

import json
from types import SimpleNamespace

import httpx2 as httpx  # the OpenAI SDK v3 uses httpx2 for its request/response objects
import openai
import pytest

from app.config import ModelPrice
from app.llm.client import CallLog, LLMError, OpenAILLMClient
from app.llm.prompts import Prompt
from app.schemas.recognition import RecognitionResult
from tests.fakes import recognition

PROMPT = Prompt(name="food_recognition", version="v1", instructions="Identify food.",
                user_template="Analyze. $note_block", params={"reasoning_effort": "low", "image_detail": "high"})
PRICE = ModelPrice(input_per_1m_tokens_usd=0.10, cached_input_per_1m_tokens_usd=0.01, output_per_1m_tokens_usd=0.50)


def make_client(tmp_path, behaviour):
    client = OpenAILLMClient(api_key="sk-test", model="gpt-6-luna", timeout_s=5, price=PRICE,
                             call_log=CallLog(tmp_path / "calls.jsonl"))
    sent = {}

    def fake_parse(**kwargs):
        sent.update(kwargs)
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour

    client._client = SimpleNamespace(responses=SimpleNamespace(parse=fake_parse))
    return client, sent


def ok_response(parsed=None):
    usage = SimpleNamespace(input_tokens=1200, output_tokens=400,
                            input_tokens_details=SimpleNamespace(cached_tokens=200),
                            output_tokens_details=SimpleNamespace(reasoning_tokens=150))
    return SimpleNamespace(id="resp_123", output_parsed=parsed or recognition(), usage=usage, status="completed")


def log_lines(tmp_path):
    return [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]


def test_cost_calculation_example():
    # 1,000 uncached x $0.10 + 200 cached x $0.01 + 400 out x $0.50, per million
    assert PRICE.cost_usd(1200, 200, 400) == pytest.approx(0.000302)
    assert ModelPrice().cost_usd(1000, 0, 100) is None  # unknown price -> no guessing


def test_successful_call_is_parsed_logged_and_priced(tmp_path):
    client, sent = make_client(tmp_path, ok_response())
    parsed, record = client.parse(PROMPT, RecognitionResult, user_text="Analyze. No note.",
                                  image_jpeg=b"\xff\xd8fakejpeg", trace_id="trace1")
    assert parsed.dish_title == "Rice with dal"
    assert record.cost_usd == pytest.approx(0.000302)
    assert record.reasoning_tokens == 150

    # What we sent to OpenAI
    assert sent["model"] == "gpt-6-luna"
    assert sent["store"] is False
    assert sent["reasoning"] == {"effort": "low"}
    assert "temperature" not in sent  # gpt-6-luna rejects it
    image_part = sent["input"][0]["content"][1]
    assert image_part["type"] == "input_image"
    assert image_part["image_url"].startswith("data:image/jpeg;base64,")
    assert image_part["detail"] == "high"

    # What we logged: numbers only, no user text, no image
    [row] = log_lines(tmp_path)
    assert row["status"] == "ok" and row["trace_id"] == "trace1" and row["prompt_version"] == "v1"
    assert "Analyze" not in json.dumps(row) and "base64" not in json.dumps(row)


@pytest.mark.parametrize("exc,kind", [
    (openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com")), "timeout"),
    (openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com")), "unavailable"),
])
def test_provider_errors_mapped_and_logged(tmp_path, exc, kind):
    client, _ = make_client(tmp_path, exc)
    with pytest.raises(LLMError) as err:
        client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
    assert err.value.kind == kind
    assert log_lines(tmp_path)[0]["status"] == kind


def test_status_errors_mapped(tmp_path):
    def status_error(cls, code):
        req = httpx.Request("POST", "https://api.openai.com")
        return cls("boom", response=httpx.Response(code, request=req), body=None)

    for exc, kind in [(status_error(openai.RateLimitError, 429), "rate_limited"),
                      (status_error(openai.AuthenticationError, 401), "auth"),
                      (status_error(openai.InternalServerError, 500), "unavailable")]:
        client, _ = make_client(tmp_path, exc)
        with pytest.raises(LLMError) as err:
            client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
        assert err.value.kind == kind


def test_missing_parsed_output_is_bad_output(tmp_path):
    response = ok_response()
    response.output_parsed = None
    response.status = "incomplete"
    client, _ = make_client(tmp_path, response)
    with pytest.raises(LLMError) as err:
        client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
    assert err.value.kind == "bad_output"
    assert log_lines(tmp_path)[0]["status"] == "bad_output"


# --- hosted web-search tool (milestone 6) -----------------------------------

WEB_PRICE = PRICE.model_copy(update={"web_search_per_1k_calls_usd": 10.0})


def web_response():
    """A response where the model ran 2 searches and opened 1 page."""
    response = ok_response()
    src = lambda url: SimpleNamespace(type="url", url=url)  # noqa: E731
    response.output = [
        SimpleNamespace(type="web_search_call", action=SimpleNamespace(
            type="search", sources=[src("https://www.fatsecret.com/a"), src("https://nutritionix.com/b")])),
        SimpleNamespace(type="web_search_call", action=SimpleNamespace(type="search", sources=None)),
        SimpleNamespace(type="web_search_call", action=SimpleNamespace(type="open_page", url="https://nutritionix.com/c")),
        SimpleNamespace(type="message", content=[]),
    ]
    return response


def test_tools_and_include_are_sent_only_when_given(tmp_path):
    client, sent = make_client(tmp_path, ok_response())
    client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
    assert "tools" not in sent and "include" not in sent

    tool = {"type": "web_search", "filters": {"allowed_domains": ["fatsecret.com"]}}
    client, sent = make_client(tmp_path, web_response())
    client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t",
                 tools=[tool], include=["web_search_call.action.sources"])
    assert sent["tools"] == [tool] and sent["include"] == ["web_search_call.action.sources"]


def test_web_search_calls_counted_and_priced(tmp_path):
    client, _ = make_client(tmp_path, web_response())
    client._price = WEB_PRICE
    _, record = client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t",
                             tools=[{"type": "web_search"}])
    assert record.web_search_calls == 2  # open_page is not a billed search
    assert record.web_sources == ["https://www.fatsecret.com/a", "https://nutritionix.com/b",
                                  "https://nutritionix.com/c"]
    assert record.cost_usd == pytest.approx(0.000302 + 2 * 0.01)
    # URLs stay out of the log file (they can contain the food name the user typed)
    [row] = log_lines(tmp_path)
    assert row["web_search_calls"] == 2 and "web_sources" not in row


def test_unknown_web_search_fee_means_unknown_cost(tmp_path):
    client, _ = make_client(tmp_path, web_response())  # PRICE has no web-search fee
    _, record = client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
    assert record.cost_usd is None
    # ...but a call without searches is still priced normally
    client, _ = make_client(tmp_path, ok_response())
    _, record = client.parse(PROMPT, RecognitionResult, user_text="x", image_jpeg=None, trace_id="t")
    assert record.cost_usd == pytest.approx(0.000302)


def test_web_search_cost_helper():
    assert WEB_PRICE.web_search_cost_usd(0) == 0.0
    assert WEB_PRICE.web_search_cost_usd(3) == pytest.approx(0.03)
    assert ModelPrice().web_search_cost_usd(1) is None
