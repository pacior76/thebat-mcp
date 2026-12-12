"""Opcjonalny jednorazowy /EXPORT. Parametry pochodzą wyłącznie z konfiguracji startowej."""

import os
from hashlib import file_digest
from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time

from search import Header, read_mailbox

AD_SCAN_LIMIT = 500
BRIDGE_RELEASES = {
    "12.4.1": "98e25051f3dbc1924e3d45f643ec285e5dd27af0127a5d4d75336996a4f91453",
    "12.4.2": "1cadddc8cd666535d21926ab7cd0c8e328ad05d04d5c1fc98716c9a089ea7096",
}


def resolve_exe(main: Path, version: str) -> Path:
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise RuntimeError("Nie rozpoznano wersji The Bat!.")
    exe = main / version / "64" / "TheBat64.exe"
    if exe.is_file():
        return exe
    # Aktualizator 12.4.2 może pozostawić poprzedni numer w rejestrze.
    if version == "12.4.1":
        updated = main / "12.4.2" / "64" / "TheBat64.exe"
        if updated.is_file():
            with updated.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() == BRIDGE_RELEASES["12.4.2"]:
                    return updated
    raise RuntimeError("Nie znaleziono The Bat! 64-bit. Sprawdź instalację programu.")


def installed_exe() -> Path:
    """Odczytaj numer wersji Ritlabs bez utrwalania go w konfiguracji Codexa."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\RIT\The Bat!") as key:
        version = winreg.QueryValueEx(key, "Version")[0]
    main = Path.home() / "AppData" / "Local" / "The Bat!" / "Main"
    return resolve_exe(main, version)


def export_command(exe: Path, account: str, folder: str, output: Path, *,
                   probe_inbox: bool = False, inbox_only: bool = False,
                   latest: int | None = None, position: int | None = None,
                   max_age: int | None = None, report_sent: bool = False) -> str:
    if report_sent and (account != "Konto Demo" or folder != "Sent" or inbox_only
                        or probe_inbox or latest is None or max_age is not None
                        or position is not None):
        raise ValueError("Raport wymaga ograniczonego eksportu Wysłanych Konto Demo.")
    if max_age is not None and (not inbox_only or probe_inbox or latest is not None
                                or position is not None or type(max_age) is not int
                                or not 1 <= max_age <= 31):
        raise ValueError("Nieprawidłowy zakres dni eksportu.")
    if position is not None and (not inbox_only or probe_inbox or latest is not None
                                 or type(position) is not int or not 1 <= position <= 999999999):
        raise ValueError("Nieprawidłowa pozycja wiadomości.")
    trash = not inbox_only and account == "Konto Demo" and folder == "Trash"
    bound = AD_SCAN_LIMIT if inbox_only and account == "Konto Demo" else 100
    if latest is not None and ((not inbox_only and not trash and not report_sent)
                               or probe_inbox or type(latest) is not int
                               or not 1 <= latest <= bound):
        raise ValueError(f"Zakres ostatnich wiadomości wymaga od 1 do {bound} pozycji.")
    if exe.name.lower() not in {"thebat.exe", "thebat32.exe", "thebat64.exe",
                                "tblauncher32.exe", "tblauncher64.exe"}:
        raise ValueError("Wskaż plik wykonywalny The Bat! lub TBLauncher.")
    for part in [account, *folder.split("\\")]:
        if (not re.fullmatch(r"[\w .@()+-]+", part)
                or part != part.strip() or part in {".", ".."}):
            raise ValueError("Nieprawidłowa nazwa konta lub folderu The Bat!.")
    if any(c in str(output) + str(exe) for c in '";\r\n\0'):
        raise ValueError("Niedozwolony znak w ścieżce programu lub eksportu.")
    # The Bat! interpretuje cudzysłowy wokół wartości po znaku '='.
    # Przekazujemy linię bezpośrednio do CreateProcess, bez cmd.exe.
    if probe_inbox or inbox_only:
        if folder != "Inbox":
            raise ValueError("Ten tryb dotyczy wyłącznie Odebranych.")
        # U bez F wskazuje bezpośrednio na Odebrane. Zakres ogranicza sam eksport,
        # zanim na dysku powstanie plik, a nie tylko liczbę wyników MCP.
        bounds = "S=1;E=1;" if probe_inbox else ""
        if latest is not None:
            bounds = f"S=-{latest};"
        if position is not None:
            bounds = f"S={position};E={position};"
        if max_age is not None:
            bounds = f"MAXAGE={max_age};"
        return f'"{exe}" /EXPORTU="{account}";{bounds}UNIX;O="{output}"'
    bounds = f"S=-{latest};" if latest is not None else ""
    return f'"{exe}" /EXPORTU="{account}";F="\\\\{account}\\{folder}";{bounds}UNIX;O="{output}"'


@contextmanager
def _wait_for_export(process: subprocess.Popen, path: Path, timeout: float):
    import pywintypes
    import win32file

    # Uruchomiona instancja może dostać polecenie od procesu, który już się zakończył.
    deadline = time.monotonic() + timeout
    previous = None
    stable_since = time.monotonic()
    while time.monotonic() < deadline:
        if process.poll() not in (None, 0):
            raise RuntimeError("The Bat! zgłosił błąd eksportu.")
        try:
            stat = path.stat()
            current = stat.st_size, stat.st_mtime_ns
            if current != previous:
                previous, stable_since = current, time.monotonic()
            elif time.monotonic() - stable_since >= 1.0:
                # Na czas odczytu zezwalamy innym procesom wyłącznie na czytanie.
                handle = win32file.CreateFile(
                    str(path), win32file.GENERIC_READ, win32file.FILE_SHARE_READ,
                    None, win32file.OPEN_EXISTING, 0, None,
                )
                break
        except (FileNotFoundError, PermissionError, pywintypes.error):
            pass
        time.sleep(0.2)
    else:
        raise TimeoutError("Brak gotowego eksportu. Sprawdź The Bat!, konto i folder.")
    try:
        yield path
    finally:
        handle.Close()


@contextmanager
def export_file(exe: Path, account: str, folder: str, *, timeout: float = 60,
                probe_inbox: bool = False, inbox_only: bool = False,
                latest: int | None = None, position: int | None = None,
                max_age: int | None = None, report_sent: bool = False):
    if os.name != "nt" or not exe.is_absolute() or not exe.is_file():
        raise ValueError("Wskaż pełną ścieżkę do programu The Bat! w Windows.")
    with TemporaryDirectory(prefix="thebat-mcp-") as directory:
        target = Path(directory) / "snapshot.mbx"
        command = export_command(exe, account, folder, target, probe_inbox=probe_inbox,
                                 inbox_only=inbox_only, latest=latest, position=position,
                                 max_age=max_age, report_sent=report_sent)
        process = subprocess.Popen(
            command, executable=str(exe), shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=exe.parent,
        )
        # Nigdy nie kończymy procesu użytkownika, również po przekroczeniu czasu.
        with _wait_for_export(process, target, timeout) as path:
            yield path


def export_snapshot(exe: Path, account: str, folder: str, *, timeout: float = 60,
                    probe_inbox: bool = False, inbox_only: bool = False,
                    latest: int | None = None) -> list[Header]:
    with export_file(exe, account, folder, timeout=timeout, probe_inbox=probe_inbox,
                     inbox_only=inbox_only, latest=latest) as path:
        rows = read_mailbox(path, latest=latest)
        if probe_inbox and len(rows) != 1:
            raise RuntimeError(f"Oczekiwano jednej wiadomości, otrzymano {len(rows)}.")
        return rows


def read_inbox(account: str, *, latest: int | None = None) -> list[Header]:
    return export_snapshot(installed_exe(), account, "Inbox", inbox_only=True, latest=latest)


def read_trash():
    """Wyłącznie do dopasowania wpisów dziennika cofania na Konto Demo."""
    return export_snapshot(installed_exe(), "Konto Demo", "Trash", latest=100)


def inbox_fingerprints(account: str, latest: int) -> list[str]:
    """Kontrola po przeniesieniu nie wymaga ponownego dekodowania i klasyfikacji."""
    from search import _headers, fingerprint
    if account != "Konto Demo" or type(latest) is not int or not 1 <= latest <= AD_SCAN_LIMIT:
        raise ValueError("Niepoprawny zakres kontroli Odebranych.")
    with export_file(installed_exe(), account, "Inbox", inbox_only=True, latest=latest) as path:
        return [fingerprint(block) for block in _headers(path)]


def trash_fingerprints(latest: int = 20) -> list[str]:
    """Tylko do kontroli przeniesienia. Nie zwracaj danych z Kosza użytkownikowi."""
    from search import _headers, fingerprint
    if type(latest) is not int or not 1 <= latest <= 100:
        raise ValueError("Niepoprawny zakres kontroli Kosza.")
    with export_file(installed_exe(), "Konto Demo", "Trash", latest=latest, timeout=30) as path:
        return [fingerprint(block) for block in _headers(path)]


def recent_inbox(account: str, days: int) -> list[Header]:
    from dataclasses import replace
    with export_file(installed_exe(), account, "Inbox", inbox_only=True, max_age=days) as path:
        # Numery w wycinku dat nie są numerami w całej bazie.
        return [replace(row, position=f"d{days}") for row in read_mailbox(path)]
