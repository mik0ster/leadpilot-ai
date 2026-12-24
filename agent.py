"""Extract a draft only. Offline mode replays fixed synthetic examples."""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from uuid import uuid4

import requests
from dotenv import load_dotenv

from contacts import supported_contact
from quantities import MONEY, check_numbers, currency_present
from leads import Lead, validate_draft

BASE = Path(__file__).resolve().parent
URL = "https://openrouter.ai/api/v1/chat/completions"
BUSINESS_FIELDS = (
    "language", "name", "contact", "need", "daily_request_volume",
    "channels", "max_budget", "currency", "timeline", "open_questions",
)
SAMPLES = {
    "ru": ("Нужен чат-бот. В день 80 заявок. Бюджет до 50000 RUB.",
           dict(language="ru", need="Нужен чат-бот", daily_request_volume=80,
                max_budget=50000, currency="RUB")),
    "en": ("I'm Alex Demo. I need email support within two weeks. Contact demo@example.com.",
           dict(language="en", name="Alex Demo", need="email support", channels=["email"],
                timeline="within two weeks", contact="demo@example.com")),
}


DEMO_TURNS = {
    "ru": (
        ("У нас интернет-магазин, 500 обращений в день. Хотим автоматизировать поддержку, бюджет до 300 000 ₽.",
         dict(language="ru", need="Хотим автоматизировать поддержку",
              daily_request_volume=500, max_budget=300000, currency="RUB")),
        ("Telegram и почта.", dict(channels=["Telegram", "почта"])),
    ),
    "en": (
        ("We run an online store with 500 requests per day. We want to automate support, budget up to 300 000 RUB.",
         dict(language="en", need="We want to automate support",
              daily_request_volume=500, max_budget=300000, currency="RUB")),
        ("Telegram and email.", dict(channels=["Telegram", "email"])),
    ),
}


class ExtractionError(Exception):
    """Safe error code without request headers or raw provider output."""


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


