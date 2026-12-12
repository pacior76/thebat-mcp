"""Lokalny protokół IPC z MailTrash.tbp. Brak dostępu do okien poczty."""
import ctypes as c
from ctypes import wintypes as w
from hashlib import file_digest
import hmac
import mmap
import secrets
from pathlib import Path
import struct
import time

from thebat_export import BRIDGE_RELEASES, installed_exe
from search import MAX_HEADER, parse_header

BUILD = Path(__file__).resolve().parent / ".venv" / "bat-sdk"
MISSING = ("Moduł MailTrash.tbp jest nieaktywny. Dodaj go w The Bat! i uruchom "
           "program ponownie. Nie używaj obsługi ekranu.")
PROBE, CHECK, PREVIEW, LOCATE = 0, 1, 3, 4
LOCATE_TRASH, CHECK_TRASH, RESTORE = 5, 6, 7
MOVE, MARK_PENDING = 8, 9  # Starszy moduł odrzuci MOVE bez zmiany poczty.
STATUS_TRASH, STATUS_INBOX = 10, 11
MAX_LOOKUP = 2048
LOCATE_LIMIT = 10
MOVED, MATCH, READY = 1, 2, 3
ERROR = {4: "Niezgodna wersja interfejsu The Bat!.",
         5: "Nie rozpoznano folderów Inbox i Trash konta Konto Demo.",
         6: "Nie udało się zweryfikować pozycji w folderze.",
         7: "Nagłówek lub pozycja różni się od podglądu. Odśwież listę.",
         8: "Nie potwierdzono wyniku przeniesienia. Nie ponawiaj.",
         9: "Moduł odrzucił polecenie lub upłynął czas.",
         10: "Nie można pobrać listy obiektów wiadomości.",
         11: "Lista nie zawiera wskazanej pozycji.",
         12: "The Bat! nie udostępnił zgodnego obiektu wiadomości.",
         13: "Nie udało się odczytać pełnego nagłówka z obiektu wiadomości.",
         14: "Interfejs wiadomości zwrócił pustą listę po odświeżeniu.",
         16: "Przeniesiono wiadomość, ale nie potwierdzono oznaczenia jako przeczytanej."}


class UnconfirmedMove(RuntimeError):
    """Moduł zakończył wywołanie, ale lista obiektów nie potwierdziła skutku."""


class TransferTimeout(RuntimeError):
    """Nie odebrano odpowiedzi. Wolno jedynie skontrolować skutek."""


class Packet(c.Structure):
    _fields_ = [("tag", c.c_size_t), ("size", w.DWORD), ("data", c.c_void_p)]


def _bind(dll, name, result, *args):
    function = getattr(dll, name)
    function.argtypes, function.restype = args, result
    return function


