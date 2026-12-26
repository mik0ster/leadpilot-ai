"""Check text fields against the current message and accepted draft."""

import re

from leadpilot.llm import ExtractionError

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


def check_text_updates(draft, text, asked, known):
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
