"""Lokalne wyszukiwanie w jednym, ograniczonym eksporcie Odebranych."""

from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
from email.utils import getaddresses
import re

from deadlines import without_quotes
from messages import _body_parts
from search import WARSAW, fold_polish, mailbox_records, parse_header
from thebat_export import AD_SCAN_LIMIT, export_file, installed_exe

ACCOUNT = "Konto Demo"
MAX_BYTES = 8 * 1024 * 1024
TOTAL_BYTES = 96 * 1024 * 1024
MAX_TEXT = 256_000


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text)


# Tylko znane odmiany. Nie dopasowuj np. „termin” do „terminal”.
_GROUPS = (
    "termin terminu terminie terminem terminy terminow terminach",
    "spotkanie spotkania spotkaniu spotkaniem spotkan spotkaniach",
    "faktura faktury fakture faktur fakturze fakturami fakturach",
    "szkolenie szkolenia szkoleniu szkoleniem szkolen szkoleniach",
    "badanie badania badaniu badan badaniach",
    "platnosc platnosci platnoscia platnosciach",
    "wizyta wizyty wizyte wizycie wizyt",
    "umowa umowy umowie umowe umow",
    "zebranie zebrania zebraniu zebran",
    "zamowienie zamowienia zamowieniu zamowien",
    "przesylka przesylki przesylce przesylke przesylek",
    "prof profesor profesora profesorowi",
)
_FORMS = {word: group[0] for group in map(str.split, _GROUPS) for word in group}
_SKIP = set(("znajdz wyszukaj poszukaj pokaz mi prosze wszystkie ostatni ostatnia ostatnie "
             "mail maile maila maili mailach wiadomosc wiadomosci wiadomosciach "
             "w ktorym ktorej ktorych ktory ktora gdzie pisal pisala napisal napisala "
             "o z ze na i od w sprawie dotyczace dotyczacy dotyczaca temacie tresci "
             "temat tresc").split())
_WHEN = re.compile(
    r"\b(?:dzis(?:iaj)?|dzisiejsz[aye]|wczoraj|wczorajsz[aye]|przedwczoraj|"
    r"(?:z )?ostatnich ([0-9]+) dni|(?:w )?(?:zeszlym|poprzednim) tygodniu|"
    r"(?:z )?(?:zeszlego|poprzedniego) tygodnia|\d{4}-\d{2}-\d{2})\b"
)
_WRITER = re.compile(r"\bw ktor(?:ym|ej|ych) (.{1,90}?) (?:na)?pisal(?:a|i)?\b")
_FROM = re.compile(r"\bod\s+(.+?)(?=\s+(?:o|w|na temat|dotyczac\w*|(?:na)?pisala?)\b|$)")


@dataclass(frozen=True)
class Query:
    sender: str
    terms: frozenset[str]
    phrases: tuple[str, ...]
    first: date | None
    last: date | None

    def matches(self, text: str) -> bool:
        words = _words(fold_polish(text))
        if self.phrases:
            line = " " + " ".join(words) + " "
            if not all(f" {phrase} " in line for phrase in self.phrases):
                return False
        return self.terms.issubset({_FORMS.get(w, w) for w in words})


def _period(match, today):
    value = match[0]
    if match[1]:
        days = int(match[1])
        if not 1 <= days <= 366:
            raise ValueError("Podaj liczbę dni od 1 do 366.")
        return today - timedelta(days=days - 1), today
    if "tygodni" in value:
        monday = today - timedelta(days=today.weekday() + 7)
        return monday, monday + timedelta(days=6)
    if value[0].isdigit():
        day = date.fromisoformat(value)
    else:
        day = today - timedelta(days=2 if value == "przedwczoraj" else int(value.startswith("wczoraj")))
    return day, day


