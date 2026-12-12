from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from briefing import briefing
from cleanup import ACCOUNT, Cleanup
from server import make_server
from thebat_export import export_command

NOW = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
ME = "me@example.invalid"
OTHER = "anna@example.invalid"


def mail(key, subject="Pytanie o termin", *, sent=False, hours=3, parent=None,
         references=None, contact=OTHER, extra=None, now=NOW):
    msg = EmailMessage()
    msg["From"], msg["To"] = (ME, contact) if sent else (contact, ME)
    if hours is not None:
        msg["Date"] = format_datetime(now-timedelta(hours=hours))
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{key}@example.invalid>"
    if parent:
        msg["In-Reply-To"] = f"<{parent}@example.invalid>"
    if references:
        msg["References"] = " ".join(f"<{i}@example.invalid>" for i in references)
    for k, v in (extra or {}).items():
        msg[k] = v
    msg.set_content("BODY_PRIVATE_MARKER")
    return b"From simulated\n" + msg.as_bytes() + b"\n"


class Fixture:
    def setUp(self):
        self.store = Cleanup()
        self.addCleanup(self.store.db.close)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"sample.mbx"
        self.folders = {"Inbox": [], "Sent": []}
        self.visits = []
        for p in (patch("briefing.installed_exe", return_value="demo"),
                  patch("briefing.export_file", self.export),
                  patch("thebat_export.installed_exe", side_effect=AssertionError("live mail disabled")),
                  patch("thebat_export.export_file", side_effect=AssertionError("live mail disabled"))):
            p.start()
            self.addCleanup(p.stop)

    @contextmanager
    def export(self, exe, account, folder, *, latest, inbox_only, report_sent, timeout):
        self.assertEqual(account, ACCOUNT)
        self.assertEqual((inbox_only, report_sent), (folder == "Inbox", folder == "Sent"))
        self.visits.append((folder, latest))
        self.path.write_bytes(b"".join(self.folders[folder][-latest:]))
        yield self.path

    def report(self, **kw):
        return briefing(self.store, now=NOW, **kw)


