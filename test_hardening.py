"""Audit 07.1 regressions. All model output below is synthetic."""

import io
import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import agent
import workflow
from conversation import Conversation
from crm import CRM, normalize_contact
from tools import ToolError, find_service


def response(data):
    content = data if isinstance(data, str) else json.dumps(data)
    reply = Mock(status_code=200)
    reply.json.return_value = {"choices": [{"message": {"content": content}}]}
    return reply


def proposal(name):
    return {"name": name, "arguments": {}}


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("agent.load_dotenv"))
        self.enterContext(patch("os.environ", {"OPENROUTER_API_KEY": "test-only"}))
        self.post = self.enterContext(patch("requests.post", side_effect=AssertionError))
        self.session = Conversation(mode="live", log_path=self.root / "tools.jsonl")

    def send(self, text, fields):
        self.post.side_effect = [response(fields)]
        return self.session.send(text)

    def test_h01_fragments_and_ids(self):
        for text, value in [("Order reference 12345678.", "12345678"),
                            ("Write to demo@example.com", "@example"),
                            ("Write to demo@example.com", "emo@example.com"),
                            ("ID: 12025550101", "12025550101"),
                            ("Бюджет до 12000000000 ₽", "12000000000"),
                            ("Contact @demo_user", "@demo"),
                            ("Do not use a@example.com", "a@example.com")]:
            with self.subTest(text=text, value=value):
                draft, _ = agent._parse(json.dumps({"contact": value}), text, "x")
                self.assertIsNone(draft["contact"])

    def test_h01_local_validation(self):
        for bad in ["12345678", "a..b@example.com", "@12345", "@foo", "a@bad-.com",
                    "a@b.c", "1(20(2)5550101", "300 000 RUB"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_contact(bad)
        for value in ["@demo_user", "a.b+qa@example.org", "+7 (999) 555-01-02", "12025550101"]:
            self.assertTrue(normalize_contact(value))

    def test_h01_complete_contacts(self):
        for text, value in [("Телефон: +7 (999) 555-01-02", "+7 (999) 555-01-02"),
                            ("Telegram: @demo_user.", "@demo_user"),
                            ("Email a.b+qa@example.org.", "a.b+qa@example.org")]:
            draft, _ = agent._parse(json.dumps({"contact": value}), text, "x")
            self.assertEqual(draft["contact"], value)

    def test_h01_multiple_contact_candidates(self):
        source = "Contact one@example.org or two@example.org"
        draft, _ = agent._parse(json.dumps({"contact":"one@example.org"}), source, "x")
        self.assertIsNone(draft["contact"])

    def test_h01_clarify_locally(self):
        self.post.side_effect = [response(dict(need="automate support", channels=["chat"],
            daily_request_volume=25, max_budget=100, contact="12345678"))]
        text = "automate support, 25 daily, chat, budget 100. Order reference 12345678."
        with patch("builtins.input", side_effect=[text, "local@example.org", "APPROVE"]), redirect_stdout(io.StringIO()):
            result = workflow.main(["live", "en", "--data-dir", str(self.root)])
        self.assertEqual(result, "saved")
        with CRM(self.root / "demo.sqlite3") as crm:
            self.assertEqual(crm.list_leads()[0]["contact"], "local@example.org")
        self.post.assert_called_once()

    def test_h02_number_roles(self):
        for text, field, value in [
            ("Budget 300,000 RUB", "max_budget", 300),
            ("Budget 50000 RUB", "daily_request_volume", 50000),
            ("Up to 500 requests a day", "max_budget", 500),
            ("Бюджет до 24000 рублей", "daily_request_volume", 24000),
            ("До 200 обращений в сутки", "max_budget", 200),
            ("Order 400. Budget 50 USD", "daily_request_volume", 400),
            ("Budget 100 EUR. Previous fee 90 USD", "currency", "USD"),
        ]:
            with self.subTest(text=text), self.assertRaises(agent.ExtractionError):
                fields = {field: value}
                if field == "currency":
                    fields["max_budget"] = 100
                agent._parse(json.dumps(fields), text, "x")

    def test_h02_locales(self):
        for text, value in [("Budget 300,000 RUB", 300000), ("Budget 2,500.50 USD", 2500.5),
                            ("Бюджет 300 000 ₽", 300000), ("Бюджет 2 500,50 руб.", 2500.5)]:
            with self.subTest(text=text):
                lead, _ = agent._parse(json.dumps({"max_budget": value}), text, "x")
                self.assertEqual(lead["max_budget"], value)

    def test_h02_question_instead_of_wrong_budget(self):
        q = self.send("automate support, chat, up to 500 requests a day",
                      dict(need="automate support", channels=["chat"], daily_request_volume=500, max_budget=500))
        self.assertEqual(self.session.asked, "max_budget")
        self.assertIsNone(self.session.draft["max_budget"])
        self.assertIn("budget", q)

    def test_h02_volume_request_and_currency_conflict(self):
        self.send("Нужна поддержка, чат. Бюджет 50 000 ₽.",
                  dict(need="поддержка", channels=["чат"], max_budget=50000,
                       currency="RUB", daily_request_volume=50000))
        self.assertEqual(self.session.asked, "daily_request_volume")
        self.assertEqual(self.session.draft["max_budget"], 50000)
        self.send("В сутки 45 обращений", {"daily_request_volume":45})
        self.assertEqual(self.session.status, "ready_for_review")
        self.send("Новый бюджет 80 000 EUR", {"max_budget":80000, "currency":"RUB"})
        self.assertEqual(self.session.asked, "max_budget")
        self.assertIsNone(self.session.draft["currency"])

    def test_h02_ambiguous_units(self):
        for text in ("Budget 10k USD", "Budget 10-20 USD", "Budget 10 to 20 USD",
                     "Budget 10 USD or EUR", "Budget 10,50,00 USD"):
            with self.subTest(text=text), self.assertRaises(agent.ExtractionError):
                agent._parse('{"max_budget":10,"currency":"USD"}', text, "x")

    def test_m01_failed_execution_trace(self):
        with self.assertRaises(ToolError):
            self.send("support", dict(need="support", tool_requests=[
                {"name":"get_service_details","arguments":{"service_id":"fake"}}]))
        self.assertEqual(self.session.tool_trace[0]["validated"], True)
        self.assertFalse(self.session.tool_trace[0]["executed"])
        self.assertFalse(self.session.strict_tools_ok)
        self.assertFalse(self.session.history)

    def test_m01_rejected_and_simulated(self):
        with self.assertRaises(ToolError):
            self.send("support", dict(need="support", tool_requests=[proposal("save_lead")]))
        event, = self.session.tool_trace
        self.assertTrue(event["proposed"])
        self.assertFalse(event["validated"] or event["executed"])
        simulation = Conversation(log_path=self.root / "sim.jsonl")
        for text, _ in agent.DEMO_TURNS["ru"]:
            simulation.send(text)
        self.assertFalse(simulation.strict_tools_ok)
        self.assertTrue(all(e["simulated"] for e in simulation.tool_trace))

    def test_m02_field_specific(self):
        self.send("25 daily, chat", dict(channels=["chat"], daily_request_volume=25))
        self.send("Actually 30 daily requests, also email", dict(channels=["email"], daily_request_volume=30))
        self.assertEqual(self.session.draft["daily_request_volume"], 30)
        self.assertEqual(self.session.draft["channels"], ["chat", "email"])
        self.send("Только Telegram вместо почты и чата", dict(channels=["Telegram"]))
        self.assertEqual(self.session.draft["channels"], ["Telegram"])

    def test_m03_budget_pair(self):
        self.send("Budget 1000 USD", dict(max_budget=1000, currency="USD"))
        self.send("Budget up to 2000 EUR", dict(max_budget=2000, currency="EUR"))
        self.assertEqual((self.session.draft["max_budget"], self.session.draft["currency"]), (2000, "EUR"))

    def test_m03_conflict_requires_confirmation(self):
        self.send("automate support, 20 daily, chat. Budget 1000 USD",
                  dict(need="automate support", daily_request_volume=20, channels=["chat"],
                       max_budget=1000, currency="USD"))
        self.send("Maybe budget 2000 EUR or 3000 USD?", dict(max_budget=2000, currency="EUR"))
        self.assertEqual(self.session.asked, "max_budget")
        self.assertEqual(self.session.status, "collecting")
        self.send("2500 EUR", dict(max_budget=2500, currency="EUR"))
        self.assertEqual(self.session.draft["max_budget"], 2500)

    def test_m03_omitted_conflict(self):
        self.send("automate support, 20 daily, chat. Budget 1000 USD",
                  dict(need="automate support", daily_request_volume=20, channels=["chat"],
                       max_budget=1000, currency="USD"))
        self.send("Budget 2000 EUR or 3000 USD", {"max_budget": None})
        self.assertEqual(self.session.asked, "max_budget")
        self.assertIsNone(self.session.draft["currency"])

    def test_m03_same_amount_changed_currency_omitted(self):
        self.send("Budget 1000 USD", dict(max_budget=1000, currency="USD"))
        self.send("Budget 1000 EUR", {"max_budget": 1000})
        self.assertIsNone(self.session.draft["currency"])
        self.assertIsNone(self.session.draft["max_budget"])

    def test_m04_mixed_refusal(self):
        self.send("automate support, chat, 25 daily", dict(need="automate support", channels=["chat"],
                                                          daily_request_volume=25))
        self.send("Budget unknown but contact me at @demo_user", dict(contact="@demo_user"))
        self.assertEqual(self.session.draft["contact"], "@demo_user")
        self.assertIn("max_budget", self.session.declined)
        self.assertIsNone(self.session.asked)

    def test_m04_unlabelled_answer_to_budget_question(self):
        self.send("automate support, chat, 25 daily", dict(need="automate support", channels=["chat"],
                                                          daily_request_volume=25))
        self.send("I don't know, but email me at demo@example.org", dict(contact="demo@example.org"))
        self.assertEqual(self.session.draft["contact"], "demo@example.org")
        self.assertIsNone(self.session.asked)

    def test_m04_russian_refusal(self):
        self.send("автоматизировать поддержку, чат, 60 в день",
                  dict(need="автоматизировать поддержку", channels=["чат"], daily_request_volume=60))
        self.send("Бюджет пока неизвестен, пишите @demo_user", dict(contact="@demo_user"))
        self.assertEqual(self.session.draft["contact"], "@demo_user")
        self.assertIsNone(self.session.asked)

    def test_m05_negation(self):
        for need in ["We do not want CRM automation", "Не нужна автоматизация CRM",
                     "No lead qualification", "Без обработки документов и автоматизация CRM не нужна",
                     "We need CRM automation but do not want CRM automation"]:
            with self.subTest(need=need):
                result = find_service({"need": need})
                self.assertIsNone(result["service_id"])
                self.assertTrue(result["review_reason"])

    def test_m05_context_not_just_excerpt(self):
        self.send("We do not want CRM automation", dict(need="CRM automation",
                  tool_requests=[proposal("find_service"), proposal("draft_lead")]))
        self.assertIsNone(self.session.draft["service_id"])
        self.assertTrue(self.session.service_review_reason)

    def test_m05_budget_refusal_not_service_refusal(self):
        self.send("Не знаю бюджет, но нужна автоматизация CRM",
                  dict(need="автоматизация CRM", tool_requests=[proposal("find_service")]))
        self.assertEqual(self.session.draft["service_id"], "crm-automation")

    def test_l01_duplicate_keys_atomic(self):
        self.send("chat", dict(channels=["chat"]))
        original = deepcopy((self.session.draft, self.session.history))
        for payload in ['{"need":"wrong","need":"chat"}',
                        '{"need":"chat","tool_requests":[{"name":"get_service_details","arguments":{"language":"en","language":"ru"}}]}']:
            with self.subTest(payload=payload), self.assertRaisesRegex(agent.ExtractionError, "invalid_json"):
                self.send("chat", payload)
        self.assertEqual((self.session.draft, self.session.history), original)
        self.assertFalse(self.session.tool_events)

    def test_l02_currency_without_amount(self):
        self.send("Currency RUB. Budget unknown.", {"currency":"RUB"})
        with redirect_stdout(io.StringIO()) as out:
            workflow._show(self.session.draft, "en", True)
        self.assertIn("RUB", out.getvalue())

    def run_script(self, lang, proposed, strict=False):
        turns = agent.DEMO_TURNS[lang]
        folder = self.root / lang / str(proposed) / str(strict)
        first = dict(language=lang, daily_request_volume=500, max_budget=300000, currency="RUB",
                     need="автоматизировать поддержку" if lang == "ru" else "automate support")
        channels = ["Telegram", "почта" if lang == "ru" else "email"]
        second = dict(channels=channels)
        names = ["find_service", "get_service_details", "draft_lead"]
        if proposed:
            first["tool_requests"] = [proposal(names[0])]
            second["tool_requests"] = [proposal(name) for name in names[1:]]
        self.post.reset_mock()
        self.post.side_effect = [response(first), response(second)]
        answers = [turns[0][0], turns[1][0], lang + "@example.com", "APPROVE"]
        with patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()) as out:
            args = ["live", lang, "--data-dir", str(folder), "--max-requests", "2"]
            result = workflow.main(args + (["--strict-tools"] if strict else []))
        self.assertEqual(result, "tool_acceptance_failed" if strict and not proposed else "saved")
        self.assertIn("CRM: saved", out.getvalue())
        self.assertEqual(self.post.call_count, 2)
        with CRM(folder / "demo.sqlite3") as crm:
            row, = crm.list_leads()
            self.assertEqual((row["channels"], row["currency"], row["contact"]),
                             (channels, "RUB", lang + "@example.com"))
            self.assertEqual((row["service_id"], row["max_budget"], row["daily_request_volume"]),
                             ("support", 300000, 500))
        self.assertIn("AI tools: PASS" if proposed else "AI tools: FAIL", out.getvalue())
        events = [json.loads(line) for line in (folder / "tools.jsonl").read_text().splitlines()]
        self.assertEqual([e["tool"] for e in events], names if proposed else names[:1])
        for event in events:
            trace = event["result"]
            self.assertEqual(trace["origin"], "model_proposal" if proposed else "application_fallback")
            self.assertEqual(trace["proposed"], proposed)
            self.assertTrue(trace["validated"] and trace["executed"])
        return out.getvalue(), row

    def test_l03_ru(self):
        self.run_script("ru", True)

    def test_l03_en(self):
        self.run_script("en", True)

    def test_m01_l03_fallback(self):
        for lang in ("ru", "en"):
            with self.subTest(language=lang):
                self.run_script(lang, False)

    def test_l03_strict_modes(self):
        for lang in ("ru", "en"):
            for proposed in (True, False):
                with self.subTest(lang=lang, proposed=proposed):
                    self.run_script(lang, proposed, strict=True)

    def test_l03_missing_one_tool(self):
        for text, fields in agent.DEMO_TURNS["en"]:
            self.send(text, dict(fields, tool_requests=[proposal("find_service"), proposal("draft_lead")]))
        self.assertEqual(self.session.status, "ready_for_review")
        self.assertFalse(self.session.strict_tools_ok)
