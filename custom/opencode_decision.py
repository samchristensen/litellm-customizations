"""
LiteLLM custom provider: OpenCode decision models (System One API) as chat models.

OpenCode's decision models (jev-*, gpt-6-luna-decision, gemini-decision-1) take
{"model", "state", "questions"} on /inference/systemone/v1/systemone and return
{"answers", "usage"}. LiteLLM can't translate that natively, and its pass-through
routes need Enterprise for per-key access. Exposing them as a custom chat provider
gives them per-key access control, budgets, rate limits and spend tracking, like any model.

Request (either form):
  1. questions as an extra body param, state = the last user message
     (a string, or chat parts such as image_url/input_audio/file for multimodal models):
       client.chat.completions.create(model="jev-1.14",
           messages=[{"role": "user", "content": "My payments failed for 3 days!"}],
           extra_body={"questions": {"urgent": {"type": "noul", "instructions": "Is this urgent?"}}})
  2. the full System One body as JSON in the last user message:
       messages=[{"role": "user", "content": '{"state": "...", "questions": {...}}'}]

Response: message.content is the JSON-encoded "answers" object, e.g.
  {"urgent": {"type": "noul", "noul": 0.93}}
The full upstream body is also in choices[0].message.provider_specific_fields["systemone"].
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
from litellm import CustomLLM
from litellm.llms.custom_llm import CustomLLMError
from litellm.types.utils import GenericStreamingChunk, ModelResponse, Usage

DEFAULT_API_BASE = "https://opencode.ai/inference/systemone/v1/systemone"
DEFAULT_TIMEOUT = 60.0
_LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50, keepalive_expiry=60)


def _content_to_state(content: Any) -> Any:
    """A user message's content as System One `state`: text stays text, parts stay parts."""
    if isinstance(content, list):
        # A text-only parts list collapses to a plain string; anything multimodal is passed as parts.
        if all(isinstance(p, dict) and p.get("type") == "text" for p in content):
            return "\n".join(p.get("text", "") for p in content)
        return content
    return content


def build_request(model: str, messages: list, optional_params: dict) -> dict:
    """Turn a chat-completions call into a System One request body."""
    user_msgs = [m for m in messages if m.get("role") == "user"]
    if not user_msgs:
        raise CustomLLMError(400, "decision models need a user message containing the state")
    content = user_msgs[-1].get("content")

    # Form 2: the whole System One body as JSON in the message.
    if isinstance(content, str) and content.lstrip().startswith("{"):
        try:
            body = json.loads(content)
        except json.JSONDecodeError:
            body = None
        if isinstance(body, dict) and "questions" in body:
            if "state" not in body:
                raise CustomLLMError(400, "JSON request body must include 'state'")
            return {**body, "model": model}

    # Form 1: questions as an extra param; LiteLLM may nest unknown params under extra_body.
    extra = optional_params.get("extra_body") or {}
    questions = optional_params.get("questions", extra.get("questions"))
    if not isinstance(questions, dict) or not questions:
        raise CustomLLMError(
            400,
            "decision models need 'questions': pass them as an extra body param "
            "(extra_body={'questions': {...}}) or send the full JSON body "
            '{"state": ..., "questions": {...}} as the user message',
        )
    state = optional_params.get("state", extra.get("state", _content_to_state(content)))
    return {"model": model, "state": state, "questions": questions}


def _upstream_model(model: str) -> str:
    return model.split("/", 1)[1] if model.startswith("opencode_decision/") else model


def _fill_response(raw: dict, model: str, model_response: ModelResponse) -> ModelResponse:
    usage = raw.get("usage") or {}
    prompt = int(usage.get("input_tokens") or 0)
    completion = int(usage.get("output_tokens") or 0)
    model_response.choices[0].message.content = json.dumps(raw.get("answers", {}))  # type: ignore[union-attr]
    model_response.choices[0].message.provider_specific_fields = {"systemone": raw}  # type: ignore[union-attr]
    model_response.choices[0].finish_reason = "stop"
    model_response.model = model
    model_response.created = int(time.time())
    model_response.usage = Usage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion)  # type: ignore[attr-defined]
    return model_response