class Reports(Fixture, unittest.TestCase):
    def test_sent_scope_is_explicit(self):
        exe, dest = Path("thebat64.exe"), Path("report.mbx")
        command = export_command(exe, ACCOUNT, "Sent", dest, report_sent=True, latest=100)
        self.assertIn(r'F="\\Konto Demo\Sent";S=-100;UNIX;', command)
        for name, folder, size in (("Obce", "Sent", 10), (ACCOUNT, "Inbox", 10),
                                   (ACCOUNT, "Sent", 101), (ACCOUNT, "Sent", None),
                                   (ACCOUNT, "Trash", 10), (ACCOUNT, "Sent", True)):
            with self.assertRaises(ValueError):
                export_command(exe, name, folder, dest, report_sent=True, latest=size)

    def test_daily_boundaries_no_sent_or_body(self):
        self.folders["Inbox"] = [
            mail(1, hours=24), mail(2, hours=25), mail(3, hours=-1), mail(4, hours=None),
            mail(5, "Alert bezpieczeństwa", contact="noreply@example.invalid"),
            mail(6, "Kod logowania 789456"), mail(7, "Newsy", extra={"List-ID": "news"}),
            mail(8, "Rabat", extra={"List-Unsubscribe": "<https://hidden.invalid>"}),
            mail(9, "Cześć"), mail(10, "Cześć jeszcze raz", hours=1)]
        result = self.report(mode="daily", limit=1)
        daily = result["last_24_hours"]
        self.assertEqual(self.visits, [("Inbox", 500)])
        self.assertNotIn("replies", result)
        self.assertEqual(daily["total"], 7)
        self.assertEqual(daily["counts"], dict(security=1, dates=1, correspondence=2,
                                               notifications=1, newsletters=1, ads=1))
        self.assertEqual(len(daily["messages"]["correspondence"]), 1)
        self.assertIn(":-1:", daily["messages"]["correspondence"][0]["message_ref"])
        self.assertIn("+01:00", result["as_of"])
        self.assertTrue(result["warnings"])
        for field in ("BODY_PRIVATE_MARKER", "hidden.invalid", "789456"):
            self.assertNotIn(field, str(result))

    def test_replies_both_directions_even_after_subject_change(self):
        self.folders["Inbox"] = [mail(1, hours=26), mail(4, "OK", references=[17, 3])]
        self.folders["Sent"] = [mail(2, "Inny temat", sent=True, parent=1, hours=24),
                                mail(3, sent=True, hours=90)]
        result = self.report()
        self.assertEqual(self.visits, [("Inbox", 500), ("Sent", 100)])
        self.assertEqual(result["last_24_hours"]["total"], 1)
        self.assertEqual(result["replies"]["needs_reply_count"], 0)
        self.assertEqual(result["replies"]["waiting_count"], 0)

    def test_same_subject_is_not_a_match_and_wait_threshold(self):
        self.folders["Inbox"] = [mail(1), mail(2, contact="no-reply@example.invalid"),
                                 mail(3, extra={"List-ID": "abc"}), mail(4, "Faktura")]
        self.folders["Sent"] = [mail(5, sent=True, hours=48), mail(6, sent=True, hours=47),
                                mail(7, sent=True, hours=350), mail(8, "Re: Pytanie", sent=True, hours=90)]
        result = self.report(mode="replies")
        self.assertNotIn("last_24_hours", result)
        report = result["replies"]
        self.assertEqual(report["needs_reply_count"], 1)
        self.assertEqual(report["waiting_count"], 1)
        self.assertEqual(report["waiting"][0]["age_days"], 2)
        self.assertEqual(report["waiting"][0]["recipient"], OTHER)
        self.assertNotIn("message_ref", report["waiting"][0])

    def test_auto_reply_unrelated_sender_and_older_message_do_not_resolve(self):
        self.folders["Sent"] = [mail(1, sent=True, hours=80)]
        self.folders["Inbox"] = [mail(2, "OK", parent=1, extra={"Auto-Submitted": "auto-replied"}),
                                 mail(3, "OK", parent=1, contact="x@example.invalid"),
                                 mail(4, "OK", parent=1, hours=81)]
        self.assertEqual(self.report()["replies"]["waiting_count"], 1)

    def test_duplicate_ids_not_used_for_matching(self):
        self.folders["Sent"] = [mail(1, sent=True, hours=80), mail(1, sent=True, hours=84)]
        self.folders["Inbox"] = [mail(2, "OK", parent=1)]
        result = self.report()["replies"]
        self.assertEqual(result["waiting_count"], 2)
        self.assertFalse(result["waiting"][0]["thread_id_available"])

    def test_address_change_with_followup_is_not_still_waiting(self):
        alt = "sekretariat@dept.example.invalid"
        self.folders["Sent"] = [
            mail(1, "Udział w badaniu", sent=True, hours=96),
            mail(3, "Re: Odp.: Udział w badaniu", sent=True, parent=2, contact=alt, hours=52)]
        self.folders["Inbox"] = [mail(2, "Odp.: Udział w badaniu", parent=1, contact=alt, hours=80)]
        report = self.report()["replies"]
        self.assertEqual((report["waiting_count"], report["needs_reply_count"],
                          report["alternate_reply_count"]), (0, 0, 0))

    def test_unconfirmed_alias_needs_verification_and_cannot_close_thread(self):
        self.folders["Sent"] = [mail(1, "Spotkanie", sent=True, hours=100)]
        self.folders["Inbox"] = [mail(2, "Re: Spotkanie", parent=1, contact="alt@dept.invalid")]
        report = self.report()["replies"]
        self.assertFalse(report["waiting"])
        self.assertFalse(report["needs_reply"])
        self.assertEqual(report["alternate_reply_count"], 1)
        candidate = report["alternate_replies"][0]
        self.assertEqual(candidate["recipient"], OTHER)
        self.assertEqual(candidate["reply"]["sender"], "alt@dept.invalid")
        for kwargs in ({"parent": None}, {"parent": 1, "extra": {"Auto-Submitted": "auto-replied"}},
                       {"parent": 1, "hours": 110}):
            self.folders["Inbox"] = [mail(2, "Re: Spotkanie", contact="alt@dept.invalid", **kwargs)]
            report = self.report()["replies"]
            self.assertEqual(report["waiting_count"], 1)
            self.assertFalse(report["alternate_replies"])

    def test_newsletter_forward_and_login_details_are_not_tasks(self):
        self.folders["Inbox"] = [
            mail(1, "Pd: Materiały informacyjne"), mail(2, "Pd: Czy możesz sprawdzić?"),
            mail(3, "Co dziś w serwisie?", contact="newsletter@social.example.invalid"),
            mail(4, "Niskie ceny, zanim czas minie", contact="shop@mail.aliexpress.com")]
        self.folders["Sent"] = [mail(5, "Dane do logowania do serwera", sent=True, hours=96)]
        result = self.report()
        self.assertEqual(result["last_24_hours"]["counts"]["ads"], 1)
        self.assertEqual(result["last_24_hours"]["counts"]["newsletters"], 1)
        self.assertEqual(result["replies"]["needs_reply_count"], 1)
        self.assertEqual(result["replies"]["needs_reply"][0]["subject"], "Pd: Czy możesz sprawdzić?")
        self.assertFalse(result["replies"]["waiting"])

    def test_missing_or_fallback_sent_suppresses_reply_claims(self):
        self.folders["Inbox"] = [mail(1), mail(2)]
        for exported in ([], self.folders["Inbox"], [mail(1), mail(2), mail(3)]):
            self.folders["Sent"] = exported
            result = self.report()
            self.assertEqual(result["replies"], {"status": "unavailable"})
            self.assertTrue(result["warnings"])
            self.assertEqual(result["last_24_hours"]["total"], len(self.folders["Inbox"]))

    def test_invalid_args_before_export(self):
        for kw in (dict(mode="all"), dict(days=0), dict(days=32), dict(wait_days=-1),
                   dict(limit=True), dict(limit=31)):
            with self.assertRaises(ValueError):
                self.report(**kw)
        self.assertFalse(self.visits)


