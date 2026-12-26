"""Resolve bundled resources and default runtime paths from the repository."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = PACKAGE_DIR.parent
ENV_FILE = ROOT / ".env"
PROMPT = PACKAGE_DIR / "llm" / "system_prompt.txt"
OUTPUT = ROOT / "output"
DEFAULT_DB = OUTPUT / "demo.sqlite3"
LOG_PATH = OUTPUT / "tools.jsonl"
