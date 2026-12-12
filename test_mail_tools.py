from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from cleanup import ACCOUNT
from mail_inventory import Snapshot, duplicates, files, grouped, largest
from mail_safety import inspect_message
from mail_work import correspondence, dictated, tasks
from replies import Drafts
from search import read_mailbox
from server import make_server
from test_briefing import Fixture, OTHER, mail


def message(key, body="Proszę potwierdzić termin do 12.12.2026.", **kw):
    msg = BytesParser(policy=policy.SMTP).parsebytes(mail(key, **kw).split(b"\n", 1)[1])
    msg.set_content(body)
    return msg


def record(msg):
    return b"From simulated\r\n" + msg.as_bytes() + b"\r\n"


class Features(Fixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for p in (patch("mail_inventory.installed_exe", return_value="demo"),
                  patch("mail_inventory.export_file", self.inventory)):
            p.start()
            self.addCleanup(p.stop)

    @contextmanager
    def inventory(self, exe, account, folder, *, latest, inbox_only, report_sent, timeout):
        self.assertEqual(account, ACCOUNT)
        self.assertEqual((inbox_only, report_sent), (folder == "Inbox", folder == "Sent"))
        self.visits.append((folder, latest))
        path = self.path.with_name(folder + ".mbx")
        path.write_bytes(b"".join(self.folders[folder][-latest:]))
        yield path

    def refs(self):
        self.path.write_bytes(b"".join(self.folders["Inbox"]))
        return [r.result(ACCOUNT)["message_ref"] for r in read_mailbox(self.path, latest=500)]

    def test_invoice_dates_and_no_forwarded_or_inline_files(self):
        a = message(1)
        a.add_attachment(b"content", maintype="application", subtype="pdf", filename="FV_Łódź.pdf")
        a.add_attachment(b"logo", maintype="image", subtype="png", filename="x.png", disposition="inline")
        b = message(2)
        b.add_attachment(a, filename="mail.eml")
        b.add_attachment(b"doc", maintype="application", subtype="msword", filename="umowa.doc")
        self.folders["Inbox"] = [record(a), record(b)]
        data = files(20, 10, kind="invoice", name="lodz", date_from="2026-12-08", sender="anna")
        self.assertEqual(self.visits, [("Inbox", 20)])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["attachments"][0]["size_bytes"], 7)
        self.assertEqual(data["attachments"][0]["message_ref"], self.refs()[1])
        self.assertEqual([x["kind"] for x in files(2, 5)["attachments"]], ["word", "pdf"])
        self.assertEqual(files(2, 5, date_to="2026-12-07")["total"], 0)

    def test_large_headers_without_parsing_attachments(self):
        self.folders["Inbox"] = [record(message(1, "a"*5000)), mail(2)]
        with patch.object(Snapshot, "parse", side_effect=AssertionError()):
            result = largest(10, 10, 1)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["total_bytes"], len(self.folders["Inbox"][0].split(b"\n", 1)[1]))

    def test_duplicate_message_and_files_ignore_filename(self):
        a, b = message(1), message(2)
        for m, name in ((a, "one.jpg"), (b, "two.png")):
            m.add_attachment(b"bytes", maintype="image", subtype="png", filename=name)
        x = record(a)
        self.folders["Inbox"] = [x, record(b), x]
        result = duplicates(10, 5)
        self.assertEqual(result["attachments"]["groups"][0]["count"], 3)
        group = result["messages"]["groups"][0]
        self.assertEqual(group["count"], 2)
        self.assertNotIn("message_ref", group["examples"][0])
        with patch.object(Snapshot, "parse", side_effect=AssertionError()):
            self.assertEqual(duplicates(10, 5, "messages")["attachments"]["total_groups"], 0)

    def test_small_budget_warns(self):
        self.folders["Inbox"] = [mail(1)]
        with patch("mail_inventory.MAX_DECODE", 0):
            self.assertEqual(files(1, 5)["skipped"], {"budget": 1})

    def test_group_by_sender_and_kind(self):
        self.folders["Inbox"] = [mail(i, "Gazetka", extra={"List-ID": "news"}) for i in range(2)]
        self.folders["Inbox"] += [mail(3, "Faktura"), mail(4, "Alert bezpieczeństwa"),
                                  mail(5, "Rabat", extra={"List-Unsubscribe": "<https://example.invalid>"})]
        result = grouped(self.store, 100, 10)
        self.assertEqual({g["category"]:g["count"] for g in result["groups"]},
                         {"ads": 1, "newsletters": 2, "notifications": 1})
        self.assertEqual(grouped(self.store, 100, 10, "ads")["grouped_messages"], 1)

    def test_tasks_selected_only_no_quotes_or_secrets(self):
        a = message(1, "Wyślę raport jutro. Proszę odpisać do 12.12.2026. Podaj kod SMS 123456.\n"
                    "> Proszę przesłać STARĄ UMOWĘ.")
        self.folders["Inbox"] = [record(a), record(message(2, "Podpisz NIEZAZNACZONE."))]
        result = tasks([self.refs()[1]])
        self.assertEqual(self.visits, [("Inbox", 2)])
        self.assertEqual([p["owner"] for p in result["items"]], ["recipient", "sender"])
        self.assertEqual(result["items"][0]["dates"][0]["date"], "2026-12-12")
        for token in ("123456", "STARĄ", "NIEZAZNACZONE"):
            self.assertNotIn(token, str(result))

    def test_tasks_reject_invalid_refs_before_export(self):
        self.folders["Inbox"] = [mail(1)]
        for refs in ([], ["bad"], self.refs()*2, ["a"]*26):
            with self.assertRaises(ValueError):
                tasks(refs)
        self.assertFalse(self.visits)
        old = self.refs()
        self.folders["Inbox"] = [mail(2)]
        self.assertEqual(tasks(old)["unavailable"], [1])

    def test_summary_only_exact_contact_in_order(self):
        a = message(1, "Ustaliliśmy termin spotkania.", hours=10)
        b = message(2, "Potwierdzam obecność.", sent=True, hours=5)
        c = message(3, "POMIŃ.", sent=True, contact=OTHER+", two@example.invalid")
        self.folders["Inbox"] = [record(a), record(message(4, "POMIŃ.", contact="bob@example.invalid"))]
        self.folders["Sent"] = [record(b), record(c)]
        data = correspondence(OTHER.upper())
        self.assertEqual(self.visits, [("Inbox", 100), ("Sent", 100)])
        self.assertEqual([p["direction"] for p in data["timeline"]], ["incoming", "outgoing"])
        self.assertIn("Ustaliliśmy", str(data))
        self.assertIn("Potwierdzam", str(data))
        self.assertNotIn("POMIŃ", str(data))
        self.assertNotIn("message_ref", data["timeline"][1]["source"])

    def test_summary_rejects_fallback_and_invalid_contact(self):
        with self.assertRaises(ValueError):
            correspondence("anna")
        self.assertFalse(self.visits)
        self.folders["Sent"] = self.folders["Inbox"] = [mail(1)]
        self.assertTrue(correspondence(OTHER)["warnings"])
        self.visits.clear()
        self.assertEqual(correspondence(OTHER, include_sent=False)["scanned_sent"], 0)
        self.assertEqual(self.visits, [("Inbox", 100)])

    def test_morning_follow_up_three_days_no_scheduler(self):
        self.folders["Inbox"] = [mail(1, "Alert bezpieczeństwa"), mail(2, parent=8)]
        self.folders["Sent"] = [mail(7, "Pytanie", sent=True, hours=71),
                                mail(8, "Pytanie", sent=True, hours=96),
                                mail(9, "Re: Czy wiesz?", sent=True, parent=3, hours=72)]
        data = self.report(mode="morning")
        self.assertEqual(data["priorities"]["follow_up"], 1)
        self.assertEqual(data["priorities"]["security"], 1)
        self.assertFalse(data["priorities"]["scheduled"])
        self.assertEqual(data["replies"]["waiting"][0]["follow_up_since"], data["as_of"])

    def test_morning_no_certainty_if_sent_unavailable(self):
        self.folders["Inbox"] = [mail(1)]
        self.assertIsNone(self.report(mode="morning")["priorities"]["follow_up"])


