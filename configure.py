"""Utwórz prywatną kopię źródeł ze wskazaną nazwą konta The Bat!."""
import argparse
from pathlib import Path
import re


FILES = """ad_review.py ads.py assistant_tools.py briefing.py build_bridge.py calendar_events.py
cleanup.py confirm_reply.py deadlines.py demo.py install_bridge.py mail_inventory.py
mail_safety.py mail_work.py messages.py pdf_attachments.py pdf_worker.py
probe.py replies.py run_tests.py search.py server.py smart_search.py test_ads.py
test_briefing.py test_cleanup.py test_deadlines.py test_install_bridge.py
test_ipc.py test_mail_tools.py test_mcp.py test_messages.py test_pdf_calendar.py
test_restore_search.py test_search.py test_selected_trash.py test_smart_search.py
thebat_export.py trash_bridge.py bridge.c test_bridge.c requirements.txt
demo.mbox""".split()


def configure(account):
    if (not re.fullmatch(r"[\w .@()+-]{1,100}", account) or account.strip() != account
            or account in (".", "..")):
        raise ValueError("Sprawdź nazwę konta. Dozwolone są litery, cyfry, spacje i znaki _.@()+-")
    root = Path(__file__).resolve().parent
    target = root / "profile.local"
    if target.exists():
        raise FileExistsError("Istnieje już profile.local. Użyj oddzielnej kopii projektu.")
    texts = {name: (root/name).read_text(encoding="utf8") for name in FILES}
    target.mkdir()
    (target/".gitignore").write_text("*\n", encoding="utf8")
    for name, content in texts.items():
        with (target/name).open("x", encoding="utf8", newline="\n") as file:
            file.write(content.replace("Konto Demo", account) if name.endswith((".py", ".c")) else content)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", help="Dokładna nazwa konta w The Bat!")
    try:
        print(configure(parser.parse_args().account))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc))
