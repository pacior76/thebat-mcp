from datetime import datetime, timezone
from email.message import EmailMessage
import unittest
from unittest.mock import patch

from deadlines import deadline_hints
from messages import read_text
from server import make_server


STAMP = datetime(2026, 11, 25, 11, 38, tzinfo=timezone.utc)


def example(body, subtype="plain"):
    msg = EmailMessage()
    msg["From"] = "biuro@example.invalid"
    msg["Date"] = "Wed, 25 Nov 2026 12:38:00 +0100"
    msg["Subject"] = "Kontakt"
    msg.set_content(body, subtype=subtype)
    return msg


class DeadlineTests(unittest.TestCase):
    def test_relative_date_and_seven_day_suggestion(self):
        text = "Prosimy o kontakt w ciągu 90 dni od dnia dzisiejszego.\nNumer sprawy ABC123"
        hints = deadline_hints(text, STAMP)
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0]["date"], "2027-02-23")
        self.assertEqual(hints[0]["basis"], "message_date_estimate")
        self.assertEqual(hints[0]["suggested_reminder"], "2027-02-16")
        self.assertNotIn("ABC123", str(hints))

    def test_polish_dates_and_invalid_day(self):
        hints = deadline_hints("Wizyta 29 lutego 2028. Do 31.02.2027. Do dnia 03/03/2027. "
                               "Termin płatności: 2027-03-01. Do 03.03.2027.", STAMP)
        self.assertEqual([x["date"] for x in hints], ["2028-02-29", "2027-03-03", "2027-03-01"])
        self.assertTrue(all(x["basis"] == "explicit" for x in hints))

    def test_no_guessing_receipt_dates_or_working_days(self):
        for text, basis in [("W ciągu 14 dni od doręczenia", "unknown_start"),
                            ("w terminie 10 dni roboczych od dziś", "working_days"),
                            ("w ciągu 7 dni od dzisiaj", "missing_message_date")]:
            with self.subTest(text=text):
                hint, = deadline_hints(text, None)
                self.assertEqual(hint["basis"], basis)
                self.assertIsNone(hint["date"])
                self.assertNotIn("suggested_reminder", hint)
        self.assertEqual(deadline_hints("Data wystawienia 11.02.2026. Rocznik 1982.", STAMP), [])

    def test_warsaw_date_and_wrapped_lines(self):
        stamp = datetime(2028, 2, 27, 23, 30, tzinfo=timezone.utc)
        hint, = deadline_hints("W terminie 1 dnia\nod dziś.", stamp)
        self.assertEqual(hint["date"], "2028-02-29")
        self.assertNotIn("suggested_reminder", hint)

    def test_ignore_history_without_hiding_body(self):
        for quote in ("> do 12.12.2026", "-----Original Message-----\nDo 12.12.2026",
                      "W dniu 5 listopada Anna napisała:\nDo 12.12.2026",
                      "Od: biuro@example.invalid\nWysłano: wczoraj\nDo 12.12.2026"):
            self.assertFalse(deadline_hints("Dziękuję.\n" + quote, STAMP))
        for tag in ("blockquote", 'div class="gmail_quote"'):
            msg = example(f"<p>Do 10.12.2026</p><{tag}>Do 12.12.2026</{tag.split()[0]}>", "html")
            with patch("messages.load_message", return_value=msg):
                result = read_text("Konto Demo", "fake", 0, 1000)
            self.assertIn("12.12.2026", result["body"])
            self.assertEqual([h["date"] for h in result["deadline_hints"]], ["2026-12-10"])


class DeadlineTool(unittest.IsolatedAsyncioTestCase):
    @patch("messages.load_message")
    async def test_only_selected_message_no_extra_read_or_schedule(self, load):
        msg = example("Proszę o odpowiedź do 12 grudnia 2026.")
        msg.add_attachment("Termin 2027-01-05", filename="other.txt")
        load.return_value = msg
        server = make_server([], "thebat-inbox", default_account="Konto Demo", other_accounts=("Test",))
        args = dict(account="Konto Demo", message_ref="fake")
        _, result = await server.call_tool("read_message", args)
        load.assert_called_once_with("Konto Demo", "fake")
        self.assertEqual([h["date"] for h in result["deadline_hints"]], ["2026-12-12"])
        for change in (dict(offset=1), dict(account="Test")):
            _, other = await server.call_tool("read_message", {**args, **change})
            self.assertNotIn("deadline_hints", other)
