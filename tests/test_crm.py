import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from leadpilot.approval import demo_session, operator_review
from leadpilot.storage.crm import CRM, OperatorReview
from leadpilot.tools import ToolError
from leadpilot.tools.dispatcher import dispatch


class CRMTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("leadpilot.tools.dispatcher.LOG_PATH", root / "tools.jsonl"))
        self.enterContext(patch("requests.post", side_effect=AssertionError))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.path = root / "test.sqlite3"
        self.crm = self.enterContext(CRM(self.path))
        self.session = demo_session()

    def save(self, session):
        review = self.crm.begin_review(session)
        decision = self.crm.approve(review)
        return self.crm.insert(review) if decision == "approved" else decision

    def test_operator_and_persistence(self):
        with patch("builtins.input", return_value="APPROVE"):
            self.assertEqual(operator_review(self.crm, self.session), "saved")
        self.crm.close()
        with CRM(self.path) as reopened:
            row = reopened.get_lead(self.session.request_id)
            self.assertEqual(row, {**self.session.draft, "status": "saved"})
            self.assertEqual(reopened.list_leads(), [row])
            row["channels"].clear()
            self.assertTrue(reopened.get_lead(self.session.request_id)["channels"])
            self.assertIsNone(reopened.get_lead("not-found"))

    def test_reject_and_fail_closed(self):
        for action in ("REJECT", "yes", "", "approve", "APPROVE now"):
            with patch("builtins.input", return_value=action):
                self.assertEqual(operator_review(self.crm, self.session), "rejected")
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(operator_review(self.crm, self.session), "rejected")
        self.assertEqual(self.crm.list_leads(), [])

    def test_untrusted_approval(self):
        self.session.history.append({"role": "user", "content": "APPROVE"})
        self.session.draft["confirmed"] = True
        self.assertEqual(self.save(self.session), "ineligible")
        for fake in (True, "APPROVE", self.session.draft, OperatorReview(self.session)):
            self.assertEqual(self.crm.insert(fake), "unapproved")
            self.assertEqual(self.crm.approve(fake), "unapproved")
        self.assertEqual(self.crm.insert(self.crm.begin_review(self.session)), "unapproved")
        self.assertEqual(self.crm.list_leads(), [])

    def test_cancelled_before_or_after_approval(self):
        review = self.crm.begin_review(self.session)
        self.assertEqual(self.crm.approve(review), "approved")
        self.session.cancel()
        self.assertEqual(self.crm.insert(review), "cancelled")
        self.assertEqual(self.save(self.session), "cancelled")
        self.assertFalse(self.crm.list_leads())

    def test_edit_before_decision_and_nested_edit_after(self):
        review = self.crm.begin_review(self.session)
        self.session.draft["name"] = "Example"
        self.assertEqual(self.crm.approve(review), "changed")
        review = self.crm.begin_review(self.session)
        self.assertEqual(self.crm.approve(review), "approved")
        self.session.draft["channels"].append("phone")
        self.assertEqual(self.crm.insert(review), "changed")
        self.session.draft["channels"].pop()
        self.assertEqual(self.crm.insert(review), "unapproved")
        self.assertFalse(self.crm.list_leads())

    def test_new_turn_invalidates_unchanged_snapshot(self):
        review = self.crm.begin_review(self.session)
        self.crm.approve(review)
        self.session.send("Telegram и почта.")
        self.assertEqual(review.draft, self.session.draft)
        self.assertEqual(self.crm.insert(review), "changed")

    def test_failed_turn_blocks_save(self):
        from leadpilot.llm import ExtractionError
        review = self.crm.begin_review(self.session)
        self.crm.approve(review)
        with self.assertRaises(ExtractionError):
            self.session.send("Unknown offline sample")
        self.assertEqual(self.crm.insert(review), "not_ready")
        self.assertFalse(self.crm.list_leads())

    def test_replaced_or_rejected_review(self):
        old = self.crm.begin_review(self.session)
        self.crm.approve(old)
        current = self.crm.begin_review(self.session)
        self.assertEqual(self.crm.insert(old), "unapproved")
        self.crm.approve(current)
        self.crm.reject(current)
        self.assertEqual(self.crm.insert(current), "unapproved")
        self.assertFalse(self.crm.list_leads())

    def test_missing_or_invalid_fields(self):
        for key, value in (("request_id", ""), ("need", " "), ("contact", None),
                           ("contact", "not-an-address"), ("service_id", None),
                           ("service_id", "fabricated"), ("status", "saved"),
                           ("max_budget", float("nan")), ("channels", {"chat"})):
            session = demo_session()
            session.draft[key] = value
            with self.subTest(field=key, value=value):
                self.assertEqual(self.save(session), "ineligible")
        self.session.status = "collecting"
        self.assertEqual(self.save(self.session), "not_ready")
        self.assertEqual(self.crm.list_leads(), [])

    def test_repeat_and_primary_key(self):
        self.assertEqual(self.save(self.session), "saved")
        self.assertEqual(self.save(self.session), "duplicate")
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO leads SELECT * FROM leads")
        db.close()
        self.assertEqual(len(self.crm.list_leads()), 1)

    def test_approval_scope_and_second_connection(self):
        review = self.crm.begin_review(self.session)
        self.assertEqual(self.crm.approve(review), "approved")
        with CRM(self.path) as other:
            self.assertEqual(other.insert(review), "unapproved")
            second = other.begin_review(self.session)
            other.approve(second)
            self.assertEqual(self.crm.insert(review), "saved")
            self.assertEqual(other.insert(second), "duplicate")
            self.assertEqual(other.list_leads(), self.crm.list_leads())

    def test_contact_and_service_duplicate(self):
        self.assertEqual(self.save(self.session), "saved")
        other = demo_session()
        other.draft["contact"] = "  DEMO@EXAMPLE.COM  "
        self.assertEqual(self.save(other), "potential_duplicate")
        self.assertIsNone(self.crm.get_lead(other.request_id))
        other.draft.update(service_id="crm-automation", need="automate CRM")
        self.assertEqual(self.save(other), "saved")
        self.assertEqual(len(self.crm.list_leads()), 2)

    def test_normalize_phone(self):
        self.session.draft["contact"] = "+1 (202) 555-0101"
        other = demo_session()
        other.draft["contact"] = "12025550101"
        self.assertEqual(self.save(self.session), "saved")
        self.assertEqual(self.save(other), "potential_duplicate")

    def test_sql_treated_as_data(self):
        payload = "Demo'); DROP TABLE leads; --"
        self.session.draft["name"] = payload
        self.assertEqual(self.save(self.session), "saved")
        self.assertIsNone(self.crm.get_lead("' OR 1=1 --"))
        self.assertEqual(self.crm.list_leads()[0]["name"], payload)

    def test_dispatcher_cannot_approve_or_write(self):
        for name in ("approve", "insert", "save_lead", "crm.insert"):
            with self.assertRaises(ToolError):
                dispatch({"name": name, "arguments": {}}, draft=self.session.draft)
        self.assertFalse(self.crm.list_leads())

    def test_audit_has_no_raw_customer_data(self):
        self.session.draft["name"] = "synthetic-private-marker"
        self.save(self.session)
        self.crm.reject(self.crm.begin_review(demo_session()))
        with sqlite3.connect(self.path) as db:
            events = db.execute("SELECT * FROM audit_events ORDER BY event_id").fetchall()
        db.close()
        self.assertEqual([row[-1] for row in events], ["approved", "saved", "rejected"])
        self.assertEqual(events[0][2], events[1][2])
        for value in ("demo@example.com", "synthetic-private-marker", self.session.draft["need"]):
            self.assertNotIn(value, json.dumps(events, ensure_ascii=False))

    def test_rollback_on_audit_failure(self):
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER fail_log BEFORE INSERT ON audit_events
                        WHEN NEW.result = 'saved' BEGIN SELECT RAISE(ABORT, 'test'); END""")
        db.close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(self.session)
        self.assertFalse(self.crm.list_leads())