class ReportTool(Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_mcp_scope_and_preview_preserved(self):
        self.folders["Inbox"] = [mail(1, "Rabat", now=datetime.now(timezone.utc),
                                      extra={"List-ID": "news"})]
        server = make_server([], "thebat-inbox", default_account=ACCOUNT, other_accounts=("Test",))
        tools = {t.name: t for t in await server.list_tools()}
        self.assertTrue(tools["mail_briefing"].annotations.readOnlyHint)
        self.assertNotIn("account", tools["mail_briefing"].inputSchema["properties"])
        self.assertFalse(self.visits)
        from briefing import parse_letter
        block = self.folders["Inbox"][0].split(b"\n", 1)[1].split(b"\n\n", 1)[0]
        rows = [parse_letter(block, -1).header]
        with patch("server.read_inbox", return_value=rows), patch(
                "ad_review.read_inbox", return_value=rows), patch("ad_review.Bridge") as bridge:
            _, preview = await server.call_tool("search_messages", {"ads_only": True, "limit": 1})
            _, report = await server.call_tool("mail_briefing", {"mode": "daily"})
            self.assertEqual(report["last_24_hours"]["counts"]["ads"], 1)
            bridge.return_value.locate.return_value = [1]
            _, check = await server.call_tool("check_trash_bridge", {"preview_id": preview["preview_id"]})
            self.assertEqual(check["matched"], 1)
        with self.assertRaises(ToolError):
            await server.call_tool("mail_briefing", {"days": 0})
        for other in (make_server([], "demo"), make_server([], "thebat-inbox", default_account="Test")):
            self.assertNotIn("mail_briefing", [t.name for t in await other.list_tools()])
