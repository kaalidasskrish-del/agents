"""Thin, provider-agnostic wrapper around an OpenAI-compatible chat completion API.

Supports OpenAI, Azure OpenAI (via OPENAI_BASE_URL) and any gateway implementing
the same REST contract. Structured output is enforced by asking for strict JSON
and validating/repairing against a Pydantic schema.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Type, TypeVar

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, BadRequestError, NotFoundError, OpenAI
from pydantic import BaseModel, ValidationError
from tenacity import retry, retry_if_exception, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import settings
from app.llm.usage_tracker import record_llm_call

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Transient network/provider errors worth retrying (in addition to malformed JSON output).
_TRANSIENT_ERRORS = (
    json.JSONDecodeError,
    ValidationError,
    APIConnectionError,
    APITimeoutError,
    APIStatusError,
    httpx.HTTPError,
)

# BadRequestError/NotFoundError under native structured outputs usually mean "this model/
# provider doesn't support response_format=json_schema" — a deterministic failure that
# should fall back immediately rather than burn retries.
_NATIVE_NON_RETRYABLE = (BadRequestError, NotFoundError)

# Throttles concurrent outbound requests so parallel pipeline stages don't all burst at
# once against low-tokens-per-minute provider limits (free tiers).
_request_semaphore = threading.Semaphore(settings.llm_max_concurrent_requests)

# Enforces a minimum gap between request starts, for providers with a hard
# requests-per-minute cap (independent of token size or concurrency).
_pacer_lock = threading.Lock()
_last_request_started_at = 0.0


def _wait_for_pacing_slot() -> None:
    interval = settings.llm_min_request_interval_seconds
    if interval <= 0:
        return
    global _last_request_started_at
    with _pacer_lock:
        now = time.monotonic()
        wait_for = _last_request_started_at + interval - now
        if wait_for > 0:
            time.sleep(wait_for)
        _last_request_started_at = time.monotonic()


class LLMNotConfiguredError(RuntimeError):
    """Raised when no LLM API key is configured."""


class LLMOutputError(RuntimeError):
    """Raised when the model repeatedly fails to produce valid structured output."""


def _client(api_key: str, base_url: str) -> OpenAI:
    if not api_key:
        raise LLMNotConfiguredError(
            "OPENAI_API_KEY is not set. Configure it in your .env file (or the org's Settings) to enable AI-generated content."
        )
    # Generous read timeout + streaming (below) avoids proxies/VPNs killing long-idle connections
    # while a large non-streamed completion is still being generated server-side.
    timeout = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)
    return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise LLMOutputError("Model response did not contain a JSON object.")
    return json.loads(text[start : end + 1])


class LLMClient:
    """Runs single structured-output completions against the configured model.

    By default reads credentials live from the global `settings` singleton (exact
    existing behavior for the CLI and single-tenant usage, including picking up
    Settings-UI changes without recreating the client). Pass `api_key`/`base_url`/
    `model` explicitly to pin this instance to one organization's own credentials
    instead — used by the multi-tenant web app, one fresh client per request.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        org_id: int | None = None,
    ) -> None:
        self._api_key_override = api_key
        self._base_url_override = base_url
        self._model_override = model
        # Tags usage records so org-scoped billing/audit stays accurate; None = global/CLI usage.
        self.org_id = org_id
        self._client: OpenAI | None = None
        self._client_key: tuple[str, str, str] | None = None
        # Cached per-instance once we learn whether the provider/model supports the SDK's
        # native structured-output parsing, so we don't retry a doomed request every call.
        self._native_structured_supported: bool | None = None

    @property
    def _api_key(self) -> str:
        return self._api_key_override if self._api_key_override is not None else settings.openai_api_key

    @property
    def _base_url(self) -> str:
        return self._base_url_override if self._base_url_override is not None else settings.openai_base_url

    @property
    def _model(self) -> str:
        return self._model_override if self._model_override is not None else settings.openai_model

    @property
    def client(self) -> OpenAI:
        # Rebuild if the API key/base URL/model changed since the last call (e.g. updated
        # via the Settings UI), rather than caching a client with stale credentials forever.
        key = (self._api_key, self._base_url, self._model)
        if self._client is None or key != self._client_key:
            self._client = _client(self._api_key, self._base_url)
            self._client_key = key
            self._native_structured_supported = None
        return self._client

    def _complete(self, system_prompt: str, user_prompt: str) -> str:
        """Stream the completion and join it, rather than waiting for one large buffered response."""
        chunks: list[str] = []
        with _request_semaphore:
            _wait_for_pacing_slot()
            stream = self.client.chat.completions.create(
                model=self._model,
                temperature=settings.llm_temperature,
                max_tokens=settings.llm_max_output_tokens,
                stream=True,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta.content
                if delta:
                    chunks.append(delta)
        result = "".join(chunks)
        # Streaming responses don't reliably report usage across providers (some error on
        # the stream_options param entirely); approximate from character counts instead.
        prompt_tokens = (len(system_prompt) + len(user_prompt)) // 4
        completion_tokens = len(result) // 4
        record_llm_call(
            self._model, prompt_tokens, completion_tokens, prompt_tokens + completion_tokens, estimated=True,
            org_id=self.org_id,
        )
        return result

    @retry(
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        retry=retry_if_exception(
            lambda exc: isinstance(exc, _TRANSIENT_ERRORS) and not isinstance(exc, _NATIVE_NON_RETRYABLE)
        ),
        reraise=True,
    )
    def _generate_native(self, system_prompt: str, user_prompt: str, schema: Type[T]) -> T:
        with _request_semaphore:
            _wait_for_pacing_slot()
            completion = self.client.beta.chat.completions.parse(
                model=self._model,
                temperature=settings.llm_temperature,
                max_tokens=settings.llm_max_output_tokens,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=schema,
            )
        message = completion.choices[0].message
        if message.refusal:
            raise LLMOutputError(f"Model refused to answer: {message.refusal}")
        if message.parsed is None:
            raise LLMOutputError("Model returned no parsed structured output.")
        if completion.usage is not None:
            record_llm_call(
                self._model,
                completion.usage.prompt_tokens,
                completion.usage.completion_tokens,
                completion.usage.total_tokens,
                estimated=False,
                org_id=self.org_id,
            )
        return message.parsed

    @retry(
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        retry=retry_if_exception_type(_TRANSIENT_ERRORS + (LLMOutputError,)),
        reraise=True,
    )
    def _generate_fallback(self, system_prompt: str, user_prompt: str, schema: Type[T]) -> T:
        """Prompt-based JSON generation, for providers without native structured-output support."""
        # Compact (no indent) encoding cuts schema token overhead roughly in half vs. pretty-printing.
        schema_json = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        instructions = (
            f"{user_prompt}\n\n"
            "Respond with ONLY a single valid JSON object (no markdown fences, no commentary) "
            f"that conforms exactly to this JSON Schema:\n{schema_json}"
        )
        content = self._complete(system_prompt, instructions)
        try:
            data = _extract_json(content)
            return schema.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Structured output validation failed: %s", exc)
            raise

    def generate_structured(self, system_prompt: str, user_prompt: str, schema: Type[T]) -> T:
        """Call the model and return `schema`-validated data.

        Prefers the SDK's native structured-output parsing (guarantees schema-conforming
        JSON) and transparently falls back to prompt+regex JSON extraction for providers
        or models that don't support it.
        """
        if settings.use_native_structured_outputs and self._native_structured_supported is not False:
            try:
                result = self._generate_native(system_prompt, user_prompt, schema)
                self._native_structured_supported = True
                return result
            except (BadRequestError, NotFoundError) as exc:
                logger.warning(
                    "Native structured outputs unsupported by model '%s' (%s); falling back to "
                    "prompt-based JSON for the rest of this run.",
                    self._model,
                    exc,
                )
                self._native_structured_supported = False
        return self._generate_fallback(system_prompt, user_prompt, schema)

    @retry(
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        retry=retry_if_exception_type(_TRANSIENT_ERRORS),
        reraise=True,
    )
    def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        return self._complete(system_prompt, user_prompt)


llm_client = LLMClient()
