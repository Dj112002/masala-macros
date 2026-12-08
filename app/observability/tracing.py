"""Tracing with Langfuse (milestone 8, OPS-3 / OPS-8) — and the privacy rules for what leaves the app.

A TRACE is the timeline of one request. For one photo analysis it looks like:

    analyze                                   12.4 s   $0.0117   tags: recognition:v3, production
    ├─ prepare_image                           0.1 s
    ├─ food_recognition (generation)           4.2 s   2,111 tokens   output: Dal tadka 150 g, ...
    ├─ nutrition_lookup                        6.1 s
    │   ├─ lookup "dal tadka"  -> web          6.1 s
    │   │   └─ web_nutrition (generation)      6.0 s   1 web search
    │   └─ lookup "white rice" -> saved table  2 ms
    └─ personalization                         1.9 s
        └─ advice (generation)                 1.9 s

PRIVACY (decided 2026-11-22: "results, no personal data"). NEVER sent to Langfuse:
  - photos (the vision call's input is replaced by a placeholder),
  - the user's note, nickname, profile, health conditions, allergies, age,
  - the advice TEXT (it can name a condition, e.g. "with high blood pressure, ..."), unless
    LANGFUSE_LOG_ADVICE_TEXT=true is set for your own testing.
  Food names, grams, nutrition numbers, sources, timings, tokens and costs ARE sent.
A second safety net, `mask()`, scrubs anything that looks like an image before it leaves the app.

When Langfuse isn't configured (no keys, or tests), Tracer is a no-op: every method does nothing,
so the rest of the code never needs `if tracing_enabled:` checks.
"""

from __future__ import annotations

import contextvars
import logging
import re
from collections.abc import Callable, Iterator
from concurrent.futures import Executor, Future
from contextlib import contextmanager
from typing import Any

log = logging.getLogger(__name__)

# Prompts whose INPUT contains personal data (the photo + note, or the profile + note).
PRIVATE_INPUT_PROMPTS = {"food_recognition", "advice"}
# Prompts whose OUTPUT may contain personal data (advice can mention a health condition).
PRIVATE_OUTPUT_PROMPTS = {"advice"}
# Single output fields that may echo the user's note, e.g. recognition "assumptions" could say
# "User noted they have diabetes". Sent only as a count.
PRIVATE_OUTPUT_FIELDS = {"food_recognition": {"assumptions"}}

MAX_TEXT_CHARS = 2000  # long inputs (e.g. web page text) are cut to keep traces readable and cheap
_IMAGE_DATA = re.compile(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]+")


