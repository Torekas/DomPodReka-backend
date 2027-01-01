# Dom pod ręką • API

Backend do współdzielenia rachunków i list zakupów. Aplikacja Android korzysta z Firebase Authentication, API HTTPS i powiadomień o zmianach przez WebSocket. Jeden proces obsługuje wszystkie połączenia.

## Uruchomienie

Wymagany jest Python 3.13. W osobnym środowisku zainstaluj zależności poleceniem `pip install -r requirements.txt`. Uruchom `uvicorn main:app --host 0.0.0.0 --port 8000`. Na Render użyj `$PORT` zamiast 8000 i jednej instancji z jednym procesem.

W ustawieniach **nowej usługi** podaj:

- `DOM_MONGO_PASSWORD` jako sekret z samym hasłem użytkownika `dom_api`, bez kodowania URL. Host, użytkownik i baza są przypięte do oddzielnego klastra w kodzie. Użytkownik wymaga wyłącznie roli readWrite dla dom_db. Na liście dozwolonych IP nowego projektu Atlas dodaj zakresy ruchu wychodzącego nowego serwisu.
- Zamiast tego możesz podać `DOM_MONGO_URI` jako sekret w formacie `mongodb+srv://dom_api:PASSWORD@HOST/dom_db`. W tym wariancie hasło musi być zakodowane do użycia w URI. Opcje po znaku zapytania są ignorowane. Jeśli podasz obie zmienne, pierwszeństwo ma `DOM_MONGO_PASSWORD`.
- Opcjonalnie `DOM_FCM_FILE` jako ścieżkę do pliku sekretów nowego projektu Firebase z uprawnieniami do wysyłania FCM. Bez tego powiadomienia lokalne i WebSocket nadal działają.

Nie umieszczaj poświadczeń w kodzie ani w plikach kontrolowanych przez Git. Tokeny użytkowników są weryfikowane dla projektu Firebase zdefiniowanego w main.py.

## Weryfikacja

Wersja 0.3.0 używa `/routines` i osobnej kolekcji `routines`. Aplikacja nie pobiera danych z wersji 0.2.0. Domyślnie tylko autor ma dostęp do swojej rutyny. Uprawnienia do podglądu pojedynczych wpisów przechowujemy wewnątrz domu poza publicznymi polami i cofamy wraz z członkostwem. Podgląd nie zwraca notatki ani historii. `DELETE /account/private` służy wyłącznie do usunięcia prywatnych wpisów zalogowanego użytkownika podczas usuwania konta.

Od wersji 0.2.0 ścieżka `/medicines` obsługuje prywatną apteczkę konta także bez domu. Dokumenty są w osobnej kolekcji `medicines`. Każdy zapis wymaga tokenu, a edycja, zmiana stanu dawki i usunięcie leku sprawdzają też wersję wpisu. Zgody na podgląd przechowujemy wewnątrz domu poza publicznymi polami. Po odejściu jednej z osób uprawnienie znika. Widok domownika pomija notatkę. Dzień według czasu polskiego. Serwer nie wysyła danych o lekach do FCM.

`GET /health` sprawdza proces. `GET /ready` łączy się z bazą, zakłada indeksy przy pierwszym połączeniu i sprawdza dostępność MongoDB. Odpowiedź 503 oznacza brak gotowości bazy. Dane użytkownika wymagają tokenu Firebase w nagłówku Authorization Bearer.

Testy w pamięci, bez Atlas i Firebase: `pip install -r requirements-test.txt`, a następnie `python -m pytest -q`. Zakres pilota obejmuje jeden dom na konto, maksymalnie 10 osób i dokument gospodarstwa do 2 MB. Zaproszenie jest jednorazowe i wygasa po godzinie.
