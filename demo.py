"""Prosty klient MCP do demonstracji na fikcyjnych wiadomościach."""

import asyncio
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def demo_server() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable, args=["-X", "utf8", str(Path(__file__).with_name("server.py"))],
    )


async def main() -> None:
    print("The Bat! MCP  |  DEMO  |  4 fikcyjne wiadomości")
    print("Pierwsze wyszukiwanie: faktura\n")
    async with stdio_client(demo_server()) as streams, ClientSession(*streams) as client:
        await client.initialize()
        query = {"subject": "faktura"}
        while True:
            response = await client.call_tool("search_messages", query)
            if response.isError:
                print(response.content[0].text)
            else:
                data = response.structuredContent
                print(f"Znaleziono: {data['total']}")
                for msg in data["messages"]:
                    print(f"  {msg['date'][:10]}  {msg['subject']}  |  {msg['sender']}")
            if "--once" in sys.argv:
                return
            print("\nPodaj co najmniej jeden filtr. Enter pomija pole, a puste pola kończą demo.")
            query = {}
            for key, label in (("subject", "Temat (np. Łódź)"), ("sender", "Nadawca (np. Anna)"),
                               ("date_from", "Od (RRRR-MM-DD)"), ("date_to", "Do (RRRR-MM-DD)")):
                value = input(label + ": ").strip()
                if value:
                    query[key] = value
            if not query:
                return


if __name__ == "__main__":
    asyncio.run(main())
