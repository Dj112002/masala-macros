"""TracedLLM: records every LLM call in Langfuse, around ANY LLM client (real or fake).

This is the "decorator" (wrapper) pattern: TracedLLM has the same `parse()` as the client it wraps,
adds tracing, and passes the call through. Because it wraps the interface rather than living
inside OpenAILLMClient, the test suite's FakeLLM gets traced too, so the privacy rules are tested.

    llm = TracedLLM(OpenAILLMClient(...), tracer)
    parsed, record = llm.parse(prompt, Schema, user_text=..., image_jpeg=..., trace_id=...)
    # -> a "generation" in Langfuse named after the prompt, with tokens, cost and prompt version
"""

from __future__ import annotations

from app.llm.client import LLMClient, LLMError
from app.observability.tracing import Tracer


class TracedLLM:
    def __init__(self, inner: LLMClient, tracer: Tracer):
        self.inner = inner
        self.tracer = tracer
        self.model = inner.model

    def parse(self, prompt, schema, *, user_text, image_jpeg, trace_id, **kwargs):
        with self.tracer.generation(prompt, model=self.model, user_text=user_text,
                                    has_image=image_jpeg is not None) as generation:
            try:
                parsed, record = self.inner.parse(prompt, schema, user_text=user_text, image_jpeg=image_jpeg,
                                                  trace_id=trace_id, **kwargs)
            except LLMError as err:
                generation.update(level="ERROR", status_message=err.kind)
                raise
            usage = {"input": record.input_tokens, "output": record.output_tokens}
            if record.cached_tokens:
                usage["input_cached_tokens"] = record.cached_tokens
            if record.reasoning_tokens:
                usage["output_reasoning_tokens"] = record.reasoning_tokens
            generation.update(
                output=self.tracer.generation_output(prompt.name, parsed),
                usage_details=usage,
                cost_details={"total": record.cost_usd} if record.cost_usd is not None else None,
                metadata={"web_search_calls": record.web_search_calls} if getattr(record, "web_search_calls", 0) else None,
            )
            return parsed, record
