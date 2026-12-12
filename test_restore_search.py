"""Cofanie wybranych maili z różnych przeniesień na sztucznych folderach."""
from dataclasses import replace
from datetime import datetime
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from ad_review import Review
from cleanup import ACCOUNT, Cleanup
from search import WARSAW, Header
from server import make_server
from trash_bridge import CHECK_TRASH, RESTORE, TransferTimeout


def mail(number, subject="Płatność", sender="Łukasz <l@example.invalid>"):
    return Header(subject, sender, datetime(2026, 12, number, 10, tzinfo=WARSAW),
                  -number, f"{number:064x}")


class RestoreSearch(unittest.TestCase):
    def setUp(self):
        self.review = Review(ACCOUNT)
        self.history = self.review.store
        self.addCleanup(self.history.db.close)
        self.a, self.b = "a"*32, "b"*32
        self.one, self.two = mail(1), mail(2, "Zaproszenie")
        self.three, self.four = mail(3), mail(4, sender="Inny <i@example.invalid>")
        with self.history.writing():
            self.history.record(self.a, 1, self.one)
            self.history.record(self.a, 2, self.two)
            self.history.record(self.b, 1, self.three, learn_ad=False)
            self.history.record(self.b, 2, self.four, learn_ad=False)
        self.trash = [mail(5, "Prywatna wiadomość"), self.four, self.three, self.two, self.one]
        self.inbox = []

        def mock(name):
            p = patch("ad_review." + name)
            self.addCleanup(p.stop)
            return p.start()

        self.export = mock("read_trash")
        self.export.return_value = self.trash
        mock("trash_fingerprints").side_effect = lambda *_: [m.fingerprint for m in self.trash]
        mock("inbox_fingerprints").side_effect = lambda *_: [m.fingerprint for m in self.inbox]
        self.bridge = mock("Bridge").return_value
        self.bridge.inbox_states.side_effect = lambda keys: ["deleted"] * len(keys)
        self.bridge.trash_states.side_effect = lambda keys: ["not_found"] * len(keys)
        self.bridge.locate.side_effect = self.locate
        self.bridge.request.side_effect = self.request

    def locate(self, digests, *, trash):
        self.assertTrue(trash)
        return [[m.fingerprint for m in self.trash].index(d)+1 for d in digests]

    def request(self, mode, offset, digest):
        self.assertEqual(self.trash[offset-1].fingerprint, digest)
        if mode == RESTORE:
            self.inbox.append(self.trash.pop(offset-1))
        else:
            self.assertEqual(mode, CHECK_TRASH)
        return True

    def test_filters_cross_batches_no_untracked_mail(self):
        p = self.review.preview_restore(sender="LUKASZ", subject="platnosc",
                                        date_from="2026-12-01", date_to="2026-12-03")
        self.assertEqual(p["messages"], [self.three.result(), self.one.result()])
        self.assertEqual((p["scanned"], p["matched_batches"], p["unavailable"]), (5, 2, 0))
        self.assertIsNone(p["batch_id"])
        self.assertNotIn("Prywatna", str(p))
        self.export.assert_called_once_with()
        self.bridge.request.assert_not_called()

    def test_restore_selected_numbers_in_original_batches_once(self):
        p = self.review.preview_restore(all_batches=True)
        self.assertEqual(p["messages"], [m.result() for m in self.trash[1:]])
        with self.assertRaises(ValueError):
            self.review.restore(p["preview_id"], [2, 4], False)
        result = self.review.restore(p["preview_id"], [2, 4], True)
        self.assertEqual(result["restored"], [2, 4])
        self.assertEqual(self.inbox, [self.one, self.three])
        self.assertEqual(self.history.entries(self.a), [self.two.fingerprint])
        self.assertEqual(self.history.entries(self.b), [self.four.fingerprint])
        self.assertEqual(self.trash, [mail(5, "Prywatna wiadomość"), self.four, self.two])
        with self.assertRaises(ValueError):
            self.review.restore(p["preview_id"], [1], True)

    def test_single_batch_and_default_keep_their_order(self):
        latest = self.review.preview_restore()
        self.assertEqual(latest["messages"], [self.three.result(), self.four.result()])
        old = self.review.preview_restore(self.a, subject="płatność")
        self.assertEqual(old["messages"], [self.one.result()])
        self.assertEqual(old["batch_id"], self.a)
        with self.assertRaises(ValueError):
            self.review.restore(latest["preview_id"], [1], True)

    def test_empty_search_invalidates_previous_preview(self):
        old = self.review.preview_restore(all_batches=True)
        p = self.review.preview_restore(subject="Prywatna")
        self.assertIsNone(p["preview_id"])
        self.assertEqual(p["messages"], [])
        with self.assertRaises(ValueError):
            self.review.restore(old["preview_id"], [1], True)
        self.bridge.request.assert_not_called()

    def test_bad_filter_never_exports(self):
        for args in (dict(sender=" "), dict(subject="   "), dict(date_from="2026-02-29"),
                     dict(date_from="2026-12-03", date_to="2026-12-01"),
                     dict(batch_id=self.a, all_batches=True), dict(all_batches="false")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.review.preview_restore(**args)
        self.export.assert_not_called()

    def test_duplicate_restored_and_undated(self):
        self.trash.append(self.one)
        self.trash[2] = replace(self.three, sent=None)
        self.history.restored(self.b, self.four.fingerprint)
        p = self.review.preview_restore(subject="platnosc", date_to="2026-12-11")
        self.assertEqual(p["unavailable"], 1)
        self.assertFalse(p["messages"])
        self.assertIsNone(p["preview_id"])

    def test_history_reassignment_after_preview_aborts_entire_selection(self):
        p = self.review.preview_restore(sender="lukasz", subject="platnosc")
        self.history.record("c"*32, 1, self.one)
        with self.assertRaisesRegex(ValueError, "Historia"):
            self.review.restore(p["preview_id"], [1, 2], True)
        self.bridge.request.assert_not_called()

    def test_native_inbox_still_active_prevents_duplicate(self):
        p = self.review.preview_restore(subject="Zaproszenie")
        self.bridge.inbox_states.side_effect = lambda _: ["read"]
        with self.assertRaisesRegex(ValueError, "Odebrane"):
            self.review.restore(p["preview_id"], [1], True)
        self.bridge.request.assert_not_called()

    def test_contradictory_trash_state_keeps_history(self):
        p = self.review.preview_restore(subject="Zaproszenie")
        self.bridge.trash_states.side_effect = lambda _: ["unread"]
        result = self.review.restore(p["preview_id"], [1], True)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["restored"], [])
        self.assertIn(self.two.fingerprint, self.history.entries(self.a))

    def test_timeout_only_updates_history_for_confirmed_mail(self):
        def timeout(*args):
            self.request(*args)
            if args[0] == RESTORE:
                raise TransferTimeout("timeout")
            return True
        self.bridge.request.side_effect = timeout
        p = self.review.preview_restore(sender="lukasz", subject="platnosc")
        result = self.review.restore(p["preview_id"], [1, 2], True)
        self.assertEqual((result["restored"], result["not_attempted"]), ([2], [1]))
        self.assertFalse(result["retry"])
        self.assertEqual(self.history.entries(self.a), [self.two.fingerprint])
        self.assertIn(self.three.fingerprint, self.history.entries(self.b))

    def test_lookup_not_limited_to_twenty_batch_summaries(self):
        for i in range(28):
            self.history.record(f"{i+1:032x}", 1, replace(self.two, fingerprint=f"{100+i:064x}"))
        p = self.review.preview_restore(subject="zaproszenie")
        self.assertEqual(len(p["batches"]), 20)
        self.assertEqual(p["messages"], [self.two.result()])


class RestoreSearchTool(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_contract_includes_read_only_search_and_strict_validation(self):
        store = Cleanup()
        self.addCleanup(store.db.close)
        store.record("a"*32, 1, mail(1))
        with patch("ad_review.Cleanup", return_value=store):
            server = make_server([], "thebat-inbox", default_account=ACCOUNT)
        tool = next(t for t in await server.list_tools() if t.name == "preview_ad_restore")
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertNotIn("account", tool.inputSchema["properties"])
        with patch("ad_review.read_trash", return_value=[mail(1)]) as export:
            for args in ({"date_from": "bad"}, {"all_batches": "yes"}, {"sender": "x"*255}):
                with self.assertRaises(ToolError):
                    await server.call_tool("preview_ad_restore", args)
            export.assert_not_called()
            _, result = await server.call_tool("preview_ad_restore", {"sender": "lukasz"})
            self.assertEqual(result["messages"], [mail(1).result()])
