"""Raport na żądanie z nagłówków. Bez trwałego indeksu i zmian w poczcie."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesHeaderParser
import re

from cleanup import ACCOUNT
from search import Header, WARSAW, _headers, header_from_message
from thebat_export import AD_SCAN_LIMIT, export_file, installed_exe

SENT_LIMIT = 100
_ID = re.compile(r"<[^<>\s@]+@[^<>\s@]+>")
_ROBOT = re.compile(r"^(?:no[._-]?reply|do[._-]?not[._-]?reply|mailer-daemon|postmaster|"
                    r"notifications?|newsletter|robot|automat)(?:[+._-]|@)", re.I)
_SECURITY = re.compile(r"\b(?:alert bezpieczeństwa|security alert|nowe logowanie|"
                       r"zmiana hasła|podejrzana aktywność|nieudane logowanie)\b", re.I)
_CODE = re.compile(r"\b(?:kod(?:u|em)?|otp|hasło|password|verification code|passcode|"
                   r"jednorazow\w*|2fa|(?:dane|link) do logowania|dane dostępowe)\b", re.I)
_ACTION = re.compile(r"\?|\b(?:proszę|prosimy|prośba|prośbą|pytanie|zapytanie|"
                     r"potrzebuję|odpowiedz|odpowiedź do|daj znać|potwierdź|"
                     r"wymaga odpowiedzi|please|request|question|action required)\b", re.I)
_DATE = re.compile(r"\b(?:pilne|termin\w*|spotkani\w*|wizyta|zaproszenie|wezwanie|"
                   r"do podpisu|do zatwierdzenia|przypomnienie|deadline|urgent|meeting)\b", re.I)
_NOTICE = re.compile(r"\b(?:potwierdzeni\w*|faktur\w*|paragon\w*|zamówieni\w*|płatnoś\w*|"
                     r"transakcj\w*|przesyłk\w*|dostaw\w*|paczka|powiadomieni\w*|"
                     r"zestawieni\w*|automatyczna odpowiedź|out of office|delivery failed|"
                     r"undeliverable|e-recepta|został[ao]? wysłan\w*)\b", re.I)
_REPLY = re.compile(r"^(?:re|odp|fw|fwd|pd)(?:\[\d+\])?\.?\s*:", re.I)
_RE_PREFIX = re.compile(r"^(?:(?:re|odp)(?:\[\d+\])?\.?\s*:\s*)+", re.I)
_FORWARD = re.compile(r"^(?:fw|fwd|pd)\.?\s*:", re.I)
_THANKS = re.compile(r"^(?:(?:re|odp)\.?:\s*)*(?:dziękuj\w*|podziękowani\w*|thanks?|"
                     r"thank you|ok(?:ay)?[.! ]*$|w porządku[.! ]*$)", re.I)


@dataclass(frozen=True)
class Letter:
    header: Header
    author: str
    recipients: tuple[str, ...]
    reply_to: str
    mid: str
    parent: str
    bulk: bool
    automatic: bool
    author_name: str = ""
    recipient_name: str = ""
    has_copy_recipients: bool = False


def _mailboxes(msg, key):
    fields = msg.get_all(key, [])
    if len(fields) != 1 or fields[0].defects:
        return ()
    return tuple(a for a in fields[0].addresses if a.username and a.domain)


def _single_address(mailboxes):
    return mailboxes[0].addr_spec.casefold() if len(mailboxes) == 1 else ""


def parse_letter(block, position):
    msg = BytesHeaderParser(policy=policy.default).parsebytes(block)
    header = header_from_message(msg, block, position)
    mid = str(msg.get("Message-ID", "")).strip()
    if len(msg.get_all("Message-ID", [])) != 1 or not _ID.fullmatch(mid):
        mid = ""
    # Tylko bezpośredni poprzednik. Wspólny przodek nie zamyka obu gałęzi rozmowy.
    field = "In-Reply-To" if "In-Reply-To" in msg else "References"
    ids = _ID.findall(str(msg.get(field, "")))
    parent = ids[-1] if (ids and len(msg.get_all(field)) == 1
                         and (field == "References" or len(ids) == 1)) else ""
    senders, recipients = _mailboxes(msg, "From"), _mailboxes(msg, "To")
    author = _single_address(senders)
    bulk = ("List-ID" in msg or "List-Unsubscribe" in msg or
            (author == "newsletter@social.example.invalid" and not parent and "?" in header.subject) or
            str(msg.get("Precedence", "")).strip().lower() in {"bulk", "list", "junk"})
    automatic = (not author or bool(_ROBOT.search(author))
                 or str(msg.get("Auto-Submitted", "no")).strip().lower() != "no"
                 or "X-Autoreply" in msg or "X-Autorespond" in msg
                 or bool(re.search(r"automatyczna odpowiedź|out of office|auto.?reply", header.subject, re.I)))
    return Letter(header, author, tuple(a.addr_spec.casefold() for a in recipients),
                  _single_address(_mailboxes(msg, "Reply-To")), mid, parent, bulk, automatic,
                  senders[0].display_name if len(senders) == 1 else "",
                  recipients[0].display_name if len(recipients) == 1 else "",
                  any(str(value).strip() for key in ("Cc", "Bcc") for value in msg.get_all(key, [])))


def _load(exe, sent=False):
    limit = SENT_LIMIT if sent else AD_SCAN_LIMIT
    folder = "Sent" if sent else "Inbox"
    with export_file(exe, ACCOUNT, folder, inbox_only=not sent, report_sent=sent,
                     latest=limit, timeout=45) as path:
        blocks = list(_headers(path))
        if len(blocks) > limit:
            raise ValueError("The Bat! przekroczył limit eksportu raportu.")
        return [parse_letter(block, -n) for n, block in enumerate(reversed(blocks), 1)]


def _stamp(item):
    return item.header.sent.astimezone(timezone.utc)


def _entry(item, *, sent=False):
    row = item.header.result(None if sent else ACCOUNT)
    if sent:
        row.pop("sender")
        row["recipient"] = item.recipients[0]
    if _CODE.search(item.header.subject):
        row["subject"] = "Wiadomość z kodem lub danymi dostępu (temat ukryty)"
    return row


def _category(item, ads):
    subject = item.header.subject
    if _SECURITY.search(subject):
        return "security"
    if item.header.fingerprint in ads:
        return "ads"
    if item.bulk:
        return "newsletters"
    if _CODE.search(subject):
        return "notifications"
    if _DATE.search(subject):
        return "dates"
    if item.automatic or _NOTICE.search(subject):
        return "notifications"
    return "correspondence"


def _daily(incoming, ads, limit):
    groups = {name: [] for name in ("security", "dates", "correspondence", "notifications",
                                    "newsletters", "ads")}
    for msg in incoming:
        groups[_category(msg, ads)].append(msg)
    return dict(total=len(incoming), counts={name: len(items) for name, items in groups.items()},
                messages={name: [_entry(m) for m in items[:limit]]
                          for name, items in groups.items() if name not in ("newsletters", "ads")})


def _linked(parent, child):
    return (not child.automatic and not child.bulk and _stamp(child) >= _stamp(parent)
            and child.author in parent.recipients
            and (parent.reply_to or parent.author) in child.recipients)


def _alternate_reply(original, reply):
    """Rozpoznaj ciągłość rozmowy, bez utożsamiania dwóch adresów nadawcy."""
    title = _RE_PREFIX.sub("", original.header.subject).strip().casefold()
    return (not reply.bulk and not reply.automatic and _stamp(reply) >= _stamp(original)
            and len(original.recipients) == 1 and reply.author not in original.recipients
            and reply.author != original.author and reply.recipients == (original.author,)
            and (original.reply_to or original.author) == original.author
            and bool(title and _RE_PREFIX.match(reply.header.subject))
            and _RE_PREFIX.sub("", reply.header.subject).strip().casefold() == title)


def _open_threads(incoming, sent, ads, now, wait_days, limit, *, morning=False):
    # Nie uznawaj dopasowania tylko po temacie ani na podstawie automatycznej odpowiedzi.
    known = Counter(m.mid for m in incoming + sent if m.mid)
    parents = {m.mid: m for m in incoming + sent if m.mid and known[m.mid] == 1}
    answered = set()
    for children, opposite in ((sent, incoming), (incoming, sent)):
        opposite_ids = {m.mid for m in opposite if m.mid}
        for child in children:
            parent = parents.get(child.parent)
            if parent and child.parent in opposite_ids and _linked(parent, child):
                answered.add(parent.mid)

    # Przy innym adresie szukamy także późniejszej odpowiedzi właściciela
    # skrzynki do tego nadawcy. Bez niej zachowujemy osobną sugestię weryfikacji.
    sent_ids = {m.mid for m in sent if m.mid}
    alternatives = {}
    for reply in incoming:
        original = parents.get(reply.parent)
        if (original and original.mid in sent_ids and original.mid not in answered
                and reply.mid in parents and _alternate_reply(original, reply)):
            if reply.mid in answered:
                answered.add(original.mid)
            else:
                alternatives.setdefault(original.mid, reply)

    todo, waiting, uncertain = [], [], []
    alternate_ids = set()
    for outbound, items in ((True, sent), (False, incoming)):
        for msg in items:
            title = msg.header.subject
            if (not title or len(msg.recipients) != 1 or msg.author in msg.recipients
                    or msg.mid in answered or msg.automatic or msg.bulk
                    or _category(msg, ads) not in ("dates", "correspondence")
                    or _NOTICE.search(title) or _THANKS.search(title)):
                continue
            age = (now - _stamp(msg)).days
            request = bool(_ACTION.search(title))
            if outbound:
                follow_up = morning and request and _RE_PREFIX.match(title) and msg.parent
                if age < wait_days or _ROBOT.search(msg.recipients[0]) or (_REPLY.match(title) and not follow_up):
                    continue
                if msg.mid in alternatives:
                    candidate = alternatives[msg.mid]
                    alternate_ids.add(candidate.mid)
                    uncertain.append(dict(recipient=msg.recipients[0], reply=_entry(candidate),
                                          reason="Odpowiedź w wątku z innego adresu. Sprawdź nadawcę."))
                    continue
            elif msg.mid in alternate_ids:
                # Odpowiedź jest już w osobnej sekcji, nie powtarzaj jej jako zadania.
                continue
            elif (_FORWARD.match(title) and not request) or not (
                    request or _DATE.search(title) or msg.parent or _REPLY.match(title)):
                continue
            info = _entry(msg, sent=outbound)
            info.update(age_days=age, reason=("pytanie lub prośba w temacie" if request else
                        "termin lub spotkanie" if _DATE.search(title) else
                        "wysłana wiadomość" if outbound else "odpowiedź w rozmowie"),
                        thread_id_available=bool(msg.mid and known[msg.mid] == 1))
            (waiting if outbound else todo).append(info)
    waiting.sort(key=lambda r: -r["age_days"])
    return dict(status="ok", needs_reply_count=len(todo), needs_reply=todo[:limit],
                waiting_count=len(waiting), waiting=waiting[:limit], wait_days=wait_days,
                alternate_reply_count=len(uncertain), alternate_replies=uncertain[:limit],
                note="Możliwe sprawy do sprawdzenia. Brak powiązanej odpowiedzi w badanym zakresie "
                     "nie oznacza, że nikt nie odpisał. Wnioski wyłącznie z nagłówków.")


def distinct_sent(inbox, sent):
    """Odrzuć eksport Wysłanych, który wygląda na awaryjny eksport Odebranych."""
    hashes = {m.header.fingerprint for m in inbox}
    identifiers = {m.mid for m in inbox if m.mid}
    overlap = sum(m.header.fingerprint in hashes or m.mid in identifiers for m in sent)
    return bool(sent and 2 * overlap < len(sent))


def briefing(store, mode="both", days=14, wait_days=None, limit=10, *, now=None):
    if wait_days is None:
        wait_days = 3 if mode == "morning" else 2
    if (mode not in ("daily", "replies", "both", "morning") or type(days) is not int or not 1 <= days <= 31
            or type(wait_days) is not int or not 0 <= wait_days <= 31
            or type(limit) is not int or not 1 <= limit <= 30):
        raise ValueError("Nieprawidłowe parametry raportu.")
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    exe = installed_exe()
    inbox = _load(exe)
    warnings = []
    result = dict(account=ACCOUNT, as_of=now.astimezone(WARSAW).isoformat(),
                  scanned_inbox=len(inbox), warnings=warnings)

    def window(rows, span, name, cap):
        valid = [m for m in rows if m.header.sent and _stamp(m) <= now]
        if len(valid) < len(rows):
            warnings.append(f"{name} — pominięto {len(rows)-len(valid)} bez poprawnej daty lub z przyszłości.")
        start = now - timedelta(days=span)
        if len(rows) == cap:
            warnings.append(f"{name} — osiągnięto limit {cap} wiadomości. Zakres może być niepełny.")
        return sorted((m for m in valid if _stamp(m) >= start), key=_stamp, reverse=True)

    incoming = window(inbox, 1 if mode == "daily" else days, "Odebrane", AD_SCAN_LIMIT)
    ads = {r.fingerprint for r in store.candidates([m.header for m in incoming])}
    if mode != "replies":
        result["last_24_hours"] = _daily(
            [m for m in incoming if now - _stamp(m) <= timedelta(hours=24)], ads, limit)
    if mode != "daily":
        result["lookback_days"] = days
        try:
            sent = _load(exe, sent=True)
            result["scanned_sent"] = len(sent)
            # /EXPORTU może zwrócić Inbox, jeśli nie odnajdzie wskazanego folderu.
            if not distinct_sent(inbox, sent):
                raise ValueError("Nie można odróżnić Wysłanych od Odebranych.")
        except (OSError, RuntimeError, ValueError):
            result["replies"] = dict(status="unavailable")
            warnings.append("Nie potwierdzono odrębnego eksportu Wysłanych. Pominięto ocenę odpowiedzi.")
        else:
            outgoing = window(sent, days, "Wysłane", SENT_LIMIT)
            result["replies"] = _open_threads(incoming, outgoing, ads, now, wait_days, limit,
                                              morning=mode == "morning")
    if mode == "morning":
        daily, replies = result["last_24_hours"], result["replies"]
        result["priorities"] = dict(security=daily["counts"]["security"], dates=daily["counts"]["dates"],
                                    needs_reply=replies.get("needs_reply_count"),
                                    follow_up=replies.get("waiting_count"), wait_days=wait_days,
                                    scheduled=False)
        for row in replies.get("waiting", []):
            row["follow_up_since"] = (datetime.fromisoformat(row["date"]).astimezone(timezone.utc)
                                      + timedelta(days=wait_days)).astimezone(WARSAW).isoformat()
        if wait_days >= days:
            warnings.append("Okres oczekiwania obejmuje cały badany zakres. Wydłuż zakres raportu.")
    return result