def _live_content(text, context=None, budget=None):
    try:
        prompt = (BASE / "system_prompt.txt").read_text(encoding="utf-8")
        load_dotenv(BASE / ".env", interpolate=False)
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
        choice = response.json(object_pairs_hook=_unique_fields)["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        raise ExtractionError("invalid_response") from None
    if not isinstance(content, str) or choice.get("finish_reason") not in (None, "stop"):
        raise ExtractionError("invalid_response")
    return content


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


CHANNEL_ALIASES = (
    ("электронная почта", "e-mail", "email", "почта"),
    ("telegram", "телеграм"),
)
CHANNEL_TERMS = {term for group in CHANNEL_ALIASES for term in group}


def _channel_excerpt(item, text, asked):
    # Translate only a direct channel answer, and store the customer's wording.
    choices = (item,)
    if asked == "channels" and item.casefold() in CHANNEL_TERMS:
        terms = re.split(r"\s*(?:[,;/&+]|\bи\b|\band\b)\s*", text.strip().rstrip(".!").casefold())
        if all(term in CHANNEL_TERMS for term in terms):
            choices = next(group for group in CHANNEL_ALIASES if item.casefold() in group)
    pattern = "|".join(map(re.escape, choices))
    match = re.search(rf"(?<![\w@.-])(?:{pattern})(?![\w@-]|\.\w)", text, re.I)
    if not match:
        return None
    clause = (re.split(r"[,;.!?]", text[:match.start()])[-1] + " " +
              re.split(r"[,;.!?]", text[match.end():])[0])
    if re.search(r"\b(?:не|без|нет|no|not|without|don['’]t)\b", clause, re.I):
        raise ExtractionError("unsupported_text field=channels reason=negated")
    return match.group()


def _text_updates(draft, text, asked, known):
    """Only accepted same-field echoes can be ignored. Never mine raw history."""
    source = text.casefold()
    for key in ("name", "need", "timeline"):
        value = draft[key]
        if value and value.casefold() not in source:
            if value != known.get(key):
                raise ExtractionError(f"unsupported_text field={key} reason=no_source_match")
            draft[key] = None
    for key in ("channels", "open_questions"):
        if not draft[key]:
            continue
        updates = []
        for item in draft[key]:
            excerpt = (_channel_excerpt(item, text, asked) if key == "channels"
                       else item if item.casefold() in source else None)
            if not excerpt:
                if item in (known.get(key) or []):
                    continue
                raise ExtractionError(f"unsupported_text field={key} reason=no_source_match")
            if excerpt not in updates:
                updates.append(excerpt)
        draft[key] = updates or None


def _parse(content, text, request_id, *, asked=None, clarify=None, language=None, known=None):
    try:
        data = json.loads(content, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ExtractionError("invalid_json") from None
    if not isinstance(data, dict) or not any(k in data for k in BUSINESS_FIELDS):
        raise ExtractionError("invalid_response")
    # Whitelist fields before validation. Only Python supplies the ID and status.
    fields = {k: data.get(k) for k in BUSINESS_FIELDS}
    try:
        draft = validate_draft(request_id, fields)
    except ValueError:
        raise ExtractionError("invalid_fields") from None

    # Require source excerpts rather than trusting plausible generated details.
    source = text.casefold()
    if draft["contact"] and not supported_contact(draft["contact"], text):
        if clarify is None and draft["contact"].casefold() not in source:
            raise ExtractionError("unsupported_text field=contact reason=no_source_match")
        draft["contact"] = None
    known = known or {}
    _text_updates(draft, text, asked, known)
    # A model may repeat the full draft on a text-only turn. Never ignore
    # conflicting numeric evidence or silently carry a changed currency.
    if not re.search(r"\d", source) and not MONEY.search(source):
        for key in ("daily_request_volume", "max_budget", "currency"):
            if draft[key] is not None and draft[key] == known.get(key):
                if key != "currency" or not currency_present(source, draft[key]):
                    draft[key] = None
    invalid = check_numbers(draft, source, asked, language or draft["language"],
                            conversation=clarify is not None)
    if invalid:
        if clarify is None:
            code = "unsupported_currency" if invalid == {"currency"} else "unsupported_number"
            raise ExtractionError(code)
        if "currency" in invalid or "max_budget" in invalid:
            invalid.update(("currency", "max_budget"))
        for field in invalid:
            draft[field] = None
        clarify.update(invalid - {"currency"})
    proposals = data.get("tool_requests", [])
    if not isinstance(proposals, list) or len(proposals) > 3:
        raise ExtractionError("invalid_tool_requests")
    return draft, proposals


def extract_turn(text: str, *, mode: str, request_id=None, context=None, budget=None, clarify=None):
    """Explicit live request or simulated replay of an exact sample message."""
    if not isinstance(text, str) or not text.strip():
        raise ExtractionError("empty_message")
    if request_id is None:
        request_id = str(uuid4())
    elif not isinstance(request_id, str) or not request_id.strip():
        raise ExtractionError("invalid_request_id")
    asked = context.get("asked") if context else None
    known = context.get("known", {}) if context else {}
    language = known.get("language")
    if mode == "offline":
        examples = [*SAMPLES.values(), *DEMO_TURNS["ru"], *DEMO_TURNS["en"]]
        for sample, fields in examples:
            if text == sample:
                response = dict(fields)
                if context is not None and (sample, fields) not in SAMPLES.values():
                    # These proposals are simulated. The dispatcher has no simulated path.
                    if "need" in fields:
                        response["tool_requests"] = [{"name": "find_service", "arguments": {}}]
                    else:
                        response["tool_requests"] = [
                            {"name": "get_service_details", "arguments": {}},
                            {"name": "draft_lead", "arguments": {}},
                        ]
                return _parse(json.dumps(response), text, request_id, asked=asked,
                              clarify=clarify, language=language, known=known)
        raise ExtractionError("unknown_simulation_sample")
    if mode != "live":
        raise ExtractionError("invalid_mode")
    return _parse(_live_content(text, context, budget), text, request_id, asked=asked,
                  clarify=clarify, language=language, known=known)


def extract_lead(text: str, *, mode: str, request_id=None, context=None) -> Lead:
    """Standalone extraction never dispatches proposals."""
    draft, _ = extract_turn(text, mode=mode, request_id=request_id, context=context)
    return draft


def main():
    parser = argparse.ArgumentParser(description="LeadPilot: synthetic examples only")
    parser.add_argument("mode", choices=("offline", "live"))
    parser.add_argument("language", choices=("ru", "en"))
    args = parser.parse_args()
    text = SAMPLES[args.language][0]
    label = "offline (simulated)" if args.mode == "offline" else "live (OpenRouter)"
    print(label, file=sys.stderr, flush=True)
    try:
        draft = extract_lead(text, mode=args.mode)
    except ExtractionError as error:
        sys.exit(str(error))
    print(json.dumps({"mode": label, "message": text, "draft": draft},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
