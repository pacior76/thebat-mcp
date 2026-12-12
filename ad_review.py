"""Jednorazowy wybór z ostatniego przeglądu w tym procesie MCP."""
from collections import Counter
from dataclasses import dataclass, replace
from secrets import token_hex
from threading import Lock
from time import monotonic

from cleanup import ACCOUNT, Cleanup
from messages import parse_message_ref
from search import Header, fold_polish, header_filter
from trash_bridge import (Bridge, CHECK, MOVE, CHECK_TRASH, RESTORE, MAX_LOOKUP,
                          LOCATE_LIMIT, TransferTimeout, UnconfirmedMove)
from thebat_export import (AD_SCAN_LIMIT, read_inbox, read_trash, inbox_fingerprints,
                           trash_fingerprints)

SELECTION_LIMIT = 50


@dataclass(frozen=True)
class SelectedMessage:
    fingerprint: str
    position: int = 0


def _folder_states(lookup, digests):
    states = {}
    for start in range(0, len(digests), LOCATE_LIMIT):
        chunk = digests[start:start+LOCATE_LIMIT]
        flags = lookup(chunk)
        if not isinstance(flags, list) or len(flags) != len(chunk):
            raise RuntimeError("Niepełna odpowiedź modułu poczty.")
        states.update(zip(chunk, flags, strict=True))
    return states


def _gone_from_source(lookup, verified):
    states = _folder_states(lookup, sorted(verified))
    return {d for d, state in states.items() if state in ("deleted", "not_found")}


def _trash_window(size):
    # Zostaw miejsce na inne maile trafiające do Kosza w trakcie operacji.
    return max(20, size + 10)


def _locate_all(bridge, digests, *, trash=False):
    """Tylko wyszukanie pozycji dzielimy na pakiety obsługiwane przez TBP."""
    if not 1 <= len(digests) <= SELECTION_LIMIT or len(set(digests)) != len(digests):
        raise ValueError("Nieprawidłowa liczba lub powtarzające się skróty wiadomości.")
    offsets = []
    for start in range(0, len(digests), LOCATE_LIMIT):
        chunk = digests[start:start+LOCATE_LIMIT]
        found = bridge.locate(chunk, trash=trash)
        if len(found) != len(chunk):
            raise ValueError("Brakuje pozycji w module pocztowym.")
        offsets.extend(found)
    if (len(set(offsets)) != len(offsets) or
            any(type(n) is not int or not 1 <= n <= MAX_LOOKUP for n in offsets)):
        raise ValueError("Niejednoznaczne pozycje w folderze. Przerwano przed przeniesieniem.")
    return offsets


def _selected_digests(account, refs):
    if account != ACCOUNT or not 1 <= len(refs) <= SELECTION_LIMIT:
        raise ValueError("Wskaż od 1 do 50 wiadomości z Odebranych konta Konto Demo.")
    digests = [parse_message_ref(account, ref)[1] for ref in refs]
    if len(set(digests)) != len(digests):
        raise ValueError("Ta sama wiadomość występuje w wyborze więcej niż raz.")
    return digests


def _checked_rows(bridge, selected, *, trash=False):
    digests = [row.fingerprint for _, row in selected]
    offsets = _locate_all(bridge, digests, trash=trash)
    resolved = [(i, replace(row, position=-offset))
                for (i, row), offset in zip(selected, offsets, strict=True)]
    resolved.sort(key=lambda pair: pair[1].position)
    for _, row in resolved:
        bridge.request(CHECK_TRASH if trash else CHECK, -row.position, row.fingerprint)
    return resolved


def verify_moves(account, limit, digests, reverse=False):
    """Jeden niezależny odczyt każdego folderu dla całej grupy."""
    inbox = Counter(inbox_fingerprints(account, limit))
    trash = Counter(trash_fingerprints(100 if reverse else _trash_window(len(digests))))
    src, dst = (trash, inbox) if reverse else (inbox, trash)
    if not reverse and not inbox and limit > len(digests):
        return set()
    return {h for h in digests if not src[h] and dst[h] == 1}


