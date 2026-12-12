from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from search import read_mailbox, search
from server import DEMO, main
from thebat_export import export_command, export_snapshot, resolve_exe


class SearchTests(unittest.TestCase):
    def test_updated_client_requires_verified_build_if_registry_entry_is_stale(self):
        import hashlib
        with TemporaryDirectory() as tmp:
            main = Path(tmp)
            updated = main / "12.4.2" / "64" / "TheBat64.exe"
            updated.parent.mkdir(parents=True)
            updated.write_bytes(b"test release")
            with self.assertRaises(RuntimeError):
                resolve_exe(main, "12.4.1")
            with patch.dict("thebat_export.BRIDGE_RELEASES",
                            {"12.4.2": hashlib.sha256(b"test release").hexdigest()}):
                self.assertEqual(resolve_exe(main, "12.4.1"), updated)
            self.assertEqual(resolve_exe(main, "12.4.2"), updated)
            with self.assertRaises(RuntimeError):
                resolve_exe(main, "../12.4.2")

    @classmethod
    def setUpClass(cls):
        cls.rows = read_mailbox(DEMO)

    def test_subject_newest_first(self):
        self.assertEqual(len(self.rows), 4)
        data = search(self.rows, "  FAKTURA ")
        self.assertEqual(data["total"], 2)
        self.assertEqual([m["subject"] for m in data["messages"]],
                         ["Faktura za grudzień", "Faktura za listopad"])

    def test_encoded_words(self):
        self.assertEqual(search(self.rows, "łÓdŹ", "klub tenisowy łódź")["total"], 1)

    def test_combined_filters_and_warsaw_midnight(self):
        data = search(self.rows, "faktura", "ANNA@", "2026-12-04", "2026-12-04")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["messages"][0]["date"], "2026-12-04T00:30:00+01:00")
        self.assertEqual(search(self.rows, "faktura", "sklep")["total"], 0)

    def test_limit_does_not_change_count(self):
        data = search(self.rows, sender="@example.invalid", limit=1)
        self.assertEqual(data["total"], 4)
        self.assertEqual(len(data["messages"]), 1)

    def test_no_bodies(self):
        self.assertEqual(search(self.rows, "tajny-kod-demo")["total"], 0)
        data = search(self.rows, sender="anna")
        self.assertNotIn("tajny-kod-demo", str(data))
        self.assertEqual(set(data["messages"][0]), {"subject", "sender", "date"})

    def test_invalid_queries(self):
        for query in [{}, {"sender": " "}, {"date_to": "2026-02-29"},
                      {"date_from": "20261202"}, {"subject": "a", "limit": 101},
                      {"date_from": "2026-12-09", "date_to": "2026-12-01"}]:
            with self.subTest(query=query), self.assertRaises(ValueError):
                search(self.rows, **query)

    def test_read_only_crlf_undated_and_summer_time(self):
        raw = (b"From abc\r\nSubject: Test\r\nDate: unknown\r\n\r\n>From body\r\n"
               b"From xyz\r\nSubject: Test\r\nDate: Wed, 1 Jul 2026 22:30:00 +0000\r\n\r\n")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.mbx"
            path.write_bytes(raw)
            rows = read_mailbox(path)
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[-1].sent)
        self.assertEqual(search(rows, date_from="2026-07-02")["total"], 1)

    def test_invalid_file_and_empty_mailbox(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.mbx"
            path.touch()
            self.assertEqual(read_mailbox(path), [])
            path.write_bytes(b"Subject: not mbox\n\n")
            with self.assertRaises(ValueError):
                read_mailbox(path)


class ExportTests(unittest.TestCase):
    def test_extended_inbox_limit(self):
        cmd = export_command(self.exe, "Konto Demo", "Inbox", self.output, inbox_only=True, latest=500)
        self.assertIn(';S=-500;UNIX;', cmd)
        with self.assertRaises(ValueError):
            export_command(self.exe, "Konto Demo", "Inbox", self.output, inbox_only=True, latest=501)

    def test_trash_check_is_bounded_and_account_specific(self):
        command = export_command(self.exe, "Konto Demo", "Trash", self.output, latest=20)
        self.assertIn(r'/EXPORTU="Konto Demo";F="\\Konto Demo\Trash";S=-20;UNIX;', command)
        for account, folder in (("Inne", "Trash"), ("Konto Demo", "Sent")):
            with self.assertRaises(ValueError):
                export_command(self.exe, account, folder, self.output, latest=20)

    def test_last_five_are_limited_by_thebat(self):
        command = export_command(self.exe, "Konto", "Inbox", self.output, inbox_only=True, latest=5)
        self.assertIn('/EXPORTU="Konto";S=-5;UNIX;O=', command)
        for invalid in (0, -1, 101, "5;DELETE", True):
            with self.assertRaises(ValueError):
                export_command(self.exe, "Konto", "Inbox", self.output, inbox_only=True, latest=invalid)

    exe = Path(r"C:\Program Files\The Bat!\thebat64.exe")
    output = Path(r"C:\Temp Folder\test.mbx")

    def test_live_inbox_is_bound_to_one_account(self):
        command = export_command(self.exe, "Konto 1", "Inbox", self.output, inbox_only=True)
        self.assertEqual(command, r'"C:\Program Files\The Bat!\thebat64.exe" '
                         r'/EXPORTU="Konto 1";UNIX;O="C:\Temp Folder\test.mbx"')
        with self.assertRaises(ValueError):
            export_command(self.exe, "Konto 1", "Sent", self.output, inbox_only=True)

    @patch("server.read_inbox")
    @patch("server.make_server")
    def test_live_inbox_is_lazy_and_refreshes(self, factory, inbox):
        main(["--inbox", "Konto 1"])
        provider, source = factory.call_args.args
        self.assertEqual(source, "thebat-inbox")
        with self.assertRaises(ValueError):
            search(provider, date_from="2026-14-01")
        with self.assertRaises(ValueError):
            search(provider)
        inbox.assert_not_called()
        inbox.side_effect = [read_mailbox(DEMO), []]
        self.assertEqual(search(provider, subject="faktura")["total"], 2)
        self.assertEqual(search(provider, subject="faktura")["total"], 0)
        self.assertEqual(inbox.call_count, 2)
        inbox.assert_called_with("Konto 1")

    def test_only_export(self):
        command = export_command(self.exe, "Konto 1", r"Zakupy\Łódź", self.output)
        self.assertEqual(command, r'"C:\Program Files\The Bat!\thebat64.exe" '
                         r'/EXPORTU="Konto 1";F="\\Konto 1\Zakupy\Łódź";UNIX;O="C:\Temp Folder\test.mbx"')

    def test_probe_is_bounded_before_export(self):
        command = export_command(self.exe, "Konto 1", "Inbox", self.output, probe_inbox=True)
        self.assertEqual(command, r'"C:\Program Files\The Bat!\thebat64.exe" '
                         r'/EXPORTU="Konto 1";S=1;E=1;UNIX;O="C:\Temp Folder\test.mbx"')
        with self.assertRaises(ValueError):
            export_command(self.exe, "Konto", "Inny", self.output, probe_inbox=True)

    @patch("server.export_snapshot")
    def test_probe_rejects_full_export_options(self, export):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--exe", str(self.exe), "--account", "a", "--folder", "b",
                  "--probe-inbox", "--allow-inbox-fallback"])
        export.assert_not_called()

    def test_reject_injected_commands(self):
        for item in ["", " ", "Foo;DELETE", 'a"/SEND', "a\n", "..", "foo\\", "*", "X:Y"]:
            with self.subTest(value=item), self.assertRaises(ValueError):
                export_command(self.exe, "Konto", item, self.output)

    @patch("server.export_snapshot")
    def test_no_implicit_fallback(self, export):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--exe", str(self.exe), "--account", "a", "--folder", "b"])
        export.assert_not_called()

    @patch("thebat_export.subprocess.Popen")
    def test_temp_copy_removed_after_mock_export(self, popen):
        def fake_export(command, **kwargs):
            self.assertFalse(kwargs["shell"])
            self.target = Path(command.split(';O="')[1][:-1])
            self.target.write_bytes(DEMO.read_bytes())
            return Mock(poll=Mock(return_value=0))

        popen.side_effect = fake_export
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "thebat64.exe"
            exe.touch()
            self.assertEqual(len(export_snapshot(exe, "Test", "Test", timeout=5)), 4)
        self.assertFalse(self.target.parent.exists())

    @patch("thebat_export.subprocess.Popen")
    def test_probe_refuses_multiple_messages_and_cleans_up(self, popen):
        def fake_export(command, **kwargs):
            self.target = Path(command.split(';O="')[1][:-1])
            self.target.write_bytes(DEMO.read_bytes())
            return Mock(poll=Mock(return_value=0))

        popen.side_effect = fake_export
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "thebat64.exe"
            exe.touch()
            with self.assertRaisesRegex(RuntimeError, "otrzymano 4"):
                export_snapshot(exe, "Test", "Inbox", probe_inbox=True, timeout=5)
        self.assertFalse(self.target.parent.exists())

    @patch("thebat_export.subprocess.Popen")
    def test_timeout_never_kills_client(self, popen):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "thebat64.exe"
            exe.touch()
            with self.assertRaises(TimeoutError):
                export_snapshot(exe, "Test", "Test", timeout=0)
        popen.return_value.kill.assert_not_called()
        popen.return_value.terminate.assert_not_called()
