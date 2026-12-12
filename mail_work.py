"""Wyciągi z korespondencji, sprawy i podgląd odpowiedzi. Bez wysyłki."""
from contextlib import ExitStack
from datetime import datetime, timezone
import re
from unicodedata import normalize

from briefing import SENT_LIMIT, _CODE, distinct_sent
from cleanup import ACCOUNT
from deadlines import deadline_hints, without_quotes
from mail_inventory import MIME_ERRORS, snapshot
from messages import _body_parts, parse_message_ref
from replies import ADDRESS
from search import fold_polish, header_filter, name_matches

_ASK = re.compile(r"\b(?:prosz[eę]|prosimy|potwierd[zź]|odpowiedz|podpisz|zaplac|zapłać|"
                  r"wyślij|prześlij|uzupełnij|wypełnij|zadzwoń|dostarcz|daj znać|"
                  r"musisz|należy|konieczne jest|czy mo[gż]\w*|please|action required)\b", re.I)
_COMMIT = re.compile(r"\b(?:zobowiązuję się|prześlę|wyślę|zadzwonię|odpiszę|przygotuję|"
                     r"zrobię|dostarczę|potwierdzę|sprawdzę|we will|i will)\b", re.I)
_FACT = re.compile(r"\b(?:ustal\w+|uzgodni\w+|potwierdz\w+|przełoż\w+|zmian\w*|odwoł\w+|"
                   r"akceptuj\w+|decyzj\w+|spotkani\w+|termin\w*)\b", re.I)
_HIDDEN = re.compile(r"\b(?:pin|otp|blik|cvv|iban|pesel|token|passcode|kod sms|hasło)\b|"
                     r"(?<!\d)(?:\d[ -]?){11,}(?!\d)", re.I)
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)


def _sentences(msg, sent):
    _, current = _body_parts(msg)
    if len(current) > 256000:
        raise ValueError("Tekst przekracza limit.")
    clean = without_quotes(current)
    data = []
    for sentence in re.split(r"(?<=[.!?])\s+|[•●]\s*", clean)[:250]:
        sentence = sentence.strip()
        if len(sentence) < 5 or _HIDDEN.search(sentence) or _CODE.search(sentence):
            continue
        deadlines = deadline_hints(sentence[:2000], sent)
        category = ("request" if _ASK.search(sentence) else "commitment" if _COMMIT.search(sentence)
                    else "deadline" if deadlines else "decision" if _FACT.search(sentence)
                    else "question" if sentence.endswith("?") else "info")
        text = _LINK.sub("[link]", sentence)
        data.append(dict(kind=category, text=text[:360] + ("…" if len(text) > 360 else ""),
                         dates=deadlines[:3]))
    return data


def _points(box, row):
    msg = box.parse(row)
    if msg is None:
        return None
    try:
        return _sentences(msg, row.header.sent)
    except MIME_ERRORS:
        box.skipped["unreadable_body"] += 1
        return None


def tasks(refs):
    if not 1 <= len(refs) <= 25:
        raise ValueError("Wskaż od 1 do 25 wiadomości.")
    parsed = [parse_message_ref(ACCOUNT, ref) for ref in refs]
    keys = [digest for _, digest in parsed]
    if len(set(keys)) != len(keys):
        raise ValueError("Powtórzona wiadomość.")
    scan = max((-int(p) if p.startswith("-") else 500) for p, _ in parsed)
    items, unavailable, no_tasks = [], [], []
    with snapshot(scan) as box:
        index = {row.header.fingerprint: row for row in box.records}
        for number, digest in enumerate(keys, 1):
            if box.counts[digest] != 1:
                unavailable.append(number)
                continue
            row = index[digest]
            points = _points(box, row)
            if points is None:
                unavailable.append(number)
                continue
            actions = [p for p in points if p["kind"] in ("request", "commitment", "deadline", "question")]
            if not actions:
                no_tasks.append(number)
                continue
            for point in actions[:5]:
                owner = "sender" if point["kind"] == "commitment" else "recipient" if point["kind"] in (
                    "request", "question") else "unspecified"
                items.append(dict(number=number, source=box.metadata(row), owner=owner, **point))
            if len(actions) > 5:
                box.skipped["extra_actions"] += len(actions) - 5
        items.sort(key=lambda p: min((d["date"] for d in p["dates"] if d.get("date")), default="9999"))
        return box.report(items=items, unavailable=unavailable, no_actions=no_tasks,
                          note="Sugestie z bieżącej treści wskazanych maili. Nie utworzono zadań ani wydarzeń.")


