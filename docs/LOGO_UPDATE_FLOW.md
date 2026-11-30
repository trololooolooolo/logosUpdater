# Aktualizacja plików logo — wykres decyzyjny

Opisuje, skąd bierze się plik PNG, który ostatecznie trafia do `station_logos.img`, i co się dzieje, gdy źródło
(np. RadioPolska) ma **inne logo** dla stacji, która już jakieś logo pokazuje. Trzy tryby:

| Tryb (`update.existing_logo`, UI: „Istniejące logo”) | Wartość | Co robi |
|---|---|---|
| **dodaj tylko nowe** (domyślny) | `keep` | Istniejących logo w ogóle nie sprawdza (zero dodatkowych pobrań) — dociąga tylko brakujące |
| **zmienione: nadpisz** | `overwrite` | Sprawdza istniejące; zmienione czekają na decyzję, wstępnie ustawioną na „nadpisz” |
| **zmienione: dodaj jako nowe** | `add_new` | Sprawdza istniejące; zmienione czekają na decyzję, wstępnie ustawioną na „dodaj jako nowy” |

Ostateczna decyzja zapada **per stacja** w oknie **🔁 Zmienione logo**. Tryb tylko ją podpowiada. Kod:
`logo_updates.py` (wykrywanie, kandydaci, zastosowanie) i `ford_db.download_missing_logos`.

Diagramy są w formacie Mermaid (GitHub i VS Code rysują je same).

## Wersje jednego pliku

Plik logo jest identyfikowany kluczem `ECC/NAZWA.PNG`. Nazwę wskazuje kolumna `LOGO_FILENAME` w bazie. Ten sam klucz może mieć kilka wersji naraz:

| Wersja | Gdzie leży | Skąd się bierze |
|---|---|---|
| `image` | wczytany `station_logos.img` (rozpakowany do `mount_dir`) | auto / zestaw z `inputs/` |
| `sync5` | `logos_sync5/ECC/NAZWA.PNG` | pobrane ze źródła, wgrane ręcznie, „Ustaw to logo” |
| `styled` | `styled_dir/ECC/NAZWA.PNG` + wpis w `_meta.json` (`base`, `base_md5`, `preset`, `params`) | 🖌 Styl logo / 🤖 AI, zawsze liczone z `image` albo `sync5` |
| kandydat | `paths.logo_pending/ECC/<id>.PNG` + `index.json` | nowe logo ze źródła czekające na decyzję |
| zbudowany | `station_logos_new.img` | wynik budowy, nigdy nie jest bazą dla kolejnych kroków |

Wybór wersji dla pliku zapisuje się w `logo_choices.json` (`image` / `sync5` / `styled`). Styl AI rozpoznajemy po
`preset` zawierającym `+ai:`.

---

## 1. Aktualizacja ze źródła — wiersz po wierszu (`ford_db.download_missing_logos`)

**Stacja = ECC + PI + częstotliwość, nigdy sam PI.** Polskie kody PI powtarzają się w różnych regionach: PI 3002 to
Polskie Radio Katowice (89,3) i Bon Ton Radio Chełm (104,9). URL logo dobierany jest do wiersza po częstotliwości;
wiersz bez URL (np. stacja Forda, której źródło nie zna) nie jest ani sprawdzany, ani przepinany.

```mermaid
flowchart TD
    R[Wiersz bazy: ECC, PI, częstotliwość, LOGO_FILENAME] --> A{LOGO_FILENAME ustawione<br/>i plik istnieje<br/>w logos_sync5/ LUB w obrazie?}
    A -- tak --> M{Tryb istniejących logo}
    M -- keep --> SKIP[[Pomiń — nic nie pobieraj]]
    M -- overwrite / add_new --> CHK([Do sprawdzenia → 2])
    A -- nie --> U{Źródło ma URL logo<br/>dla tej stacji i częstotliwości?}
    U -- nie --> NONE[[Bez zmian]]
    U -- tak --> L{Wiersz ma pustą nazwę logo<br/>a inny wiersz tej samej stacji ze źródła<br/>ECC+PI+ten sam URL ma już plik?}
    L -- tak --> REUSE[Wpisz istniejący plik stacji<br/>bez pobierania]
    L -- nie --> N[Nazwa = dotychczasowa nazwa wiersza<br/>albo plik zaplanowany już dla tego URL<br/>albo md5 URL]
    N --> H{Plik o tej nazwie istnieje?}
    H -- tak --> PTR[Tylko ustaw LOGO_FILENAME]
    H -- nie --> DL[Pobierz URL raz, 160×120<br/>zapisz logos_sync5/ECC/NAZWA.PNG] --> PTR
```

