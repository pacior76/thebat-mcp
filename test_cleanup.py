import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ad_review import Review
from cleanup import ACCOUNT
from search import parse_header
from server import make_server
from trash_bridge import CHECK, CHECK_TRASH, RESTORE, MOVE, UnconfirmedMove


def mail(i, subject="Kupon", extra="List-ID: <shop.invalid>", sender="sale@news.shop.invalid"):
    return parse_header((f"From: Shop <{sender}>\r\nSubject: {subject}\r\n"
                         f"Message-ID: <{i}@shop.invalid>\r\n{extra}\r\n").encode(), -i)


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.review = Review(ACCOUNT)
        self.store = self.review.store
        self.rows = [mail(i) for i in range(1, 11)]
        hashes = patch("ad_review.inbox_fingerprints", return_value=[r.fingerprint for r in self.rows])
        self.hashes = hashes.start()
        self.addCleanup(hashes.stop)
        self.batch = "a"*32
        self.addCleanup(self.store.db.close)

    def record(self, n=2):
        with self.store.writing():
            for i, row in enumerate(self.rows[:n], 1):
                self.store.record(self.batch, i, row)

    def test_learn_only_from_two_distinct_verified_moves(self):
        weak = mail(11, "Nowa kolekcja")
        self.record(1)
        self.record(1)
        self.assertFalse(self.review.preview([weak])[1])
        self.record(2)
        found = self.review.preview([weak, mail(12, "Nowa kolekcja", sender="other@shop.invalid"),
                                     mail(13, "Faktura i rabat"), mail(14, "Alert logowania"),
                                     mail(15, "Kupon", "References: <abc@b.invalid>"),
                                     mail(16, "Pytanie", ""), mail(17, "Re: Kupon")])[1]
        self.assertEqual(len(found), 1)
        self.assertIn("Znany nadawca", found[0]["reason"])
        self.store.set_rule("sale@news.shop.invalid", "forget", True)
        self.assertFalse(self.review.preview([weak])[1])
        self.assertEqual(len(self.store.entries(self.batch)), 2)

    def test_domain_protection_and_ambiguous_headers(self):
        self.store.set_rule("SALE@news.shop.invalid", "suggest", True)
        self.assertEqual(len(self.review.preview([mail(20, "Kolekcja")])[1]), 1)
        self.store.set_rule("@SHOP.invalid", "protect", True)
        self.assertFalse(self.review.preview(self.rows + [mail(11, "Kolekcja")])[1])
        self.assertEqual(len(self.review.preview([mail(12, sender="sale@myshop.invalid")])[1]), 1)
        self.store.set_rule("@shop.invalid", "forget", True)
        self.assertFalse(self.review.preview([mail(13, extra="From: fake@shop.invalid\nList-ID: a")])[1])
        for rule, action, confirm in [("@shop.invalid", "suggest", True),
                                      ("Joe <joe@a.invalid>", "protect", True),
                                      ("*@example.invalid", "protect", False),
                                      ("@invalid", "protect", True)]:
            with self.assertRaises(ValueError):
                self.store.set_rule(rule, action, confirm)

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints", return_value=[])
    def test_new_protection_blocks_old_selection(self, trash, inbox, bridge):
        token, _ = self.review.preview(self.rows)
        self.store.set_rule("sale@news.shop.invalid", "protect", True)
        inbox.return_value = self.rows
        bridge.return_value.locate.return_value = [1]
        with self.assertRaises(ValueError):
            self.review.move(token, [1], True)
        bridge.return_value.request.assert_not_called()

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints")
    def test_ten_moves_four_exports_plus_initial_preview(self, trash, inbox, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]*10
        token, _ = self.review.preview(self.rows)
        bridge.return_value.locate.return_value = list(range(1, 11))
        inbox.return_value = self.rows
        self.hashes.return_value = []
        trash.side_effect = [[], [row.fingerprint for row in self.rows]]
        result = self.review.move(token, list(range(1, 11)), True)
        self.assertEqual((result["count"], inbox.call_count, self.hashes.call_count,
                          trash.call_count), (10, 1, 1, 2))
        self.assertEqual(self.store.entries(result["batch_id"]), [r.fingerprint for r in self.rows])
        self.assertEqual(bridge.return_value.request.call_count, 20)

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints")
    def test_partial_verification_no_learning_from_unconfirmed(self, trash, inbox, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]
        token, _ = self.review.preview(self.rows)
        bridge.return_value.locate.return_value = [1, 2, 3]
        inbox.return_value = self.rows
        self.hashes.return_value = [r.fingerprint for r in self.rows[:2]]
        trash.side_effect = [[], [self.rows[2].fingerprint]]
        result = self.review.move(token, [1, 2, 3], True)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["moved"], [3])
        self.assertEqual(set(result["unresolved"]), {1, 2})
        self.assertFalse(self.review.preview([mail(11, "Nowa kolekcja")])[1])
        self.assertEqual(self.store.entries(result["batch_id"]), [self.rows[2].fingerprint])

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints")
    def test_timeout_and_unverified_earlier_item_both_reported(self, trash, inbox, bridge):
        token, _ = self.review.preview(self.rows)
        bridge.return_value.locate.return_value = [1, 2, 3]
        bridge.return_value.request.side_effect = [None]*4 + [RuntimeError("timeout")]
        inbox.return_value, trash.return_value = self.rows, []
        result = self.review.move(token, [1, 2, 3], True)
        self.assertEqual(result["unresolved"], [3, 2])
        self.assertFalse(result["moved"])
        self.assertFalse(result["retry"])
        self.assertEqual(bridge.return_value.request.call_count, 5)

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints")
    def test_uncertain_stops_before_next_mail(self, trash, inbox, bridge):
        token, _ = self.review.preview(self.rows)
        bridge.return_value.locate.return_value = [1, 2, 3]
        bridge.return_value.request.side_effect = [None]*3 + [UnconfirmedMove()]
        inbox.return_value, trash.return_value = self.rows, []
        result = self.review.move(token, [1, 2, 3], True)
        self.assertFalse(result["retry"])
        self.assertEqual(bridge.return_value.request.call_args.args[0], MOVE)
        self.assertEqual(bridge.return_value.request.call_count, 4)
        self.assertEqual(self.store.batches(), [])

    @patch("ad_review.read_trash")
    def test_only_confirmed_unique_trash_entries(self, trash):
        self.assertFalse(self.review.preview_restore()["messages"])
        trash.assert_not_called()
        self.record()
        trash.return_value = self.rows + [self.rows[0]]
        p = self.review.preview_restore()
        self.assertEqual(p["messages"], [self.rows[1].result()])
        self.assertEqual(p["unavailable"], 1)
        for token, nums, confirm in [(p["preview_id"], [1], False), ("bad", [1], True),
                                     (p["preview_id"], [2], True), (p["preview_id"], [1, 1], True)]:
            with self.assertRaises(ValueError):
                self.review.restore(token, nums, confirm)
        self.review.undo_expires = 0
        with self.assertRaises(ValueError):
            self.review.restore(p["preview_id"], [1], True)

    @patch("ad_review.Bridge")
    @patch("ad_review.trash_fingerprints")
    @patch("ad_review.read_trash")
    def test_restore_one_reverses_learning_without_relisting(self, trash, hashes, bridge):
        self.record()
        trash.return_value = self.rows
        hashes.side_effect = [[r.fingerprint for r in self.rows], [r.fingerprint for r in self.rows[1:]]]
        self.hashes.side_effect = [[], [self.rows[0].fingerprint]]
        bridge.return_value.locate.return_value = [7]
        bridge.return_value.inbox_states.return_value = ["deleted"]
        bridge.return_value.trash_states.return_value = ["deleted"]
        p = self.review.preview_restore()
        result = self.review.restore(p["preview_id"], [1], True)
        self.assertEqual(result["restored"], [1])
        self.assertEqual([x.args[0] for x in bridge.return_value.request.call_args_list],
                         [CHECK_TRASH, RESTORE])
        self.assertEqual(self.store.entries(self.batch), [self.rows[1].fingerprint])
        self.assertFalse(self.review.preview([self.rows[0], mail(11, "Kolekcja")])[1])
        with self.assertRaises(ValueError):
            self.review.restore(p["preview_id"], [1], True)

    @patch("ad_review.Bridge")
    @patch("ad_review.trash_fingerprints")
    @patch("ad_review.read_trash")
    def test_restore_cannot_duplicate_inbox(self, trash, hashes, bridge):
        self.record()
        trash.return_value = self.rows
        hashes.return_value = [r.fingerprint for r in self.rows]
        p = self.review.preview_restore()
        with self.assertRaises(ValueError):
            self.review.restore(p["preview_id"], [1], True)
        bridge.return_value.request.assert_not_called()

    def test_persistent_store_contains_no_subject_or_automatic_address(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"test.sqlite"
            first = Review(ACCOUNT, path).store
            with first.writing():
                first.record(self.batch, 1, self.rows[0])
            first.set_rule("friend@a.invalid", "protect", True)
            first.db.close()
            second = Review(ACCOUNT, path).store
            self.assertEqual(second.entries(self.batch), [self.rows[0].fingerprint])
            self.assertEqual(second.rules(), {"friend@a.invalid": "protect"})
            second.db.close()
            self.assertNotIn(b"sale@news.shop.invalid", path.read_bytes())
            self.assertNotIn(b"Kupon", path.read_bytes())

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints", return_value=[])
    def test_bad_last_chunk_rejects_all_before_move(self, trash, inbox, bridge):
        inbox.return_value = [mail(i) for i in range(1, 52)]
        token, _ = self.review.preview(inbox.return_value)
        with self.assertRaises(ValueError):
            self.review.move(token, list(range(1, 52)), True)
        bridge.assert_not_called()
        for last in ([1], [], [2049]):
            token, _ = self.review.preview(inbox.return_value)
            bridge.return_value.locate.side_effect = [list(range(1, 11)), last]
            with self.assertRaises(ValueError):
                self.review.move(token, list(range(1, 12)), True)
        bridge.return_value.request.assert_not_called()
        self.assertEqual(self.store.batches(), [])

    @patch("ad_review.Bridge")
    @patch("ad_review.read_inbox")
    @patch("ad_review.trash_fingerprints", return_value=[])
    def test_last_check_at_limit_aborts_before_first_move(self, trash, inbox, bridge):
        inbox.return_value = [mail(i) for i in range(1, 51)]
        token, _ = self.review.preview(inbox.return_value)
        bridge.return_value.locate.side_effect = [list(range(i, i+10)) for i in range(1, 51, 10)]
        bridge.return_value.request.side_effect = [None]*49 + [RuntimeError("stale")]
        with self.assertRaises(RuntimeError):
            self.review.move(token, list(range(1, 51)), True)
        self.assertEqual([x.args[0] for x in bridge.return_value.request.call_args_list],
                         [CHECK]*50)
        self.assertFalse(self.store.batches())


class McpRules(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip_47_of_500_via_mcp_with_four_exports_each_way(self):
        server = make_server([], "thebat-inbox", default_account=ACCOUNT)
        selected = list(range(1, 48))
        messages = [f"From demo\nFrom: shop@example.invalid\nSubject: Kupon\nList-ID: shop\n"
                    f"Message-ID: <{i}@example.invalid>\n\nbody\n".encode() for i in range(500)]
        # Wybieramy 47 pozycji, a pozostałe 453 muszą zostać w skrzynce.
        original = list(reversed(messages[-47:]))
        folders = {"Inbox": messages.copy(), "Trash": []}
        exports = []
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"test.mbx"

            @contextmanager
            def export(exe, account, folder, *, latest, **kwargs):
                self.assertEqual(account, ACCOUNT)
                exports.append((folder, latest))
                path.write_bytes(b"".join(folders[folder][-latest:]))
                yield path

            def locate(digests, *, trash=False):
                self.assertLessEqual(len(digests), 10)
                return [positions[d] for d in digests]

            def request(op, offset, digest):
                self.assertEqual(positions[digest], offset)
                if op in (MOVE, RESTORE):
                    src, dst = ("Inbox", "Trash") if op == MOVE else ("Trash", "Inbox")
                    folders[dst].append(folders[src].pop(-offset))
                return True

            with patch("thebat_export.installed_exe", return_value="demo"), patch(
                    "thebat_export.export_file", export), patch("ad_review.Bridge") as bridge:
                bridge.return_value.locate.side_effect = locate
                bridge.return_value.inbox_states.side_effect = lambda hashes: ["deleted"]*len(hashes)
                bridge.return_value.trash_states.side_effect = lambda hashes: ["deleted"]*len(hashes)
                bridge.return_value.request.side_effect = request
                _, shown = await server.call_tool("search_messages", {"ads_only": True, "limit": 500})
                self.assertEqual(shown["scanned"], 500)
                positions = {m["message_ref"].split(":")[-1]: i
                             for i, m in enumerate(shown["messages"][:47], 1)}
                exports.clear()
                _, result = await server.call_tool("move_ads_to_trash", {
                    "preview_id": shown["preview_id"], "numbers": selected[::-1], "confirmed": True})
                self.assertEqual(result["moved"], selected)
                self.assertEqual(result["read_confirmed"], selected)
                self.assertEqual(result["read_unconfirmed"], [])
                self.assertEqual(exports, [("Trash", 57), ("Inbox", 500), ("Inbox", 500), ("Trash", 57)])
                self.assertEqual(folders["Inbox"], messages[:-47])
                self.assertEqual(folders["Trash"], original[::-1])
                self.assertEqual(bridge.return_value.locate.call_count, 5)
                _, undo = await server.call_tool("preview_ad_restore", {})
                self.assertEqual(len(undo["messages"]), 47)
                self.assertEqual(undo["batch_id"], result["batch_id"])
                exports.clear()
                _, back = await server.call_tool("restore_ads_from_trash", {
                    "preview_id": undo["preview_id"], "numbers": selected, "confirmed": True})
                self.assertEqual(back["restored"], selected)
                self.assertEqual(len(exports), 4)
                self.assertEqual(folders, {"Inbox": messages, "Trash": []})
                self.assertEqual(bridge.return_value.request.call_count, 47*4)

    async def test_rules_and_empty_history_without_reading_mail(self):
        server = make_server([], "thebat-inbox", default_account=ACCOUNT)
        with patch("ad_review.read_trash") as trash:
            await server.call_tool("set_ad_rule", dict(target="@shop.invalid", action="protect",
                                                       confirmed=True))
            _, rules = await server.call_tool("list_ad_rules", {})
            self.assertEqual(rules["rules"], {"@shop.invalid": "protect"})
            _, undo = await server.call_tool("preview_ad_restore", {})
            self.assertFalse(undo["messages"])
            trash.assert_not_called()
