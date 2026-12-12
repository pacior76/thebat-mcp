from contextlib import nullcontext
from datetime import date
from email.message import EmailMessage
from email import policy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from messages import _body_parts, _selected
from server import make_server
from smart_search import find_mail, parse_query


def mail(subject, body, sender="Anna Żak <anna@example.invalid>", *,
         stamp="Mon, 7 Dec 2026 23:30:00 +0000", html=False, attachment=None):
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"], msg["Subject"], msg["Date"] = sender, subject, stamp
    msg.set_content(body, subtype="html" if html else "plain")
    if attachment:
        msg.add_attachment(attachment, filename="plik.txt")
    return b"From example\r\n" + msg.as_bytes()


class Fixture:
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "poczta.mbx"
        self.path.write_bytes(b"")
        for name, value in (("installed_exe", "test"), ("export_file", nullcontext(self.path))):
            mock = patch("smart_search." + name, return_value=value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)


class SmartSearchTests(Fixture, unittest.TestCase):
    def test_dates(self):
        today = date(2026, 12, 8)
        for query, first, last in [
                ("dzisiejsze maile", "2026-12-08", "2026-12-08"),
                ("wczoraj", "2026-12-07", "2026-12-07"),
                ("z ostatnich 7 dni", "2026-12-02", "2026-12-08"),
                ("z zeszłego tygodnia", "2026-11-30", "2026-12-06"),
                ("w poprzednim tygodniu", "2026-11-30", "2026-12-06")]:
            with self.subTest(query=query):
                result = parse_query(query, today)
                self.assertEqual((str(result.first), str(result.last)), (first, last))
                self.assertFalse(result.terms)

    def test_sender_inflection_date_in_warsaw_and_subject(self):
        self.path.write_bytes(mail("Faktura", "nic") +
                              mail("Faktury", "nic", "Adam <a@example.invalid>") +
                              mail("Faktury", "nic", stamp="Mon, 7 Dec 2026 19:00:00 +0000"))
        with patch("smart_search._body_parts") as body:
            result = find_mail("Znajdź wiadomości od Anny Zak o fakturach z 2026-12-08")
            body.assert_not_called()
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["messages"][0]["matched_in"], ["sender", "date", "subject"])
        self.assertEqual(result["bodies_checked"], 0)
        self.export_file.assert_called_once_with("test", "Konto Demo", "Inbox", inbox_only=True, latest=100)

    def test_role_and_body_only_no_disclosure(self):
        sender = "Prof. Piotr Nowak <p@example.invalid>"
        self.path.write_bytes(mail("Inne", "Niech termin spotkania będzie tajny.") +
                              mail("Informacje", "Tajny kod 12345. Termin naszego spotkania.", sender) +
                              mail("Termin spotkania", "Zmiana sali", sender))
        with patch("smart_search._body_parts", wraps=_body_parts) as bodies:
            result = find_mail("Znajdź maila, w którym profesor pisał o terminie spotkania", "body")
            self.assertEqual(bodies.call_count, 2)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["messages"][0]["subject"], "Informacje")
        self.assertNotIn("12345", str(result))
        self.assertEqual(result["messages"][0]["matched_in"], ["sender", "body"])
        self.export_file.assert_called_once()

    def test_quotes_html_and_attachments(self):
        self.path.write_bytes(mail("A", "> termin spotkania", attachment="termin spotkania") +
                              mail("B", "OK\nDnia 1.12 Jan napisał:\ntermin spotkania") +
                              mail("C", "<script>termin spotkania</script>"
                                   "<blockquote>termin spotkania</blockquote>", html=True) +
                              mail("D", "<p>Termin <b>spotkania</b></p>", html=True))
        result = find_mail("w treści „termin spotkania”", "body")
        self.assertEqual([m["subject"] for m in result["messages"]], ["D"])
        self.assertEqual(result["bodies_checked"], 4)

    def test_bounded_order_refs_and_count(self):
        self.path.write_bytes(b"".join(mail(f"Szkolenie {i}", "Treść") for i in range(5)))
        result = find_mail("szkolenia", scan=3, limit=2)
        self.assertEqual((result["scanned"], result["total"]), (3, 3))
        self.assertEqual([m["subject"] for m in result["messages"]], ["Szkolenie 4", "Szkolenie 3"])
        for i, hit in enumerate(result["messages"], 1):
            _, pos, digest = hit["message_ref"].split(":")
            self.assertEqual(pos, str(-i))
            self.assertEqual(_selected(self.path, digest, True)["Subject"], hit["subject"])

    def test_500_bodies_in_one_snapshot(self):
        first = mail("Najstarszy", "Termin spotkania")
        noise = mail("Bez znaczenia", "Przypomnienie o szkoleniu")
        self.path.write_bytes(first + 498 * noise + mail("Najnowszy", "Termin spotkania"))
        result = find_mail("o terminie spotkania", "body", scan=500)
        self.assertEqual((result["scanned"], result["bodies_checked"], result["total"]), (500, 500, 2))
        self.assertEqual([m["subject"] for m in result["messages"]], ["Najnowszy", "Najstarszy"])
        self.assertIn(":-500:", result["messages"][1]["message_ref"])
        self.export_file.assert_called_once_with("test", "Konto Demo", "Inbox", inbox_only=True, latest=500)

    def test_email_exact_and_name_forms(self):
        self.path.write_bytes(mail("A", "A", "Jan Kowalski <jan@example.invalid>") +
                              mail("B", "B", "Maria Nowacka <jan@example.invalid.pl>"))
        for query, subject in (("od Jana Kowalskiego", "A"), ("od Marii Nowackiej", "B"),
                               ("od jan@example.invalid", "A")):
            self.assertEqual([m["subject"] for m in find_mail(query)["messages"]], [subject])

    def test_no_fallback_or_false_prefix(self):
        self.path.write_bytes(mail("Terminal", "Termin"))
        self.assertEqual(find_mail("termin")["total"], 0)
        self.export_file.assert_called_once()
        self.export_file.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            find_mail("termin")
        self.assertEqual(self.export_file.call_count, 2)

    def test_phrase_and_no_date_expansion(self):
        self.path.write_bytes(mail("Wczoraj było spotkanie", "tekst") +
                              mail("Wczoraj spotkanie", "tekst"))
        result = find_mail('„wczoraj spotkanie”')
        self.assertEqual(result["total"], 1)
        self.assertIsNone(result["date_from"])

    def test_report_skips(self):
        self.path.write_bytes(mail("Duży", "Wiadomość") + mail("Mały", "OK"))
        with patch("smart_search.MAX_BYTES", 1):
            self.assertEqual(find_mail("OK", "body")["skipped"], {"size": 2})
        with patch("smart_search.MAX_TEXT", 5):
            result = find_mail("OK", "body")
            self.assertEqual(result["skipped"], {"long_text": 1})
            self.assertEqual(result["total"], 1)
        with patch("smart_search._body_parts", side_effect=ValueError("test")):
            self.assertEqual(find_mail("OK", "body")["skipped"], {"unreadable": 2})

    def test_invalid_queries_before_export(self):
        for args in [("znajdź mi maila",), ("od Anny", "body"), ("wczoraj dziś",),
                     ('"xyz',), ("ostatnich 0 dni",), ("2026-02-29",),
                     ("a", "all"), ("a", "headers", 501), ("a", "body", 1, True)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                find_mail(*args)
        self.installed_exe.assert_not_called()
        self.export_file.assert_not_called()


class SmartTool(Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_mcp_scope_and_strict_bounds(self):
        server = make_server([], "thebat-inbox", default_account="Konto Demo", other_accounts=("Test",))
        tools = {t.name: t for t in await server.list_tools()}
        self.assertTrue(tools["smart_search"].annotations.readOnlyHint)
        self.assertEqual(set(tools["smart_search"].inputSchema["properties"]),
                         {"query", "scope", "scan", "limit"})
        for args in ({"scope": "all"}, {"scan": 501}, {"limit": False}):
            with self.assertRaises(ToolError):
                await server.call_tool("smart_search", dict(query="faktura", **args))
        self.export_file.assert_not_called()
        self.path.write_bytes(mail("Faktura", "TAJNE"))
        _, result = await server.call_tool("smart_search", {"query": "faktury"})
        self.assertEqual(result["total"], 1)
        self.assertNotIn("TAJNE", str(result))
