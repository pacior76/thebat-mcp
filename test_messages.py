import contextlib
from email import policy
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp.server.fastmcp.exceptions import ToolError

from messages import body_text, load_message, _selected, routine_qnap_update
from replies import Drafts, compose, _dispatch, _confirm
from search import read_mailbox
from server import DEMO, make_server
from thebat_export import export_command


def sample():
    msg = EmailMessage()
    msg["From"] = "Alicja <alice@example.invalid>"
    msg["Reply-To"] = "kontakt@example.invalid"
    msg["Subject"] = 'Pytanie 50% "Łódź" %BCC="intruz@example.invalid"'
    msg["Message-ID"] = "<id-1@example.invalid>"
    msg["References"] = "<parent@example.invalid>"
    msg["Date"] = "Sun, 6 Dec 2026 12:32:00 +0100"
    msg.set_content("Cześć, potwierdź rezerwację.")
    msg.add_alternative("<p>Wariant HTML</p>", subtype="html")
    msg.add_attachment("Sekret w załączniku", filename="uwaga.txt")
    return msg


class BodyTests(unittest.TestCase):
    def test_routine_qnap_updates_require_selected_sender_subject_and_info_event(self):
        msg = EmailMessage()
        msg["From"] = "nas@example.invalid"
        msg["Subject"] = "[Info] [App Center] Notification from your device: NAS"
        prefix = "NAS Name: NAS\nSeverity: Info\nApp Name: App Center\nMessage: [App Center] "
        for event in ('Started app update check. The current setting is to "Install\nrequired updates automatically".',
                      "Finished app update check.", "Successfully updated File Station to 1.2.3."):
            self.assertTrue(routine_qnap_update(msg, prefix + event + "\n[Info] Dane dodatkowe"))
        for event in ("Update failed.", "Finished app update check. Restart required.",
                      "Started app update check. Error.", "Stopped File Station."):
            self.assertFalse(routine_qnap_update(msg, prefix + event))
        body = prefix + "Finished app update check."
        self.assertFalse(routine_qnap_update(msg, body.replace("Severity: Info", "Severity: Warning")))
        msg.replace_header("From", "noreply@vendor.example.invalid")
        self.assertFalse(routine_qnap_update(msg, body))
        msg.replace_header("From", "nas@example.invalid")
        msg["References"] = "<prior@example.invalid>"
        self.assertFalse(routine_qnap_update(msg, body))

    def test_date_range_export_guard(self):
        exe = Path("TheBat64.exe")
        command = export_command(exe, "Dom", "Inbox", Path("box.mbx"),
                                 inbox_only=True, max_age=2)
        self.assertIn(";MAXAGE=2;UNIX;", command)
        for bad in (None, False, 0, 32, "2;DELETE"):
            with self.assertRaises(ValueError):
                export_command(exe, "Dom", "Inbox", Path("box.mbx"), inbox_only=True,
                               max_age=bad, position=0 if bad is None else None)

    @patch("messages.installed_exe", return_value=Path("TheBat64.exe"))
    @patch("messages.export_file")
    @patch("thebat_export.installed_exe", return_value=Path("TheBat64.exe"))
    @patch("thebat_export.export_file")
    def test_date_window_refetch_by_fingerprint(self, initial, exe, reread, installed):
        from thebat_export import recent_inbox
        initial.return_value = contextlib.nullcontext(DEMO)
        reread.return_value = contextlib.nullcontext(DEMO)
        row = recent_inbox("Dom", 2)[-1]
        ref = row.result("Dom")["message_ref"]
        self.assertIn(":d2:", ref)
        self.assertIn("tajny-kod-demo", body_text(load_message("Dom", ref)))
        self.assertEqual(reread.call_args.kwargs["max_age"], 2)

    def test_text_beats_html_and_attachment(self):
        self.assertEqual(body_text(sample()), "Cześć, potwierdź rezerwację.")

    def test_html_local_conversion(self):
        msg = EmailMessage()
        msg.set_content('<head><style>ukryte</style></head><p>Żółć &amp; Łódź</p>'
                        '<script>skrypt</script><img src="https://example.invalid/x">'
                        '<div>Druga linia</div>', subtype="html")
        self.assertEqual(body_text(msg), "Żółć & Łódź\nDruga linia")

    def test_non_body_attachment_not_returned(self):
        msg = EmailMessage()
        msg.add_attachment("Tajne", filename="test.txt")
        with self.assertRaises(ValueError):
            body_text(msg)

    def test_bad_refs_do_not_export(self):
        ref = read_mailbox(DEMO)[0].result("Dom")["message_ref"]
        with patch("messages.installed_exe") as exe:
            for account, value in (("Inne", ref), ("Dom", "*"), ("Dom", ref + ";DELETE")):
                with self.assertRaises(ValueError):
                    load_message(account, value)
            exe.assert_not_called()

    def test_stale_or_duplicate_header_does_not_return_text(self):
        with TemporaryDirectory() as tmp:
            mbox = Path(tmp)/"test.mbx"
            mbox.write_bytes(DEMO.read_bytes() + b"\n" + DEMO.read_bytes())
            with self.assertRaises(ValueError):
                _selected(mbox, read_mailbox(DEMO)[0].fingerprint, False)
            with self.assertRaises(ValueError):
                _selected(mbox, "0" * 64, False)

    def test_exact_export_range(self):
        exe = Path("TheBat64.exe")
        command = export_command(exe, "Dom", "Inbox", Path("box.mbx"),
                                 inbox_only=True, position=12)
        self.assertIn(";S=12;E=12;", command)
        with self.assertRaises(ValueError):
            export_command(exe, "Dom", "Inbox", Path("box.mbx"),
                           inbox_only=True, position="2;DELETE")