class Bridge:
    def __init__(self):
        exe = installed_exe()
        checksum = BRIDGE_RELEASES.get(exe.parent.parent.name)
        if not checksum:
            raise RuntimeError(ERROR[4])
        self._connect(exe, checksum)

    def _connect(self, executable, checksum, channel="MailTrash.MCP.2"):
        kernel, user = c.WinDLL("kernel32", use_last_error=True), c.WinDLL("user32", use_last_error=True)
        # HWND_MESSAGE udostępnia tylko niewidoczne punkty IPC. Nie ma okien aplikacji.
        find = _bind(user, "FindWindowExW", w.HWND, w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR)
        self.endpoint = find(-3, None, channel, None)
        if not self.endpoint:
            raise RuntimeError(MISSING)
        pid = w.DWORD()
        _bind(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))(
            self.endpoint, c.byref(pid))
        process = _bind(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)(
            0x1000, False, pid.value)
        if not process:
            raise RuntimeError(MISSING)
        try:
            buf = c.create_unicode_buffer(32768)
            size = w.DWORD(len(buf))
            query = _bind(kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD,
                          w.LPWSTR, c.POINTER(w.DWORD))
            if not query(process, 0, buf, c.byref(size)) or Path(buf.value) != executable:
                raise RuntimeError("Nie potwierdzono procesu modułu.")
        finally:
            _bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)(process)
        with executable.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != checksum:
                raise RuntimeError(ERROR[4])
        self._tick = _bind(kernel, "GetTickCount64", c.c_uint64)
        self._send = _bind(user, "SendMessageTimeoutW", c.c_ssize_t, w.HWND, w.UINT,
                           c.c_size_t, c.POINTER(Packet), w.UINT, w.UINT, c.POINTER(c.c_size_t))
        self._key = (BUILD / "ipc.key").read_bytes()
        if len(self._key) != 32:
            raise RuntimeError(MISSING)
        self.request(PROBE)

    def request(self, mode, offset=0, digest="00" * 32):
        bound = {PROBE: 0, CHECK: MAX_LOOKUP, MOVE: MAX_LOOKUP, PREVIEW: 100, LOCATE: LOCATE_LIMIT,
                 LOCATE_TRASH: LOCATE_LIMIT, CHECK_TRASH: MAX_LOOKUP, RESTORE: MAX_LOOKUP,
                 MARK_PENDING: MAX_LOOKUP, STATUS_TRASH: LOCATE_LIMIT, STATUS_INBOX: LOCATE_LIMIT}
        if (mode not in bound or (mode and not 1 <= offset <= bound[mode])
                or len(digest) != 64 or (not mode and offset)):
            raise ValueError("Niepoprawne polecenie.")
        # GetTickCount64 w Windows ma rozdzielczość ok. 16 ms.
        time.sleep(0.025)
        # Odbiornik wymaga rosnących terminów ważności również po kontroli stanu.
        payload = struct.pack("<QII32s", self._tick()+10000, mode, offset, bytes.fromhex(digest))
        data = c.create_string_buffer(payload + hmac.digest(self._key, payload, "sha256"))
        packet = Packet(0x50414331, 80, c.addressof(data))
        result = c.c_size_t()
        if not self._send(self.endpoint, 0x4A, 0, c.byref(packet), 0x23, 12000, c.byref(result)):
            if mode in (MOVE, RESTORE):
                raise TransferTimeout("Brak odpowiedzi modułu. Sprawdzono tylko skutek, nie ponawiaj.")
            raise RuntimeError(MISSING)
        if mode in (MOVE, RESTORE) and result.value == 8:
            raise UnconfirmedMove(ERROR[8])
        if mode == MOVE and result.value == 16:
            return False
        if result.value != (READY, MATCH, None, 15, 15, 15, MATCH, MOVED, MOVED, 17, 15, 15)[mode]:
            raise RuntimeError(ERROR.get(result.value, ERROR[8]))
        return True

    def mark_pending(self, digest):
        # Tylko po niezależnym potwierdzeniu przeniesienia w obu eksportach.
        offset, = self.locate([digest], trash=True)
        return self.request(MARK_PENDING, offset, digest)

    def locate(self, digests, *, trash=False):
        offsets = self._lookup(digests, LOCATE_TRASH if trash else LOCATE)
        if any(not 1 <= x <= MAX_LOOKUP for x in offsets) or len(set(offsets)) != len(offsets):
            raise ValueError("Brak jednoznacznego dopasowania. Nie przeniesiono wiadomości.")
        return offsets

    def trash_states(self, digests):
        """Tylko odczyt. Brak lub duplikat nie jest dowodem nieprzeczytania."""
        return self._states(digests, STATUS_TRASH)

    def inbox_states(self, digests):
        return self._states(digests, STATUS_INBOX)

    def _states(self, digests, mode):
        states = {17: "read", 18: "unread", 19: "deleted", 0: "not_found", 0xffffffff: "duplicate"}
        return [states.get(code, "unknown") for code in self._lookup(digests, mode)]

    def _lookup(self, digests, mode):
        if mode not in (LOCATE, LOCATE_TRASH, STATUS_TRASH, STATUS_INBOX):
            raise ValueError("Nieprawidłowy tryb odczytu.")
        if not 1 <= len(digests) <= LOCATE_LIMIT or len(set(digests)) != len(digests):
            raise ValueError("Wymagane różne skróty wybranych wiadomości.")
        nonce = secrets.token_hex(32)
        with mmap.mmap(-1, 36 * len(digests), tagname="Local\\MailTrash-"+nonce) as mem:
            for i, digest in enumerate(digests):
                raw = bytes.fromhex(digest)
                if len(raw) != 32:
                    raise ValueError("Niepoprawny skrót nagłówka.")
                struct.pack_into("<32sI", mem, i * 36, raw, 0)
            self.request(mode, len(digests), nonce)
            return [struct.unpack_from("<I", mem, i * 36 + 32)[0] for i in range(len(digests))]

    def recent(self, limit):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Zakres od 1 do 100.")
        nonce = secrets.token_hex(32)
        stride = MAX_HEADER + 4
        rows = []
        with mmap.mmap(-1, stride*limit, tagname="Local\\MailTrash-"+nonce) as mem:
            self.request(PREVIEW, limit, nonce)
            for index in range(limit):
                start = stride*index
                length, = struct.unpack_from("<I", mem, start)
                if length == 0:
                    break
                if length > MAX_HEADER:
                    raise ValueError("Nieprawidłowy rozmiar nagłówka.")
                rows.append(parse_header(mem[start+4:start+4+length], -index-1))
        return rows