def mask(*, data: Any, **_: Any) -> Any:
    """Langfuse calls this on every input/output/metadata before sending. Second safety net:
    removes embedded images and cuts very long strings, recursively.

    Example: "data:image/jpeg;base64,/9j/4AAQ..." -> "[image removed]"
    """
    if isinstance(data, str):
        data = _IMAGE_DATA.sub("[image removed]", data)
        return data if len(data) <= MAX_TEXT_CHARS else data[:MAX_TEXT_CHARS] + " …[truncated]"
    if isinstance(data, dict):
        return {k: mask(data=v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask(data=v) for v in data]
    return data


class _Noop:
    """Stands in for a Langfuse span when tracing is off: accepts any update and ignores it."""

    def update(self, **_: Any) -> "_Noop":
        return self


NOOP = _Noop()


class Tracer:
    def __init__(self, client=None, *, log_advice_text: bool = False):
        self._client = client          # a langfuse.Langfuse, or None = disabled
        self.log_advice_text = log_advice_text

    # ---------------------------------------------------------------- setup

    @classmethod
    def from_settings(cls, settings) -> "Tracer":
        """Enabled only when both keys are set (and never in tests)."""
        if settings.app_env == "testing" or not (settings.langfuse_public_key and settings.langfuse_secret_key):
            return cls(None)
        try:
            from langfuse import Langfuse

            client = Langfuse(
                public_key=settings.langfuse_public_key.get_secret_value(),
                secret_key=settings.langfuse_secret_key.get_secret_value(),
                host=settings.langfuse_host,
                environment=settings.app_env,       # "development" / "production" filter in the UI
                release=settings.app_version,
                mask=mask,
            )
        except Exception as exc:  # noqa: BLE001 - monitoring must never stop the app from starting
            log.warning("Langfuse disabled: could not start client (%s)", type(exc).__name__)
            return cls(None)
        return cls(client, log_advice_text=settings.langfuse_log_advice_text)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    # ---------------------------------------------------------------- traces and spans

    @contextmanager
    def request(self, name: str, *, trace_id: str, tags: list[str] | None = None,
                metadata: dict | None = None) -> Iterator[Any]:
        """The root of one trace. We reuse our request id (32 hex chars) as the Langfuse trace id,
        so a later /api/feedback call can attach the user's corrections to the same trace."""
        if not self.enabled:
            yield NOOP
            return
        from langfuse import propagate_attributes

        with self._client.start_as_current_observation(trace_context={"trace_id": trace_id},
                                                       name=name, as_type="span", metadata=metadata) as span:
            with propagate_attributes(trace_name=name, tags=tags or []):
                yield span

    @contextmanager
    def span(self, name: str, *, input: Any = None, metadata: dict | None = None,
             as_type: str = "span") -> Iterator[Any]:
        """A step inside the current trace (e.g. "nutrition_lookup"). Call `.update(output=...)` on it."""
        if not self.enabled:
            yield NOOP
            return
        with self._client.start_as_current_observation(name=name, as_type=as_type, input=input,
                                                       metadata=metadata) as span:
            yield span

    @contextmanager
    def generation(self, prompt, *, model: str, user_text: str, has_image: bool) -> Iterator[Any]:
        """One LLM call. Applies the privacy rules to the input here; the output via `generation_output`."""
        if not self.enabled:
            yield NOOP
            return
        if prompt.name in PRIVATE_INPUT_PROMPTS:
            safe_input = {"note": "[not sent: personal data]", "photo": "[not sent]" if has_image else None,
                          "profile": "[not sent: personal data]" if prompt.name == "advice" else None}
        else:
            safe_input = user_text  # food names and public web-page text only
        with self._client.start_as_current_observation(
            name=prompt.name, as_type="generation", model=model, input=safe_input,
            model_parameters={"reasoning_effort": prompt.params.reasoning_effort or "default",
                              "max_output_tokens": prompt.params.max_output_tokens},
            metadata={"prompt_name": prompt.name, "prompt_version": prompt.version,
                      "prompt_hash": prompt.content_hash},
            version=prompt.version,
        ) as generation:
            yield generation

    def generation_output(self, prompt_name: str, parsed: Any) -> Any:
        """What to show as the LLM's output in Langfuse (the advice text only if explicitly allowed)."""
        data = parsed.model_dump() if hasattr(parsed, "model_dump") else parsed
        if prompt_name in PRIVATE_OUTPUT_PROMPTS and not self.log_advice_text and isinstance(data, dict):
            return {k: (f"[not sent: {len(v)} chars]" if isinstance(v, str) else v) for k, v in data.items()}
        if isinstance(data, dict):
            for field in PRIVATE_OUTPUT_FIELDS.get(prompt_name, ()):
                if isinstance(data.get(field), list):
                    data = {**data, field: f"[not sent: {len(data[field])} items, may echo the user's note]"}
        return data

    # ---------------------------------------------------------------- scores, links, threads

    def score(self, *, trace_id: str, name: str, value: float | str, comment: str | None = None,
              data_type: str | None = None) -> None:
        """Attach a score to a trace, e.g. how many corrections the user made to that analysis."""
        if not self.enabled:
            return
        try:
            self._client.create_score(trace_id=trace_id, name=name, value=value, comment=comment, data_type=data_type)
        except Exception as exc:  # noqa: BLE001
            log.warning("Langfuse score failed: %s", type(exc).__name__)

    def trace_url(self, trace_id: str) -> str | None:
        if not self.enabled:
            return None
        try:
            return self._client.get_trace_url(trace_id=trace_id)
        except Exception:  # noqa: BLE001
            return None

    def flush(self) -> None:
        if self.enabled:
            self._client.flush()

    @staticmethod
    def submit(pool: Executor, fn: Callable, *args: Any) -> Future:
        """pool.submit() that keeps the current trace.

        Why: tracing remembers "where we are" (the current span) in a context variable. A new
        thread starts with an EMPTY context, so spans made in it would float as separate traces.
        Copying the context per task (in the submitting thread) keeps them inside the right trace.
        """
        return pool.submit(contextvars.copy_context().run, fn, *args)


DISABLED = Tracer(None)
