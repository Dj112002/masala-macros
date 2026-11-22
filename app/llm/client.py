"""The ONE place that talks to the LLM provider (OPS-3, OPS-9).

Every call:
  - uses a versioned prompt (app/llm/prompts.py)
  - must return data matching a Pydantic schema (structured output, OPS-2)
  - is timed, token-counted, priced, and written to the call log (no personal data)
  - turns provider errors into a small set of LLMError kinds the API can explain to users

Swapping models = change OPENAI_MODEL in .env. Swapping providers = add another class
with the same `parse()` method.

Hosted tools (milestone 6): `parse(..., tools=[{"type": "web_search", ...}])` lets the model
search the web before answering. The record then also counts the searches (their fee is
added to cost_usd) and lists the URLs the search tool returned (kept in memory for checks,
NOT written to the log file because URLs can contain the user's food name).
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, fields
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
    web_search_calls: int = 0  # searches made by the hosted web-search tool (each one has a fee)
    # Every URL the web-search tool returned or opened. Used to check that a URL the model cites
    # really came from the search. metadata={"log": False} keeps it OUT of the log file.
    web_sources: list[str] = field(default_factory=list, metadata={"log": False})

    def log_row(self) -> dict:
        """The fields that go into the call log (everything except fields marked log=False)."""
        return {f.name: getattr(self, f.name) for f in fields(self) if f.metadata.get("log", True)}


class CallLog:
    """Append-only JSON Lines file: one LLM call per line. Easy to read, grep, or load into pandas.

    Example line:
    {"trace_id": "a1b2…", "prompt_name": "food_recognition", "prompt_version": "v1", "latency_ms": 6210,
     "input_tokens": 1410, "output_tokens": 690, "cost_usd": 0.000486, ...}
    """

    MAX_TRACES = 500  # how many recent requests we keep running totals for (memory stays small)

    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        self._per_trace: OrderedDict[str, dict] = OrderedDict()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: LLMCallRecord) -> None:
        log.info(
            "llm_call prompt=%s/%s model=%s status=%s latency_ms=%s tokens=%s/%s cost_usd=%s trace=%s",
            record.prompt_name, record.prompt_version, record.model, record.status, record.latency_ms,
            record.input_tokens, record.output_tokens, record.cost_usd, record.trace_id,
        )
        with self._lock:
            self._add_to_trace(record)
            if self.path:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record.log_row()) + "\n")

    def _add_to_trace(self, record: LLMCallRecord) -> None:
        totals = self._per_trace.setdefault(record.trace_id, {"llm_calls": 0, "cost_usd": 0.0, "cost_known": True,
                                                              "by_prompt": {}})
        self._per_trace.move_to_end(record.trace_id)
        totals["llm_calls"] += 1
        totals["by_prompt"][record.prompt_name] = totals["by_prompt"].get(record.prompt_name, 0) + 1
        if record.cost_usd is None:
            totals["cost_known"] = False
        else:
            totals["cost_usd"] += record.cost_usd
        while len(self._per_trace) > self.MAX_TRACES:
            self._per_trace.popitem(last=False)

    def trace_summary(self, trace_id: str) -> dict:
        """All LLM calls made for one request, e.g. one photo analysis:
        {"llm_calls": 5, "cost_usd": 0.0121, "by_prompt": {"food_recognition": 1, "usda_match": 2, ...}}.
        cost_usd is None if any call's price was unknown. Tavily searches are not LLM calls and are not included.
        """
        with self._lock:
            t = self._per_trace.get(trace_id)
            if t is None:
                return {"llm_calls": 0, "cost_usd": 0.0, "by_prompt": {}}
            return {"llm_calls": t["llm_calls"], "cost_usd": round(t["cost_usd"], 6) if t["cost_known"] else None,
                    "by_prompt": dict(t["by_prompt"])}


class LLMClient(Protocol):
    model: str

    def parse(self, prompt: Prompt, schema: type[T], *, user_text: str,
              image_jpeg: bytes | None, trace_id: str,
              tools: list[dict] | None = None, include: list[str] | None = None) -> tuple[T, LLMCallRecord]: ...


class OpenAILLMClient:
    def __init__(self, *, api_key: str, model: str, timeout_s: float,
                 price: ModelPrice | None, call_log: CallLog, max_retries: int = 1):
        self.model = model
        self._price = price
        self._log = call_log
        self._client = openai.OpenAI(api_key=api_key, timeout=timeout_s, max_retries=max_retries)

    def parse(self, prompt: Prompt, schema: type[T], *, user_text: str,
              image_jpeg: bytes | None, trace_id: str,
              tools: list[dict] | None = None, include: list[str] | None = None) -> tuple[T, LLMCallRecord]:
        """Call the model and return (parsed answer, call record).

        tools:   optional hosted tools, e.g. [{"type": "web_search",
                 "filters": {"allowed_domains": ["fatsecret.com"]}}]
        include: optional extra response fields, e.g. ["web_search_call.action.sources"]
                 (needed to see every URL the search returned, not just the cited ones)
        """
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
        if tools:
            kwargs["tools"] = tools
        if include:
            kwargs["include"] = include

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
        record.web_search_calls, record.web_sources = _web_search_activity(response)
        if self._price is not None:
            token_cost = self._price.cost_usd(record.input_tokens, record.cached_tokens, record.output_tokens)
            tool_cost = self._price.web_search_cost_usd(record.web_search_calls)
            # Unknown + anything = unknown: never log a cost that silently leaves out a fee.
            if token_cost is not None and tool_cost is not None:
                record.cost_usd = round(token_cost + tool_cost, 8)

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


def _web_search_activity(response) -> tuple[int, list[str]]:
    """Count billable web searches and collect every URL the search tool touched.

    The response's `output` list holds one "web_search_call" item per tool action. An action is:
      - "search":        a search query (this is what OpenAI bills as a tool call); with
                         include=["web_search_call.action.sources"] it lists the result URLs
      - "open_page":     the model opened one URL from the results
      - "find_in_page":  the model searched inside an opened page
    Example: 1 search returning 15 URLs + 1 open_page -> (1, [16 URLs]).
    """
    calls = 0
    urls: list[str] = []
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) != "web_search_call":
            continue
        action = getattr(item, "action", None)
        kind = getattr(action, "type", "search")
        if kind == "search":
            calls += 1
            for source in getattr(action, "sources", None) or []:
                if getattr(source, "url", None):
                    urls.append(source.url)
        elif getattr(action, "url", None):
            urls.append(action.url)
    return calls, list(dict.fromkeys(urls))  # de-duplicate, keep order
