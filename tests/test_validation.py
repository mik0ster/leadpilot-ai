import unittest

from leadpilot.leads import save_lead, validate_lead


class LeadValidationTests(unittest.TestCase):
    def assert_rejected(self, request_id, draft):
        records = {}
        with self.assertRaises(ValueError):
            save_lead(records, request_id, draft, confirmed=True)
        self.assertEqual(records, {})

    def test_complete_lead(self):
        draft = dict(
            name=" Demo ", contact="demo@example.com", language=" EN ",
            need=" Support ", daily_request_volume=25, channels=[" chat ", "email"],
            service_id="support", max_budget=1200.50, currency="usd",
            timeline="Two weeks", open_questions=[" Which hours? "],
        )
        self.assertEqual(validate_lead(" a ", draft), {
            "request_id": "a", "language": "en", "name": "Demo",
            "contact": "demo@example.com", "need": "Support",
            "daily_request_volume": 25, "channels": ["chat", "email"],
            "service_id": "support", "max_budget": 1200.50, "currency": "USD",
            "timeline": "Two weeks", "open_questions": ["Which hours?"],
            "status": "pending_review",
        })
        self.assertEqual(draft["channels"], [" chat ", "email"])
        self.assertNotIn("status", draft)

    def test_unknown_optional_information(self):
        lead = validate_lead("a", {"need": "Поддержка", "name": "  ", "channels": None})
        self.assertEqual(len(lead), 13)
        self.assertEqual(lead["need"], "Поддержка")
        for field in lead.keys() - {"need", "request_id", "status"}:
            self.assertIsNone(lead[field])
        self.assertEqual(validate_lead("a", lead), lead)

    def test_required_fields(self):
        for value in (None, "", " \t\n", False, 1, [], {}):
            with self.subTest(value=value):
                self.assert_rejected(value, {"need": "support"})
                self.assert_rejected("a", {"need": value})

    def test_invalid_draft(self):
        for draft in (None, True, 1, "support", []):
            self.assert_rejected("a", draft)

    def test_optional_text_types(self):
        for field in ("name", "contact", "language", "service_id", "timeline", "currency"):
            for value in (1, True, [], {}):
                with self.subTest(field=field, value=value):
                    self.assert_rejected("a", {"need": "support", field: value})

    def test_language_and_currency(self):
        lead = validate_lead("a", dict(need="Помощь", language="RU", currency="rub"))
        self.assertEqual((lead["language"], lead["currency"]), ("ru", "RUB"))
        self.assert_rejected("a", dict(need="support", language="unknown"))
        for code in ("US", "EU1", "РУБ", "USDD"):
            self.assert_rejected("a", dict(need="support", currency=code))

    def test_budget(self):
        for value in (False, True, -1, -0.01, "10", [], {}, float("inf"),
                      float("-inf"), float("nan")):
            with self.subTest(value=value):
                self.assert_rejected("a", dict(need="support", max_budget=value))
        lead = validate_lead("a", dict(need="support", max_budget=0))
        self.assertEqual(lead["max_budget"], 0)
        self.assertIsNone(lead["currency"])

    def test_daily_volume(self):
        for value in (False, True, 0, -1, 1.0, 0.5, "12", [], {}):
            with self.subTest(value=value):
                self.assert_rejected("a", dict(need="support", daily_request_volume=value))
        lead = validate_lead("a", dict(need="support", daily_request_volume=1))
        self.assertEqual(lead["daily_request_volume"], 1)

    def test_lists(self):
        for field in ("channels", "open_questions"):
            for value in ("chat", {}, (), [""], ["  "], ["email", None], [True], [[]]):
                with self.subTest(field=field, value=value):
                    self.assert_rejected("a", {"need": "support", field: value})
            self.assertEqual(validate_lead("a", {"need": "support", field: []})[field], [])


class SaveBoundaryTests(unittest.TestCase):
    def test_model_cannot_confirm(self):
        records = {}
        draft = {"need": "support", "confirmed": True, "status": "saved", "approved": True}
        self.assertEqual(validate_lead("a", draft)["status"], "pending_review")
        self.assertEqual(save_lead(records, "a", draft), "pending")
        for flag in (1, 1.0, "YES", "true", None, False, [True], {"confirmed": True}):
            self.assertEqual(save_lead(records, "a", draft, confirmed=flag), "pending")
        self.assertFalse(records)
        self.assertEqual(save_lead(records, "a", draft, confirmed=True), "saved")
        self.assertEqual(records["a"]["status"], "saved")
        self.assertNotIn("confirmed", records["a"])
        self.assertNotIn("approved", records["a"])

    def test_confirmation_is_keyword_only(self):
        with self.assertRaises(TypeError):
            save_lead({}, "a", {"need": "support"}, True)

    def test_conflicting_id(self):
        records = {}
        with self.assertRaises(ValueError):
            save_lead(records, "a", {"request_id": "b", "need": "support"}, confirmed=True)
        self.assertFalse(records)

    def test_duplicate_cannot_overwrite(self):
        records = {}
        save_lead(records, " a ", {"need": "support"}, confirmed=True)
        self.assertEqual(save_lead(records, "a", {"need": "sales"}, confirmed=True), "duplicate")
        self.assertEqual(list(records), ["a"])
        self.assertEqual(records["a"]["need"], "support")

    def test_saved_snapshot(self):
        records = {}
        draft = dict(need="support", channels=["chat"], open_questions=["When?"])
        save_lead(records, "a", draft, confirmed=True)
        draft["need"] = "sales"
        draft["channels"].append("email")
        draft["open_questions"].clear()
        self.assertEqual(records["a"]["need"], "support")
        self.assertEqual(records["a"]["channels"], ["chat"])
        self.assertEqual(records["a"]["open_questions"], ["When?"])
