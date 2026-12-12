"""Odczyt nagłówków ze skrzynki UNIX mbox, bez zapisu i indeksu na dysku."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from hashlib import sha256
from datetime import date, datetime, timezone
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
from unicodedata import combining, normalize
from zoneinfo import ZoneInfo

from ads import signals

WARSAW = ZoneInfo("Europe/Warsaw")
MAX_HEADER = 128 * 1024


def mailbox_records(path: Path) -> Iterator[tuple[bytes, int, int]]:
    """Nagłówek i granice wiadomości bez linii From. Treść pozostaje na dysku."""
    with path.open("rb") as stream:
        start = None
        collecting = False
        start_of_line = True
        header = bytearray()
        while line := stream.readline(MAX_HEADER + 1):
            if start_of_line and line.startswith(b"From "):
                if start is not None:
                    yield bytes(header), start, stream.tell() - len(line)
                start = stream.tell()
                collecting = True
                header.clear()
            elif collecting:
                if line in (b"\r\n", b"\n"):
                    collecting = False
                elif len(header) + len(line) > MAX_HEADER:
                    raise ValueError("Nagłówki wiadomości przekraczają limit 128 KiB.")
                else:
                    header.extend(line)
            elif start is None:
                raise ValueError("Plik nie jest skrzynką UNIX mbox.")
            start_of_line = line.endswith(b"\n")
        if start is not None:
            yield bytes(header), start, stream.tell()


def _headers(path: Path) -> Iterator[bytes]:
    for block, _, _ in mailbox_records(path):
        yield block


def _local_time(raw: str) -> datetime | None:
    try:
        stamp = parsedate_to_datetime(raw)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=WARSAW)
        return stamp.astimezone(WARSAW)
    except (ValueError, TypeError, OverflowError, IndexError):
        return None


def _fold(text: str) -> str:
    return normalize("NFC", text.strip()).casefold()


def fold_polish(text: str) -> str:
    text = normalize("NFD", text.casefold().replace("ł", "l"))
    return "".join(c for c in text if not combining(c))


def name_matches(query: str, label: str) -> bool:
    """Porównaj całe wyrazy w dowolnej kolejności, także w typowych polskich przypadkach."""
    wanted = re.findall(r"[^\W_]+", fold_polish(query))
    available = set(re.findall(r"[^\W_]+", fold_polish(label)))
    for word in wanted:
        forms = {word}
        if word in ("prof", "profesora", "profesor"):
            forms.update(("prof", "profesor"))
        elif word.endswith("iej"):
            forms.add(word[:-3] + "a")
        elif word.endswith("ej"):
            forms.add(word[:-2] + "a")
        elif word.endswith("iego"):
            forms.add(word[:-3])
        elif word.endswith("ego"):
            forms.add(word[:-3] + "y")
        elif len(word) >= 5 and word.endswith("em"):
            forms.add(word[:-2])
            if word.endswith("kiem"):
                forms.add(word[:-3])
        elif len(word) >= 5 and word.endswith(("im", "ym")):
            forms.add(word[:-1])
        elif len(word) >= 3 and word.endswith("a"):
            forms.add(word[:-1])
        elif len(word) >= 3 and word.endswith(("y", "i", "e")):
            forms.add(word[:-1] + "a")
        if forms.isdisjoint(available):
            return False
    return bool(wanted)


@dataclass(frozen=True, slots=True)
class Header:
    subject: str
    sender: str
    sent: datetime | None
    position: int | str = 0
    fingerprint: str = ""
    ad_hint: str | None = None
    possible_offer: bool = False

    def result(self, account: str | None = None) -> dict:
        result = {"subject": self.subject, "sender": self.sender,
                  "date": self.sent.isoformat() if self.sent else None}
        if account and self.position and self.fingerprint:
            result["message_ref"] = message_ref(account, self.position, self.fingerprint)
        return result


def message_ref(account: str, position: int | str, fingerprint: str) -> str:
    tag = sha256(account.encode()).hexdigest()[:16]
    return f"{tag}:{position}:{fingerprint}"


def fingerprint(block: bytes) -> str:
    return sha256(block.replace(b"\r\n", b"\n").rstrip(b"\n")).hexdigest()


def parse_header(block: bytes, position: int) -> Header:
    msg = BytesHeaderParser(policy=policy.default).parsebytes(block)
    return header_from_message(msg, block, position)


def header_from_message(msg, block: bytes, position: int) -> Header:
    subject = " ".join(str(msg.get("Subject", "")).split())
    sender = " ".join(str(msg.get("From", "")).split())
    sent = _local_time(str(msg.get("Date", "")))
    hint, possible = signals(msg)
    return Header(subject, sender, sent, position, fingerprint(block), hint, possible)


def read_mailbox(path: Path, *, latest: int | None = None) -> list[Header]:
    rows = [parse_header(block, i) for i, block in enumerate(_headers(path), 1)]
    if latest is not None:
        # Kolejność dodania do folderu, niezależna od zegara nadawcy.
        return [replace(row, position=-i)
                for i, row in enumerate(reversed(rows[-latest:]), 1)]
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=lambda row: row.sent.astimezone(timezone.utc) if row.sent else oldest,
              reverse=True)
    return rows


def _day(value: str | None) -> date | None:
    if value is None:
        return None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Podaj prawidłową datę w formacie RRRR-MM-DD.")


RowSource = list[Header] | Callable[[], list[Header]]


def header_filter(subject: str, sender: str, date_from: str | None, date_to: str | None,
                  *, fold: Callable[[str], str] = _fold) -> Callable[[Header], bool]:
    """Sprawdź kryteria przed eksportem. Daty wysłania są już w czasie warszawskim."""
    subject, sender = fold(subject.strip()), fold(sender.strip())
    first, last = _day(date_from), _day(date_to)
    if first and last and first > last:
        raise ValueError("Data początkowa jest późniejsza od końcowej.")
    if not (subject or sender or first or last):
        raise ValueError("Podaj temat, nadawcę lub datę.")

    def matches(row: Header) -> bool:
        if first and (not row.sent or row.sent.date() < first):
            return False
        if last and (not row.sent or row.sent.date() > last):
            return False
        return (not subject or subject in fold(row.subject)) and (not sender or sender in fold(row.sender))

    return matches


def search(rows: RowSource, subject: str = "", sender: str = "",
           date_from: str | None = None, date_to: str | None = None,
           limit: int = 20, *, account: str | None = None) -> dict:
    matches = header_filter(subject, sender, date_from, date_to)
    if not 1 <= limit <= 100:
        raise ValueError("Limit musi wynosić od 1 do 100.")
    hits = []
    total = 0
    # Nie uruchamiaj programu pocztowego przy błędnym lub pustym zapytaniu.
    for row in (rows() if callable(rows) else rows):
        if not matches(row):
            continue
        total += 1
        if len(hits) < limit:
            hits.append(row.result(account))
    return {"total": total, "messages": hits}
