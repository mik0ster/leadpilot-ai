"""LeadPilot's in-memory lead schema and operator-controlled save boundary."""

from math import isfinite
from typing import Literal, TypedDict

from leadpilot.tools.catalog import load_catalog


class Lead(TypedDict):
    request_id: str
    language: str | None
    name: str | None
    contact: str | None
    need: str | None
    daily_request_volume: int | None
    channels: list[str] | None
    service_id: str | None
    max_budget: int | float | None
    currency: str | None
    timeline: str | None
    open_questions: list[str] | None
    status: Literal["pending_review", "saved"]


def _text(field, value, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{field} is required")
    return value or None


def _items(field, value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    # Build fresh lists so later draft edits cannot change the saved lead.
    return [_text(field, item, required=True) for item in value]


def validate_draft(request_id, draft) -> Lead:
    """Validate known fields while the business need may still be unknown."""
    request_id = _text("request_id", request_id, required=True)
    if not isinstance(draft, dict):
        raise ValueError("draft must be a dictionary")
    if "request_id" in draft and _text("request_id", draft["request_id"], required=True) != request_id:
        raise ValueError("Conflicting request_id")

    language = _text("language", draft.get("language"))
    if language is not None and language.lower() not in ("ru", "en"):
        raise ValueError("language must be ru or en")
    currency = _text("currency", draft.get("currency"))
    if currency is not None and not (len(currency) == 3 and currency.isascii() and currency.isalpha()):
        raise ValueError("currency must be a three-letter code")

    volume = draft.get("daily_request_volume")
    if volume is not None and (type(volume) is not int or volume <= 0):
        raise ValueError("daily_request_volume must be a positive integer")
    budget = draft.get("max_budget")
    if budget is not None and (
        type(budget) not in (int, float)
        or (type(budget) is float and not isfinite(budget))
        or budget < 0
    ):
        raise ValueError("max_budget must be a finite non-negative number")

    service_id = _text("service_id", draft.get("service_id"))
    if service_id is not None and service_id not in load_catalog():
        raise ValueError("unknown_service")
    # Status and permission are never taken from the model's payload.
    return Lead(
        request_id=request_id,
        language=language.lower() if language else None,
        name=_text("name", draft.get("name")),
        contact=_text("contact", draft.get("contact")),
        need=_text("need", draft.get("need")),
        daily_request_volume=volume,
        channels=_items("channels", draft.get("channels")),
        service_id=service_id,
        max_budget=budget,
        currency=currency.upper() if currency else None,
        timeline=_text("timeline", draft.get("timeline")),
        open_questions=_items("open_questions", draft.get("open_questions")),
        status="pending_review",
    )


def validate_lead(request_id, draft) -> Lead:
    """Require a business need before saving, even for operator-approved drafts."""
    lead = validate_draft(request_id, draft)
    if lead["need"] is None:
        raise ValueError("need is required")
    return lead


def save_lead(records, request_id, draft, *, confirmed=False):
    """Confirmation must come from the operator interface, never the model."""
    if confirmed is not True:
        return "pending"
    request_id = _text("request_id", request_id, required=True)
    if request_id in records:
        return "duplicate"
    lead = validate_lead(request_id, draft)
    lead["status"] = "saved"
    records[request_id] = lead
    return "saved"
