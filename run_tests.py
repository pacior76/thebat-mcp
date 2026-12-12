"""Testy lokalne z blokadą dostępu do rzeczywistej instalacji The Bat!."""
import sys
import unittest


def guard(event, args):
    if event == "subprocess.Popen":
        command = f"{args[0]} {args[1]}".casefold()
        if any(s in command for s in ("thebat64.exe", "thebat32.exe", "thebat.exe",
                                      "tblauncher", "/exportu=", "/mailu=", "confirm_reply.py")):
            raise AssertionError("Próba użycia rzeczywistego klienta poczty w teście.")
    if event == "winreg.OpenKey" and "rit\\the bat!" in str(args[1]).casefold():
        raise AssertionError("Próba otwarcia konfiguracji The Bat! w teście.")


if __name__ == "__main__":
    sys.addaudithook(guard)
    suite = unittest.defaultTestLoader.discover(".")
    if not suite.countTestCases():
        raise SystemExit("Nie znaleziono testów. Uruchom w katalogu wtyczki.")
    result = unittest.TextTestRunner(verbosity=2 if "-v" in sys.argv else 1).run(suite)
    raise SystemExit(not result.wasSuccessful())
