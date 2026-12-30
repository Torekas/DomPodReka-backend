# Dom pod ręką • API

Backend do współdzielenia rachunków i list zakupów. Aplikacja Android korzysta z Firebase Authentication, API HTTPS i powiadomień o zmianach przez WebSocket. Jeden proces obsługuje wszystkie połączenia.

## Uruchomienie

Wymagany jest Python 3.13. W osobnym środowisku zainstaluj zależności poleceniem `pip install -r requirements.txt`. Uruchom `uvicorn main:app --host 0.0.0.0 --port 8000`. Na Render użyj `$PORT` zamiast 8000 i jednej instancji z jednym procesem.

W ustawieniach **nowej usługi** podaj:

- `DOM_ATLAS_HOST` jako samą nazwę hosta nowego klastra Atlas SRV.
- `DOM_MONGO_URI` jako sekret w formacie `mongodb+srv://USER:PASSWORD@HOST/dom_db`, bez opcji po znaku zapytania. Dane logowania muszą być zakodowane do użycia w URI. Użytkownik wymaga wyłącznie roli readWrite dla dom_db. Na liście dozwolonych IP nowego projektu Atlas dodaj zakresy ruchu wychodzącego nowego serwisu.
- Opcjonalnie `DOM_FCM_FILE` jako ścieżkę do pliku sekretów nowego projektu Firebase z uprawnieniami do wysyłania FCM. Bez tego powiadomienia lokalne i WebSocket nadal działają.

Nie umieszczaj poświadczeń w kodzie ani w plikach kontrolowanych przez Git. Tokeny użytkowników są weryfikowane dla projektu Firebase zdefiniowanego w main.py.

## Weryfikacja

`GET /health` sprawdza proces. `GET /ready` łączy się z bazą, zakłada indeksy przy pierwszym połączeniu i sprawdza dostępność MongoDB. Odpowiedź 503 oznacza brak gotowości bazy. Dane użytkownika wymagają tokenu Firebase w nagłówku Authorization Bearer.

Testy w pamięci, bez Atlas i Firebase: `pip install -r requirements-test.txt`, a następnie `python -m pytest -q`. Zakres pilota obejmuje jeden dom na konto, maksymalnie 10 osób i dokument gospodarstwa do 2 MB. Zaproszenie jest jednorazowe i wygasa po godzinie.
