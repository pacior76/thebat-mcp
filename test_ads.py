from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp.server.fastmcp.exceptions import ToolError

from ads import ad_reason, signals
from ad_review import Review, verify_moves
from search import Header, read_mailbox
from trash_bridge import CHECK, MOVE, TransferTimeout, UnconfirmedMove
from server import make_server


class AdTests(unittest.TestCase):
    def setUp(self):
        self.review = Review("Konto Demo")
        self.rows = [Header("Kupon", "news@shop.invalid", None, -i, str(i)*64, "oferta")
                     for i in (1, 3, 5)]
        self.token, _ = self.review.preview(self.rows)
        inbox = patch("ad_review.read_inbox", return_value=self.rows)
        self.inbox = inbox.start()
        self.addCleanup(inbox.stop)
        trash = patch("ad_review.trash_fingerprints", return_value=[])
        self.trash = trash.start()
        self.addCleanup(trash.stop)
        verify = patch("ad_review.verify_moves", side_effect=lambda a, n, hashes, rev: set(hashes))
        self.verify = verify.start()
        self.addCleanup(verify.stop)

    @patch("ad_review.Bridge")
    def test_timeout_checks_actual_effect_without_another_move(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]
        bridge.return_value.locate.return_value = [1, 5]
        bridge.return_value.request.side_effect = [True, True, TransferTimeout("timeout")]
        bridge.return_value.trash_states.return_value = ["read"]
        result = self.review.move(self.token, [1, 3], True)
        self.assertEqual(result["moved"], [3])
        self.assertEqual(result["read_confirmed"], [3])
        self.assertEqual(result["not_attempted"], [1])
        self.assertEqual(result["unresolved"], [])
        self.assertFalse(result["retry"])
        self.assertEqual(bridge.return_value.request.call_count, 3)
        bridge.return_value.mark_pending.assert_not_called()

    @patch("ad_review.Bridge")
    def test_read_only_trash_state_requires_valid_account_and_distinct_refs(self, bridge):
        refs = [row.result("Konto Demo")["message_ref"] for row in self.rows]
        for invalid in [[], refs[:1]*2, ["invalid"], [self.rows[0].result("inne")["message_ref"]]]:
            with self.assertRaises(ValueError):
                self.review.check(message_refs=invalid)
        with self.assertRaises(ValueError):
            self.review.check(self.token, refs)
        bridge.assert_not_called()
        bridge.return_value.trash_states.return_value = ["unread", "read", "duplicate"]
        bridge.return_value.inbox_states.return_value = ["deleted", "read", "unknown"]
        result = self.review.check(message_refs=refs)
        self.assertEqual([x["inbox_state"] for x in result["results"]], ["deleted", "read", "unknown"])
        self.assertEqual([x["state"] for x in result["results"]], ["unread", "read", "duplicate"])
        self.assertEqual(result["moved"], 0)
        bridge.return_value.request.assert_not_called()
        self.inbox.assert_not_called()
        self.trash.assert_called_once_with(20)

    @patch("ad_review.Bridge")
    def test_conflicting_trash_results_are_not_proof_of_read_status(self, bridge):
        refs = [row.result("Konto Demo")["message_ref"] for row in self.rows]
        self.trash.return_value = ["1"*64, "1"*64, "3"*64]
        bridge.return_value.trash_states.return_value = ["read", "not_found", "unread"]
        bridge.return_value.inbox_states.return_value = ["not_found"]*3
        result = self.review.check(message_refs=refs)
        self.assertEqual([x["state"] for x in result["results"]], ["duplicate", "unknown", "unread"])
        bridge.return_value.request.assert_not_called()

    @patch("ad_review.Bridge")
    def test_delayed_flag_or_unread_are_not_counted_as_failed_moves(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted", "not_found"]
        bridge.return_value.locate.return_value = [1, 5]
        bridge.return_value.request.side_effect = [True, True, False, False]
        bridge.return_value.trash_states.return_value = ["read", "unread"]
        result = self.review.move(self.token, [1, 3], True)
        self.assertEqual(result["moved"], [1, 3])
        self.assertEqual(result["read_confirmed"], [3])
        self.assertEqual(result["unread"], [1])
        self.assertFalse(result["read_unconfirmed"])
        self.assertEqual(bridge.return_value.request.call_count, 4)

    @patch("ad_review.Bridge")
    def test_previously_moved_stops_before_action(self, bridge):
        self.trash.return_value = [self.rows[0].fingerprint]
        with self.assertRaises(ValueError):
            self.review.move(self.token, [1], True)
        bridge.return_value.request.assert_not_called()

    @patch("ad_review.inbox_fingerprints")
    def test_post_move_must_be_in_trash_once_only_and_not_in_inbox(self, inbox):
        digest = self.rows[0].fingerprint
        inbox.return_value = [digest]
        self.trash.return_value = [digest]
        self.assertFalse(verify_moves("Konto Demo", 3, [digest]))
        inbox.return_value = [r.fingerprint for r in self.rows[1:]]
        self.assertEqual(verify_moves("Konto Demo", 3, [digest]), {digest})
        for copies in ([], [digest, digest]):
            self.trash.return_value = copies
            self.assertFalse(verify_moves("Konto Demo", 3, [digest]))

    @patch("ad_review.Bridge")
    def test_delayed_counters_require_independent_confirmation_only_once(self, bridge):
        bridge.return_value.locate.return_value = [1]
        bridge.return_value.request.side_effect = [None, UnconfirmedMove("lag")]
        self.verify.side_effect = RuntimeError("missing from trash")
        outcome = self.review.move(self.token, [1], True)
        self.assertEqual(outcome["status"], "stopped")
        self.assertFalse(outcome["moved"])
        self.verify.assert_called_once_with("Konto Demo", 3, [self.rows[0].fingerprint], False)
        self.assertEqual(bridge.return_value.request.call_count, 2)
        bridge.return_value.mark_pending.assert_not_called()

    @patch("ad_review.Bridge")
    def test_only_verified_delayed_move_can_be_marked(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]
        bridge.return_value.locate.return_value = [1]
        bridge.return_value.request.side_effect = [True, UnconfirmedMove("lag")]
        bridge.return_value.mark_pending.return_value = True
        outcome = self.review.move(self.token, [1], True)
        bridge.return_value.mark_pending.assert_called_once_with(self.rows[0].fingerprint)
        self.assertEqual(outcome["read_confirmed"], [1])
        self.assertEqual(outcome["read_unconfirmed"], [])
        self.assertEqual(bridge.return_value.request.call_count, 2)

    @patch("ad_review.Bridge")
    def test_missing_read_confirmation_does_not_repeat_move(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]*2
        bridge.return_value.locate.return_value = [1, 5]
        bridge.return_value.request.side_effect = [True, True, False, True]
        outcome = self.review.move(self.token, [1, 3], True)
        self.assertEqual(outcome["moved"], [1, 3])
        self.assertEqual(outcome["read_confirmed"], [1])
        self.assertEqual(outcome["read_unconfirmed"], [3])
        bridge.return_value.mark_pending.assert_not_called()
        self.assertEqual(bridge.return_value.request.call_count, 4)

    @patch("ad_review.Bridge")
    def test_selected_only_once(self, bridge):
        bridge.return_value.inbox_states.return_value = ["not_found"]*2
        bridge.return_value.locate.return_value = [1, 5]
        result = self.review.move(self.token, [1, 3], True)
        self.assertEqual(result["moved"], [1, 3])
        self.assertEqual([c.args for c in bridge.return_value.request.call_args_list], [
            (CHECK, 5, "5"*64), (CHECK, 1, "1"*64),
            (MOVE, 5, "5"*64), (MOVE, 1, "1"*64)])
        with self.assertRaises(ValueError):
            self.review.move(self.token, [1, 3], True)

    @patch("ad_review.Bridge")
    def test_requires_fresh_unambiguous_choice(self, bridge):
        for numbers in ([], [1, 1], [0], [4], [True]):
            with self.assertRaises(ValueError):
                self.review.move(self.token, numbers, True)
        with self.assertRaises(ValueError):
            self.review.move(self.token, [1], False)
        token, _ = self.review.preview(self.rows + [self.rows[0]])
        for bad in (token, self.token):
            with self.assertRaises(ValueError):
                self.review.move(bad, [1], True)
        self.review.expires = 0
        with self.assertRaises(ValueError):
            self.review.move(token, [2], True)
        bridge.assert_not_called()

    @patch("ad_review.Bridge")
    def test_stop_before_first_move_on_mismatch(self, bridge):
        bridge.return_value.locate.return_value = [1, 3]
        bridge.return_value.request.side_effect = [None, RuntimeError("stale")]
        with self.assertRaises(RuntimeError):
            self.review.move(self.token, [1, 2], True)
        self.assertEqual(bridge.return_value.request.call_count, 2)

    @patch("ad_review.Bridge")
    def test_uncertain_result_never_retried(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]
        bridge.return_value.locate.return_value = [1, 3, 5]
        bridge.return_value.request.side_effect = [None]*4 + [RuntimeError("timeout")]
        result = self.review.move(self.token, [1, 2, 3], True)
        self.assertEqual(result["moved"], [3])
        self.assertEqual(result["unconfirmed"], 2)
        self.assertFalse(result["retry"])
        self.assertEqual(bridge.return_value.request.call_count, 5)

    @patch("ad_review.Bridge")
    def test_different_native_order(self, bridge):
        bridge.return_value.inbox_states.return_value = ["deleted"]
        bridge.return_value.locate.return_value = [311]
        self.review.move(self.token, [3], True)
        self.assertEqual(bridge.return_value.request.call_args.args, (MOVE, 311, "5"*64))

    @patch("ad_review.Bridge")
    def test_native_inbox_blocks_false_confirmation_despite_export(self, bridge):
        bridge.return_value.locate.return_value = [1, 3, 5]
        bridge.return_value.inbox_states.return_value = ["read", "unread", "duplicate"]
        outcome = self.review.move(self.token, [1, 2, 3], True)
        self.assertEqual(outcome["status"], "stopped")
        self.assertFalse(outcome["moved"])
        self.assertFalse(outcome["read_confirmed"])
        self.assertEqual(set(outcome["unresolved"]), {1, 2, 3})
        self.assertEqual(self.review.store.batches(), [])

    @patch("ad_review.Bridge")
    def test_reject_ambiguous_native_and_missing_inbox(self, bridge):
        bridge.return_value.locate.return_value = [1, 0xffffffff, 3]
        with self.assertRaises(ValueError):
            self.review.check(self.token)
        bridge.return_value.locate.return_value = [1]
        self.inbox.return_value = self.rows[1:]
        with self.assertRaises(ValueError):
            self.review.move(self.token, [1], True)
        bridge.return_value.request.assert_not_called()

    def test_two_signals(self):
        self.assertIsNone(ad_reason("Rabat 20%", "anna@example.invalid"))
        self.assertIsNone(ad_reason("Ważna wiadomość", "newsletter@example.invalid", bulk=True))
        self.assertTrue(ad_reason("Przed-mikołajkowy kupon dla Ciebie!", "a@newsletter.example.invalid"))
        self.assertTrue(ad_reason("Kup 3+, oszczędź na imporcie", "ae-daily-note01@example.invalid"))
        self.assertTrue(ad_reason("50 zł za KAŻDE wydane 400 zł! To się opłaca 😎",
                                  "info@example.invalid", bulk=True))

    def test_marketing_campaigns_without_literal_discount(self):
        for title in ("Black Week wystartował", "Nie przegap BLIK WEEK",
                      "Dziś za jedyne 10 zł", "Buy 1 Get 2 Free Offer",
                      "200zł do odebrania", "Od jutra podwyżka, tej ceny już nie będzie"):
            with self.subTest(title=title):
                self.assertTrue(ad_reason(title, "shop@example.invalid", bulk=True))
                self.assertIsNone(ad_reason(title, "person@example.invalid"))
        for title, domain in (("Twój koszyk cię woła", "mail.aliexpress.com"),
                              ("Obniżyliśmy ceny", "deals.aliexpress.com"),
                              ("Telewizor - czy warto wrócić do tematu?", "newsletter.allegro.pl"),
                              ("Zachowaliśmy to dla Ciebie", "mail.aliexpress.com")):
            with self.subTest(title=title):
                self.assertTrue(ad_reason(title, "info@" + domain))
                # "deals" jest również samodzielnym sygnałem adresu marketingowego.
                self.assertIsNone(ad_reason("Zachowaliśmy to dla Ciebie",
                                            "info@" + domain + ".example.invalid"))

    def test_matching_product_and_sender(self):
        for sender, title in (
            ("offer@lowcosters.tech", "Wsparcie szyi i głęboki sen"),
            ("shop@aliexpress.com", "Nadal Cię to interesuje?"),
            ("Świetlne motyle <a@example.invalid>", "Automatyczne oświetlenie RGB"),
            ("Światło LED <a@example.invalid>", "Brak jakichkolwiek kabli"),
            ("Your Wi-Fi <a@example.invalid>", "Nielimitowany internet w 175 krajach"),
            ("STOP SZKODNIKOM <a@example.invalid>", "4 sztuki w korzystnej cenie"),
        ):
            with self.subTest(sender=sender):
                self.assertTrue(ad_reason(title, sender))
                self.assertIsNone(ad_reason(title, "anna@example.invalid"))
                self.assertIsNone(ad_reason("Powiadomienie", sender))
                self.assertIsNone(ad_reason("Faktura " + title, sender))
                self.assertIsNone(ad_reason(title, sender, reply=True))

    def test_no_blanket_marketing_domain_rule(self):
        for title in ("Telewizor wysłany – Black Week", "Potwierdzenie zakupu za 10 zł",
                      "Zmiana regulaminu – ostatnia szansa", "Paczka dostarczona – kupon",
                      "Twoje zamówienie z Black Week", "Bezpieczeństwo konta – kupon",
                      "Zmiana hasła", "Re: Twój koszyk", "Wiadomość od sprzedawcy"):
            self.assertIsNone(ad_reason(title, "deals@mail.aliexpress.com", bulk=True))
        self.assertIsNone(ad_reason("Czy warto wrócić do tematu?", "news@example.invalid", bulk=True))
        self.assertIsNone(ad_reason("Zachowaliśmy to dla Ciebie", "a@notice.aliexpress.com"))

    def test_protected_subjects(self):
        for subject in ("Faktura za zakupy w promocji", "Kod logowania -20%",
                        "Potwierdzenie zamówienia – odbierz rabat", "Re: rabat",
                        "Odp.: promocja", "Alert bezpieczeństwa – okazja",
                        "Zwrot płatności, kupon", "Paczka gotowa! Kup taniej"):
            with self.subTest(subject=subject):
                self.assertIsNone(ad_reason(subject, "newsletter@example.invalid", bulk=True))
        self.assertIsNone(ad_reason("Rabat", "newsletter@example.invalid", reply=True))

    def test_store_campaigns_and_paid_installments(self):
        daily = "ae-daily-note01@mail.aliexpress.com"
        for sender, subject in (
            ("nespresso@mail-pl.nespresso.com", "Przykład oferty – 5 kaw w prezencie"),
            (daily, "Sklep testowy – czyszczenie magazynów"),
            ("newsletter@notino.pl", "−12% na zakupy testowe"),
            (daily, "Musiałem pogratulować. Sam zobaczysz dlaczego"),
            ("ae-pick-shelf02@deals.aliexpress.com", "To pasuje do Twoich poprzednich zakupów"),
            ("info@email.rtveuroagd.pl", "Zapłacimy za Ciebie 3 raty!"),
            ("hello@newsletter.allegro.pl", "Czy ten produkt nadal Cię interesuje?"),
        ):
            with self.subTest(subject=subject):
                self.assertTrue(ad_reason(subject, sender))
                self.assertIsNone(ad_reason("Faktura – " + subject, sender, bulk=True))
                self.assertIsNone(ad_reason("Re: " + subject, sender))

    def test_financial_and_editorial_messages_are_not_learned_as_ads(self):
        for subject in (
            "Zapłać kolejną ratę", "Płatność za zakup – zapłacimy za Ciebie 2 raty",
            "Zaproszenie na webinar", "Przegląd roku 2026",
            "Przykładowa okazja biznesowa",
            "Paczka PX123 przeszła odprawę celną", "Przesyłka PX123: rozpoczęto odprawę importową",
        ):
            with self.subTest(subject=subject):
                msg = EmailMessage()
                msg["From"], msg["Subject"], msg["Precedence"] = "info@email.rtveuroagd.pl", subject, "bulk"
                self.assertEqual(signals(msg), (None, False))
        self.assertIsNone(ad_reason("Czyszczenie magazynów", "transaction@notice.aliexpress.com"))
        self.assertTrue(ad_reason("Webinar z rabatem 25%", "newsletter@example.invalid"))

    def test_product_and_shipping_campaigns_in_both_classifiers(self):
        daily = "ae-daily-note01@mail.aliexpress.com"
        weekly = "ae-week-digest03@mail.aliexpress.com"
        for sender, subject in (
            (daily, "Mała niespodzianka dla Ciebie"),
            (daily, "Wysyłka lokalna bez opłat importowych"),
            (daily, "40 zł taniej przy zamówieniach 800 zł+"),
            (weekly, "25,50 zł taniej przy zamówieniach od 500 zł"),
            (daily, "Bez wysyłki z daleka"),
            ("newsletter@notino.pl", "Perfumy na prezent w zestawie testowym"),
            (daily, "JUŻ DOSTĘPNE: nowe produkty z wysokimi ocenami"),
            (daily, "Bez cła. Bez opłat. Bez zmartwień."),
            (daily, "Opłaty importowe nie są Twoje"),
            (weekly, "Świetne produkty czekają na odwiedzenie"),
            (weekly, "Dostępne – polecane produkty na święta"),
            ("newsletter@notino.pl", "Kosmetyki na prezent"),
        ):
            with self.subTest(subject=subject):
                msg = EmailMessage()
                msg["From"], msg["Subject"] = sender, subject
                self.assertTrue(signals(msg)[0])
                self.assertEqual(signals(msg)[0], ad_reason(subject, sender))
                msg["References"] = "<original@example.invalid>"
                self.assertEqual(signals(msg), (None, False))

    def test_campaign_exceptions_keep_transactional_headers_protected(self):
        daily = "ae-daily-note01@mail.aliexpress.com"
        for sender, subject in (
            (daily, "40 zł taniej przy zamówieniach 800 zł+ – Twoje zamówienie wysłano"),
            (daily, "Potwierdzenie płatności – 40 zł taniej przy zamówieniach 800 zł+"),
            (daily, "Przesyłka w drodze – Wysyłka lokalna bez opłat importowych"),
            (daily, "Mała niespodzianka dla Ciebie – faktura za zakupy"),
            ("transaction@notice.aliexpress.com", "40 zł taniej przy zamówieniach 800 zł+"),
            (daily, "JUŻ DOSTĘPNE: nowe produkty – faktura jest gotowa"),
            (daily, "JUŻ DOSTĘPNE: nowe produkty – dostęp do konta"),
            (daily, "Twój dostęp do konta – świetne produkty"),
            (daily, "Opłaty importowe nie są Twoje – potwierdzenie zamówienia"),
            (daily, "Re: JUŻ DOSTĘPNE: nowe produkty z wysokimi ocenami"),
            ("newsletter@notino.pl", "Perfumy pod choinkę – przesyłka jest w drodze"),
            ("newsletter@notino.pl", "Perfumy na prezent – paragon elektroniczny"),
        ):
            with self.subTest(subject=subject):
                msg = EmailMessage()
                msg["From"], msg["Subject"], msg["Precedence"] = sender, subject, "bulk"
                self.assertEqual(signals(msg), (None, False))
                self.assertIsNone(ad_reason(subject, sender, bulk=True))
        for sender, subject in (
            ("transaction@notice.aliexpress.com", "Mała niespodzianka dla Ciebie"),
            (daily + ".example.invalid", "Wysyłka lokalna bez opłat importowych"),
            ("transaction@notice.aliexpress.com", "Bez wysyłki z daleka"),
            (daily + ".example.invalid", "Opłaty importowe nie są Twoje"),
            ("newsletter@notino.pl.example.invalid", "Perfumy pod choinkę"),
            ("newsletter@notino.pl", "Informacja o godzinach otwarcia"),
        ):
            with self.subTest(sender=sender):
                self.assertIsNone(ad_reason(subject, sender, bulk=True))


class AdPreviewTests(unittest.IsolatedAsyncioTestCase):
    @patch("server.read_inbox")
    async def test_extended_ad_scan_is_bounded(self, read):
        srv = make_server([], "thebat-inbox", default_account="Konto Demo")
        read.return_value = [Header("List", "User", None, -i) for i in range(1, 500)]
        read.return_value.append(Header("Oferta", "shop@example.invalid", None, -500, "a"*64, "promocja"))
        _, result = await srv.call_tool("search_messages", {"ads_only": True, "limit": 500})
        self.assertEqual((result["scanned"], result["total"]), (500, 1))
        self.assertIn(":-500:", result["messages"][0]["message_ref"])
        for args in ({"ads_only": True, "limit": 501}, {"latest": True, "limit": 500},
                     {"subject": "test", "limit": 500}):
            with self.assertRaises(ToolError):
                await srv.call_tool("search_messages", args)
        read.assert_called_once_with("Konto Demo", latest=500)

    @patch("server.read_inbox")
    async def test_preview_only_default_inbox(self, read):
        data = (b"From test\nFrom: Shop <shop@example.invalid>\nSubject: Promocja\n"
                b"List-Unsubscribe: <https://example.invalid/private>\n\nSecret text\n\n"
                b"From test\nFrom: Shop <shop@example.invalid>\nSubject: Faktura i rabat\n"
                b"Precedence: bulk\n\nSecret invoice\n\n"
                b"From test\nFrom: Shop <shop@example.invalid>\nSubject: Kup taniej\n"
                b"List-ID: example\nIn-Reply-To: <id@example.invalid>\n\nSecret reply\n")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.mbx"
            path.write_bytes(data)
            read.return_value = read_mailbox(path, latest=3)
        normal = Mock()
        srv = make_server(normal, "thebat-inbox", default_account="Dom", other_accounts=("Klub",))
        _, result = await srv.call_tool("search_messages", {"ads_only": True, "limit": 3})
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["messages"][0]["subject"], "Promocja")
        self.assertIn(":-3:", result["messages"][0]["message_ref"])
        self.assertNotIn("Secret", str(result))
        self.assertNotIn("private", str(result))
        with self.assertRaises(ToolError):
            await srv.call_tool("search_messages", {"ads_only": True, "sender": "test"})
        read.assert_called_once_with("Dom", latest=3)
        normal.assert_not_called()
