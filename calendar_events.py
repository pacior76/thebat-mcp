"""Jednorazowy podgląd danych do połączonego Kalendarza Google w Codexie."""
from datetime import date, datetime, time, timedelta, timezone
import re
from secrets import token_hex
from threading import Lock
from time import monotonic
import unicodedata

from search import WARSAW

TTL = 600


def _local(day, at):
    wall = datetime.combine(day, at)
    local = wall.replace(tzinfo=WARSAW)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Godzina niejednoznaczna lub pominięta przy zmianie czasu. Wybierz inną.")
    return local


def event_fields(day, title, start, duration, remind_days):
    title = title.strip()
    if (not 1 <= len(title) <= 120 or any(unicodedata.category(c).startswith("C") for c in title)
            or re.search(r"\b\d{11}\b|https?://|@", title, re.I)):
        raise ValueError("Podaj krótki tytuł bez linku, adresu e-mail i numerów identyfikacyjnych.")
    if type(duration) is not int or not 1 <= duration <= 1440:
        raise ValueError("Wybierz czas trwania od 1 do 1440 minut.")
    if remind_days is not None and (type(remind_days) is not int or not 1 <= remind_days <= 28):
        raise ValueError("Wybierz powiadomienie od 1 do 28 dni wcześniej.")
    event = dict(calendar_id="primary", title=title, visibility="private",
                 attendees=[], self_attendance="omit", notify=False, add_google_meet=False,
                 reminders={"use_default": False, "overrides": []})
    if start is None:
        if duration != 30:
            raise ValueError("Czas trwania w minutach wymaga godziny rozpoczęcia.")
        first = _local(day, time.min)
        end = _local(day + timedelta(days=1), time.min)
        event.update(start_date=day.isoformat(), end_date=end.date().isoformat(),
                     transparency="transparent")
    else:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
            raise ValueError("Podaj godzinę w formacie GG:MM.")
        first = _local(day, time.fromisoformat(start))
        end = (first.astimezone(timezone.utc) + timedelta(minutes=duration)).astimezone(WARSAW)
        event.update(start_time=first.isoformat(), end_time=end.isoformat(),
                     timezone_str="Europe/Warsaw")
    reminder = None
    if remind_days is not None:
        popup = _local(day - timedelta(days=remind_days), time(9))
        minutes = int((first.timestamp() - popup.timestamp()) / 60)
        event["reminders"]["overrides"].append({"method": "popup", "minutes": minutes})
        reminder = popup.isoformat()
    window = dict(calendar_id="primary", time_min=first.isoformat(),
                  time_max=end.isoformat(), timezone_str="Europe/Warsaw")
    return event, window, reminder


class EventPlans:
    """Nie przechowuj treści maili, plików, adresów ani poświadczeń Google."""
    def __init__(self):
        self.lock = Lock()
        self.dates = {}
        self.plans = {}

    @staticmethod
    def _put(cache, value):
        now = monotonic()
        for key in [k for k, (expiry, _) in cache.items() if expiry <= now]:
            del cache[key]
        while len(cache) >= 100:
            del cache[next(iter(cache))]
        key = token_hex(16)
        cache[key] = (now + TTL, value)
        return key

    def attach(self, result, source):
        with self.lock:
            for h in result.get("deadline_hints", []):
                if h.get("date") and h["basis"] in ("explicit", "message_date_estimate"):
                    h["deadline_id"] = self._put(self.dates, (h["date"], h["basis"], source))
        return result

    def prepare(self, deadline_id, title, start=None, duration=30, remind_days=None):
        with self.lock:
            entry = self.dates.get(deadline_id)
            if not entry or monotonic() >= entry[0]:
                raise ValueError("Termin wygasł lub jest nieznany. Odczytaj źródło ponownie.")
            day, basis, source = entry[1]
            try:
                event, window, popup = event_fields(date.fromisoformat(day), title, start,
                                                    duration, remind_days)
            except OverflowError:
                raise ValueError("Data poza zakresem kalendarza.") from None
            plan = self._put(self.plans, (event, window))
            return dict(status="preview", plan_id=plan, valid_seconds=TTL, source=source,
                        basis=basis, title=event["title"], date=day, start=start,
                        end=event.get("end_time"), all_day=start is None, popup=popup,
                        timezone="Europe/Warsaw", calendar="primary", private=True, guests=[])

    def release(self, plan_id, confirmed):
        if confirmed is not True:
            raise ValueError("Wymagana zgoda na pokazany wpis.")
        with self.lock:
            entry = self.plans.pop(plan_id, None)
            if not entry or monotonic() >= entry[0]:
                raise ValueError("Podgląd wykorzystany lub wygasł. Nie ponawiaj zapisu.")
            event, window = entry[1]
        return dict(status="ready_for_google_calendar", created=False,
                    search_events=window, create_event=event)
