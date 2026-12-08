"""Tracing tests: the REAL Langfuse SDK, exporting to memory instead of the internet.

The most important test is the privacy one: it runs a full personalized analysis and checks every
byte that WOULD be sent to Langfuse for photos, notes, profile details and the advice text.
"""

import io
import json
import uuid

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import create_app
from app.observability.tracing import Tracer, mask
from app.schemas.recognition import RecognitionResult
from app.services.nutrition.matcher import UsdaMatchOutput
from app.services.personalization import AdviceOutput
from tests.conftest import make_settings
from tests.fakes import FakeLLM, make_image_bytes
from tests.test_pipeline import MEAL, PROFILE, FakeUsda, web_biryani

NOTE = "I have diabetes, is this ok for my sugar?"
ADVICE_TEXT = "This meal has about 120 g of carbs; with diabetes, consider a smaller rice portion."


@pytest.fixture
def traced_app():
    exporter = InMemorySpanExporter()
    # A unique public key per test: the SDK keeps one client per key.
    client = Langfuse(public_key=f"pk-lf-{uuid.uuid4().hex}", secret_key="sk-lf-test",
                      host="http://127.0.0.1:9", span_exporter=exporter, mask=mask, flush_at=1)
    tracer = Tracer(client)
    llm = FakeLLM({
        RecognitionResult: MEAL,
        UsdaMatchOutput: UsdaMatchOutput(fdc_id=168878, confidence="high", reason="plain rice"),
        AdviceOutput: AdviceOutput(advice_line=ADVICE_TEXT, answer="It has a lot of carbs for your diabetes.",
                                   may_contain=[], mentions_medication=False, mentions_diagnosis=False),
    })
    app = create_app(make_settings(), llm_client=llm, usda_client=FakeUsda(), web_finder=web_biryani, tracer=tracer)
    return app.test_client(), tracer, client, exporter


def analyze(client):
    form = {"image": (io.BytesIO(make_image_bytes()), "meal.jpg"), "comment": NOTE,
            "profile": json.dumps({**PROFILE, "name": "Mom"})}
    return client.post("/api/analyze", data=form, content_type="multipart/form-data")


def exported(client, exporter):
    client.flush()
    return exporter.get_finished_spans()


def test_one_trace_with_all_steps_even_across_threads(traced_app):
    http, _, lf, exporter = traced_app
    body = analyze(http).get_json()
    spans = exported(lf, exporter)
    names = [s.name for s in spans]
    for expected in ("analyze", "prepare_image", "food_recognition", "nutrition_lookup", "lookup",
                     "usda_match", "personalization", "advice"):
        assert expected in names, f"missing span {expected}: {names}"
    assert names.count("lookup") == 4  # one per detected food, each made in its own thread

    # Every span (including those from the lookup threads) belongs to ONE trace: our analysis_id
    trace_ids = {format(s.context.trace_id, "032x") for s in spans}
    assert trace_ids == {body["analysis_id"]}


def test_privacy_nothing_personal_leaves_the_app(traced_app):
    http, _, lf, exporter = traced_app
    analyze(http)
    spans = exported(lf, exporter)
    sent = json.dumps([dict(s.attributes) for s in spans])

    assert NOTE not in sent and "is this ok" not in sent      # the user's note
    assert "data:image" not in sent and "base64" not in sent  # the photo
    assert '"Mom"' not in sent                                 # the nickname
    assert "diabetes" not in sent.lower()                      # health condition (incl. inside advice text)
    assert "hypertension" not in sent
    assert ADVICE_TEXT not in sent
    assert "Assumed dal cooked with 1 tsp ghee" not in sent   # recognition assumptions may echo the note
    assert "[not sent: personal data]" in sent                 # placeholders show what was withheld
    # ...while the useful, non-personal parts ARE there
    assert "Chicken biryani" in sent or "chicken biryani" in sent
    usage = [json.loads(s.attributes["langfuse.observation.usage_details"]) for s in spans
             if "langfuse.observation.usage_details" in s.attributes]
    assert usage and all(u["input"] == 1000 for u in usage)    # token usage of every (fake) LLM call


def test_advice_text_only_when_explicitly_allowed(traced_app):
    http, tracer, lf, exporter = traced_app
    tracer.log_advice_text = True
    analyze(http)
    assert ADVICE_TEXT in json.dumps([dict(s.attributes) for s in exported(lf, exporter)])


def test_feedback_becomes_a_score_on_the_analysis_trace(traced_app, monkeypatch):
    http, _, lf, _ = traced_app
    scores = []
    monkeypatch.setattr(lf, "create_score", lambda **kw: scores.append(kw))
    resp = http.post("/api/feedback", json={"analysis_id": "a" * 32, "events": [
        {"type": "portion_change", "item": "Rice", "before": "160", "after": "220"},
        {"type": "remove", "item": "Jalebi", "before": None, "after": None}]})
    assert resp.status_code == 204
    assert scores == [{"trace_id": "a" * 32, "name": "user_corrections", "value": 2,
                       "comment": "portion_change: Rice 160 -> 220; remove: Jalebi", "data_type": None}]


def test_errors_are_marked_on_the_trace(traced_app):
    http, _, lf, exporter = traced_app
    http.post("/api/analyze", data={}, content_type="multipart/form-data")  # no image -> 400
    root = next(s for s in exported(lf, exporter) if s.name == "analyze")
    assert root.attributes.get("langfuse.observation.level") == "WARNING"


def test_mask_removes_images_and_truncates():
    data = {"a": "x data:image/jpeg;base64,/9j/4AAQSkZJRg== y", "b": ["z" * 5000], "c": 3}
    out = mask(data=data)
    assert out["a"] == "x [image removed] y"
    assert len(out["b"][0]) < 2100 and out["b"][0].endswith("…[truncated]")
    assert out["c"] == 3


def test_tracing_off_without_keys_and_in_tests():
    assert not Tracer.from_settings(make_settings()).enabled  # testing
    assert not Tracer.from_settings(make_settings(app_env="development")).enabled  # no keys
