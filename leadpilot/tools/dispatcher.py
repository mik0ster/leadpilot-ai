"""Application-level tools. The caller supplies the draft, never the model."""

from leadpilot.config import LOG_PATH
from leadpilot.leads import validate_draft
from leadpilot.storage.tool_log import log_tool
from leadpilot.tools import ToolError
from leadpilot.tools.handlers import draft_lead, find_service, get_service_details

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
        log_tool(request_id, name, status, event, log_path)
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
