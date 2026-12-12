"""Ostrożny wybór kandydatów do przeglądu. Bez odczytu treści i otwierania linków."""

from email.utils import parseaddr
from email.message import Message
import re
from unicodedata import normalize


_PROTECTED = re.compile(
    r"^\s*(?:re|odp|fw|fwd|pd)(?:\[\d+\])?\.?\s*:|"
    r"\b(?:faktur\w*|paragon\w*|rachun\w*|zamów\w*|zamow\w*|potwierdz\w*|"
    r"przesył\w*|pacz(?:ka|kę|ki|ce|komat\w*)|kurier\w*|odbiór|odbior\w*|"
    r"płatno\w*|zapła\w*|zwrot\w*|reklamac\w*|rezerwac\w*|dostęp\w*|"
    r"alert\w*|bezpieczeń\w*|logowa\w*|weryfik\w*|hasł\w*|autoryza\w*|"
    r"dostarczo\w*|doręcze\w*|przewoźnik\w*|wysłan\w*|śledzenie|"
    r"regulamin\w*|transakcj\w*|reset\w*|aktywacj\w*|zestawieni\w*|"
    r"kod\s+(?!rabatow|promocyj)|order|invoice|receipt|delivery|password|"
    r"security|verification|payment|refund|tracking|confirmation|OTP|2FA)\b", re.I,
)
_OFFER = re.compile(
    r"\b(?:promocj\w*|wyprzedaż\w*|przecen\w*|zniżk\w*|rabat\w*|kupon\w*|"
    r"okazj\w*|kup(?:uj)?|oszczędź|zaoszczędź|taniej|gratis|sale|discount\w*|"
    r"black friday|(?:black|blik|cyber) weeks?|cyber monday|ostatnia szansa|"
    r"last minute|to się opłaca|(?:niskie|najniższe) ceny|obniż(?:yliśmy|ka|ki) cen\w*|tej ceny już nie będzie|"
    r"buy \d+ get \d+ free|promotion|special offer|limited[ -]time offer|"
    r"idealny prezent|co podarować|hity dnia|pakiet polecanych kursów|"
    r"(?:twój|porzucony) koszyk|w koszyku|ulubione produkty|"
    r"tylko do końca dnia|w korzystnej cenie|zmień smartfon|nowe plany w \w+ mobile)\b|"
    r"\bza (?:jedyne |tylko )?\d+(?:[.,]\d{1,2})?\s*zł\b|"
    r"\b\d+\s*zł (?:do odebrania|oszczędności)\b|"
    r"\b\d{1,2}\s*%\s*(?:off|taniej|rabatu)|[-−–]\s*\d{1,2}\s*%", re.I,
)
_MAILING = re.compile(
    r"(?:^|[.@_+-])(?:newsletter|promocje|marketing|offers|deals|promo|mailing|"
    r"daily-note\d*)(?:[.@_+-]|$)", re.I,
)
# Adresy kampanii zakupowych są oddzielone od potwierdzeń i śledzenia paczek.
_SHOPPING = re.compile(
    r"@(?:(?:(?:mail|deals)\.)?aliexpress\.com|newsletter\.allegro\.pl|"
    r"students\.udemy\.com|mail-pl\.nespresso\.com|bmail\.sony-europe\.com|"
    r"eu\.ph\.mc\.philips\.com)$", re.I,
)
_PRODUCT = re.compile(
    r"\b(?:zachowaliśmy to dla ciebie|masz dobry gust|lokalny towar|"
    r"przykuł\w* twoją uwagę|nadal przyciąga twoją uwagę|warto wrócić do tematu|"
    r"nadal cię (?:to )?interesuje|wciąż interesuje cię|"
    r"chcesz zdobyć nową umiejętność|ostatni dzień, aby dołączyć|"
    r"słuchawki|ekspres\w* do kawy|z kawą|twój rytuał|korzyści ze smart)\b", re.I,
)
_ALI_CAMPAIGN = re.compile(
    r"ae-(?:(?:daily-note|week-digest)\d*@mail|pick-shelf\d*@deals)\.aliexpress\.com", re.I,
)
_ALI_PRODUCTS = r"(?:nowe|świetne|polecane)\s+produkty\b"
_PRODUCT_ANNOUNCEMENT = re.compile(
    rf"^(?:już\s+)?dostępne\s*[:!–—-]\s*(?={_ALI_PRODUCTS})", re.I,
)
_ALI_ORDER_DISCOUNT = re.compile(
    r"\b\d+(?:[.,]\d{1,2})?\s*zł\s+taniej przy zamówieniach (?:od )?\d+(?:[.,]\d{1,2})?\s*zł\b", re.I,
)
_ALI_OFFER = re.compile(
    rf"\b(?:{_ALI_PRODUCTS}|bez\s+wysyłki\s+z\s+daleka|"
    r"bez\s+cła[\s.,!–—-]+bez\s+opłat|opłaty\s+importowe\s+nie\s+są\s+twoje|"
    r"czyszczenie magazynów|pasuje do twoich poprzednich zakupów|"
    r"(?:mała )?niespodzianka dla ciebie|(?:wysyłka lokalna|lokalna wysyłka) bez opłat importowych|"
    r"musiałem pogratulować[.! ]+sam zobaczysz dlaczego)\b", re.I,
)
_FREE_INSTALLMENTS = re.compile(r"\bzapłacimy za ciebie \d{1,2} rat(?:ę|y)?\b", re.I)
_EDITORIAL = re.compile(r"\b(?:przegląd roku \d{4}|okazja biznesowa|webinar\w*)\b", re.I)
_BEAUTY_GIFT = re.compile(
    r"\b(?:perfumy|zapachy|kosmetyki|zestawy)\b.{0,70}\b(?:pod choinkę|na prezent|na święta)\b", re.I,
)
# Niektóre kampanie używają sloganu zamiast nazwy firmy. Dopasuj także
# rodzaj produktu w temacie, aby sam slogan nie wystarczał.
_PITCHES = (
    (r"\b(?:światło|świetlne|bez kabli)\b", r"\b(?:oświetlenie|bez kabli|brak .{0,24}kabli)\b"),
    (r"\bwi-?fi\b", r"\bnielimitowany internet w \d+ krajach\b"),
    (r"\bstop szkodnikom\b", r"\b(?:odstraszacz|odpędzania|w korzystnej cenie)\b"),
)


