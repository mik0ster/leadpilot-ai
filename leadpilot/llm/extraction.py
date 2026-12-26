"""Extract a draft only. Offline mode replays fixed synthetic examples."""

import argparse
import json
import re
import sys
from uuid import uuid4

from examples.scenarios import DEMO_TURNS, SAMPLES
from leadpilot.leads import Lead, validate_draft
from leadpilot.llm import ExtractionError
from leadpilot.llm.client import live_content, unique_fields
from leadpilot.validation.contacts import supported_contact
from leadpilot.validation.grounding import check_text_updates
from leadpilot.validation.quantities import MONEY, check_numbers, currency_present

BUSINESS_FIELDS = (
    "language", "name", "contact", "need", "daily_request_volume",
    "channels", "max_budget", "currency", "timeline", "open_questions",
)


def _parse(content, text, request_id, *, asked=None, clarify=None, language=None, known=None):
    try:
        data = json.loads(content, object_pairs_hook=unique_fields)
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
    check_text_updates(draft, text, asked, known)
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
    return _parse(live_content(text, context, budget), text, request_id, asked=asked,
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
