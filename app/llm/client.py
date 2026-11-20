"""The ONE place that talks to the LLM provider (OPS-3, OPS-9).

Every call:
  - uses a versioned prompt (app/llm/prompts.py)
  - must return data matching a Pydantic schema (structured output, OPS-2)
  - is timed, token-counted, priced, and written to the call log (no personal data)
  - turns provider errors into a small set of LLMError kinds the API can explain to users

Swapping models = change OPENAI_MODEL in .env. Swapping providers = add another class
with the same `parse()` method.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, TypeVar

import openai
from pydantic import BaseModel

from app.config import ModelPrice
from app.llm.prompts import Prompt

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """kind is one of: not_configured, auth, timeout, rate_limited, unavailable, bad_output, refused."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


@dataclass
class LLMCallRecord:
    """One row of the call log. Deliberately contains NO user text and NO image."""

    trace_id: str
    prompt_name: str
    prompt_version: str
    prompt_hash: str
    model: str
    status: str = "ok"  # "ok" or an LLMError kind
    latency_ms: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    provider_response_id: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))


class CallLog:
    """Append-only JSON Lines file: one LLM call per line. Easy to read, grep, or load into pandas.

    Example line:
    {"trace_id": "a1b2…", "prompt_name": "food_recognition", "prompt_version": "v1", "latency_ms": 6210,
     "input_tokens": 1410, "output_tokens": 690, "cost_usd": 0.000486, ...}
    """

    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: LLMCallRecord) -> None:
        log.info(
            "llm_call prompt=%s/%s model=%s status=%s latency_ms=%s tokens=%s/%s cost_usd=%s trace=%s",
            record.prompt_name, record.prompt_version, record.model, record.status, record.latency_ms,
            record.input_tokens, record.output_tokens, record.cost_usd, record.trace_id,
        )
        if not self.path:
            return
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(record)) + "\n")


class LLMClient(Protocol):
    model: str

    def parse(self, prompt: Prompt, schema: type[T], *, user_text: str,
              image_jpeg: bytes | None, trace_id: str) -> tuple[T, LLMCallRecord]: ...


class OpenAILLMClient:
    def __init__(self, *, api_key: str, model: str, timeout_s: float,
                 price: ModelPrice | None, call_log: CallLog, max_retries: int = 1):
        self.model = model
        self._price = price
        self._log = call_log
        self._client = openai.OpenAI(api_key=api_key, timeout=timeout_s, max_retries=max_retries)

    def parse(self, prompt: Prompt, schema: type[T], *, user_text: str,
              image_jpeg: bytes | None, trace_id: str) -> tuple[T, LLMCallRecord]:
        record = LLMCallRecord(trace_id=trace_id, prompt_name=prompt.name, prompt_version=prompt.version,
                               prompt_hash=prompt.content_hash, model=self.model)
        content: list[dict] = [{"type": "input_text", "text": user_text}]
        if image_jpeg is not None:
            data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
            content.append({"type": "input_image", "image_url": data_url, "detail": prompt.params.image_detail})

        kwargs: dict = {
            "model": self.model,
            "instructions": prompt.instructions,
            "input": [{"role": "user", "content": content}],
            "text_format": schema,
            "max_output_tokens": prompt.params.max_output_tokens,
            "store": False,  # don't keep our users' meals on the provider side
        }
        if prompt.params.reasoning_effort:
            kwargs["reasoning"] = {"effort": prompt.params.reasoning_effort}

        start = time.perf_counter()
        try:
            response = self._client.responses.parse(**kwargs)
        except openai.APITimeoutError as exc:
            raise self._fail(record, start, LLMError("timeout", str(exc))) from exc
        except openai.RateLimitError as exc:
            raise self._fail(record, start, LLMError("rate_limited", str(exc))) from exc
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise self._fail(record, start, LLMError("auth", str(exc))) from exc
        except openai.LengthFinishReasonError as exc:
            raise self._fail(record, start, LLMError("bad_output", "response cut off (max_output_tokens)")) from exc
        except openai.ContentFilterFinishReasonError as exc:
            raise self._fail(record, start, LLMError("refused", "content filter")) from exc
        except (openai.APIConnectionError, openai.APIStatusError) as exc:
            raise self._fail(record, start, LLMError("unavailable", str(exc))) from exc

        record.latency_ms = round((time.perf_counter() - start) * 1000)
        record.provider_response_id = getattr(response, "id", None)
        usage = getattr(response, "usage", None)
        if usage is not None:
            record.input_tokens = usage.input_tokens or 0
            record.output_tokens = usage.output_tokens or 0
            record.cached_tokens = getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
            record.reasoning_tokens = getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
        if self._price is not None:
            record.cost_usd = self._price.cost_usd(record.input_tokens, record.cached_tokens, record.output_tokens)

        parsed = getattr(response, "output_parsed", None)
        if parsed is None:
            status = getattr(response, "status", "unknown")
            record.status = "bad_output"
            self._log.write(record)
            raise LLMError("bad_output", f"no parsed output (response status: {status})")

        self._log.write(record)
        return parsed, record

    def _fail(self, record: LLMCallRecord, start: float, err: LLMError) -> LLMError:
        record.latency_ms = round((time.perf_counter() - start) * 1000)
        record.status = err.kind
        self._log.write(record)
        return err
