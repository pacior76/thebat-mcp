"""Ograniczone, tylko lokalne przeglądy poczty. Jeden eksport na folder."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
from hashlib import sha256
from pathlib import PureWindowsPath
import re

from briefing import Letter, SENT_LIMIT, _category, _entry, parse_letter
from cleanup import ACCOUNT
from search import fold_polish, header_filter, mailbox_records
from thebat_export import AD_SCAN_LIMIT, export_file, installed_exe

MIB = 1024 * 1024
MAX_MIME = 32 * MIB
MAX_DECODE = 192 * MIB
MAX_PARTS = 250
INVOICE = re.compile(r"\b(?:faktur\w*|invoice\w*|rachun\w*|fv)(?=\b|[_\d])", re.I)
MIME_ERRORS = (ValueError, TypeError, LookupError, AttributeError, MessageError, RecursionError, OverflowError)


@dataclass(frozen=True)
class Record:
    letter: Letter
    start: int
    end: int

    @property
    def size(self):
        return self.end - self.start

    @property
    def header(self):
        return self.letter.header


class Snapshot:
    def __init__(self, path, limit, sent):
        self.path, self.sent = path, sent
        self.skipped = Counter()
        self.remaining = MAX_DECODE
        blocks = []
        for item in mailbox_records(path):
            if len(blocks) >= limit:
                raise ValueError("Eksport przekroczył żądany zakres. Przerwano.")
            blocks.append(item)
        self.records = []
        for i, (block, start, end) in enumerate(reversed(blocks), 1):
            try:
                self.records.append(Record(parse_letter(block, -i), start, end))
            except MIME_ERRORS:
                self.skipped["invalid_header"] += 1
        self.counts = Counter(r.header.fingerprint for r in self.records)
        self.scanned = len(blocks)

    def metadata(self, row):
        data = _entry(row.letter, sent=self.sent)
        if self.counts[row.header.fingerprint] != 1:
            data.pop("message_ref", None)
            data["ambiguous"] = True
        return data

    def parse(self, row):
        if row.size > MAX_MIME or row.size > self.remaining:
            self.skipped["size" if row.size > MAX_MIME else "budget"] += 1
            return None
        self.remaining -= row.size
        with self.path.open("rb") as stream:
            stream.seek(row.start)
            raw = stream.read(row.size)
        if len(raw) != row.size:
            raise ValueError("Niepełny odczyt eksportu.")
        if raw.count(b"\n--") > 2 * MAX_PARTS:
            self.skipped["many_parts"] += 1
            return None
        try:
            return BytesParser(policy=policy.default).parsebytes(re.sub(rb"(?m)^>From ", b"From ", raw))
        except MIME_ERRORS:
            self.skipped["invalid_mime"] += 1
            return None

    def digest(self, row):
        # Porównuj całe wiadomości łącznie z załącznikami, poza separatorem mbox.
        result = sha256()
        left = row.size
        with self.path.open("rb") as stream:
            stream.seek(row.start)
            while left:
                data = stream.read(min(MIB, left))
                if not data:
                    raise ValueError("Niepełny odczyt eksportu.")
                result.update(data)
                left -= len(data)
        return result.digest()

    def report(self, **fields):
        return dict(account=ACCOUNT, scanned=self.scanned, skipped=dict(self.skipped), **fields)


@contextmanager
def snapshot(scan, *, sent=False):
    cap = SENT_LIMIT if sent else AD_SCAN_LIMIT
    if type(scan) is not int or not 1 <= scan <= cap:
        raise ValueError("Zakres przekracza dopuszczalny limit folderu.")
    with export_file(installed_exe(), ACCOUNT, "Sent" if sent else "Inbox", latest=scan,
                     inbox_only=not sent, report_sent=sent, timeout=45) as path:
        yield Snapshot(path, scan, sent)


def _filter(sender, subject, date_from, date_to):
    if not (sender or subject or date_from is not None or date_to is not None):
        return lambda _: True
    return header_filter(subject, sender, date_from, date_to, fold=fold_polish)


def attachments(msg):
    """Pomiń zawartość załączonych maili i obrazy osadzone w stopkach."""
    pending = [msg]
    visited = 0
    while pending:
        part = pending.pop()
        visited += 1
        if visited > MAX_PARTS:
            raise ValueError("Zbyt wiele części MIME.")
        if part.get_content_maintype() == "message":
            continue
        if part.is_multipart():
            pending.extend(reversed(list(part.iter_parts())))
            continue
        name = part.get_filename()
        if not part.is_attachment() and (not name or part.get("Content-ID") or
                                         part.get_content_disposition() == "inline"):
            continue
        name = re.sub(r"[\x00-\x1f\x7f]", " ", str(name or "bez nazwy"))
        yield part, (PureWindowsPath(name).name or "bez nazwy")[:255]


def _kind(part, name):
    mime = part.get_content_type()
    ext = PureWindowsPath(name).suffix.lower()
    if ext == ".pdf" or mime == "application/pdf":
        return "pdf"
    if ext in (".doc", ".docx", ".docm", ".odt", ".rtf") or mime in (
            "application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"):
        return "word"
    if mime.startswith("image/") or ext in (".jpg", ".jpeg", ".png", ".heic", ".webp", ".tiff"):
        return "image"
    return "other"


def files(scan, limit, *, kind="all", name="", sender="", subject="", date_from=None, date_to=None):
    match = _filter(sender, subject, date_from, date_to)
    wanted = fold_polish(name.strip())
    if kind not in ("all", "pdf", "word", "image", "invoice", "other"):
        raise ValueError("Nieznany rodzaj pliku.")
    with snapshot(scan) as box:
        hits, total = [], 0
        for row in box.records:
            if not match(row.header):
                continue
            msg = box.parse(row)
            if msg is None:
                continue
            try:
                for index, (part, filename) in enumerate(attachments(msg), 1):
                    category = _kind(part, filename)
                    label = (row.header.subject + " " + filename).replace("_", " ")
                    invoice = bool(INVOICE.search(label))
                    if (wanted not in fold_polish(filename) or
                            (kind == "invoice" and not invoice) or kind not in ("all", "invoice", category)):
                        continue
                    total += 1
                    if len(hits) < limit:
                        data = part.get_payload(decode=True)
                        hits.append(dict(box.metadata(row), filename=filename, kind=category,
                                         possible_invoice=invoice, attachment_number=index,
                                         size_bytes=len(data) if data is not None else None))
            except MIME_ERRORS:
                box.skipped["invalid_attachment"] += 1
        return box.report(total=total, attachments=hits)


def largest(scan, limit, min_kib=0, sender="", date_from=None, date_to=None):
    match = _filter(sender, "", date_from, date_to)
    with snapshot(scan) as box:
        rows = sorted((r for r in box.records if r.size >= min_kib * 1024 and match(r.header)),
                      key=lambda r: -r.size)
        return box.report(total=len(rows), total_bytes=sum(r.size for r in rows),
                          messages=[dict(box.metadata(r), size_bytes=r.size) for r in rows[:limit]])


def duplicates(scan, limit, scope="both"):
    if scope not in ("messages", "attachments", "both"):
        raise ValueError("Wskaż wiadomości, załączniki lub oba rodzaje.")
    with snapshot(scan) as box:
        letters, parts = defaultdict(list), defaultdict(list)
        sizes = Counter(r.size for r in box.records)
        for row in box.records:
            if scope != "attachments" and sizes[row.size] > 1:
                letters[box.digest(row)].append((row.size, box.metadata(row)))
            if scope == "messages":
                continue
            msg = box.parse(row)
            if msg is None:
                continue
            try:
                for i, (part, name) in enumerate(attachments(msg), 1):
                    data = part.get_payload(decode=True)
                    if not data or part.defects:
                        box.skipped["empty_or_invalid_file"] += 1
                        continue
                    parts[sha256(data).digest()].append((len(data), dict(
                        box.metadata(row), filename=name, attachment_number=i)))
            except MIME_ERRORS:
                box.skipped["invalid_attachment"] += 1

        def groups(found):
            hits = [dict(count=len(items), size_each_bytes=items[0][0],
                         repeated_bytes=(len(items)-1)*items[0][0],
                         examples=[entry for _, entry in items[:5]])
                    for items in found.values() if len(items) > 1]
            hits.sort(key=lambda hit: -hit["repeated_bytes"])
            return dict(total_groups=len(hits), groups=hits[:limit])

        return box.report(messages=groups(letters), attachments=groups(parts),
                          scope=scope, note="Identyczna zawartość. Nie sumuj obu zestawień. Niczego nie usunięto.")


def grouped(store, scan, limit, category="all"):
    with snapshot(scan) as box:
        ads = {r.fingerprint for r in store.candidates([r.header for r in box.records])}
        groups = defaultdict(list)
        for row in box.records:
            kind = _category(row.letter, ads)
            if kind not in ("ads", "newsletters", "notifications") or category not in ("all", kind):
                continue
            if not row.letter.author:
                box.skipped["unknown_sender"] += 1
                continue
            groups[(row.letter.author, kind)].append(row)
        items = [dict(sender=addr, category=kind, count=len(rows), size_bytes=sum(r.size for r in rows),
                      latest=box.metadata(rows[0])["subject"], date=box.metadata(rows[0])["date"])
                 for (addr, kind), rows in groups.items()]
        items.sort(key=lambda x: (-x["count"], -x["size_bytes"], x["sender"]))
        return box.report(total_groups=len(items), grouped_messages=sum(g["count"] for g in items),
                          groups=items[:limit])
