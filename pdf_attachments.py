"""Załączniki PDF z jednoznacznie wskazanej wiadomości w Odebranych."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from cleanup import ACCOUNT
from deadlines import deadline_hints
from messages import load_message

MAX_PDF = 16 * 1024**2
ROOT = Path(__file__).resolve().parent
SAVED = ROOT / "zalaczniki.local.pdfs"


def _parts(msg):
    # Nie zaglądaj do skrzynek EML dołączonych do innej wiadomości.
    stack = [msg]
    while stack:
        part = stack.pop()
        if part.get_content_maintype() == "message":
            continue
        if part.is_multipart():
            stack.extend(reversed(list(part.iter_parts())))
            continue
        name = part.get_filename() or ""
        if (part.get_content_type() == "application/pdf" or
                (part.get_content_type() == "application/octet-stream" and name.lower().endswith(".pdf"))):
            yield part


def _name(part):
    name = re.split(r"[/\\]", part.get_filename() or "")[-1]
    name = "".join(c for c in name if not unicodedata.category(c).startswith("C"))
    return name.strip()[:160] or "dokument.pdf"


def _documents(msg, ref):
    for number, part in enumerate(_parts(msg), 1):
        if number > 50:
            raise ValueError("Za dużo załączników PDF. Otwórz wiadomość w The Bat!.")
        data = part.get_payload(decode=True) or b""
        token = sha256(f"{ref}/{number}/".encode() + data).hexdigest()
        error = None
        if len(data) > MAX_PDF:
            error = "Dokument przekracza 16 MiB."
        elif not data.startswith(b"%PDF-") or part.defects:
            error = "Nieprawidłowy nagłówek PDF lub uszkodzone kodowanie MIME."
        yield dict(number=number, name=_name(part), size_bytes=len(data),
                   pdf_id=token if not error else None, error=error), data


def list_pdfs(ref, msg=None):
    if msg is None:
        msg = load_message(ACCOUNT, ref)
    return [info for info, _ in _documents(msg, ref)]


def selected_pdf(ref, pdf_id):
    if not re.fullmatch(r"[a-f0-9]{64}", pdf_id):
        raise ValueError("Użyj identyfikatora PDF z listy załączników.")
    for info, data in _documents(load_message(ACCOUNT, ref), ref):
        if info["pdf_id"] == pdf_id:
            return info, data
    raise ValueError("Załącznik nie pasuje do wiadomości albo się zmienił. Pobierz listę ponownie.")


def read_pdf(ref, pdf_id, page, offset):
    if type(page) is not int or page < 1 or type(offset) is not int or offset < 0:
        raise ValueError("Niepoprawny numer strony lub pozycja tekstu.")
    info, data = selected_pdf(ref, pdf_id)
    try:
        proc = subprocess.run([sys.executable, "-I", str(ROOT / "pdf_worker.py"), str(page), str(offset)],
                              input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=15, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ValueError("Odczyt PDF przekroczył 15 sekund.") from None
    if proc.returncode or not proc.stdout:
        raise ValueError("Nie udało się odczytać PDF w procesie pomocniczym.")
    result = json.loads(proc.stdout)
    if error := result.get("error"):
        raise ValueError({
            "locked": "PDF jest zaszyfrowany. Otwórz go samodzielnie.",
            "page": f"Numer strony poza zakresem. Liczba stron wynosi {result.get('pages')}.",
            "offset": "Pozycja poza zakresem tekstu strony.",
            "memory": "Przekroczono limit pamięci odczytu PDF.",
            "limit": "Nie udało się ustawić limitu pamięci dla PDF.",
        }.get(error, "Dokument PDF jest nieprawidłowy lub nieobsługiwany."))
    # Data e-maila nie musi być datą sporządzenia dokumentu.
    result["deadline_hints"] = deadline_hints(result["text"], None)
    if not result["has_text"]:
        result["warning"] = "Brak tekstu na stronie. To może być skan wymagający OCR."
    return dict(account=ACCOUNT, attachment=info, **result)


def save_pdf(ref, pdf_id, confirmed):
    if confirmed is not True:
        raise ValueError("Zapis pliku wymaga wyraźnej zgody.")
    info, data = selected_pdf(ref, pdf_id)
    SAVED.mkdir(exist_ok=True)
    if SAVED.is_symlink() or SAVED.is_junction() or SAVED.resolve().parent != ROOT:
        raise ValueError("Nieprawidłowy folder załączników.")
    digest = sha256(data).hexdigest()
    dest = SAVED / f"PDF-{digest[:24]}.pdf"
    # Nazwa z maila nigdy nie trafia do ścieżki. Nie wywołuj powłoki ani przeglądarki.
    try:
        target = dest.open("xb")
    except FileExistsError:
        raise ValueError("Plik o tej nazwie już istnieje. Nie nadpisano pliku.") from None
    try:
        with target:
            target.write(data)
        if os.name == "nt":
            # Zachowaj ostrzeżenia Windows przy otwarciu nieznanego załącznika.
            with open(str(dest) + ":Zone.Identifier", "wb") as zone:
                zone.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    return dict(account=ACCOUNT, name=info["name"], path=str(dest), size_bytes=len(data), sha256=digest)
