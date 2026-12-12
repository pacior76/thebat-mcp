"""Podpowiedzi dat z polskiej treści. Nie zapisuje danych ani przypomnień."""
from datetime import date, datetime, timedelta
import re

from search import WARSAW


_MONTHS = ("stycznia lutego marca kwietnia maja czerwca lipca sierpnia września "
           "października listopada grudnia").split()
_MONTH = "|".join(_MONTHS)
_OLD = re.compile(
    r"^[ \t]*(?:-{2,}\s*(?:original message|wiadomość oryginalna|"
    r"oryginalna wiadomość|forwarded message|wiadomość przekazana)|"
    r"(?:w dniu|dnia|on)\s+[^\n]{1,400}(?:napisał[ai]?|wrote)\s*:|"
    r"(?:od|from):[^\n]{1,300}\n[ \t]*(?:wysłano|sent|data|date):|--[ \t]*$)",
    re.I | re.M,
)
_EXPLICIT = re.compile(
    r"\b(?:do(?: dnia)?|najpóźniej(?: dnia)?|termin(?: upływa| mija| płatności| odpowiedzi)?"
    r"(?: w dniu| dnia)?|spotkanie(?: w dniu)?|wizyta(?: w dniu)?)\s*[:–-]?\s*"
    rf"(?:(?P<day>\d{{1,2}})\s+(?P<month>{_MONTH})\s+(?P<year>\d{{4}})|"
    r"(?P<d>\d{1,2})(?P<sep>[./-])(?P<m>\d{1,2})(?P=sep)(?P<y>\d{4})|"
    r"(?P<iso>\d{4}-\d{2}-\d{2}))\b", re.I,
)
_RELATIVE = re.compile(
    r"\b(?:w ciągu|w terminie|w przeciągu|nie później niż w ciągu)\s+"
    r"(?P<days>\d{1,4})\s+(?:dni|dnia|dzień)\b"
    r"(?:\s+(?P<unit>roboczych|roboczego|roboczy|kalendarzowych|kalendarzowego))?"
    r"(?:\s+(?P<anchor>od (?:dnia dzisiejszego|dzisiaj|dziś|"
    r"(?:(?:daty|dnia) )?wysłania (?:tej |niniejszej )?wiadomości))\b)?", re.I,
)


def _absolute(match):
    if match["iso"]:
        return date.fromisoformat(match["iso"])
    if match["month"]:
        return date(int(match["year"]), _MONTHS.index(match["month"].casefold()) + 1,
                    int(match["day"]))
    return date(int(match["y"]), int(match["m"]), int(match["d"]))


def without_quotes(text: str) -> str:
    """Pomiń typowe cytaty i historię korespondencji."""
    prefix = _OLD.split(text, maxsplit=1)[0]
    clean = " ".join(line.strip() for line in prefix.splitlines()
                     if not line.lstrip().startswith(">"))
    return " ".join(clean.split())


def deadline_hints(text: str, sent: datetime | None) -> list[dict]:
    """Wyłącznie wyrażenie daty, bez cytowania otoczenia i danych osobowych."""
    clean = without_quotes(text[:65536])
    base = sent.astimezone(WARSAW).date() if sent and sent.tzinfo else None
    hints = []
    seen = set()
    matches = sorted([*_EXPLICIT.finditer(clean), *_RELATIVE.finditer(clean)], key=lambda m: m.start())
    for match in matches:
        hint = {"expression": match[0], "date": None}
        try:
            if match.re is _EXPLICIT:
                due = _absolute(match)
                hint["basis"] = "explicit"
            else:
                days = int(match["days"])
                if not days:
                    continue
                hint["days"] = days
                due = None
                if (match["unit"] or "").casefold().startswith("robocz"):
                    hint["basis"] = "working_days"
                elif not match["anchor"]:
                    hint["basis"] = "unknown_start"
                elif not base:
                    hint["basis"] = "missing_message_date"
                else:
                    due = base + timedelta(days=days)
                    hint.update(basis="message_date_estimate", start=base.isoformat())
            if due:
                hint["date"] = due.isoformat()
                if base and (due - base).days > 7:
                    hint["suggested_reminder"] = (due - timedelta(days=7)).isoformat()
        except (ValueError, OverflowError):
            continue
        key = (hint["basis"], hint["date"], hint.get("days"))
        if key not in seen:
            seen.add(key)
            hints.append(hint)
        if len(hints) >= 10:
            break
    return hints
