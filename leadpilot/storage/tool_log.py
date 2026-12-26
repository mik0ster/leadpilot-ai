"""Persist sanitized tool events without storing customer messages."""

import json
from datetime import datetime, timezone
from uuid import UUID

from leadpilot.tools import ToolError


def log_tool(request_id, name, status, result, path):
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
