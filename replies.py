"""Jednorazowe odpowiedzi. Do programu trafia tylko zatwierdzona wersja tekstu."""

from dataclasses import dataclass
from email.message import EmailMessage
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
import time

from messages import load_message
from thebat_export import installed_exe

ADDRESS = re.compile(r"[A-Za-z0-9_+.-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+")
MID = re.compile(r"<[a-zA-Z0-9_.+=/-]+@[a-zA-Z0-9_.-]+>")
TTL = 600


def _address(msg: EmailMessage, field: str) -> str:
    values = msg.get_all(field, [])
    if len(values) != 1 or values[0].defects or len(values[0].addresses) != 1:
        raise ValueError(f"Pole {field} nie wskazuje jednoznacznie jednego odbiorcy.")
    addr = values[0].addresses[0].addr_spec
    if not ADDRESS.fullmatch(addr) or len(addr) > 254:
        raise ValueError("Nietypowy adres. Odpowiedz bezpośrednio w The Bat!.")
    return addr


@dataclass(frozen=True)
class Reply:
    account: str
    sender: str
    recipient: str
    subject: str
    body: str
    parent: str
    references: str

    def preview(self) -> dict:
        return {"account": self.account, "original_sender": self.sender,
                "recipient": self.recipient, "subject": self.subject, "body": self.body,
                "different_reply_to": self.sender.casefold() != self.recipient.casefold(),
                "thread_header": bool(self.parent)}


def compose(account: str, msg: EmailMessage, body: str) -> Reply:
    sender = _address(msg, "From")
    recipient = _address(msg, "Reply-To") if "Reply-To" in msg else sender
    if not body.strip() or "\0" in body or len(body) > 16000:
        raise ValueError("Odpowiedź musi zawierać od 1 do 16000 znaków tekstu.")
    subject = " ".join(str(msg.get("Subject", "")).split())
    if not re.match(r"(?i)^re(?:\[\d+\])?:", subject):
        subject = "Re: " + subject
    if len(subject) > 900 or "\0" in subject:
        raise ValueError("Nietypowy temat. Odpowiedz bezpośrednio w The Bat!.")
    parent = str(msg.get("Message-ID", "")).strip()
    if parent and (not MID.fullmatch(parent) or len(parent) > 400 or len(msg.get_all("Message-ID")) != 1):
        raise ValueError("Nieprawidłowy Message-ID. Odpowiedz bezpośrednio w The Bat!.")
    refs = MID.findall(str(msg.get("References", "")))
    references = " ".join([*refs[-8:], parent]).strip() if parent else ""
    if len(references) > 900:
        references = parent
    return Reply(account, sender, recipient, subject, body, parent, references)


def _confirm(reply: Reply) -> bool:
    # Osobny proces GUI. Widoczne są dokładnie te dane, które zostaną użyte.
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("confirm_reply.py"))],
            input=json.dumps(reply.preview()).encode("ascii"), timeout=90,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and result.stdout.strip() == b"CONFIRMED"


def _dispatch(reply: Reply) -> None:
    exe = installed_exe()
    if not re.fullmatch(r"[\w .@()+-]+", reply.account) or not ADDRESS.fullmatch(reply.recipient):
        raise ValueError("Nieprawidłowe konto lub adres.")
    with TemporaryDirectory(prefix="thebat-reply-") as tmp:
        root = Path(tmp)
        if any(c in str(root) + str(exe) for c in ("'", '"', "%", ";", "\n", "\r")):
            raise ValueError("Nieobsługiwana ścieżka do programu lub folderu tymczasowego.")
        subject, body, template = root / "subject.txt", root / "body.txt", root / "reply.tpl"
        # %PUT wstawia zwykły tekst, bez rozwijania makr z tematu lub odpowiedzi.
        subject.write_bytes(reply.subject.encode("utf-8"))
        body.write_bytes(reply.body.replace("\r\n", "\n").replace("\r", "\n")
                         .replace("\n", "\r\n").encode("utf-8"))
        macros = ["%BLANK", f"""%SUBJECT='%PUT("{subject}","utf8")'"""]
        if reply.parent:
            macros.extend([f'%SETHEADER("In-Reply-To","{reply.parent}")',
                           f'%SETHEADER("References","{reply.references}")'])
        macros.append(f'%PUT("{body}","utf8")')
        template.write_text("%-\r\n".join(macros), encoding="utf-8-sig", newline="")
        # SEND jest parametrem tej jednej wiadomości. /SEND wysłałby całą kolejkę.
        command = (f'"{exe}" /MAILU="{reply.account}";TO="{reply.recipient}";'
                   f'T="{template}";SEND')
        proc = subprocess.Popen(command, executable=str(exe), cwd=exe.parent, shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            status = proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            # The Bat! mógł pozostać otwarty jako główny proces. Nie zamykaj go.
            status = None
        if status != 0:
            raise RuntimeError("Niepewny wynik. Sprawdź Wysłane i Do wysyłki. Nie ponawiaj automatycznie.")
        time.sleep(2)  # czas na przekazanie szablonu działającej instancji


class Drafts:
    def __init__(self):
        self._items: dict[str, tuple[float, Reply]] = {}
        self._lock = Lock()

    def prepare(self, account: str, ref: str, body: str) -> dict:
        msg = load_message(account, ref, headers_only=True)
        reply = compose(account, msg, body)
        key = secrets.token_urlsafe(24)
        with self._lock:
            now = time.monotonic()
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            if len(self._items) >= 20:
                self._items.pop(next(iter(self._items)))
            self._items[key] = (now + TTL, reply)
        return {**reply.preview(), "draft_id": key, "valid_seconds": TTL, "status": "preview"}

    def send(self, key: str, account: str, recipient: str) -> dict:
        with self._lock:
            item = self._items.get(key)
            if not item or item[0] <= time.monotonic():
                self._items.pop(key, None)
                raise ValueError("Podgląd jest nieaktualny lub wykorzystany. Przygotuj nowy.")
            reply = item[1]
            if (account, recipient) != (reply.account, reply.recipient):
                raise ValueError("Konto lub odbiorca różnią się od podglądu.")
            # Zablokuj powtórzenia również po anulowaniu albo niepewnym wyniku.
            del self._items[key]
        if not _confirm(reply):
            return {"status": "cancelled", "detail": "Brak potwierdzenia. Nic nie wysłano."}
        _dispatch(reply)
        return {"status": "submitted_to_the_bat", "account": account, "recipient": recipient,
                "detail": "Przekazano polecenie do The Bat!. Dostarczenie nie zostało potwierdzone."}
