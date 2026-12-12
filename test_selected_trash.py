import unittest
from unittest.mock import patch

from ad_review import Review
from cleanup import ACCOUNT
from search import message_ref, parse_header
from server import make_server
from trash_bridge import CHECK, MOVE, TransferTimeout


class SelectedTrashTests(unittest.TestCase):
    def setUp(self):
        self.review = Review(ACCOUNT)
        self.addCleanup(self.review.store.db.close)
        self.digests = [parse_header(
            f"From: nas@example.invalid\nSubject: App Center\nMessage-ID: <{i}@nas>\n".encode(), -i
        ).fingerprint for i in range(1, 4)]
        self.refs = [message_ref(ACCOUNT, pos, d) for pos, d in zip(("d2", -12), self.digests)]
        self.inbox = self.digests.copy()
        self.trash = []
        def mock(name):
            watcher = patch("ad_review." + name)
            self.addCleanup(watcher.stop)
            return watcher.start()
        mock("inbox_fingerprints").side_effect = lambda *args: self.inbox.copy()
        mock("trash_fingerprints").side_effect = lambda *args: self.trash.copy()
        self.bridge = mock("Bridge").return_value
        self.bridge.inbox_states.side_effect = lambda ds: [
            "unread" if d in self.inbox else "deleted" for d in ds]
        self.bridge.trash_states.side_effect = lambda ds: [
            "read" if d in self.trash else "not_found" for d in ds]
        self.bridge.locate.side_effect = lambda ds, **kw: [self.inbox.index(d) + 1 for d in ds]
        self.bridge.request.side_effect = self.request

    def request(self, op, offset, digest):
        self.assertEqual(self.inbox[offset - 1], digest)
        if op == MOVE:
            self.trash.append(self.inbox.pop(offset - 1))
        else:
            self.assertEqual(op, CHECK)
        return True

    def test_exact_choice_after_position_change_and_no_ad_learning(self):
        result = self.review.move_selected(self.refs, True)
        self.assertEqual(result["moved"], [1, 2])
        self.assertEqual(result["read_confirmed"], [1, 2])
        self.assertEqual(self.inbox, self.digests[2:])
        self.assertEqual(set(self.trash), set(self.digests[:2]))
        self.assertEqual(self.review.store.entries(result["batch_id"]), self.digests[:2])
        self.assertEqual(self.review.store.db.execute(
            "SELECT count(vote) FROM history").fetchone()[0], 0)
        before = self.bridge.request.call_count
        with self.assertRaises(ValueError):
            self.review.move_selected(self.refs, True)
        self.assertEqual(self.bridge.request.call_count, before)

    def test_reject_entire_invalid_selection(self):
        for refs, confirmed in [
                (self.refs, False), ([], True), (self.refs[:1] * 2, True),
                ([self.refs[0], message_ref("other", -2, self.digests[1])], True),
                ([self.refs[0], message_ref(ACCOUNT, -1, "0" * 64)], True)]:
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.review.move_selected(refs, confirmed)
        self.trash.append(self.digests[1])
        with self.assertRaises(ValueError):
            self.review.move_selected(self.refs, True)
        self.bridge.request.assert_not_called()

    def test_timeout_after_first_move_reports_only_verified_effect(self):
        def timeout(op, offset, digest):
            self.request(op, offset, digest)
            if op == MOVE:
                raise TransferTimeout("timeout")
            return True
        self.bridge.request.side_effect = timeout
        result = self.review.move_selected(self.refs, True)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["moved"], [2])
        self.assertEqual(result["not_attempted"], [1])
        self.assertEqual(self.trash, self.digests[1:2])


class SelectedToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_tool_is_scoped_and_calls_exact_selection(self):
        server = make_server([], "thebat-inbox", default_account=ACCOUNT)
        refs = [message_ref(ACCOUNT, 999, "a" * 64)]
        with patch.object(Review, "move_selected", return_value={"moved": [1]}) as move:
            _, result = await server.call_tool("move_messages_to_trash", {
                "message_refs": refs, "confirmed": True})
        self.assertEqual(result["moved"], [1])
        move.assert_called_once_with(refs, True)
        tool = next(t for t in await server.list_tools() if t.name == "move_messages_to_trash")
        self.assertTrue(tool.annotations.destructiveHint)
        self.assertFalse(tool.annotations.openWorldHint)