## 2. Wykrycie zmiany (`logo_updates.detect`)

Wiersze baz, które pokazują ten sam plik i dostają ze źródła ten sam URL (np. sieć z jednym logo), tworzą **jednego**
kandydata: jedna decyzja, ten sam obrazek. Kandydat pamięta dokładnie te wiersze (baza, PI, częstotliwość) i tylko
je przepina. Kandydaci zapisani przez wersję 0.10.0 (bez listy wierszy) są odrzucani i wykrywani od nowa. Rejestr `paths.logo_sources` (JSON, klucz `ECC/NAZWA|URL`) pamięta
wynik sprawdzenia: `same`, `pending`, `keep` (użytkownik zostawił stare) albo `applied`.

```mermaid
flowchart TD
    G[Plik + URL ze źródła<br/>stacje: PI...] --> P{Już czeka na decyzję?}
    P -- tak --> X[[Pomiń]]
    P -- nie --> Q{Rejestr: sprawdzony<br/>młodziej niż update.logo_check_days<br/>domyślnie 7 dni?}
    Q -- tak --> X
    Q -- nie --> DL[Pobierz przez Fetcher, 160×120]
    DL --> CMP{Piksele = któraś wersja bazowa pliku?<br/>logos_sync5 lub wczytany obraz}
    CMP -- tak --> SAME[Rejestr: same] --> X
    CMP -- nie --> K{Użytkownik już raz zostawił<br/>dokładnie ten obrazek?}
    K -- tak --> X
    K -- nie --> CAND([Kandydat → okno 🔁, decyzja → 3])
```

Piksele porównujemy po przeskalowaniu (RGBA; całkiem przezroczyste piksele liczą się jako równe), nie bajty pliku.
Ten sam obrazek zapisany innym koderem nie jest więc „zmianą”.

**Wstępny wybór w oknie** = tryb aktualizacji, z dwoma wyjątkami:
- plik pokazują też **inne wiersze** baz (inna stacja albo częstotliwość bez tego URL) → `add_new`, a „nadpisz” jest
  niedostępne;
- w 🎨 ręcznie wybrano wersję **z obrazu** → `keep`. Użytkownik może mimo to wybrać „nadpisz”, co zmieni wybór na `sync5`.

## 3. Decyzja dla zmienionego logo (`logo_updates.apply`)

```mermaid
flowchart TD
    CHG([Decyzja dla stacji]) --> M{Wybór w oknie 🔁}
    M -- zostaw --> KEEP[Rejestr: keep + md5 obrazka<br/>ten sam obrazek nie wróci]
    M -- nadpisz --> SH{Plik używają<br/>inne stacje?}
    SH -- tak --> AN
    SH -- nie --> OW[Nowa treść jako logos_sync5/ECC/NAZWA.PNG<br/>stara → logos_sync5.bak-update-data/]
    OW --> OWS{Plik ma styl?}
    OWS -- nie --> OWC[logo_choices = sync5, gdy obraz ma ten plik<br/>budowa weźmie nową wersję]
    OWS -- lokalny 🖌 --> RS[Styl przeliczony z nowego obrazka<br/>tymi samymi params; base = sync5, base_md5<br/>wybór zostaje styled]
    OWS -- AI 🤖 --> AI[Styl usunięty: plik → backup, wpis z _meta.json<br/>wybór → sync5 — ponowne AI tylko ręcznie, płatne]
    M -- dodaj jako nowy --> AN[Nowy plik md5 URL w logos_sync5<br/>gdy ta nazwa ma inny obrazek: md5 URL+treści<br/>TYLKO wiersze kandydata przepięte<br/>PI+częstotliwość, obie bazy]
    AN --> ANS{Stary plik miał styl?}
    ANS -- lokalny 🖌 --> INH[Nowy plik dostaje ten sam styl<br/>wybór styled]
    ANS -- AI 🤖 / brak --> PLAIN[Nowy plik bez stylu]
    INH --> DONE[[Stary plik i jego styl zostają<br/>dla innych wierszy / powrotu]]
    PLAIN --> DONE
```

