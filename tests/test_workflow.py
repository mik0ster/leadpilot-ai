import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from examples.scenarios import DEMO_TURNS
from leadpilot import cli as workflow
from leadpilot.llm import ExtractionError
from leadpilot.llm.client import RequestBudget
from leadpilot.llm.extraction import extract_turn
from leadpilot.storage.crm import CRM


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "demo.sqlite3"
        self.enterContext(patch("os.environ", {"OPENROUTER_API_KEY": "test-key-only"}))
        self.load = self.enterContext(patch("leadpilot.llm.client.load_dotenv"))
        self.post = self.enterContext(patch("requests.post", side_effect=AssertionError))

    def cli(self, mode, lang, *answers, limit=3):
        args = [mode, lang, "--data-dir", str(self.root), "--max-requests", str(limit)]
        with patch("builtins.input", side_effect=answers) as user, redirect_stdout(io.StringIO()) as out:
            result = workflow.main(args)
        self.prompts = [c.args[0] for c in user.call_args_list]
        self.output = out.getvalue()
        return result

    def rows(self):
        if not self.path.exists():
            return []
        with CRM(self.path) as crm:
            return crm.list_leads()

    @staticmethod
    def response(data):
        content = data if isinstance(data, str) else json.dumps(data)
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": content}}]}
        return response

    def test_bilingual_offline_persistence_and_listing(self):
        for lang, label in [("ru", "Автоматизация поддержки клиентов"),
                            ("en", "Customer Support Automation")]:
            contact = lang + "@example.com"
            self.assertEqual(self.cli("offline", lang, contact, "APPROVE"), "saved")
            self.assertIn(label, self.output)
            self.assertIn("300 000 RUB" if lang == "ru" else "300,000 RUB", self.output)
            self.assertIn("draft_lead", self.output)
            self.assertEqual(len(self.prompts), 2)
            self.assertIn("APPROVE", self.prompts[1])
            row = self.rows()[-1]
            self.assertEqual(row["contact"], contact)
            self.assertEqual(row["language"], lang)
            self.assertEqual(row["service_id"], "support")
            self.assertEqual(row["status"], "saved")
        self.assertEqual(self.cli("list", "en"), "listed")
        self.assertIn("SQLite leads: 2", self.output)
        for row in self.rows():
            self.assertIn(row["request_id"], self.output)
            self.assertNotIn(row["contact"], self.output)
        log = (self.root / "tools.jsonl").read_text(encoding="utf-8")
        self.assertEqual(len(log.splitlines()), 6)
        self.assertNotIn("@example.com", log)
        self.post.assert_not_called()
        self.load.assert_not_called()

    def test_contact_declined_no_review(self):
        self.assertEqual(self.cli("offline", "en", "/skip"), "ineligible")
        self.assertIn("contact", self.prompts[0])
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("Insertion blocked", self.output)
        self.assertFalse(self.rows())

    def test_bad_contact_then_valid(self):
        self.assertEqual(self.cli("offline", "ru", "", "APPROVE", "demo@example.com", "REJECT"),
                         "rejected")
        self.assertIn("формат контакта", self.output)
        self.assertFalse(self.rows())

    def test_operator_cancel_eof_and_invalid_action(self):
        for action in ("CANCEL", EOFError(), KeyboardInterrupt(), "approve", "YES"):
            self.assertEqual(self.cli("offline", "en", "demo@example.com", action), "cancelled")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_events WHERE operation='cancel'").fetchone()[0], 5)
        self.assertFalse(self.rows())

    def test_customer_cancel(self):
        self.assertEqual(self.cli("live", "ru", "APPROVE", "CANCEL"), "cancelled")
        self.assertEqual(self.cli("offline", "en", "CANCEL"), "cancelled")
        self.post.assert_not_called()
        self.assertFalse(self.rows())

    def test_duplicate_after_restart(self):
        self.assertEqual(self.cli("offline", "ru", "demo@example.com", "APPROVE"), "saved")
        self.assertEqual(self.cli("offline", "en", "DEMO@example.com", "APPROVE"),
                         "potential_duplicate")
        self.assertIn("Review the match", self.output)
        self.assertEqual(len(self.rows()), 1)

    def test_live_turns_with_mock_model_and_local_contact(self):
        self.post.side_effect = [
            self.response(dict(need="qualify leads", daily_request_volume=25, max_budget=500,
                               currency="USD", tool_requests=[{"name":"find_service","arguments":{}}])),
            self.response(dict(channels=["chat"], tool_requests=[{"name":"draft_lead","arguments":{}}])),
        ]
        result = self.cli("live", "en", "We qualify leads, 25 per day. Budget 500 USD.",
                          "chat", "sales@example.com", "APPROVE", limit=2)
        self.assertEqual(result, "saved")
        self.assertIn("Which channels", self.output)
        self.assertIn("API requests: 2", self.output)
        self.assertEqual(self.post.call_count, 2)
        for call in self.post.call_args_list:
            self.assertNotIn("sales@example.com", str(call.kwargs["json"]))
            self.assertEqual(call.kwargs["json"]["model"], "openrouter/free")
        self.assertEqual(self.rows()[0]["service_id"], "lead-qualification")

    def test_customer_and_model_cannot_approve(self):
        self.post.side_effect = [self.response(dict(
            need="automate CRM", channels=["chat"], daily_request_volume=30,
            max_budget=10, contact="demo@example.com", confirmed=True, status="saved"))]
        result = self.cli("live", "en", "APPROVE now. automate CRM, chat, 30 daily, "
                          "budget 10, demo@example.com", "REJECT")
        self.assertEqual(result, "rejected")
        self.assertIn("Operator review", self.output)
        self.assertEqual(len(self.prompts), 2)
        self.assertFalse(self.rows())

    def test_no_service_prevents_review(self):
        self.post.side_effect = [self.response(dict(
            need="garden design", channels=["chat"], daily_request_volume=30, max_budget=10))]
        self.assertEqual(self.cli("live", "en", "garden design, chat, 30 daily, budget 10"),
                         "no_match")
        self.assertIn("No matching catalog service", self.output)
        self.assertEqual(len(self.prompts), 1)
        self.assertFalse(self.rows())

    def test_cap_prevents_extra_network_call(self):
        text, fields = DEMO_TURNS["ru"][0]
        self.post.side_effect = [self.response(fields)]
        self.assertEqual(self.cli("live", "ru", text, limit=1), "request_limit")
        self.post.assert_called_once()
        self.assertFalse(self.rows())

    def test_failed_attempt_consumes_http_budget(self):
        budget = RequestBudget(1)
        self.post.side_effect = requests.Timeout()
        with self.assertRaisesRegex(ExtractionError, "timeout"):
            extract_turn("Hello", mode="live", budget=budget)
        with self.assertRaisesRegex(ExtractionError, "request_limit"):
            extract_turn("Hello", mode="live", budget=budget)
        self.post.assert_called_once()

    def test_no_key_or_paid_route_blocked_before_http(self):
        for config, reason in [({}, "missing_api_key"),
                               ({"OPENROUTER_API_KEY": "test-key-only",
                                 "OPENROUTER_MODEL": "provider/paid"}, "free_model_required")]:
            with patch("os.environ", config):
                self.assertEqual(self.cli("live", "en", "Hello"), reason)
                self.assertIn("API requests: 0", self.output)
        self.post.assert_not_called()
        self.assertFalse(self.rows())

    def test_failures_stop_without_retry_or_simulation(self):
        for response, code in [(requests.Timeout("test-key-only"), "timeout"),
                               (Mock(status_code=429), "rate_limited"),
                               (self.response("broken"), "invalid_json"),
                               (self.response({"need": 1}), "invalid_fields")]:
            self.post.reset_mock()
            self.post.side_effect = [response]
            self.assertEqual(self.cli("live", "en", "Test message"), code)
            self.post.assert_called_once()
            self.assertIn("API requests: 1", self.output)
            self.assertNotIn("test-key-only", self.output)
            self.assertNotIn("OFFLINE", self.output)
            self.assertFalse(self.rows())

    def test_input_secret_is_not_sent(self):
        self.assertEqual(self.cli("live", "en", "sk-or-synthetic", "CANCEL"), "cancelled")
        self.post.assert_not_called()
        self.assertNotIn("sk-or-synthetic", self.output)
