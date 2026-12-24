"""Local synthetic service definitions shared by validation and lookup."""

import json
import re
from pathlib import Path

CATALOG_PATH = Path(__file__).with_name("services.json")


def load_catalog():
    try:
        rows = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        catalog = {row["service_id"]: row for row in rows}
        if len(catalog) != 5 or len(rows) != len(catalog):
            raise ValueError
        for key, row in catalog.items():
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", key):
                raise ValueError
            for lang in ("ru", "en"):
                for field in ("name", "description"):
                    if not isinstance(row[field][lang], str) or not row[field][lang].strip():
                        raise ValueError
                for field in ("criteria", "use_cases"):
                    items = row[field][lang]
                    if not isinstance(items, list) or not items or not all(
                        isinstance(item, str) and item.strip() for item in items
                    ):
                        raise ValueError
        return catalog
    except (OSError, ValueError, TypeError, KeyError):
        raise ValueError("invalid_catalog") from None
