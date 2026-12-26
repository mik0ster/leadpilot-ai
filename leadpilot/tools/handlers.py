"""Match catalog services and prepare a draft without CRM access."""

import re

from leadpilot.leads import validate_draft
from leadpilot.tools import ToolError
from leadpilot.tools.catalog import load_catalog


def service_negated(text):
    phrases = [p for row in load_catalog().values() for lang in ("ru", "en")
               for p in row["criteria"][lang]]
    for clause in re.split(r"[.!?;,]|\b(?:but|но)\b", " ".join(text.casefold().split())):
        if re.search(r"\b(?:not|no|never|without|don['’]t|reject|exclude|не|нет|без|исключить)\b", clause):
            if any(p in clause for p in phrases):
                return True
    return False


def find_service(draft, *, blocked=False):
    """Match the actual need only. Ambiguous results require operator review."""
    need = " ".join((draft.get("need") or "").casefold().split())
    if blocked or service_negated(need):
        return {"service_id": None, "review_reason": "negated"}
    matches = []
    for service_id, service in load_catalog().items():
        phrases = service["criteria"]["ru"] + service["criteria"]["en"]
        if any(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", need) for p in phrases):
            matches.append(service_id)
    if len(matches) == 1:
        return {"service_id": matches[0], "review_reason": None}
    return {"service_id": None, "review_reason": "ambiguous" if matches else "no_match"}


def get_service_details(draft, *, service_id=None, language=None, blocked=False):
    catalog = load_catalog()
    if service_id is not None and service_id not in catalog:
        raise ToolError("unknown_service")
    match = find_service(draft, blocked=blocked)
    if match["review_reason"] == "negated":
        return match
    if service_id is not None and service_id != match["service_id"]:
        raise ToolError("service_mismatch")
    if not match["service_id"]:
        return match
    service = catalog[match["service_id"]]
    lang = language or draft.get("language") or "en"
    return {**match, "language": lang, "name": service["name"][lang],
            "description": service["description"][lang], "use_cases": service["use_cases"][lang]}


def draft_lead(draft, *, blocked=False):
    """Create an independent pending snapshot, without any persistence."""
    snapshot = validate_draft(draft["request_id"], draft)
    match = find_service(snapshot, blocked=blocked)
    snapshot["service_id"] = match["service_id"]
    return {**match, "draft": snapshot}
