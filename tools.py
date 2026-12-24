"""Application-level tools. The caller supplies the draft, never the model."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from catalog import load_catalog
from leads import validate_draft

BASE = Path(__file__).resolve().parent
LOG_PATH = BASE / "output" / "tools.jsonl"


class ToolError(Exception):
    """Only fixed error codes may cross the dispatch boundary."""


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


ALLOWLIST = {"find_service": find_service, "get_service_details": get_service_details,
             "draft_lead": draft_lead}


def _validate(request):
    if type(request) is not dict or set(request) != {"name", "arguments"}:
        raise ToolError("invalid_request")
    name, args = request["name"], request["arguments"]
    if type(name) is not str or name not in ALLOWLIST:
        raise ToolError("unknown_tool")
    if type(args) is not dict:
        raise ToolError("invalid_arguments")
    allowed = {"language", "service_id"} if name == "get_service_details" else set()
    if set(args) - allowed or any(type(v) is not str or not v.strip() for v in args.values()):
        raise ToolError("invalid_arguments")
    if "language" in args and args["language"] not in ("ru", "en"):
        raise ToolError("invalid_arguments")
    return name, args


def _log(request_id, name, status, result, path):
    # Only application-generated UUIDs, fixed codes and catalog IDs are logged.
    try:
        safe_id = str(UUID(str(request_id)))
    except ValueError:
        safe_id = "redacted"
    event = {"timestamp": datetime.now(timezone.utc).isoformat(), "request_id": safe_id,
             "tool": name, "status": status, "result": result}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(event) + "\n")
    except OSError:
        raise ToolError("log_unavailable") from None


def dispatch(request, *, draft, log_path=None, origin="application_fallback", trace=None,
             blocked=False, simulated=False):
    """Execute one decoded JSON proposal. No tool receives model-supplied lead data."""
    log_path = log_path or LOG_PATH
    raw_name = request.get("name") if type(request) is dict else None
    name = raw_name if isinstance(raw_name, str) and raw_name in ALLOWLIST else "unknown"
    request_id = draft.get("request_id") if isinstance(draft, dict) else None
    if origin not in ("model_proposal", "application_fallback"):
        raise ToolError("invalid_origin")
    stages = {"origin": origin, "simulated": simulated, "proposed": origin == "model_proposal",
              "validated": False, "executed": False}

    def record(status, summary):
        event = {**stages, **summary}
        _log(request_id, name, status, event, log_path)
        if trace is not None:
            trace.append({"tool": name, "status": status, **event})

    try:
        name, args = _validate(request)
        current = validate_draft(request_id, draft)
        stages["validated"] = True
        result = ALLOWLIST[name](current, blocked=blocked, **args)
        stages["executed"] = True
    except ToolError as error:
        record("rejected", {"error": str(error)})
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        record("error", {"error": "execution_failed"})
        raise ToolError("execution_failed") from None
    summary = {k: result[k] for k in ("service_id", "review_reason")}
    record("review" if result["review_reason"] else "ok", summary)
    return result