class Review:
    def __init__(self, account, database=":memory:"):
        self.account = account
        self.store = Cleanup(database) if account == ACCOUNT else None
        self.lock = Lock()
        self.preview_id = None
        self.rows = ()
        self.expires = 0
        self.undo_id = None

    def preview(self, recent: list[Header]):
        counts = Counter(row.fingerprint for row in recent)
        with self.lock:
            rows = (tuple(self.store.candidates(recent)) if self.store else
                    tuple(row for row in recent if row.ad_hint))
            self.rows = rows
            self.limit = len(recent)
            self.unique = counts
            self.expires = monotonic() + 600
            self.preview_id = token_hex(16) if rows else None
            return self.preview_id, [
                dict(row.result(self.account), reason=row.ad_hint) for row in rows
            ]

    def _resolve(self, bridge, selected):
        # Eksport jest źródłem numeracji użytkownika i inicjalizuje bazę folderu.
        # Pozycje obiektów ITBPMessageList mogą się od niej znacząco różnić.
        inbox = read_inbox(self.account, latest=self.limit)
        counts = Counter(r.fingerprint for r in inbox)
        allowed = {r.fingerprint: r for r in self.store.candidates(inbox)}
        digests = [row.fingerprint for _, row in selected]
        if any(counts[h] != 1 or h not in allowed for h in digests):
            raise ValueError("Brak jednoznacznego dopasowania w Odebranych. Przerwano.")
        return _checked_rows(bridge, [(i, allowed[row.fingerprint]) for i, row in selected])

    def check(self, preview_id=None, message_refs=None):
        with self.lock:
            if message_refs is not None:
                if preview_id is not None:
                    raise ValueError("Podaj tylko jeden rodzaj wyboru do sprawdzenia.")
                digests = _selected_digests(self.account, message_refs)
                bridge = Bridge()
                # Eksport otwiera folder przed ograniczonym czasowo odczytem listy
                # obiektów po restarcie. To także niezależna kontrola duplikatów.
                recent = Counter(trash_fingerprints(_trash_window(len(digests))))
                states = _folder_states(bridge.trash_states, digests)
                inbox = _folder_states(bridge.inbox_states, digests)
                for digest in digests:
                    if recent[digest] > 1:
                        states[digest] = "duplicate"
                    elif recent[digest] and states[digest] == "not_found":
                        states[digest] = "unknown"
                return dict(account=ACCOUNT, status="trash_checked", moved=0,
                            results=[dict(number=i, state=states[d], inbox_state=inbox[d])
                                     for i, d in enumerate(digests, 1)])
            bridge = Bridge()
            if preview_id is None:
                return {"status": "ready", "account": self.account}
            if not preview_id or preview_id != self.preview_id or monotonic() >= self.expires:
                raise ValueError("Nieaktualna lista.")
            if len(self.rows) > SELECTION_LIMIT:
                raise ValueError(f"Test rozpoznania obsługuje do {SELECTION_LIMIT} reklam.")
            matches = self._resolve(bridge, list(enumerate(self.rows, 1)))
            return {"status": "checked", "account": self.account, "matched": len(matches),
                    "moved": 0}

    def move(self, preview_id, numbers, confirmed):
        if self.account != "Konto Demo" or confirmed is not True:
            raise ValueError("Wymagana zgoda na przeniesienie wybranych reklam z Konto Demo.")
        with self.lock, self.store.writing():
            if not preview_id or preview_id != self.preview_id or monotonic() >= self.expires:
                raise ValueError("Lista wygasła lub została zastąpiona. Pokaż reklamy ponownie.")
            if (not 1 <= len(numbers) <= SELECTION_LIMIT or any(type(i) is not int or
                    not 1 <= i <= len(self.rows) for i in numbers) or len(set(numbers)) != len(numbers)):
                raise ValueError(f"Wybierz od 1 do {SELECTION_LIMIT} różnych numerów z pokazanej listy.")
            selected = [(i, self.rows[i-1]) for i in numbers]
            if any(self.unique[row.fingerprint] != 1 or not row.fingerprint or
                   type(row.position) is not int or not -AD_SCAN_LIMIT <= row.position <= -1
                   for _, row in selected):
                raise ValueError("Nie udało się jednoznacznie rozpoznać wyboru.")
            # Najpierw starsze. Usunięcie starszej pozycji z Odebranych nie zmienia
            # indeksu nowszej liczonego od końca. Moduł ponownie sprawdza każdy skrót.
            self.preview_id = None
            bridge = Bridge()
            previous = set(trash_fingerprints(_trash_window(len(selected))))
            if any(row.fingerprint in previous for _, row in selected):
                raise ValueError("W Koszu jest już taki sam nagłówek. Przerwano przed przeniesieniem.")
            selected = self._resolve(bridge, selected)
            return self._transfer(bridge, selected, token_hex(16), self.expires, self.limit)

    def move_selected(self, message_refs, confirmed):
        if confirmed is not True:
            raise ValueError("Wymagane jest polecenie przeniesienia tych wiadomości do Kosza.")
        digests = _selected_digests(self.account, message_refs)
        with self.lock, self.store.writing():
            # Eksport otwiera folder przed odczytem obiektów. O wyborze decyduje
            # pełny skrót w aktywnej liście The Bat!, także gdy pozycja się zmieniła.
            recent = inbox_fingerprints(ACCOUNT, _trash_window(len(digests)))
            bridge = Bridge()
            recent_trash = set(trash_fingerprints(_trash_window(len(digests))))
            active = _folder_states(bridge.inbox_states, digests)
            if not recent or any(active[d] not in ("read", "unread") for d in digests):
                raise ValueError("Brak jednoznacznej aktywnej wiadomości w Odebranych.")
            states = _folder_states(bridge.trash_states, digests)
            if any(d in recent_trash or states[d] not in ("not_found", "deleted") for d in digests):
                raise ValueError("W Koszu jest już pasująca wiadomość lub jej stan jest niepewny.")
            selected = _checked_rows(bridge, list(enumerate(map(SelectedMessage, digests), 1)))
            return self._transfer(bridge, selected, token_hex(16), monotonic() + 600,
                                  len(recent), learn_ad=False)

    def preview_restore(self, batch_id=None, *, sender="", subject="", date_from=None,
                        date_to=None, all_batches=False):
        if self.account != ACCOUNT:
            raise ValueError("Cofanie dotyczy tylko konta Konto Demo.")
        with self.lock:
            self.undo_id = None
            if type(all_batches) is not bool or (batch_id is not None and all_batches):
                raise ValueError("Wybierz konkretną partię albo wyszukiwanie we wszystkich partiach.")
            filtered = bool(sender or subject or date_from is not None or date_to is not None)
            matches = header_filter(subject, sender, date_from, date_to, fold=fold_polish) if filtered else None
            across = batch_id is None and (filtered or all_batches)
            batches = self.store.batches()
            if not batches:
                return dict(account=ACCOUNT, batches=[], messages=[], preview_id=None,
                            scanned=0, unavailable=0, matched_batches=0)
            batch = None if across else (batch_id or batches[0]["batch_id"])
            digests = self.store.entries(batch) if batch else []
            if not across and not digests:
                raise ValueError("Nie ma takiej partii do przywrócenia.")
            # Jeden eksport niezależnie od liczby partii. Do czatu trafiają tylko
            # zgodne nagłówki z niecofniętych wpisów lokalnego dziennika.
            trash = read_trash()
            counts = Counter(r.fingerprint for r in trash)
            index = {r.fingerprint: r for r in trash}
            if across:
                owners = self.store.pending_batches(list(index))
                digests = [h for h in index if h in owners]
            else:
                owners = dict.fromkeys(digests, batch)
            if matches:
                digests = [h for h in digests if h in index and matches(index[h])]
            available = [h for h in digests if counts[h] == 1]
            self.undo_rows = [index[h] for h in available]
            self.undo_batches = {h: owners[h] for h in available}
            self.undo_id = token_hex(16) if self.undo_rows else None
            self.undo_expires = monotonic() + 600
            return dict(account=ACCOUNT, batches=batches, batch_id=batch, preview_id=self.undo_id,
                        scanned=len(trash), matched_batches=len(set(self.undo_batches.values())),
                        unavailable=len(digests)-len(available),
                        messages=[row.result() for row in self.undo_rows])

    def restore(self, preview_id, numbers, confirmed):
        if self.account != ACCOUNT or confirmed is not True:
            raise ValueError("Wymagana zgoda na przywrócenie do Odebranych Konto Demo.")
        with self.lock, self.store.writing():
            if not preview_id or preview_id != self.undo_id or monotonic() >= self.undo_expires:
                raise ValueError("Nieaktualny podgląd cofania.")
            if (not 1 <= len(numbers) <= SELECTION_LIMIT or any(type(i) is not int or
                    not 1 <= i <= len(self.undo_rows) for i in numbers)
                    or len(set(numbers)) != len(numbers)):
                raise ValueError("Nieprawidłowy wybór do przywrócenia.")
            self.undo_id = None
            selected = [(i, self.undo_rows[i-1]) for i in numbers]
            digests = [row.fingerprint for _, row in selected]
            owners = {h: self.undo_batches[h] for h in digests}
            if self.store.pending_batches(digests) != owners:
                raise ValueError("Historia zmieniła się od podglądu.")
            bridge = Bridge()
            trash = Counter(trash_fingerprints(100))
            inbox = set(inbox_fingerprints(ACCOUNT, AD_SCAN_LIMIT))
            if any(trash[h] != 1 or h in inbox for h in digests):
                raise ValueError("Nie można jednoznacznie rozpoznać wiadomości w Koszu.")
            if _gone_from_source(bridge.inbox_states, digests) != set(digests):
                raise ValueError("Odebrane zawierają aktywny lub niejednoznaczny wpis. Przerwano.")
            resolved = _checked_rows(bridge, selected, trash=True)
            batches = set(owners.values())
            batch = next(iter(batches)) if len(batches) == 1 else None
            return self._transfer(bridge, resolved, batch, self.undo_expires,
                                  AD_SCAN_LIMIT, restore_batches=owners)

    def _transfer(self, bridge, selected, batch, expires, inbox_limit, *, restore_batches=None, learn_ad=True):
        # Moduł potwierdza każde przesunięcie osobno. Po niepewnym wyniku
        # przed kolejnym poleceniem natychmiast sprawdzamy oba eksporty.
        reverse = restore_batches is not None
        done, pending = [], []
        read = set()
        unread = set()
        action = "restored" if reverse else "moved"
        result = dict(account=ACCOUNT, batch_id=batch, destination="Odebrane" if reverse else "Kosz")
        def read_status():
            if reverse:
                return {}
            return dict(read_confirmed=sorted(read.intersection(done)),
                        unread=sorted(unread), read_unconfirmed=sorted(set(done) - read - unread))

        for index, (i, row) in enumerate(selected):
            problem = None
            delayed = None
            timed_out = False
            try:
                if monotonic() >= expires:
                    raise RuntimeError("Upłynął czas ważności listy.")
                ok = bridge.request(RESTORE if reverse else MOVE, -row.position, row.fingerprint)
                if not reverse and ok is True:
                    read.add(i)
                pending.append((i, row))
                if index + 1 < len(selected):
                    continue
            except UnconfirmedMove:
                pending.append((i, row))
                if not reverse:
                    delayed = i
            except TransferTimeout as exc:
                # Skutek mógł już nastąpić. Nie wykonuj kolejnych operacji zapisu.
                pending.append((i, row))
                timed_out, problem = True, str(exc)
            except (OSError, RuntimeError, ValueError) as exc:
                problem = str(exc)
            interrupted = problem is not None and not timed_out
            if pending:
                try:
                    verified = verify_moves(self.account, inbox_limit,
                                            [r.fingerprint for _, r in pending], reverse)
                    if verified:
                        lookup = bridge.trash_states if reverse else bridge.inbox_states
                        removed = _gone_from_source(lookup, verified)
                        if removed != verified:
                            problem = "Folder źródłowy nadal zawiera aktywny lub niejednoznaczny wpis."
                        verified = removed
                except (OSError, RuntimeError, ValueError) as exc:
                    verified, problem = set(), str(exc)
                for number, item in pending:
                    if item.fingerprint not in verified:
                        problem = problem or "Nie potwierdzono wyniku w obu folderach."
                        continue
                    if reverse:
                        self.store.restored(restore_batches[item.fingerprint], item.fingerprint)
                    else:
                        self.store.record(batch, number, item, learn_ad=learn_ad)
                        if number == delayed:
                            try:
                                if bridge.mark_pending(item.fingerprint) is True:
                                    read.add(number)
                            except (OSError, RuntimeError, ValueError):
                                # Nie powtarzaj przeniesienia ani zmiany flagi.
                                pass
                    done.append(number)
                if not reverse:
                    missing = {item.fingerprint: n for n, item in pending if n in done and n not in read}
                    if missing:
                        try:
                            states = _folder_states(bridge.trash_states, list(missing))
                        except (OSError, RuntimeError, ValueError):
                            states = {}
                        for digest, state in states.items():
                            if state == "read":
                                read.add(missing[digest])
                            elif state == "unread":
                                unread.add(missing[digest])
            if problem:
                unclear = [n for n, _ in pending if n not in done]
                if interrupted:
                    unclear.append(i)
                return dict(result, **read_status(), status="stopped", **{action: sorted(done)}, count=len(done),
                            unconfirmed=unclear[0] if unclear else None, unresolved=unclear,
                            not_attempted=[n for n, _ in selected[index+1:]], detail=problem, retry=False)
            pending.clear()
        return dict(result, **read_status(), status=action, **{action: sorted(done)}, count=len(done))
