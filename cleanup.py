"""Lokalne reguły i dziennik potwierdzonych przeniesień konta Konto Demo."""
from contextlib import contextmanager
from dataclasses import replace
from email.utils import parseaddr
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from threading import RLock


DATABASE = Path(__file__).with_name("cleanup.local.sqlite3")
ACCOUNT = "Konto Demo"


def target(value):
    value = value.strip().casefold()
    local, sep, domain = value.partition("@")
    if not sep or len(value) > 254 or (local and not re.fullmatch(
            r"[a-z0-9!#$%&'*+/=?^_{}|~.-]{1,64}", local)):
        raise ValueError("Podaj sam adres e-mail albo domenę poprzedzoną znakiem @.")
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("Niepoprawna domena.") from None
    if ("." not in domain or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s)
                                 for s in domain.split("."))):
        raise ValueError("Niepoprawna domena.")
    return local + "@" + domain


def address(row):
    try:
        addr = target(parseaddr(row.sender)[1])
        return None if addr.startswith("@") else addr
    except (ValueError, IndexError):
        return None


def key(addr):
    return sha256(addr.encode()).hexdigest() if addr else None


class Cleanup:
    def __init__(self, path=":memory:"):
        self.lock = RLock()
        self.db = sqlite3.connect(path, timeout=5, check_same_thread=False, isolation_level=None)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS rules (target TEXT PRIMARY KEY, action TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history (
                digest TEXT PRIMARY KEY, batch TEXT NOT NULL, num INTEGER NOT NULL,
                vote TEXT, restored INTEGER NOT NULL DEFAULT 0);
        """)

    @contextmanager
    def writing(self):
        # Serializuje też zmiany z innych procesów MCP, od kontroli do zapisu.
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def set_rule(self, value, action, confirmed):
        value = target(value)
        if confirmed is not True or action not in ("protect", "suggest", "forget"):
            raise ValueError("Wymagana wyraźna zgoda na zmianę reguły.")
        if value.startswith("@") and action == "suggest":
            raise ValueError("Sugestie można włączyć tylko dla konkretnego adresu.")
        with self.writing():
            if action == "forget":
                self.db.execute("DELETE FROM rules WHERE target=?", (value,))
                self.db.execute("UPDATE history SET vote=NULL WHERE vote=?", (key(value),))
            else:
                self.db.execute("INSERT OR REPLACE INTO rules VALUES (?,?)", (value, action))
        return dict(account=ACCOUNT, target=value, action=action)

    def rules(self):
        with self.lock:
            return dict(self.db.execute("SELECT target,action FROM rules ORDER BY target"))

    def candidates(self, rows):
        with self.lock:
            rules = self.rules()
            learned = {r[0] for r in self.db.execute(
                "SELECT vote FROM history WHERE restored=0 AND vote IS NOT NULL "
                "GROUP BY vote HAVING count(*)>=2")}
            restored = {r[0] for r in self.db.execute("SELECT digest FROM history WHERE restored=1")}
        for row in rows:
            if not (row.ad_hint or row.possible_offer) or row.fingerprint in restored:
                continue
            addr = address(row)
            if not addr:
                continue
            domain = addr.split("@")[1]
            if rules.get(addr) == "protect" or any(
                    rules.get("@" + ".".join(domain.split(".")[i:])) == "protect"
                    for i in range(domain.count("."))):
                continue
            if row.ad_hint:
                yield row
            elif rules.get(addr) == "suggest" or key(addr) in learned:
                yield replace(row, ad_hint="Znany nadawca reklam i sygnał oferty lub wysyłki masowej")

    def record(self, batch, number, row, *, learn_ad=True):
        self.db.execute("INSERT OR REPLACE INTO history(digest,batch,num,vote) VALUES (?,?,?,?)",
                        (row.fingerprint, batch, number, key(address(row)) if learn_ad else None))

    def batches(self):
        with self.lock:
            return [dict(batch_id=b, count=n) for b, n in self.db.execute(
                "SELECT batch,count(*) FROM history WHERE restored=0 GROUP BY batch "
                "ORDER BY max(rowid) DESC LIMIT 20")]

    def entries(self, batch):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT digest FROM history WHERE batch=? AND restored=0 ORDER BY num", (batch,))]

    def pending_batches(self, digests):
        """Odszukaj partię dla każdej pozycji z ograniczonego podglądu Kosza."""
        if not digests:
            return {}
        placeholders = ",".join("?" for _ in digests)
        with self.lock:
            return dict(self.db.execute(
                f"SELECT digest,batch FROM history WHERE restored=0 AND digest IN ({placeholders})",
                tuple(digests)))

    def previously_moved(self, digest):
        with self.lock:
            return self.db.execute("SELECT 1 FROM history WHERE digest=?", (digest,)).fetchone() is not None

    def restored(self, batch, digest):
        if self.db.execute("UPDATE history SET restored=1,vote=NULL "
                           "WHERE batch=? AND digest=? AND restored=0", (batch, digest)).rowcount != 1:
            raise RuntimeError("Pozycja nie należy już do wybranej partii.")
