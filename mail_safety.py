"""Lokalna analiza sygnałów ostrzegawczych, bez sieci i otwierania plików."""
from html.parser import HTMLParser
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

from cleanup import ACCOUNT
from mail_inventory import attachments, MIME_ERRORS
from messages import load_message
from search import fold_polish

_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"']{1,2048}")
_SECRET = re.compile(r"\b(?:podaj|wpisz|przeslij|wyslij|potwierdz|enter|send|verify)\b"
                     r".{0,65}\b(?:hasl\w*|pin|kod\w* (?:blik|sms)|cvv|password|otp|seed phrase)\b")
_RUSH = re.compile(r"\b(?:natychmiast|pilne|ostatnie ostrzezenie|zablokujem\w*|urgent|w ciagu 24 godzin)\b")
_BAD_EXT = re.compile(r"\.(?:exe|msi|cmd|scr|bat|com|js|vbs|lnk|hta|ps1|jar|iso|docm|xlsm)\s*$", re.I)


def _domain(value):
    return value.rpartition("@")[2].lower().rstrip(".")


def _host(url):
    try:
        return (urlsplit(url if "://" in url else "//" + url.lstrip("/")).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.label, self.href = [], [], None
        self.forms = False

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            self.forms = True
        if tag == "a" and len(self.links) < 500:
            self.href, self.label = dict(attrs).get("href") or "", []

    def handle_data(self, data):
        if self.href is not None:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, "".join(self.label).strip()))
            self.href = None


def inspect_message(message_ref):
    msg = load_message(ACCOUNT, message_ref)
    signals, hosts = {}, set()
    examined = 0
    incomplete = False

    def issue(code, description, points=1):
        signals[code] = (description, points)

    def address(key):
        values = msg.get_all(key, [])
        if len(values) == 1 and not values[0].defects and len(values[0].addresses) == 1:
            addr = values[0].addresses[0]
            if addr.username and addr.domain:
                return addr
        issue("ambiguous_sender", "Niejednoznaczny adres nadawcy lub odpowiedzi.", 2)

    author = address("From")
    reply = address("Reply-To") if "Reply-To" in msg else None
    if author and reply and _domain(author.addr_spec) != _domain(reply.addr_spec):
        issue("reply_domain", "Odpowiedź trafiłaby do innej domeny.")
    if author and "@" in author.display_name and author.addr_spec.casefold() != author.display_name.casefold():
        issue("display_address", "Adres pokazany w nazwie różni się od adresu nadawcy.", 2)
    if any(re.search(r"\b(?:dmarc|dkim|spf)\s*=\s*(?:fail|softfail)\b", str(value), re.I)
           for value in msg.get_all("Authentication-Results", [])):
        issue("authentication", "Nagłówek wskazuje problem z weryfikacją nadawcy. Sam nagłówek może być fałszywy.")

    def link(url, label):
        nonlocal examined, incomplete
        url = url.strip()
        if not url or url.lower().startswith(("mailto:", "tel:", "#", "cid:")):
            return
        if examined >= 500:
            incomplete = True
            return
        examined += 1
        if url.lower().startswith(("javascript:", "data:", "file:")):
            issue("scheme", "Odnośnik próbuje uruchomić skrypt lub otworzyć lokalne dane.", 3)
            return
        host = _host(url)
        if not host:
            issue("malformed_link", "Nie można ustalić celu odnośnika.")
            return
        hosts.add(host)
        shown = _URL.search(label)
        visible = _host(shown[0]) if shown else ""
        if not visible and re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", label):
            visible = _host(label)
        if visible and visible.removeprefix("www.") != host.removeprefix("www."):
            issue("different_link", "Widoczny adres prowadzi do innego hosta.", 2)
        if "@" in url.split("://")[-1].split("/", 1)[0].split("?", 1)[0]:
            issue("userinfo", "Odnośnik zawiera mylący prefiks przed znakiem @.", 2)
        if host in ("bit.ly", "tinyurl.com", "t.co", "cutt.ly", "is.gd"):
            issue("short_link", "Skrócony adres ukrywa stronę docelową.")
        if "xn--" in host or any(ord(c) > 127 for c in host):
            issue("idn", "Domena zawiera znaki międzynarodowe. Sprawdź jej pisownię.")
        try:
            ip_address(host)
            issue("ip", "Odnośnik prowadzi bezpośrednio do adresu IP.")
        except ValueError:
            pass

    text = [str(msg.get("Subject", ""))]
    try:
        for kind in ("plain", "html"):
            part = msg.get_body(preferencelist=(kind,))
            if not part or part.get_filename() or part.is_attachment():
                continue
            content = part.get_content()
            incomplete |= len(content) > 256000
            content = content[:256000]
            if kind == "html":
                parser = Anchors()
                parser.feed(content)
                parser.close()
                incomplete |= len(parser.links) >= 500
                for href, label in parser.links:
                    link(href, label)
                if parser.forms:
                    issue("form", "Wiadomość zawiera formularz.")
                content = re.sub(r"<[^>]{0,2048}>", " ", content)
            else:
                for match in _URL.finditer(content):
                    link(match[0], "")
            text.append(content)
        for _, name in attachments(msg):
            if _BAD_EXT.search(name) or any(c in name for c in "\u202e\u202d\u2066\u2067"):
                issue("file", "Ryzykowne rozszerzenie lub ukryty kierunek zapisu nazwy pliku.", 3)
    except MIME_ERRORS:
        incomplete = True
    words = fold_polish(" ".join(" ".join(text).split()))
    if _SECRET.search(words):
        issue("secrets", "Wiadomość zawiera prośbę o hasło lub kod autoryzacji.", 3)
    if _RUSH.search(words):
        issue("hurry", "Nadawca wywiera presję czasu.")
    score = sum(points for _, points in signals.values())
    return dict(account=ACCOUNT, message_ref=message_ref, links_checked=examined,
                different_hosts=len(hosts), incomplete=incomplete,
                assessment="high" if score >= 3 else "review" if score else "incomplete" if incomplete else "no_signals",
                signals=[dict(code=k, reason=v[0]) for k, v in signals.items()],
                note="Ocena heurystyczna. Brak sygnałów nie gwarantuje bezpieczeństwa. "
                     "Nie otwierano linków ani plików. Wątpliwe prośby sprawdź niezależnym kanałem.")