def _raise_for_upstream(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400 or not isinstance(data, dict):
        msg = resp.text[:1000] if data is None else json.dumps(data)[:1000]
        raise CustomLLMError(resp.status_code if resp.status_code >= 400 else 502, f"OpenCode System One error: {msg}")
    return data


def _timeout(timeout: Any) -> Any:
    return timeout if isinstance(timeout, (int, float, httpx.Timeout)) else DEFAULT_TIMEOUT


class OpenCodeDecision(CustomLLM):
    def __init__(self) -> None:
        super().__init__()
        self._aclient: httpx.AsyncClient | None = None
        self._client: httpx.Client | None = None

    @property
    def aclient(self) -> httpx.AsyncClient:
        # Created lazily so it binds to the proxy's running event loop; reused for keep-alive.
        if self._aclient is None or self._aclient.is_closed:
            self._aclient = httpx.AsyncClient(limits=_LIMITS, timeout=DEFAULT_TIMEOUT)
        return self._aclient

    @property
    def client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(limits=_LIMITS, timeout=DEFAULT_TIMEOUT)
        return self._client

    @staticmethod
    def _prepare(model, messages, api_base, api_key, optional_params):
        if not api_key:
            raise CustomLLMError(500, "OPENCODE_API_KEY is not configured for this deployment")
        upstream = _upstream_model(model)
        body = build_request(upstream, messages, optional_params or {})
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        return upstream, api_base or DEFAULT_API_BASE, headers, body

    async def acompletion(self, model, messages, api_base, custom_prompt_dict, model_response, print_verbose,
                          encoding, api_key, logging_obj, optional_params, acompletion=None, litellm_params=None,
                          logger_fn=None, headers={}, timeout=None, client=None) -> ModelResponse:
        upstream, url, hdrs, body = self._prepare(model, messages, api_base, api_key, optional_params)
        try:
            resp = await self.aclient.post(url, headers=hdrs, json=body, timeout=_timeout(timeout))
        except httpx.TimeoutException as e:
            raise CustomLLMError(408, f"OpenCode System One timed out: {e}") from e
        except httpx.HTTPError as e:
            raise CustomLLMError(502, f"OpenCode System One request failed: {e}") from e
        return _fill_response(_raise_for_upstream(resp), upstream, model_response)

    def completion(self, model, messages, api_base, custom_prompt_dict, model_response, print_verbose,
                   encoding, api_key, logging_obj, optional_params, acompletion=None, litellm_params=None,
                   logger_fn=None, headers={}, timeout=None, client=None) -> ModelResponse:
        upstream, url, hdrs, body = self._prepare(model, messages, api_base, api_key, optional_params)
        try:
            resp = self.client.post(url, headers=hdrs, json=body, timeout=_timeout(timeout))
        except httpx.TimeoutException as e:
            raise CustomLLMError(408, f"OpenCode System One timed out: {e}") from e
        except httpx.HTTPError as e:
            raise CustomLLMError(502, f"OpenCode System One request failed: {e}") from e
        return _fill_response(_raise_for_upstream(resp), upstream, model_response)

    # Decisions arrive in one piece; for stream=True clients, emit them as a single chunk.
    @staticmethod
    def _as_chunk(resp: ModelResponse) -> GenericStreamingChunk:
        u = resp.usage  # type: ignore[attr-defined]
        return {
            "text": resp.choices[0].message.content or "",  # type: ignore[union-attr]
            "tool_use": None,
            "is_finished": True,
            "finish_reason": "stop",
            "usage": {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
                      "total_tokens": u.total_tokens},
            "index": 0,
        }

    async def astreaming(self, *args, **kwargs) -> AsyncIterator[GenericStreamingChunk]:
        yield self._as_chunk(await self.acompletion(*args, **kwargs))

    def streaming(self, *args, **kwargs) -> Iterator[GenericStreamingChunk]:
        yield self._as_chunk(self.completion(*args, **kwargs))


handler = OpenCodeDecision()
