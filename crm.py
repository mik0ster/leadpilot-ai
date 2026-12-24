"""Local SQLite demonstration CRM. No network or model-facing actions."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from contacts import normalize_contact
from leads import Lead, validate_lead

DEFAULT_DB = Path(__file__).resolve().parent / "output" / "demo.sqlite3"


def _now():
    return datetime.now(timezone.utc).isoformat()


def validate_for_crm(request_id, draft):
    """Stricter than conversational validation and the legacy in-memory gate."""
    if not isinstance(draft, dict) or draft.get("request_id") != request_id:
        raise ValueError("invalid_request_id")
    if set(draft) - Lead.__annotations__.keys() or draft.get("status") != "pending_review":
        raise ValueError("invalid_draft")
    lead = validate_lead(request_id, draft)
    if not lead["service_id"]:
        raise ValueError("missing_service")
    normalize_contact(lead["contact"])
    return lead


def _snapshot(draft):
    # Comparing serialized values distinguishes e.g. 1, 1.0 and True.
    return json.dumps(draft, sort_keys=True, ensure_ascii=False, allow_nan=False)


class OperatorReview:
    """Opaque to the model. The displayed draft is a detached copy."""

    def __init__(self, session):
        self._session = session
        self._revision = session.revision
        self._request_id = session.request_id
        try:
            self._snapshot = _snapshot(session.draft)
        except (ValueError, TypeError):
            self._snapshot = None
        self._audit_id = str(uuid4())

    @property
    def draft(self):
        return json.loads(self._snapshot) if self._snapshot is not None else None

    def check(self):
        session = self._session
        if session.status == "cancelled":
            return "cancelled"
        if session.status != "ready_for_review" or session.awaiting_retry:
            return "not_ready"
        if self._snapshot is None:
            return "ineligible"
        try:
            if (session.revision != self._revision or session.request_id != self._request_id
                    or _snapshot(session.draft) != self._snapshot):
                return "changed"
            validate_for_crm(self._request_id, self.draft)
        except (TypeError, ValueError):
            return "ineligible"
        return None


class CRM:
    def __init__(self, path=DEFAULT_DB):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._reviews = {}
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS leads (
                request_id TEXT PRIMARY KEY NOT NULL,
                contact_key TEXT NOT NULL,
                service_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS lead_match ON leads(contact_key, service_id);
            CREATE TABLE IF NOT EXISTS audit_events (
                event_id INTEGER PRIMARY KEY,
                timestamp TEXT NOT NULL,
                review_id TEXT,
                operation TEXT NOT NULL,
                result TEXT NOT NULL
            );
        """)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._reviews.clear()
        self._db.close()

    def _audit(self, operation, result, review=None):
        # Never log payloads, user-supplied IDs, SQL errors or contact keys.
        self._db.execute(
            "INSERT INTO audit_events(timestamp, review_id, operation, result) VALUES (?, ?, ?, ?)",
            (_now(), review._audit_id if review else None, operation, result))
        return result

    @contextmanager
    def _transaction(self, operation, review=None):
        try:
            with self._db:
                # Serialize the duplicate checks and insert across connections.
                self._db.execute("BEGIN IMMEDIATE")
                yield
        except sqlite3.Error:
            with self._db:
                self._audit(operation, "database_error", review)
            raise

    def get_lead(self, request_id):
        with self._transaction("get"):
            row = self._db.execute("SELECT payload FROM leads WHERE request_id = ?",
                                   (request_id,)).fetchone()
            self._audit("get", "found" if row else "not_found")
            return json.loads(row[0]) if row else None

    def list_leads(self):
        with self._transaction("list"):
            rows = self._db.execute("SELECT payload FROM leads ORDER BY rowid")
            leads = [json.loads(row[0]) for row in rows]
            self._audit("list", "ok")
            return leads

    def begin_review(self, session):
        review = OperatorReview(session)
        self._reviews[session.request_id] = (review, None)
        return review

    def _active(self, review):
        if type(review) is not OperatorReview:
            return False
        entry = self._reviews.get(review._request_id)
        return entry is not None and entry[0] is review

    def approve(self, review):
        """Only the separate operator interface calls this method."""
        with self._transaction("approve"):
            if not self._active(review):
                return self._audit("approve", "unapproved")
            error = review.check()
            if error:
                self._reviews.pop(review._request_id)
                return self._audit("approve", error, review)
            self._audit("approve", "approved", review)
        self._reviews[review._request_id] = (review, review._snapshot)
        return "approved"

    def reject(self, review):
        with self._transaction("reject"):
            if not self._active(review):
                return self._audit("reject", "unapproved")
            self._reviews.pop(review._request_id)
            return self._audit("reject", "rejected", review)

    def cancel(self, review):
        with self._transaction("cancel"):
            if not self._active(review):
                return self._audit("cancel", "unapproved")
            self._reviews.pop(review._request_id)
            review._session.cancel()
            return self._audit("cancel", "cancelled", review)

    def insert(self, review):
        with self._transaction("insert"):
            if not self._active(review):
                return self._audit("insert", "unapproved")
            _, approved_snapshot = self._reviews.pop(review._request_id)
            if approved_snapshot is None:
                return self._audit("insert", "unapproved", review)
            if approved_snapshot != review._snapshot:
                return self._audit("insert", "changed", review)
            error = review.check()
            if error:
                return self._audit("insert", error, review)
            lead = validate_for_crm(review._request_id, review.draft)
            key = normalize_contact(lead["contact"])
            if self._db.execute("SELECT 1 FROM leads WHERE request_id = ?",
                                (lead["request_id"],)).fetchone():
                return self._audit("insert", "duplicate", review)
            if self._db.execute("SELECT 1 FROM leads WHERE contact_key = ? AND service_id = ?",
                                (key, lead["service_id"])).fetchone():
                return self._audit("insert", "potential_duplicate", review)
            lead["status"] = "saved"
            self._db.execute(
                "INSERT INTO leads(request_id, contact_key, service_id, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (lead["request_id"], key, lead["service_id"], _snapshot(lead), _now()))
            return self._audit("insert", "saved", review)
