"""Test prawdziwego eksportu z The Bat! przez MCP. Nie wyświetla danych poczty."""

import argparse
import asyncio
from pathlib import Path
import sys
from tempfile import gettempdir
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def probe(exe: Path, account: str) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-X", "utf8", str(Path(__file__).resolve().with_name("server.py")),
              "--probe-inbox", "--exe", str(exe), "--account", account],
    )
    temp = Path(gettempdir())
    before = set(temp.glob("thebat-mcp-*"))
    try:
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            if len(tools) != 1 or tools[0].name != "search_messages" or not tools[0].annotations.readOnlyHint:
                raise RuntimeError("Nieoczekiwana lista narzędzi MCP.")
            print("Połączenie MCP i narzędzie tylko do odczytu: OK")

            async def query(**filters):
                result = await client.call_tool("search_messages", filters)
                data = result.structuredContent
                if result.isError or not data or data["source"] != "thebat-probe":
                    raise RuntimeError("Błąd weryfikacji źródła MCP.")
                return data

            data = await query(date_from="0001-01-01")
            if not data["total"]:
                data = await query(sender="@")
            if data["total"] != 1 or len(data["messages"]) != 1:
                raise RuntimeError("W próbce nie znaleziono nagłówka z datą lub adresem.")
            message = data["messages"][0]
            if set(message) != {"sender", "subject", "date"}:
                raise RuntimeError("Nieoczekiwane pola wiadomości.")
            print("Eksport The Bat! i odczyt nagłówka: 1 wiadomość")
            for key in ("sender", "subject", "date"):
                if not message[key]:
                    print(f"{key}: brak pola w próbce")
                    continue
                day = message[key][:10]
                filters = ({"date_from": day, "date_to": day} if key == "date"
                           else {key: message[key].swapcase()})
                found = await query(**filters)
                if found["messages"] != [message]:
                    raise RuntimeError(f"Niepoprawne filtrowanie: {key}")
                print(f"{key}: OK")
            if (await query(subject=uuid4().hex))["total"] != 0:
                raise RuntimeError("Błędne dopasowanie.")
            print("Zapytanie kontrolne: 0 wyników")
    finally:
        if set(temp.glob("thebat-mcp-*")) - before:
            raise RuntimeError("Pozostał nowy katalog eksportu. Sprawdź %TEMP%.")
        print("Nowe katalogi eksportu po próbie: 0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--account", required=True)
    args = parser.parse_args()
    asyncio.run(probe(args.exe, args.account))
