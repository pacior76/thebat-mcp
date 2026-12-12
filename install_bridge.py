"""Rejestracja modułu w obsługiwanym The Bat! x64 z pustą listą TBP."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from thebat_export import BRIDGE_RELEASES, installed_exe
from trash_bridge import BUILD

MODULE = Path(__file__).resolve().with_name("MailTrash.tbp")
EMPTY = b"[Bat64Plugins]\r\nBat64Count=0\r\n"


def transform(original: bytes, module: Path, *, remove=False):
    path = str(module).encode("ascii")
    if any(ch in path for ch in (b"\r", b"\n", b"%", b";", b'"')):
        raise ValueError("Nieobsługiwana ścieżka wtyczki.")
    active = b"[Bat64Plugins]\r\nBat64Count=1\r\nBat64Plugin #1=" + path + b"\r\n"
    source, target = (active, EMPTY) if remove else (EMPTY, active)
    if (original.lower().count(b"[bat64plugins]") != 1 or
            original.lower().count(b"bat64count") != 1 or
            original.lower().count(b"bat64plugin #") != int(remove) or
            original.count(source) != 1 or original.split(source)[1].strip()):
        raise RuntimeError("Lista wtyczek różni się od oczekiwanej. Nic nie zmieniono.")
    return original.replace(source, target)


def closed():
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "if (Get-Process -Name TheBat64,TheBat32,TheBat,TBLauncher64 "
                    "-ErrorAction SilentlyContinue) { exit 1 }; exit 0"],
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def install(expected_root: Path, remove=False):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\RIT\The Bat!") as k:
        root = Path(winreg.QueryValueEx(k, "Working Directory")[0])
    if not expected_root.is_absolute() or root != expected_root:
        raise RuntimeError("Nie rozpoznano katalogu The Bat!.")
    if not remove:
        exe = installed_exe()
        with exe.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != BRIDGE_RELEASES.get(exe.parent.parent.name):
                raise RuntimeError("Inna wersja The Bat!.")
        if not MODULE.is_file() or (BUILD/"ipc.key").stat().st_size != 32:
            raise RuntimeError("Brak modułu lub klucza.")
    closed()
    config = root / "TBPlugin.INI"
    if config.is_symlink() or not config.is_file():
        raise RuntimeError("Nie rozpoznano pliku TBPlugin.INI.")
    original = config.read_bytes()
    updated = transform(original, MODULE, remove=remove)
    backup = root / ("TBPlugin.INI.mail-" + hashlib.sha256(original).hexdigest()[:16] + ".bak")
    if not backup.exists():
        with backup.open("xb") as f:
            f.write(original)
    if backup.read_bytes() != original:
        raise RuntimeError("Błąd kopii ustawień.")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        f.write(updated)
        f.flush()
        os.fsync(f.fileno())
    try:
        closed()
        if config.read_bytes() != original:
            raise RuntimeError("Plik zmienił się. Przerwano.")
        os.replace(f.name, config)
    finally:
        Path(f.name).unlink(missing_ok=True)
    if config.read_bytes() != updated:
        raise RuntimeError("Nie udało się potwierdzić zapisu.")
    print("Zapisano ustawienia. Kopia w", backup)
    print("Uruchom ponownie The Bat!.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--mail-root", type=Path, required=True,
                        help="Pełna ścieżka katalogu roboczego z plikiem TBPlugin.INI")
    args = parser.parse_args()
    try:
        install(args.mail_root, args.remove)
    except subprocess.CalledProcessError:
        raise SystemExit("Zamknij The Bat! i ponownie uruchom instalator.")
    except (RuntimeError, OSError, ValueError) as exc:
        raise SystemExit(str(exc))