def _protected_subject(title: str, addr: str) -> bool:
    if _ALI_CAMPAIGN.fullmatch(addr):
        # W zapowiedzi produktów słowo „dostępne” dotyczy towaru. Resztę
        # tematu nadal sprawdzamy pod kątem faktur, przesyłek i dostępu do konta.
        title = _PRODUCT_ANNOUNCEMENT.sub("", title, count=1)
        # Kwotowy próg rabatu zawiera „zamówieniach”. Sprawdź nadal
        # wszystkie inne wzmianki o zamówieniu i pozostałe sygnały chronione.
        title = _ALI_ORDER_DISCOUNT.sub("", title)
    if addr.casefold() == "info@email.rtveuroagd.pl":
        # Tylko obietnica pokrycia rat przez sklep. Pozostałe wezwania do
        # zapłaty i inne słowa chronione w tym samym temacie nadal obowiązują.
        title = _FREE_INSTALLMENTS.sub("", title)
    if _EDITORIAL.search(title) and not _OFFER.search(_EDITORIAL.sub("", title)):
        return True
    return bool(_PROTECTED.search(title))


def _marketing_reason(title: str, name: str, addr: str, bulk: bool) -> str | None:
    if addr.casefold() == "info@email.rtveuroagd.pl" and _FREE_INSTALLMENTS.search(title):
        return "Oferta pokrycia rat przez RTV EURO AGD"
    if addr.casefold() == "nespresso@mail-pl.nespresso.com" and re.search(
            r"\b\d+ kaw(?:y)? w prezencie\b", title, re.I):
        return "Oferta dodatkowych kaw w prezencie od Nespresso"
    if _ALI_CAMPAIGN.fullmatch(addr) and _ALI_OFFER.search(title):
        return "Kampania zakupowa AliExpress z ofertą produktów lub warunków wysyłki"
    if addr.casefold() == "newsletter@notino.pl" and _BEAUTY_GIFT.search(title):
        return "Newsletter Notino z propozycją produktów na prezent"
    offer = _OFFER.search(title)
    if addr.casefold().endswith("@lowcosters.tech") and re.search(
            r"\b(?:wsparcie szyi|głęboki sen|mięśnie i stawy)\b", title, re.I):
        return "Reklama produktu z adresu kampanii handlowej"
    if any(re.search(label, name, re.I) and re.search(product, title, re.I)
           for label, product in _PITCHES):
        return "Hasło reklamowe w nazwie nadawcy i oferta produktu w temacie"
    if _SHOPPING.search(addr) and (offer or _PRODUCT.search(title)):
        return "Przypomnienie o zakupie lub oferta z adresu marketingowego"
    if not offer:
        return None
    if bulk:
        return "Oferta w temacie i nagłówek wysyłki masowej"
    if _MAILING.search(addr):
        return "Oferta w temacie i adres newslettera"
    return None


def ad_reason(subject: str, sender: str, *, bulk: bool = False, reply: bool = False) -> str | None:
    """Wymagaj dwóch sygnałów marketingowych. Nigdy nie kwalifikuj odpowiedzi."""
    title = " ".join(normalize("NFKC", subject).split())
    name, addr = parseaddr(sender)
    if reply or not title or _protected_subject(title, addr):
        return None
    return _marketing_reason(title, name, addr, bulk)


def signals(msg: Message) -> tuple[str | None, bool]:
    """Drugi wynik dopuszcza sugestię po nauczeniu się adresu nadawcy."""
    bulk = ("List-Unsubscribe" in msg or "List-ID" in msg
            or str(msg.get("Precedence", "")).strip().casefold() in {"list", "bulk"})
    title = " ".join(normalize("NFKC", str(msg.get("Subject", ""))).split())
    if ("In-Reply-To" in msg or "References" in msg or not title
            or len(msg.get_all("Subject", [])) != 1 or len(msg.get_all("From", [])) != 1):
        return None, False
    sender = msg["From"]
    if getattr(sender, "defects", ()) or len(getattr(sender, "addresses", ())) != 1:
        return None, False
    name, addr = parseaddr(str(sender))
    if _protected_subject(title, addr):
        return None, False
    return _marketing_reason(title, name, addr, bulk), bool(bulk or _OFFER.search(title))


def classify(msg: Message) -> str | None:
    return signals(msg)[0]
