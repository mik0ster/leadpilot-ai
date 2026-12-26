"""Free-only OpenRouter transport and request limits."""

import json
import os
import re

import requests
from dotenv import load_dotenv

from leadpilot.config import ENV_FILE, PROMPT
from leadpilot.llm import ExtractionError

URL = "https://openrouter.ai/api/v1/chat/completions"


class RequestBudget:
    """Count attempts at the HTTP boundary, including failed requests."""

    def __init__(self, limit):
        if type(limit) is not int or limit < 1:
            raise ValueError("invalid_request_limit")
        self.limit = limit
        self.used = 0

    def consume(self):
        if self.used >= self.limit:
            raise ExtractionError("request_limit")
        self.used += 1


def live_content(text, context=None, budget=None):
    try:
        prompt = PROMPT.read_text(encoding="utf-8")
        load_dotenv(ENV_FILE, interpolate=False)
    except (OSError, UnicodeError):
        raise ExtractionError("configuration_error") from None
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise ExtractionError("missing_api_key")
    model = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip()
    if model != "openrouter/free" and not re.fullmatch(r"[\w.-]+/[\w.-]+:free", model, re.ASCII):
        raise ExtractionError("free_model_required")
    if context is not None:
        text = json.dumps({"context": context, "latest_message": text}, ensure_ascii=False)
    if budget is not None:
        budget.consume()
    try:
        response = requests.post(
            URL, headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": text},
            ]},
            timeout=60, allow_redirects=False,
        )
    except requests.Timeout:
        raise ExtractionError("timeout") from None
    except requests.RequestException:
        raise ExtractionError("network_error") from None
    if response.status_code == 429:
        raise ExtractionError("rate_limited")
    if response.status_code != 200:
        raise ExtractionError(f"http_{response.status_code}")
    try:
        choice = response.json(object_pairs_hook=unique_fields)["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        raise ExtractionError("invalid_response") from None
    if not isinstance(content, str) or choice.get("finish_reason") not in (None, "stop"):
        raise ExtractionError("invalid_response")
    return content


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result
