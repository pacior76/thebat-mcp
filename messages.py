"""Wybór jednego maila na podstawie wyniku wyszukiwania i bezpieczny odczyt MIME."""

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
import re

from search import MAX_HEADER, _local_time, fingerprint, message_ref
from deadlines import deadline_hints
from thebat_export import AD_SCAN_LIMIT, export_file, installed_exe

MAX_MESSAGE = 48 * 1024 * 1024
STALE = "Nie potwierdzono jednoznacznie wiadomości. Wyszukaj ją ponownie."


def _selected(path: Path, digest: str, headers_only: bool) -> EmailMessage:
    # Nie wczytuj do pamięci załączników innych wiadomości z końcówki folderu.
    header = bytearray()
    selected = bytearray()
    in_headers = taking = False
    line_start = True
    with path.open("rb") as f:
        while line := f.readline(MAX_HEADER + 1):
            if line_start and line.startswith(b"From "):
                header.clear()
                in_headers, taking = True, False
            elif in_headers:
                if line in (b"\n", b"\r\n"):
                    in_headers = False
                    if fingerprint(header) == digest:
                        if selected:
                            raise ValueError(STALE)
                        selected.extend(header + line)
                        taking = not headers_only
                else:
                    if len(header) + len(line) > MAX_HEADER:
                        raise ValueError("Zbyt długie nagłówki wiadomości.")
                    header.extend(line)
            elif taking:
                if len(selected) + len(line) > MAX_MESSAGE:
                    raise ValueError("Wiadomość ma ponad 48 MiB. Otwórz ją w The Bat!.")
                selected.extend(line[1:] if line_start and line.startswith(b">From ") else line)
            line_start = line.endswith(b"\n")
    if not selected:
        raise ValueError(STALE)
    return BytesParser(policy=policy.default).parsebytes(bytes(selected), headersonly=headers_only)


def parse_message_ref(account: str, ref: str) -> tuple[str, str]:
    match = re.fullmatch(r"[a-f0-9]{16}:(-?[1-9][0-9]{0,8}|d[1-9][0-9]?):([a-f0-9]{64})", ref)
    if not match:
        raise ValueError("Użyj message_ref z wyników wyszukiwania.")
    position, digest = match[1], match[2]
    if ref != message_ref(account, position, digest):
        raise ValueError("Identyfikator nie pasuje do wskazanego konta lub zakresu.")
    if position.startswith("d") and int(position[1:]) > 31:
        raise ValueError("Nieprawidłowy zakres dat.")
    if position.startswith("-") and -int(position) > (AD_SCAN_LIMIT if account == "Konto Demo" else 100):
        raise ValueError("Nieprawidłowy zakres.")
    return position, digest


def load_message(account: str, ref: str, *, headers_only: bool = False) -> EmailMessage:
    position, digest = parse_message_ref(account, ref)
    if position.startswith("d"):
        bounds = {"max_age": int(position[1:])}
    else:
        index = int(position)
        bounds = {"latest": -index} if index < 0 else {"position": index}
    with export_file(installed_exe(), account, "Inbox", inbox_only=True, **bounds) as path:
        return _selected(path, digest, headers_only)


class _PlainHTML(HTMLParser):
    """Wyłącznie lokalna konwersja. Nie ładujemy zasobów ani nie wykonujemy skryptów."""

    hidden = {"script", "style", "head", "template", "noscript", "svg"}
    blocks = {"br", "p", "div", "tr", "li", "blockquote", "h1", "h2", "h3", "hr"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.depth = 0
        self.quote_start = None

    def handle_starttag(self, tag, attrs):
        if self.quote_start is None and (tag == "blockquote" or any(
                k in ("class", "id") and re.search(r"gmail_quote|divRplyFwdMsg|yahoo_quoted", v or "", re.I)
                for k, v in attrs)):
            self.quote_start = len(self.parts)
        if tag in self.hidden:
            self.depth += 1
        if not self.depth and tag in self.blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            self.depth = max(0, self.depth - 1)
        if not self.depth and tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(re.sub(r"\s+", " ", data))


def _body_parts(msg: EmailMessage) -> tuple[str, str]:
    part = msg.get_body(preferencelist=("plain", "html"))
    if not part or part.is_attachment() or part.get_filename():
        raise ValueError("Brak czytelnej treści tekstowej. Sprawdź wiadomość w The Bat!.")
    try:
        text = part.get_content()
    except LookupError:
        text = part.get_payload(decode=True).decode("utf-8", errors="replace")
    current = text
    if part.get_content_type() == "text/html":
        parser = _PlainHTML()
        parser.feed(text)
        parser.close()
        current = "".join(parser.parts[:parser.quote_start])
        text = "\n".join(s.strip() for s in "".join(parser.parts).splitlines() if s.strip())
    return (text.replace("\r\n", "\n").replace("\r", "\n").strip(),
            current.replace("\r\n", "\n").replace("\r", "\n"))


def body_text(msg: EmailMessage) -> str:
    return _body_parts(msg)[0]


def routine_qnap_update(msg: EmailMessage, text: str) -> bool:
    """Only standalone, informational App Center events from this NAS."""
    if ("In-Reply-To" in msg or "References" in msg or
            len(msg.get_all("From", [])) != 1 or len(msg.get_all("Subject", [])) != 1 or
            str(msg["Subject"]).strip() != "[Info] [App Center] Notification from your device: NAS"):
        return False
    sender = msg["From"]
    if (sender.defects or len(sender.addresses) != 1 or
            sender.addresses[0].addr_spec.casefold() != "nas@example.invalid"):
        return False
    body = " ".join(text.split())
    if (body.count("Severity:") != 1 or "NAS Name: NAS Severity: Info " not in body or
            "App Name: App Center " not in body or body.count("Message:") != 1 or
            re.search(r"\b(?:fail\w*|error\w*|warning|critical|restart|reboot|action required|"
                      r"błąd|błę\w*|ostrzeż\w*|nie powiod\w*|nie udało|wymagane działanie)\b", body, re.I)):
        return False
    event = re.split(r" \[(?:Info|Warning|Error)\] | To configure notification rules",
                     body.split("Message: ", 1)[-1], maxsplit=1)[0].strip()
    return bool(re.fullmatch(
        r'\[App Center\] (?:Started app update check\.(?: The current setting is to "[^"]{1,100}"\.)?'
        r'|Finished app update check\.|Successfully updated [^.!?]{1,100}(?: to [\w.-]+)?\.'
        r'|Updated [^.!?]{1,100} successfully\.)', event, re.I))


def read_text(account: str, ref: str, offset: int, length: int) -> dict:
    msg = load_message(account, ref)
    text, current = _body_parts(msg)
    if not 0 <= offset <= len(text) or not 1 <= length <= 16000:
        raise ValueError("Nieprawidłowy zakres tekstu.")
    stamp = _local_time(str(msg.get("Date", "")))
    end = offset + length
    result = {
        "account": account, "message_ref": ref, "sender": str(msg.get("From", "")),
        "subject": str(msg.get("Subject", "")), "date": stamp.isoformat() if stamp else None,
        "body": text[offset:end], "next_offset": end if end < len(text) else None,
    }
    if offset == 0 and account == "Konto Demo":
        if routine_qnap_update(msg, text):
            result["routine_qnap_update"] = True
        result["deadline_hints"] = deadline_hints(current, stamp)
        from pdf_attachments import list_pdfs
        result["pdfs"] = list_pdfs(ref, msg)
    return result
