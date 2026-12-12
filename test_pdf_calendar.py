from datetime import datetime
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from calendar_events import EventPlans, event_fields
from cleanup import ACCOUNT
from pdf_attachments import list_pdfs, read_pdf, save_pdf
from server import make_server


def pdf(locked=False):
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(500, 700)
    page = writer.add_blank_page(500, 700)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 50 640 Td (Termin: 23.02.2027) Tj ET")
    page[NameObject("/Contents")] = stream
    if locked:
        writer.encrypt("sample")
    writer.write(buffer)
    return buffer.getvalue()


def letter():
    msg = EmailMessage()
    msg["From"] = "biuro@example.invalid"
    msg["Date"] = "Wed, 25 Nov 2026 12:38:00 +0100"
    msg["Subject"] = "Sprawa prywatna 01234567890"
    msg.set_content("W ciągu 90 dni od dnia dzisiejszego. W ciągu 7 dni od doręczenia.")
    msg.add_attachment(pdf(), maintype="application", subtype="pdf", filename="../okno.pdf")
    msg.add_attachment(pdf(True), maintype="application", subtype="octet-stream", filename="okno.pdf")
    msg.add_attachment(b"not a pdf", maintype="application", subtype="pdf", filename="opis.pdf")
    msg.add_attachment("Prywatna korespondencja", filename="inna.txt")
    return msg


class PDFTest(unittest.TestCase):
    def setUp(self):
        self.msg = letter()
        load = patch("pdf_attachments.load_message", return_value=self.msg)
        self.load = load.start()
        self.addCleanup(load.stop)
        self.files = list_pdfs("ref")

    def test_listing_and_binding(self):
        self.assertEqual(len(self.files), 3)
        self.assertEqual(self.files[0]["name"], "okno.pdf")
        self.assertNotEqual(self.files[0]["pdf_id"], self.files[1]["pdf_id"])
        self.assertIsNone(self.files[2]["pdf_id"])
        self.assertNotIn("Prywatna", str(self.files))
        with self.assertRaises(ValueError):
            read_pdf("other", self.files[0]["pdf_id"], 1, 0)
        self.load.return_value = EmailMessage()
        with self.assertRaises(ValueError):
            read_pdf("ref", self.files[0]["pdf_id"], 1, 0)

    def test_ignores_nested_mail_and_large_pdf(self):
        outer = EmailMessage()
        outer.set_content("tekst")
        outer.add_attachment(self.msg)
        self.assertEqual(list_pdfs("ref", outer), [])
        with patch("pdf_attachments.MAX_PDF", 50):
            self.assertIsNone(list_pdfs("ref")[0]["pdf_id"])

    def test_scan_invalid_page_offset_and_locked(self):
        pid = self.files[0]["pdf_id"]
        result = read_pdf("ref", pid, 1, 0)
        self.assertEqual(result["pages"], 2)
        self.assertFalse(result["has_text"])
        self.assertIn("OCR", result["warning"])
        with self.assertRaisesRegex(ValueError, "poza zakresem"):
            read_pdf("ref", pid, 3, 0)
        with self.assertRaisesRegex(ValueError, "Pozycja"):
            read_pdf("ref", pid, 2, 1000)
        with self.assertRaisesRegex(ValueError, "zaszyfrowany"):
            read_pdf("ref", self.files[1]["pdf_id"], 1, 0)

    def test_save_selected_only_once_with_safe_name(self):
        pid = self.files[0]["pdf_id"]
        with TemporaryDirectory() as tmp, patch("pdf_attachments.ROOT", Path(tmp)), patch(
                "pdf_attachments.SAVED", Path(tmp)/"docs"):
            with self.assertRaises(ValueError):
                save_pdf("ref", pid, False)
            self.assertFalse((Path(tmp)/"docs").exists())
            dest = Path(save_pdf("ref", pid, True)["path"])
            self.assertEqual(dest.parent, Path(tmp)/"docs")
            self.assertRegex(dest.name, r"^PDF-[a-f0-9]{24}\.pdf$")
            self.assertEqual(dest.read_bytes(), list(self.msg.iter_attachments())[0].get_payload(decode=True))
            with self.assertRaisesRegex(ValueError, "istnieje"):
                save_pdf("ref", pid, True)