class SingleMail(unittest.TestCase):
    def test_suspicious_link_without_disclosing_its_target(self):
        msg = message(1, "Pilne! Podaj hasło.", extra={"Reply-To":"bad@other.invalid"})
        msg.add_alternative('<a href="https://192.0.2.1/?x=HIDDEN">https://bank.invalid</a>', subtype="html")
        msg.add_attachment(b"dummy", maintype="application", subtype="octet-stream", filename="a.pdf.exe")
        with patch("mail_safety.load_message", return_value=msg), patch(
                "socket.getaddrinfo", side_effect=AssertionError()):
            result = inspect_message("demo")
        self.assertEqual(result["assessment"], "high")
        self.assertTrue({"reply_domain", "file", "different_link", "ip", "secrets", "hurry"}
                        <= {s["code"] for s in result["signals"]})
        self.assertNotIn("HIDDEN", str(result))

    def test_no_signals_is_not_a_guarantee(self):
        with patch("mail_safety.load_message", return_value=message(1)):
            result = inspect_message("demo")
        self.assertEqual(result["assessment"], "no_signals")
        self.assertIn("nie gwarantuje", result["note"])

    def test_dictated_preview_does_not_dispatch(self):
        with patch("replies.load_message", return_value=message(1)), patch("replies._dispatch") as send:
            data = dictated(Drafts(), "demo", "Dziękuję za informację", "formal", "Szanowna Pani,", "Jan")
            self.assertEqual(data["status"], "preview")
            self.assertEqual(data["body"], "Szanowna Pani,\n\nDziękuję za informację.\n\nZ wyrazami szacunku\nJan")
            self.assertEqual(data["recipient"], OTHER)
            with self.assertRaises(ValueError):
                dictated(Drafts(), "demo", "Tak", signature="Jan\nInny")
            send.assert_not_called()


class Tools(unittest.IsolatedAsyncioTestCase):
    async def test_only_default_account_and_bounded_tools(self):
        names = {"list_attachments", "find_large_messages", "find_duplicates", "group_inbox",
                 "check_message_safety", "summarize_correspondence", "list_mail_tasks", "prepare_dictated_reply"}
        for name in ("Inne", ACCOUNT):
            server = make_server([], "thebat-inbox", default_account=name)
            tools = {t.name:t for t in await server.list_tools()}
            self.assertEqual(names & tools.keys(), names if name == ACCOUNT else set())
        for name in names:
            self.assertNotIn("account", tools[name].inputSchema["properties"])
            self.assertEqual(tools[name].annotations.readOnlyHint, name != "prepare_dictated_reply")
        with patch("mail_inventory.installed_exe") as exe:
            for name, params in [("list_attachments", {"scan":501}), ("find_duplicates", {"scan":True}),
                                 ("group_inbox", {"limit":0}), ("list_mail_tasks", {"message_refs":[]}),
                                 ("summarize_correspondence", {"contact":OTHER, "include_sent":"yes"})]:
                with self.assertRaises(ToolError):
                    await server.call_tool(name, params)
            exe.assert_not_called()
