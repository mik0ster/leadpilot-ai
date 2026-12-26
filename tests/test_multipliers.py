"""Verify scaled source amounts using synthetic data and mocked HTTP only."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from leadpilot import cli as workflow
from leadpilot.llm import extraction as agent
from leadpilot.storage.crm import CRM
from tests.helpers import proposal, response


class MultiplierTests(unittest.TestCase):
    examples = [
        ("Бюджет до 300 тысяч рублей", 300, 300000, "RUB"),
        ("Бюджет 300 тыс. руб.", 300, 300000, "RUB"),
        ("Бюджет 300 тыс ₽", 300, 300000, "RUB"),
        ("Бюджет 1 миллион рублей", 1, 1000000, "RUB"),
        ("Бюджет 1,5 млн рублей", 1.5, 1500000, "RUB"),
        ("Budget 300 thousand RUB", 300, 300000, "RUB"),
        ("Budget 1.5 million USD", 1.5, 1500000, "USD"),
        ("Бюджет 2,35 миллиона евро", 2.35, 2350000, "EUR"),
        ("Budget 4.25 THOUSAND EUR", 4.25, 4250, "EUR"),
    ]

    def parse(self, text, **fields):
        return agent._parse(json.dumps(fields), text, "synthetic")[0]

    def test_scaled_amount(self):
        for text, _, amount, code in self.examples:
            with self.subTest(text=text):
                result = self.parse(text, max_budget=amount, currency=code)
                self.assertEqual(result["max_budget"], amount)

    def test_wrong_scale(self):
        for text, raw, amount, code in self.examples:
            for wrong in (raw, amount * 1000):
                with self.subTest(text=text, wrong=wrong), self.assertRaises(agent.ExtractionError):
                    self.parse(text, max_budget=wrong, currency=code)

    def test_daily_counts_and_money(self):
        text = "2 тысячи обращений в день, бюджет 1,2 млн ₽"
        result = self.parse(text, daily_request_volume=2000, max_budget=1200000, currency="RUB")
        self.assertEqual(result["daily_request_volume"], 2000)
        self.assertEqual(self.parse("1.5 thousand requests per day",
                                    daily_request_volume=1500)["daily_request_volume"], 1500)

    def test_incompatible_roles(self):
        for text, fields in [
            ("Budget 2 thousand USD", {"daily_request_volume": 2000}),
            ("Up to 2 thousand requests a day", {"max_budget": 2000}),
            ("В день 2 тысячи рублей", {"daily_request_volume": 2}),
            ("Бюджет 2 тысячи заявок в день", {"max_budget": 2}),
            ("Budget 2 thousand EUR", {"max_budget": 2000, "currency": "USD"}),
        ]:
            with self.subTest(text=text), self.assertRaises(agent.ExtractionError):
                self.parse(text, **fields)

    def test_short_budget_answers(self):
        for text, amount in [("300 тыс. руб.", 300000), ("1.5 million USD", 1500000)]:
            with self.subTest(text=text):
                result, _ = agent._parse(json.dumps({"max_budget": amount}), text, "id",
                                         asked="max_budget")
                self.assertEqual(result["max_budget"], amount)

    def test_unsupported_or_ambiguous_needs_clarification(self):
        for text, value in [("Budget 2 billion USD", 2), ("Бюджет 2 млрд ₽", 2),
                            ("Budget 2 thousand million USD", 2000), ("Budget 2 k USD", 2),
                            ("Budget 2 to 3 million USD", 2), ("Budget 2 million or 3 million", 2000000),
                            ("Бюджет 2 тыс. или 3 тыс. руб.", 2000),
                            ("Budget 2 × 1000 RUB", 2), ("Budget 1/2 million USD", 1),
                            ("Бюджет 3–4 тыс. руб.", 3), ("Budget 2 and a half million USD", 2),
                            ("Бюджет 2 тыс. и 500 рублей", 2000)]:
            clarify = set()
            draft, _ = agent._parse(json.dumps({"max_budget": value}), text, "id", clarify=clarify)
            with self.subTest(text=text):
                self.assertIsNone(draft["max_budget"])
                self.assertIn("max_budget", clarify)

    def run_flow(self, amount, skip=False):
        with TemporaryDirectory() as folder, patch("leadpilot.llm.client.load_dotenv"), \
                patch("os.environ", {"OPENROUTER_API_KEY": "test-only"}):
            replies = [
                response(dict(language="ru", need="автоматизировать поддержку",
                              max_budget=amount, currency="RUB", tool_requests=[proposal("find_service")])),
                response(dict(daily_request_volume=500, channels=["Telegram"],
                              tool_requests=[proposal("get_service_details"), proposal("draft_lead")])),
            ]
            inputs = ["Хотим автоматизировать поддержку, бюджет до 300 тысяч рублей.",
                      "500 обращений в день, Telegram"]
            if skip:
                inputs.append("/skip")
            inputs.extend(["demo@example.org", "APPROVE"])
            with patch("requests.post", side_effect=replies) as post, \
                    patch("builtins.input", side_effect=inputs) as read, redirect_stdout(io.StringIO()) as out:
                status = workflow.main(["live", "ru", "--strict-tools", "--max-requests",
                                        "3" if skip else "2", "--data-dir", folder])
            self.assertEqual(post.call_count, 2)
            db = Path(folder) / "demo.sqlite3"
            rows = []
            if db.exists():
                with CRM(db) as crm:
                    rows = crm.list_leads()
            return status, rows, read.call_count, out.getvalue()

    def test_approved_scaled_budget_persisted(self):
        status, rows, reads, output = self.run_flow(300000)
        self.assertEqual((status, reads), ("saved", 4))
        self.assertIn("AI tools: PASS", output)
        self.assertEqual([row["max_budget"] for row in rows], [300000])

    def test_wrong_budget_blocks_review_at_limit(self):
        status, rows, reads, output = self.run_flow(300)
        self.assertEqual((status, rows, reads), ("request_limit", [], 2))
        self.assertIn("Какой максимальный бюджет", output)

    def test_approval_after_skip_cannot_restore_wrong_budget(self):
        status, rows, reads, output = self.run_flow(300, skip=True)
        self.assertEqual((status, reads), ("saved", 5))
        self.assertIn("Какой максимальный бюджет", output)
        self.assertEqual([(r["max_budget"], r["currency"]) for r in rows], [(None, None)])
