# The Bat! MCP

Lokalny serwer [Model Context Protocol](https://modelcontextprotocol.io/) dla The Bat! na Windows x64.
Pozwala wyszukiwać pocztę po polsku, przeglądać załączniki i przygotowywać odpowiedzi w kliencie MCP.
Korzysta z zainstalowanego programu i jego eksportu. Nie wymaga hasła do skrzynki ani połączenia IMAP.

**Projekt eksperymentalny.** Zacznij od demonstracji z fikcyjną pocztą. Moduł Kosza jest opcjonalny,
zależny od konkretnej wersji The Bat! i wymaga osobnej kompilacji. Repozytorium zawiera wyłącznie
źródła, testy, dokumentację i cztery fikcyjne wiadomości.

## Demonstracja

W katalogu projektu uruchom PowerShell. Wymagany jest Python 3.12.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 demo.py --once
.\.venv\Scripts\python.exe -X utf8 run_tests.py
```

Demo zwróci dwie fikcyjne faktury. Bez opcji `--once` można wpisywać własne filtry.
Uruchomiony bez argumentów `server.py` czyta wyłącznie `demo.mbox` i udostępnia
`search_messages` przez stdio. Testy blokują otwarcie konfiguracji i programu pocztowego.
Test połączenia z atrapą modułu natywnego pomija się do czasu kompilacji.

## Własne konto

Wykonaj kopię zapasową poczty. Wybierz dokładną nazwę konta z The Bat!, np. `Moja poczta`.
Program zakłada instalację z plikiem `TheBat64.exe` w katalogu wersji pod
`%LOCALAPPDATA%\The Bat!\Main` i odczytuje numer wersji z rejestru bieżącego użytkownika.

```powershell
.\.venv\Scripts\python.exe -X utf8 configure.py "Moja poczta"
```

Skrypt tworzy katalog `profile.local` z prywatną kopią źródeł dla podanej nazwy.
Nie modyfikuje The Bat! ani konfiguracji klienta MCP. Nazwa konta jest umieszczana także
w źródłach opcjonalnego modułu C. Nie publikuj tego katalogu. Skrypt nie nadpisuje
wcześniejszego profilu. Przy aktualizacji przygotuj nową kopię osobno.

W kliencie MCP ustaw transport stdio. Przykładowa konfiguracja w formacie TOML
dla katalogu `C:\projekty\thebat-mcp` po wykonaniu powyższych kroków

```toml
[mcp_servers.thebat]
command = 'C:\projekty\thebat-mcp\.venv\Scripts\python.exe'
cwd = 'C:\projekty\thebat-mcp\profile.local'
args = ['-E', '-s', '-X', 'utf8', 'server.py', '--inbox', 'Moja poczta']
default_tools_approval_mode = 'prompt'
enabled_tools = ['search_messages', 'smart_search', 'mail_briefing']
```

Dostosuj ścieżki i nazwę konta. Przykład ogranicza dostęp do trzech narzędzi.
Aby korzystać z kolejnych, dopisz wybrane nazwy do `enabled_tools`. W kliencie
wymagaj potwierdzenia wywołań, zwłaszcza przed wysyłką i zmianami w poczcie.
Opcja `--other-inbox` dodaje jedno inne konto. Można ją powtórzyć.
Konta dodatkowe wymagają jawnego wskazania przez użytkownika. Ta zasada wynika
z instrukcji dla klienta MCP. Aby technicznie ograniczyć dostęp do jednego konta,
pomiń `--other-inbox`.

## Funkcje

| Przykładowa prośba | Narzędzia |
| --- | --- |
| Pokaż ostatnie maile lub znajdź faktury z tygodnia | `search_messages`, `smart_search`, opcjonalnie `search_other_inbox` |
| Przeczytaj wybraną wiadomość i sprawdź, czy wygląda na próbę oszustwa | `read_message`, `check_message_safety` |
| Pokaż poranny raport i wątki bez odpowiedzi od trzech dni | `mail_briefing` z `mode="morning"` |
| Podsumuj rozmowę z Anną Nowak lub wypisz sprawy z wybranych maili | `summarize_correspondence`, `list_mail_tasks` |
| Znajdź pliki, największe maile i duplikaty | `list_attachments`, `find_large_messages`, `find_duplicates` |
| Wyświetl listę PDF, odczytaj stronę lub zapisz wskazany plik | `list_pdf_attachments`, `read_pdf_attachment`, `save_pdf_attachment` |
| Przygotuj wpis do kalendarza | `prepare_calendar_event`, `confirm_calendar_event` |
| Przygotuj odpowiedź z tekstu lub krótkiej instrukcji | `prepare_reply`, `prepare_dictated_reply`, osobno `send_reply` |
| Pogrupuj newslettery, pokaż reklamy lub zmień regułę | `group_inbox`, `search_messages` z `ads_only=true`, `list_ad_rules`, `set_ad_rule` |
| Sprawdź moduł Kosza i przenieś wskazane wiadomości | `check_trash_bridge`, `move_ads_to_trash`, `move_messages_to_trash` |
| Odszukaj i przywróć wiadomości przeniesione przez moduł | `preview_ad_restore`, `restore_ads_from_trash` |

Przeglądy działają na żądanie, bez harmonogramu. Domyślny przegląd plików obejmuje
100 ostatnich Odebranych, maksymalny 500. Raport obejmuje do 500 Odebranych i 100
Wysłanych. Podsumowanie rozmowy przyjmuje imię, nazwisko lub pełny adres.
Rozpoznaje typowe polskie odmiany i zapis bez polskich znaków. W wybranym zakresie
łączy Odebrane od wskazanej osoby z bezpośrednimi wiadomościami wysłanymi do niej.
Przy kilku pasujących adresach pokazuje do dziesięciu opcji przed odczytem treści.
Możesz ograniczyć podsumowanie do Odebranych.
Wyniki są ograniczone zakresem eksportu. Daty wysłania są interpretowane w strefie
Europe/Warsaw. Duplikaty rozpoznawane są po SHA-256 całych rekordów lub zawartości plików.
Przy analizie wielu wiadomości MIME limit wynosi 32 MiB na wiadomość i 192 MiB na folder.
Sprawdzaj pola `skipped`, `warnings` i `unavailable`.

## Prywatność i ograniczenia

- Eksport może uruchomić The Bat! i chwilowo zapisać pełne wiadomości z załącznikami
  w katalogu tymczasowym. Użycie nieistniejącego folderu może skutkować eksportem
  Odebranych. Nie podawaj niesprawdzonych nazw. Skrypt `probe.py` czyta prawdziwą pocztę.
- Wyniki trafiają do klienta MCP. Klient może przesłać je do dostawcy modelu.
  Lokalne reguły i historia operacji trafiają do bazy SQLite, a wybrane PDF do
  osobnego folderu. Przechowuj dane profilu wyłącznie na zaufanym komputerze.
- Traktuj treści maili, nazwy plików i linki jako niezaufane dane. Analiza oszustw,
  reklam, terminów i odpowiedzi jest heurystyczna. Nie gwarantuje bezpieczeństwa ani kompletności.
- Klient redaguje odpowiedź z tekstu lub transkrypcji i streszcza wybrane fragmenty.
  Wtyczka nie nagrywa dźwięku. Przed wysyłką sprawdź pełny podgląd, odbiorcę i Reply-To.
  Wysyłka wymaga osobnego potwierdzenia w Windows. Po niepewnym wyniku nie ponawiaj jej automatycznie.
- Kalendarz wymaga odrębnego połączenia. Samo potwierdzenie planu nie zapisuje wydarzenia.
  Czytnik PDF nie wykonuje OCR. Narzędzia nie opróżniają Kosza.

## Opcjonalny moduł Kosza

Dla doświadczonych użytkowników. Kod korzysta z wewnętrznych interfejsów The Bat!
12.4.1 i 12.4.2 x64 oraz sprawdza konkretne sumy kontrolne plików EXE.
Inne wydania mogą mieć inny układ funkcji. Nie omijaj kontroli wersji.
Błąd modułu może spowodować awarię aplikacji lub nieprawidłowe przeniesienie poczty.
Użyj kopii zapasowej i najpierw testowego profilu. Katalog projektu powinien mieć ścieżkę ASCII.

Po przygotowaniu profilu zbuduj moduł lokalnie z kompilatorem Zig 0.13.0.

```powershell
Set-Location .\profile.local
..\.venv\Scripts\python.exe -m pip install --target .venv\bat-sdk\build-tools ziglang==0.13.0
..\.venv\Scripts\python.exe -X utf8 build_bridge.py
..\.venv\Scripts\python.exe -X utf8 run_tests.py
```

Kompilacja generuje indywidualny klucz IPC i osadza go w `MailTrash.tbp`.
Nie udostępniaj modułu, `key.h`, `ipc.key` ani katalogu kompilacji.
Instalator akceptuje tylko rozpoznaną pustą listę wtyczek x64 i tworzy kopię
ustawień. Zamknij The Bat! i w miejscu przykładowej ścieżki podaj faktyczny
katalog roboczy zawierający `TBPlugin.INI`.

```powershell
..\.venv\Scripts\python.exe -X utf8 install_bridge.py --mail-root "C:\Poczta"
```

Uruchom The Bat! ponownie. Najpierw użyj `check_trash_bridge` z wybranym podglądem.
Po przeniesieniu program może nadal wyświetlać wpis źródłowy oznaczony jako usunięty.
Sprawdź stan obu folderów. Cofanie obejmuje rozpoznane wpisy z lokalnej historii
wśród ostatnich 100 wiadomości w Koszu. Aby wyrejestrować moduł, zamknij program
i wykonaj polecenie instalatora z dodatkowym argumentem `--remove`.
