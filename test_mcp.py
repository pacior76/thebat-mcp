import unittest
from unittest.mock import Mock, patch

from mcp import ClientSession
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError

from demo import demo_server
from search import read_mailbox
from server import DEMO, make_server


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_with_demo_only(self):
        async with stdio_client(demo_server()) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            self.assertEqual([t.name for t in tools], ["search_messages"])
            self.assertTrue(tools[0].annotations.readOnlyHint)
            self.assertEqual(set(tools[0].inputSchema["properties"]),
                             {"subject", "sender", "date_from", "date_to", "limit", "latest", "ads_only"})
            result = await client.call_tool("search_messages", {"sender": "Anna"})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["source"], "demo")
            self.assertEqual(result.structuredContent["total"], 2)
            error = await client.call_tool("search_messages", {"date_from": "2026-13-01"})
            self.assertTrue(error.isError)


class InboxIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.primary = Mock(return_value=[])
        patcher = patch("server.read_inbox", return_value=read_mailbox(DEMO))
        self.other = patcher.start()
        self.addCleanup(patcher.stop)
        self.server = make_server(self.primary, "thebat-inbox", default_account="Dom",
                                  other_accounts=("Praca", "Klub"))

    @patch("server.recent_inbox")
    @patch("server.datetime")
    async def test_exact_day_and_sender_are_combined(self, now, recent):
        from datetime import date
        now.now.return_value.date.return_value = date(2026, 12, 5)
        recent.return_value = read_mailbox(DEMO)
        _, result = await self.server.call_tool("search_messages", {
            "sender": "ANNA", "date_from": "2026-12-04", "date_to": "2026-12-04"})
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["messages"][0]["subject"], "Faktura za grudzień")
        recent.assert_called_once_with("Dom", 2)
        self.primary.assert_not_called()
        self.other.assert_not_called()

    async def test_catalog_never_opens_mail(self):
        tools = {tool.name: tool for tool in await self.server.list_tools()}
        self.assertEqual(set(tools), {"search_messages", "search_other_inbox",
                                     "read_message", "prepare_reply", "send_reply"})
        self.assertNotIn("move_ads_to_trash", tools)
        self.assertEqual({n for n,t in tools.items() if t.annotations.readOnlyHint},
                         {"search_messages", "search_other_inbox", "read_message"})
        self.assertTrue(tools["send_reply"].annotations.destructiveHint)
        self.assertTrue(tools["send_reply"].annotations.openWorldHint)
        self.assertNotIn("account", tools["search_messages"].inputSchema["properties"])
        extra = tools["search_other_inbox"].inputSchema
        self.assertEqual(extra["required"], ["account"])
        self.assertEqual(extra["properties"]["account"]["enum"], ["Praca", "Klub"])
        self.primary.assert_not_called()
        self.other.assert_not_called()

    async def test_no_fallback_on_empty_result_or_error(self):
        _, data = await self.server.call_tool("search_messages", {"sender": "Klub"})
        self.assertEqual((data["account"], data["total"]), ("Dom", 0))
        self.primary.side_effect = TimeoutError("test")
        with self.assertRaises(ToolError):
            await self.server.call_tool("search_messages", {"subject": "faktura"})
        self.other.assert_not_called()

    async def test_latest_uses_bounded_default_inbox_only(self):
        self.other.return_value = read_mailbox(DEMO, latest=2)
        _, data = await self.server.call_tool("search_messages", {"latest": True, "limit": 2})
        self.other.assert_called_once_with("Dom", latest=2)
        self.primary.assert_not_called()
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["account"], "Dom")
        self.assertTrue(data["messages"][0]["subject"].startswith("Odbiór"))
        with self.assertRaises(ToolError):
            await self.server.call_tool("search_messages", {"latest": True, "sender": "Klub"})
        self.other.assert_called_once()

    async def test_one_explicit_account_per_call(self):
        for name in ("Praca", "Klub"):
            self.other.reset_mock()
            _, data = await self.server.call_tool("search_other_inbox",
                                                  {"account": name, "subject": "faktura"})
            self.assertEqual((data["account"], data["total"]), (name, 2))
            self.other.assert_called_once_with(name)
        self.primary.assert_not_called()

    async def test_invalid_accounts_and_empty_query_do_not_export(self):
        for args in ({}, {"account": "*"}, {"account": "Dom"}, {"account": "Obce"},
                     {"account": ["Klub", "Praca"]}, {"account": "Praca", "sender": ""}):
            with self.subTest(args=args), self.assertRaises(ToolError):
                await self.server.call_tool("search_other_inbox", {"sender": "Anna", **args})
        self.primary.assert_not_called()
        self.other.assert_not_called()