def _contact_rows(boxes, match, query, exact):
    """Rozpoznaj adres w nagłówkach, zanim odczytana zostanie treść pierwszego maila."""
    candidates = set()
    rows_by_address = {}
    for box in boxes:
        for row in box.records:
            item = row.letter
            if not item.author or item.bulk or not match(row.header):
                continue
            if box.sent:
                if item.has_copy_recipients or len(item.recipients) != 1 or item.author == item.recipients[0]:
                    continue
                address, label = item.recipients[0], item.recipient_name
            else:
                address, label = item.author, item.author_name
            if exact:
                if address != query:
                    continue
            elif len(address) <= 254 and ADDRESS.fullmatch(address):
                local_name = address.partition("@")[0].partition("+")[0]
                if ("@" not in label and name_matches(query, label)) or name_matches(query, local_name):
                    candidates.add(address)
            rows_by_address.setdefault(address, []).append((box, row))
    return rows_by_address, sorted(candidates)


def correspondence(contact, subject="", date_from=None, date_to=None, scan=100, limit=12,
                   include_sent=True):
    query = normalize("NFC", contact.strip())
    exact = bool(ADDRESS.fullmatch(query))
    if not 2 <= len(query) <= 254 or not (exact or re.fullmatch(
            r"[^\W\d_]+(?:[ '’.-]+[^\W\d_]+)*\.?", query)):
        raise ValueError("Podaj imię, nazwisko lub pełny adres e-mail jednej osoby.")
    if exact:
        query = query.casefold()
    match = header_filter(subject, "", date_from, date_to, fold=fold_polish) if (
        subject or date_from is not None or date_to is not None) else lambda _: True
    with ExitStack() as stack:
        inbox = stack.enter_context(snapshot(scan))
        boxes = [inbox]
        warnings = []
        if include_sent:
            try:
                sent = stack.enter_context(snapshot(SENT_LIMIT, sent=True))
                if not distinct_sent([r.letter for r in inbox.records], [r.letter for r in sent.records]):
                    raise ValueError("Nie odróżniono Wysłanych.")
                boxes.append(sent)
            except (OSError, RuntimeError, ValueError):
                warnings.append("Nie potwierdzono Wysłanych. Podsumowanie obejmuje tylko Odebrane.")
        groups, candidates = _contact_rows(boxes, match, query, exact)
        resolved = query if exact else None
        if not exact and len(candidates) == 1:
            resolved = candidates[0]
        result = dict(account=ACCOUNT, contact=resolved, scanned_inbox=inbox.scanned,
                      scanned_sent=boxes[1].scanned if len(boxes) > 1 else 0, warnings=warnings,
                      skipped={("sent" if b.sent else "inbox"): b.skipped for b in boxes})
        if resolved is None:
            return dict(result, status="choose_contact" if candidates else "not_found",
                        contact_query=query, candidate_count=len(candidates), candidates=candidates[:10],
                        matched=0, timeline=[], note="Wybierz adres lub doprecyzuj nazwisko." if candidates
                        else "W podanym zakresie nie znaleziono osoby o tej nazwie.")
        rows = []
        for box, row in groups.get(resolved, ()):
            if box.counts[row.header.fingerprint] == 1:
                rows.append((box, row))
            else:
                box.skipped["ambiguous"] += 1
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        rows.sort(key=lambda x: x[1].header.sent or oldest, reverse=True)
        timeline = []
        for box, row in reversed(rows[:limit]):
            points = _points(box, row)
            if points is None:
                continue
            important = [p for p in points if p["kind"] != "info"]
            highlights = important[:3] or [p for p in points if len(p["text"]) > 15][:2] or points[:1]
            timeline.append(dict(direction="outgoing" if box.sent else "incoming",
                                 source=box.metadata(row), highlights=highlights,
                                 more_points=len(important) > len(highlights)))
        return dict(result, status="ok" if rows else "not_found", matched=len(rows), timeline=timeline,
                    note="Wybrane fragmenty bez typowych cytatów. "
                    "Różne wątki tej samej osoby mogą dotyczyć odrębnych spraw.")


def dictated(drafts, ref, body, tone="neutral", greeting=None, signature=None):
    """Codex redaguje sens polecenia, a wtyczka składa podpis i zwykły tekst."""
    if tone not in ("formal", "neutral", "friendly"):
        raise ValueError("Nieznany styl odpowiedzi.")
    for line in (greeting, signature):
        if line is not None and (len(line) > 120 or any(ord(c) < 32 for c in line)):
            raise ValueError("Zwrot i podpis muszą mieścić się w jednej linii.")
    if not body.strip() or "\0" in body:
        raise ValueError("Brak treści do podglądu.")
    opening, closing = {
        "formal": ("Szanowni Państwo,", "Z wyrazami szacunku"),
        "neutral": ("Dzień dobry,", "Pozdrawiam"),
        "friendly": ("Cześć!", "Pozdrawiam serdecznie"),
    }[tone]
    text = body.strip()
    if text[-1] not in ".!?…:»”\"":
        text += "."
    parts = [opening if greeting is None else greeting.strip(), text,
             closing + ("\n"+signature.strip() if signature and signature.strip() else "")]
    return drafts.prepare(ACCOUNT, ref, "\n\n".join(p for p in parts if p))
