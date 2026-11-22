"""Test doubles: a fake LLM that returns canned answers instantly and for free."""

from __future__ import annotations

import io

from PIL import Image

from app.llm.client import LLMCallRecord
from app.schemas.recognition import DetectedItem, RecognitionResult


def item(name="Rice", grams=160.0, eaten=True, **kw) -> DetectedItem:
    data = dict(name=name, dish_key=name.lower(), usda_query=name.lower(), is_composite_dish=False, est_grams=grams,
                household_unit="1 cup", confidence="high", likely_eaten=eaten, cooking_method=None)
    data.update(kw)
    return DetectedItem(**data)


def recognition(items=None, is_food=True, title="Rice with dal", **kw) -> RecognitionResult:
    data = dict(is_food=is_food, image_quality="good", dish_title=title,
                items=items if items is not None else [item(), item("Dal tadka", 150, is_composite_dish=True)],
                assumptions=["Assumed dal cooked with 1 tsp ghee"])
    data.update(kw)
    return RecognitionResult(**data)


class FakeLLM:
    """Records every call and returns a canned answer.

    `answer` can be:
      - a single object/exception: returned/raised for every call
      - a dict {SchemaClass: answer}: chosen by the schema requested (e.g. RecognitionResult vs AdviceOutput)
      - a callable (prompt, schema, user_text) -> answer: for answers that depend on the input
    Exceptions are raised instead of returned.
    """

    model = "fake-model"

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def parse(self, prompt, schema, *, user_text, image_jpeg, trace_id, **kwargs):
        self.calls.append({"prompt": prompt, "schema": schema, "user_text": user_text,
                           "image_jpeg": image_jpeg, "trace_id": trace_id, **kwargs})
        answer = self.answer
        if isinstance(answer, dict):
            answer = answer[schema]
        elif callable(answer) and not isinstance(answer, Exception):
            answer = answer(prompt, schema, user_text)
        if isinstance(answer, Exception):
            raise answer
        record = LLMCallRecord(trace_id=trace_id, prompt_name=prompt.name, prompt_version=prompt.version,
                               prompt_hash=prompt.content_hash, model=self.model, latency_ms=12,
                               input_tokens=1000, output_tokens=300, cost_usd=0.00025)
        return answer, record


def make_image_bytes(fmt="JPEG", size=(800, 600), color=(200, 150, 50), mode="RGB", **save_kw) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color if mode != "RGBA" else (*color, 128)).save(buf, format=fmt, **save_kw)
    return buf.getvalue()