def parse_query(query: str, today: date) -> Query:
    if not 1 <= len(query) <= 300:
        raise ValueError("Podaj zapytanie do 300 znaków.")
    parts = fold_polish(query).replace("„", '"').replace("”", '"').replace("“", '"').split('"')
    phrases = tuple(" ".join(_words(p)) for p in parts[1::2])
    if len(parts) % 2 == 0 or not all(phrases):
        raise ValueError("Domknij cudzysłów i podaj szukaną frazę.")
    text = " ".join(" ".join(parts[::2]).split())
    dates = list(_WHEN.finditer(text))
    if len(dates) > 1:
        raise ValueError("Wskaż jeden dzień lub jeden okres wysłania.")
    first, last = _period(dates[0], today) if dates else (None, None)
    if dates:
        before = re.sub(r"\b(?:z|ze|w dniu)\s+$", "", text[:dates[0].start()])
        text = before + " " + text[dates[0].end():]
    text = " ".join(text.split()).strip(" ,?!")
    sender = ""
    match = _WRITER.search(text) or _FROM.search(text)
    if match:
        sender = match[1].strip(" ,.!?")
        text = text[:match.start()] + " " + text[match.end():]
        if not _words(sender):
            raise ValueError("Podaj nadawcę po słowie „od”.")
    terms = frozenset(_FORMS.get(w, w) for w in _words(text) if w not in _SKIP)
    if not (terms or phrases or sender or first):
        raise ValueError("Podaj szukane słowa, nadawcę lub datę.")
    return Query(sender, terms, phrases, first, last)


def _sender_matches(wanted: str, raw: str) -> bool:
    if "@" in wanted:
        return wanted in {address.casefold() for _, address in getaddresses([raw])}
    names = set(_words(fold_polish(raw)))
    for word in _words(wanted):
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
        elif len(word) >= 3 and word.endswith("a"):
            forms.add(word[:-1])
        elif len(word) >= 3 and word.endswith(("y", "i")):
            forms.add(word[:-1] + "a")
        if not names.intersection(forms):
            return False
    return True


def find_mail(query: str, scope: str = "headers", scan: int = 100, limit: int = 10) -> dict:
    if (scope not in ("headers", "body") or type(scan) is not int or not 1 <= scan <= AD_SCAN_LIMIT
            or type(limit) is not int or not 1 <= limit <= 50):
        raise ValueError("Nieprawidłowy zakres wyszukiwania.")
    filters = parse_query(query, datetime.now(WARSAW).date())
    if scope == "body" and not (filters.terms or filters.phrases):
        raise ValueError("Podaj słowa do wyszukania w treści.")
    hits = []
    skipped = Counter()
    checked = total = 0
    remaining = TOTAL_BYTES
    with export_file(installed_exe(), ACCOUNT, "Inbox", inbox_only=True, latest=scan) as path:
        records = deque(mailbox_records(path), maxlen=scan)
        with path.open("rb") as stream:
            for index, (block, start, end) in enumerate(reversed(records), 1):
                row = parse_header(block, -index)
                if filters.first and (not row.sent or not filters.first <= row.sent.date() <= filters.last):
                    continue
                if filters.sender and not _sender_matches(filters.sender, row.sender):
                    continue
                fields = []
                if filters.sender:
                    fields.append("sender")
                if filters.first:
                    fields.append("date")
                if scope == "body":
                    size = end - start
                    if size > min(MAX_BYTES, remaining):
                        skipped["size"] += 1
                        continue
                    remaining -= size
                    stream.seek(start)
                    raw = re.sub(rb"(?m)^>From ", b"From ", stream.read(size))
                    try:
                        msg = BytesParser(policy=policy.default).parsebytes(raw)
                        _, current = _body_parts(msg)
                    except (MessageError, ValueError, LookupError, RecursionError, TypeError, AttributeError):
                        skipped["unreadable"] += 1
                        continue
                    if len(current) > MAX_TEXT:
                        skipped["long_text"] += 1
                        continue
                    checked += 1
                    if not filters.matches(without_quotes(current)):
                        continue
                    fields.append("body")
                elif filters.terms or filters.phrases:
                    matched = [name for name, value in (("subject", row.subject), ("sender", row.sender))
                               if filters.matches(value)]
                    if not matched:
                        continue
                    fields.extend(name for name in matched if name not in fields)
                total += 1
                if len(hits) < limit:
                    hits.append(dict(row.result(ACCOUNT), matched_in=fields))
    return dict(account=ACCOUNT, scope=scope, scanned=len(records), bodies_checked=checked,
                skipped=dict(skipped), date_from=filters.first.isoformat() if filters.first else None,
                date_to=filters.last.isoformat() if filters.last else None, total=total, messages=hits)
