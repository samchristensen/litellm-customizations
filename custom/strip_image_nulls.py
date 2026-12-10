"""
LiteLLM proxy hook: drop null fields from /v1/images/generations and /v1/images/edits responses.

LiteLLM serializes ImageResponse with every optional field present, e.g.
  {"data": [{"b64_json": "...", "url": null, "revised_prompt": null}], "background": null,
   "usage": {..., "output_tokens_details": null}, ...}
OpenAI itself omits such fields, and strict clients reject the nulls: OpenCode's generate_image
tool (v2.4.6) fails with "OpenAI Images returned an invalid response". Several fields trip it,
so every null is removed, recursively.

The cleaned body is a dict that keeps the original _hidden_params, so the endpoint still sets
x-litellm-response-cost and the other response headers. Spend logging is unaffected (it runs
from the logging callbacks, not from this hook's return value).

Registered in config.yaml:  litellm_settings.callbacks: [custom.strip_image_nulls.handler]
"""

from __future__ import annotations

from typing import Any

from litellm.integrations.custom_logger import CustomLogger
from litellm.types.utils import ImageResponse


def strip_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: strip_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [strip_nulls(v) for v in value]
    return value


class CleanImageBody(dict):
    """A plain JSON body that still carries the response's _hidden_params for the endpoint's headers."""

    _hidden_params: dict


def clean_image_response(response: ImageResponse) -> CleanImageBody:
    body = CleanImageBody(strip_nulls(response.model_dump(mode="json")))
    body._hidden_params = dict(getattr(response, "_hidden_params", None) or {})
    return body


class StripImageNulls(CustomLogger):
    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        if isinstance(response, ImageResponse):
            return clean_image_response(response)
        return None  # keep the response as is


handler = StripImageNulls()
