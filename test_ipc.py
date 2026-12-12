"""Test procesu ze sztuczną skrzynką, bez uruchamiania programu pocztowego."""
import hashlib
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from server import make_server
from search import Header, fingerprint
from trash_bridge import Bridge, BUILD, CHECK

HOST = BUILD / "test_bridge.exe"


@unittest.skipUnless(HOST.exists(), "Wymaga lokalnego build_bridge.py")
class TestIPC(unittest.IsolatedAsyncioTestCase):
    async def test_signed_mock_move_from_mcp(self):
        with subprocess.Popen([str(HOST), "--ipc"], stdout=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), b"ready")
                with HOST.open("rb") as f:
                    checksum = hashlib.file_digest(f, "sha256").hexdigest()
                bridge = Bridge.__new__(Bridge)
                bridge._connect(HOST, checksum, "MailTrash.Mock.2")
                with self.assertRaises(RuntimeError):
                    bridge.request(CHECK, 1, "0"*64)
                row = Header("Kupon", "newsletter@example.invalid", None, -1,
                    fingerprint(b"From: newsletter@example.invalid\r\nTo: a@b.invalid\r\nSubject: Kupon\r\n"
                                b"Message-ID: <1@x>\r\n"), "Oferta")
                srv = make_server([], "thebat-inbox", default_account="Konto Demo")
                self.assertEqual(bridge.locate([row.fingerprint]), [1539])
                with self.assertRaises(ValueError):
                    bridge.locate(["0"*64])
                with self.assertRaises(ValueError):
                    bridge.locate([fingerprint(b"From: xewsletter@example.invalid\nTo: a@b.invalid\nSubject: Kupon\nMessage-ID: <1@x>")])
                tools = {t.name: t for t in await srv.list_tools()}
                self.assertTrue(tools["move_ads_to_trash"].annotations.destructiveHint)
                self.assertTrue(tools["check_trash_bridge"].annotations.readOnlyHint)
                with patch("ad_review.Bridge", return_value=bridge), patch(
                        "server.read_inbox", return_value=[row]), patch(
                        "ad_review.read_inbox", side_effect=[[row], [row]]), patch(
                        "ad_review.inbox_fingerprints", side_effect=[[], [], [row.fingerprint]]), patch(
                        "ad_review.read_trash", return_value=[row]), patch(
                        "ad_review.trash_fingerprints", side_effect=[[], [row.fingerprint], [row.fingerprint],
                                                                   [row.fingerprint], []]):
                    _, preview = await srv.call_tool("search_messages", {"ads_only": True, "limit": 1})
                    self.assertEqual(preview["messages"][0]["subject"], row.subject)
                    self.assertNotIn("Body", str(preview))
                    _, check = await srv.call_tool("check_trash_bridge", {"preview_id": preview["preview_id"]})
                    self.assertEqual((check["matched"], check["moved"]), (1, 0))
                    _, result = await srv.call_tool("move_ads_to_trash", {
                        "preview_id": preview["preview_id"], "numbers": [1], "confirmed": True})
                    self.assertEqual(result["moved"], [1])
                    self.assertEqual(result["read_confirmed"], [1])
                    self.assertEqual(result["read_unconfirmed"], [])
                    _, status = await srv.call_tool("check_trash_bridge", {
                        "message_refs": [preview["messages"][0]["message_ref"]]})
                    self.assertEqual(status["results"], [{"number": 1, "state": "read", "inbox_state": "deleted"}])
                    self.assertEqual(bridge.trash_states(["0"*64]), ["not_found"])
                    self.assertEqual(status["moved"], 0)
                    self.assertEqual(result["count"], 1)
                    self.assertTrue(tools["restore_ads_from_trash"].annotations.destructiveHint)
                    _, undo = await srv.call_tool("preview_ad_restore", {})
                    self.assertEqual(undo["batch_id"], result["batch_id"])
                    self.assertEqual(undo["messages"], [row.result()])
                    _, back = await srv.call_tool("restore_ads_from_trash", {
                        "preview_id": undo["preview_id"], "numbers": [1], "confirmed": True})
                    self.assertEqual(back["restored"], [1])
                    self.assertEqual(bridge.trash_states([row.fingerprint]), ["not_found"])
                    self.assertEqual(bridge.inbox_states([row.fingerprint]), ["read"])
                    self.assertNotIn("read_confirmed", back)
                    self.assertEqual(bridge.locate([row.fingerprint]), [1])
                    with self.assertRaises(ValueError):
                        bridge.locate([row.fingerprint], trash=True)
                    _, empty = await srv.call_tool("preview_ad_restore", {})
                    self.assertEqual(empty["messages"], [])
            finally:
                if proc.poll() is None:
                    proc.terminate()