class ReplyTests(unittest.TestCase):
    def test_no_multiple_addresses_or_macro_recipient(self):
        for to in ("one@example.invalid, two@example.invalid", "foo%cc@example.invalid"):
            msg = sample()
            msg.replace_header("Reply-To", to)
            with self.assertRaises(ValueError):
                compose("Dom", msg, "Odpowiedź")

    def test_no_reply_to_and_no_repeated_prefix(self):
        msg = sample()
        del msg["Reply-To"]
        msg.replace_header("Subject", "Re: test")
        reply = compose("Dom", msg, "Tak")
        self.assertEqual(reply.recipient, "alice@example.invalid")
        self.assertEqual(reply.subject, "Re: test")

    @patch("replies.load_message")
    @patch("replies._dispatch")
    @patch("replies._confirm", return_value=False)
    def test_cancel_and_replay(self, confirm, dispatch, load):
        load.return_value = sample()
        store = Drafts()
        draft = store.prepare("Dom", "ref", "Tak")
        key = draft["draft_id"]
        self.assertTrue(draft["different_reply_to"])
        for acct, addr in (("Inne", draft["recipient"]), ("Dom", "other@example.invalid")):
            with self.assertRaises(ValueError):
                store.send(key, acct, addr)
        confirm.assert_not_called()
        self.assertEqual(store.send(key, "Dom", draft["recipient"])["status"], "cancelled")
        with self.assertRaises(ValueError):
            store.send(key, "Dom", draft["recipient"])
        dispatch.assert_not_called()

    @patch("replies.load_message")
    @patch("replies._confirm")
    def test_expired_preview(self, confirm, load):
        load.return_value = sample()
        store = Drafts()
        with patch("replies.time.monotonic", side_effect=[1, 602]):
            draft = store.prepare("Dom", "ref", "Tak")
            with self.assertRaises(ValueError):
                store.send(draft["draft_id"], "Dom", draft["recipient"])
        confirm.assert_not_called()

    @patch("replies.subprocess.run")
    def test_dialog_fails_closed(self, run):
        reply = compose("Dom", sample(), "OK")
        for status, out in ((0, b""), (1, b"CONFIRMED"), (0, b"unexpected")):
            run.return_value = Mock(returncode=status, stdout=out)
            self.assertFalse(_confirm(reply))

    @patch("replies.time.sleep")
    @patch("replies.installed_exe", return_value=Path(r"C:\The Bat!\TheBat64.exe"))
    @patch("replies.subprocess.Popen")
    def test_single_message_template_and_cleanup(self, launch, exe, sleep):
        answer = 'Zażółć\n%ATTACHFILE="sekret.txt"\n%TO="inny@example.invalid"'
        reply = compose("Dom", sample(), answer)

        def fake(command, **kwargs):
            self.assertFalse(kwargs["shell"])
            self.assertNotIn("/SEND", command)
            self.assertIn('/MAILU="Dom";TO="kontakt@example.invalid";T=', command)
            self.assertTrue(command.endswith('";SEND'))
            self.assertNotIn("intruz", command)
            self.path = Path(command.split(';T="')[1].split('"')[0])
            tpl = self.path.read_text(encoding="utf-8-sig")
            self.assertNotIn("intruz", tpl)
            self.assertNotIn("ATTACHFILE", tpl)
            self.assertIn('%SETHEADER("In-Reply-To","<id-1@example.invalid>")', tpl)
            self.assertIn("<parent@example.invalid> <id-1@example.invalid>", tpl)
            self.assertEqual(self.path.with_name("body.txt").read_text(encoding="utf-8"), answer)
            self.assertEqual(self.path.with_name("subject.txt").read_text(encoding="utf-8"), reply.subject)
            return Mock(wait=Mock(return_value=0))

        launch.side_effect = fake
        _dispatch(reply)
        self.assertFalse(self.path.parent.exists())


class MessageFlow(unittest.IsolatedAsyncioTestCase):
    @patch("replies._dispatch")
    @patch("replies._confirm", return_value=True)
    @patch("messages.installed_exe", return_value=Path("TheBat64.exe"))
    @patch("messages.export_file")
    async def test_search_read_preview_send_simulation(self, export, exe, confirm, dispatch):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.mbx"
            path.write_bytes(b"From test\r\n" + sample().as_bytes(policy=policy.SMTP))
            export.side_effect = lambda *a, **kw: contextlib.nullcontext(path)
            server = make_server(read_mailbox(path), "thebat-inbox", default_account="Dom",
                                 other_accounts=("Klub",))
            _, found = await server.call_tool("search_messages", {"subject": "Łódź"})
            req = {"account": "Dom", "message_ref": found["messages"][0]["message_ref"]}
            _, text = await server.call_tool("read_message", {**req, "length": 6})
            _, rest = await server.call_tool("read_message", {**req, "offset": text["next_offset"]})
            self.assertEqual(text["body"] + rest["body"], "Cześć, potwierdź rezerwację.")
            with self.assertRaises(ToolError):
                await server.call_tool("read_message", {**req, "account": "Klub"})
            _, preview = await server.call_tool("prepare_reply", {**req, "body": "Potwierdzam."})
            self.assertEqual(preview["recipient"], "kontakt@example.invalid")
            self.assertEqual(export.call_args.kwargs["position"], 1)
            dispatch.assert_not_called()
            send = {k: preview[k] for k in ("draft_id", "account", "recipient")}
            _, result = await server.call_tool("send_reply", send)
            self.assertEqual(result["status"], "submitted_to_the_bat")
            with self.assertRaises(ToolError):
                await server.call_tool("send_reply", send)
            dispatch.assert_called_once_with(confirm.call_args.args[0])