Kopie zapasowe powstają tylko dla tego, co się faktycznie zmienia:
- nadpisane pliki `sync5` i `styled` trafiają do `logos_sync5.bak-update-<data>/` (style do `_styled/`);
- bazy dostają `*.bak-<data>` przy przepięciu wierszy;
- `logo_choices.json` i `_meta.json` też dostają `*.bak-<data>`.

Po **ręcznej** podmianie pliku bazowego (albo wczytaniu innego zestawu) okno 🎨 oznacza styl jako
**⚠ nieaktualny**: md5 obecnej wersji bazowej ≠ `base_md5` z `_meta.json`, albo tej wersji już nie ma. Filtr
„Nieaktualny styl” i przycisk **🖌 Przelicz nieaktualne** (`/api/style_apply` `{action:"restyle", keys}`) przeliczają
style lokalne tymi samymi parametrami. Styl AI tylko ostrzega: ponowne AI jest płatne i ręczne.

**Zapisany styl kraju** (💾 w 🖌, `_meta.json` `profiles`) obejmuje też pliki, które dopiero przyjdą: przycisk
„🖌 Zapisany styl → nowe logo” albo `auto_update.py` nakładają go na pliki kraju bez stylu (poza wykluczonymi i ⚠)
i przeliczają nieaktualne style lokalne. W CLI decyzje z 🔁 zapadają bez pytań: wstępny wybór każdego kandydata
(tryb `--existing-logo` z wyjątkami jak wyżej).

## 4. Budowa obrazu (`build_logo_img.merge`) — bez zmian

```mermaid
flowchart TD
    F[Plik ECC/NAZWA.PNG] --> C{Wybór w 🎨<br/>logo_choices}
    C -- styled<br/>i plik stylu istnieje --> ST[Do obrazu idzie styled_dir/ECC/NAZWA.PNG]
    C -- sync5 --> S5[Do obrazu idzie logos_sync5]
    C -- image --> IM[Zostaje wersja z obrazu]
    C -- brak wyboru --> E{Obraz ma już<br/>plik o tej nazwie?}
    E -- nie --> ADD[Dodaj z logos_sync5]
    E -- tak --> O{Przełącznik przy budowie<br/>„Nadpisz wszystkie”}
    O -- tak --> S5
    O -- nie, „tylko brakujące” --> IM
```

Przełącznik nadpisywania przy budowie rozstrzyga tylko spór `image` ↔ `sync5` o ten sam plik. Decyzje z 🔁
ustawiają wybór pliku (`sync5` / `styled`), więc budowa bierze nową wersję bez względu na ten przełącznik.

## 5. Macierz przypadków (testy: `tests/test_logo_changes.py`)

| Przypadek | zostaw | nadpisz | dodaj jako nowy |
|---|---|---|---|
| Plik zwykły, tylko ta stacja | bez zmian; ten sam obrazek nie wróci | nowa treść pod starą nazwą, wiersze bez zmian | nowy plik, wiersze przepięte |
| Kilka stacji, ten sam plik i ten sam URL | jeden kandydat | nadpisanie dla wszystkich (dostają to samo) | nowy plik dla wszystkich |
| Plik wspólny z innymi stacjami (inny URL) | bez zmian | **jak „dodaj jako nowy”**: logo innych stacji się nie zmienia | nowy plik tylko dla tych stacji |
| Plik z obrazu Forda | bez zmian | `sync5` pod nazwą Forda + wybór `sync5` | nowy plik, plik Forda nietknięty |
| Styl lokalny (np. RMF FM w `white`) | stary obrazek w stylu | nowy obrazek, styl przeliczony | nowy plik w tym samym stylu, stary zostaje |
| Styl AI | bez zmian | styl usunięty, nowy obrazek bez stylu | nowy plik bez stylu, stary ze stylem AI zostaje |
| Ręczny wybór `image` w 🎨 | domyślne | dopiero na wyraźny wybór; wybór → `sync5` | nowy plik, wiersze przepięte |
| Wiersz bez logo | pobierz / reużyj | jak obok | jak obok |

## 6. Znane ograniczenia

- Styl nałożony przed wersją 0.10.0 nie ma `base_md5`, więc 🎨 nie wie, czy jest aktualny (bez ostrzeżenia).
  Wystarczy go raz nałożyć ponownie albo przeliczyć.
- Kandydat, który już czeka na decyzję, nie jest odświeżany, jeśli źródło w międzyczasie zmieni obrazek jeszcze raz.
  Zostanie odświeżony po decyzji „zostaw” i kolejnej aktualizacji.
