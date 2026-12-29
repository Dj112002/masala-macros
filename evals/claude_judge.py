"""The AI judge on Claude (Anthropic), used ONLY by the evaluations, never by the live app.

Why a different company: the advice is written by OpenAI (gpt-6-luna). Models from the same company
share training data and habits, so they tend to like the same answers. A Claude judge is a more
independent second opinion. Its scores can still be checked against a human (evals/judge_review.py).

ClaudeJudgeClient has the same `parse()` shape as app.llm.client.OpenAILLMClient, so the judge in
evals/advice.py works with either. Every call is timed, token-counted, priced and written to the call log.

    judge = ClaudeJudgeClient(api_key=..., model="claude-sonnet-5-5", timeout_s=45, price=..., call_log=...)
    verdict, record = judge.parse(prompt, JudgeOutput, user_text="...", image_jpeg=None, trace_id="t1")

Settings: JUDGE_MODEL (default claude-sonnet-5-5) and ANTHROPIC_API_KEY in .env.
No refusal fallback on purpose: a judge must be ONE known model. If Claude declines, the call fails,
the scenario has no judge score, and the quality gate fails visibly instead of silently switching judges.
"""

from __future__ import annotations

import time
from typing import TypeVar

import anthropic
from pydantic import BaseModel

from app.config import ModelPrice
from app.llm.client import CallLog, LLMCallRecord, LLMError
from app.llm.prompts import Prompt

T = TypeVar("T", bound=BaseModel)

# Room for adaptive thinking plus the short JSON verdict; you pay only for tokens actually used.
MAX_TOKENS = 16000


def is_claude(model: str) -> bool:
    return model.startswith("claude-")


class ClaudeJudgeClient:
    def __init__(self, *, api_key: str, model: str, timeout_s: float, price: ModelPrice | None,
                 call_log: CallLog, max_retries: int = 2, client: anthropic.Anthropic | None = None):
        self.model = model
        self._price = price
        self._log = call_log
        self._client = client or anthropic.Anthropic(api_key=api_key, timeout=timeout_s, max_retries=max_retries)

    def parse(self, prompt: Prompt, schema: type[T], *, user_text: str, image_jpeg: bytes | None,
              trace_id: str, tools: list[dict] | None = None, include: list[str] | None = None) -> tuple[T, LLMCallRecord]:
        if image_jpeg is not None or tools or include:
            raise ValueError("ClaudeJudgeClient only judges text: no images or tools")
        record = LLMCallRecord(trace_id=trace_id, prompt_name=prompt.name, prompt_version=prompt.version,
                               prompt_hash=prompt.content_hash, model=self.model)
        kwargs: dict = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": prompt.instructions,
            "messages": [{"role": "user", "content": user_text}],
            "output_format": schema,  # structured output: the reply is validated against the Pydantic model
        }
        if prompt.params.reasoning_effort:  # the judge prompt asks for "low": a short, focused check
            kwargs["output_config"] = {"effort": prompt.params.reasoning_effort}

        start = time.perf_counter()
        try:
            response = self._client.messages.parse(**kwargs)
        except anthropic.APITimeoutError as exc:
            raise self._fail(record, start, LLMError("timeout", str(exc))) from exc
        except anthropic.RateLimitError as exc:
            raise self._fail(record, start, LLMError("rate_limited", str(exc))) from exc
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise self._fail(record, start, LLMError("auth", str(exc))) from exc
        except (anthropic.APIConnectionError, anthropic.APIStatusError) as exc:
            raise self._fail(record, start, LLMError("unavailable", str(exc))) from exc

        record.latency_ms = round((time.perf_counter() - start) * 1000)
        record.provider_response_id = response.id
        usage = response.usage
        cache_read = usage.cache_read_input_tokens or 0
        cache_write = usage.cache_creation_input_tokens or 0
        # Anthropic reports cached tokens separately; the call log counts input INCLUDING cached tokens.
        record.input_tokens = (usage.input_tokens or 0) + cache_read + cache_write
        record.cached_tokens = cache_read
        record.output_tokens = usage.output_tokens or 0  # includes thinking tokens
        if self._price is not None and not cache_write:  # cache writes have their own price: never guess it
            record.cost_usd = self._price.cost_usd(record.input_tokens, record.cached_tokens, record.output_tokens)

        if response.stop_reason == "refusal":
            raise self._fail(record, start, LLMError("refused", "Claude declined to judge"), timed=False)
        if response.stop_reason == "max_tokens":
            raise self._fail(record, start, LLMError("bad_output", "response cut off (max_tokens)"), timed=False)
        parsed = response.parsed_output
        if parsed is None:
            raise self._fail(record, start, LLMError("bad_output", f"no parsed output (stop: {response.stop_reason})"),
                             timed=False)
        self._log.write(record)
        return parsed, record

    def _fail(self, record: LLMCallRecord, start: float, err: LLMError, *, timed: bool = True) -> LLMError:
        if timed:
            record.latency_ms = round((time.perf_counter() - start) * 1000)
        record.status = err.kind
        self._log.write(record)
        return err
