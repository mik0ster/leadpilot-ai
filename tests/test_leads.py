import unittest
from leadpilot.leads import save_lead


class LeadTests(unittest.TestCase):
    def test_untrusted_confirmation(self):
        db = {}
        self.assertEqual(save_lead(db,"a",{"confirmed":True}), "pending")
        self.assertFalse(db)

    def test_double_click(self):
        db = {}
        draft = {"need":"support"}
        self.assertEqual(save_lead(db,"a",draft,confirmed=True),"saved")
        self.assertEqual(save_lead(db,"a",draft,confirmed=True),"duplicate")
        self.assertEqual(len(db),1)

    def test_empty(self):
        with self.assertRaises(ValueError):
            save_lead({},"b",{},confirmed=True)