class PlansTest(unittest.TestCase):
    def setUp(self):
        self.plan = EventPlans()
        data = {"deadline_hints": [{"date": "2027-02-23", "basis": "explicit"},
                                    {"date": None, "basis": "unknown_start"}]}
        hints = self.plan.attach(data, "pdf")["deadline_hints"]
        self.key = hints[0]["deadline_id"]
        self.assertNotIn("deadline_id", hints[1])

    def test_all_day_preview_one_use_and_no_private_fields(self):
        p = self.plan.prepare(self.key, "Kontakt", remind_days=7)
        self.assertTrue(p["all_day"])
        self.assertEqual(p["popup"], "2027-02-16T09:00:00+01:00")
        with self.assertRaises(ValueError):
            self.plan.release(p["plan_id"], False)
        payload = self.plan.release(p["plan_id"], True)
        self.assertFalse(payload["created"])
        event = payload["create_event"]
        self.assertEqual((event["start_date"], event["end_date"]), ("2027-02-23", "2027-02-24"))
        self.assertFalse(event["attendees"])
        self.assertFalse(event["add_google_meet"])
        self.assertEqual(event["visibility"], "private")
        self.assertNotIn("description", event)
        self.assertNotIn("start_time", event)
        self.assertEqual(event["reminders"]["overrides"][0]["minutes"], 9540)
        with self.assertRaises(ValueError):
            self.plan.release(p["plan_id"], True)

    def test_expired_ticket_and_preview(self):
        p = self.plan.prepare(self.key, "Spotkanie")
        with patch("calendar_events.monotonic", return_value=10**14):
            with self.assertRaises(ValueError):
                self.plan.release(p["plan_id"], True)
            with self.assertRaises(ValueError):
                self.plan.prepare(self.key, "Kontakt")

    def test_time_change_and_sensitive_titles(self):
        day = datetime(2027, 3, 28).date()
        with self.assertRaises(ValueError):
            event_fields(day, "Spotkanie", "02:30", 30, None)
        with self.assertRaises(ValueError):
            event_fields(datetime(2027, 10, 31).date(), "Spotkanie", "02:30", 30, None)
        event, window, popup = event_fields(day, "Wizyta", "10:00", 45, 1)
        self.assertEqual(event["end_time"], "2027-03-28T10:45:00+02:00")
        self.assertEqual(window["time_min"], event["start_time"])
        self.assertEqual(popup, "2027-03-27T09:00:00+01:00")
        self.assertEqual(event["reminders"]["overrides"][0]["minutes"], 1440)
        self.assertNotIn("start_date", event)
        for title in (" ", "user@example.invalid", "Id 01234567890", "https://example.invalid", "x\ny"):
            with self.assertRaises(ValueError):
                self.plan.prepare(self.key, title)


class PdfCalendarMcp(unittest.IsolatedAsyncioTestCase):
    @patch("messages.load_message")
    @patch("pdf_attachments.load_message")
    async def test_real_pdf_text_to_google_payload_without_calling_google(self, files, load):
        files.return_value = load.return_value = letter()
        srv = make_server([], "thebat-inbox", default_account=ACCOUNT, other_accounts=("Test",))
        _, body = await srv.call_tool("read_message", {"account": ACCOUNT, "message_ref": "ref"})
        self.assertEqual(body["deadline_hints"][0]["date"], "2027-02-23")
        self.assertIn("deadline_id", body["deadline_hints"][0])
        self.assertNotIn("deadline_id", body["deadline_hints"][1])
        files.assert_not_called()
        _, index = await srv.call_tool("list_pdf_attachments", {"message_ref": "ref"})
        self.assertEqual(index["pdfs"], body["pdfs"])
        _, page = await srv.call_tool("read_pdf_attachment", {
            "message_ref": "ref", "pdf_id": index["pdfs"][0]["pdf_id"], "page": 2})
        self.assertIn("23.02.2027", page["text"])
        _, preview = await srv.call_tool("prepare_calendar_event", {
            "deadline_id": page["deadline_hints"][0]["deadline_id"], "title": "Wizyta", "start": "13:45"})
        self.assertEqual(preview["source"], "pdf")
        self.assertEqual(preview["status"], "preview")
        args = {"plan_id": preview["plan_id"], "confirmed": True}
        _, payload = await srv.call_tool("confirm_calendar_event", args)
        self.assertEqual(payload["create_event"]["start_time"], "2027-02-23T13:45:00+01:00")
        self.assertNotIn("01234567890", str(payload))
        self.assertNotIn("example.invalid", str(payload))
        with self.assertRaises(ToolError):
            await srv.call_tool("confirm_calendar_event", args)
