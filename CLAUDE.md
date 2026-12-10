# Energy Tracker (Home Assistant) – Projektstand

Custom Integration `energy_tracker` (HACS) mit eigenem Sidebar-Panel: Zählerstände erfassen,
Verbrauch/Kosten auswerten, Abrechnung prognostizieren. Aktuelle Version: **0.7.4**,
Mindestversion HA 2025.11 (hacs.json), getestet mit HA 2026.2.

## 1. Architektur (`custom_components/energy_tracker/`)

- `calc.py` – Rechenkern ohne HA: Tagesverteilung zwischen Ablesungen (Saisonprofil),
  Jahresrate/Prognose, Tarife inkl. Preisphasen, Abrechnungszeiträume, Abschlagsplan,
  `billing_forecast`, `compare_bill`/`bill_plausibility`, `reading_at` (Interpolation zum Stichtag),
  `bill_conversion_factor` (gemeinsamer Faktor-Helfer), `combined_plausibility`, `bills_summary`,
  `suggest_bill_kind`, `tariff_for_period`/`bill_provider` (Versorger einer Rechnung).
- `costs.py` – ohne HA: Kostenentwicklung je Kalender-/Abrechnungsjahr, `bill_days`
  (Abrechnungskosten auf Tage verteilen + Hochrechnung angrenzender Tage), Randlücken, `sum_years`.
- `importer.py` – ohne HA: CSV-Import (iOS-App „Energy Tracker“ + eigenes Format), Vorschau.
- `analysis.py` – Auswertungen auf Basis des Stores (Übersicht, Statistik, Abrechnung, Kostenhistorie).
- `store.py` – Persistenz (`homeassistant.helpers.storage.Store`), CRUD, Validierung, Migration.
- `energy_stats.py` – externe Langzeitstatistiken fürs Energie-Dashboard (Recorder), inkrementell.
- `reminder.py` – Ablese-Erinnerung (reine Entscheidungslogik + `ReminderManager`).
- `photo.py` – Foto-Upload-View `/api/energy_tracker/recognize`, AI-Task-Erkennung,
  Zählernummer-Abgleich, Fotoarchiv im Media-Ordner.
- `permissions.py` – `can_record_readings(hass, user, options)`, Decorator
  `require_reading_permission`, Benutzerliste/-namen für Options-Flow und Panel.
- `devices.py` – Gerätesuche: `async_get_device_by_identifier` mit Fallback `async_get_device`.
- `websocket.py` – alle `energy_tracker/*`-Befehle; schreibende Befehle mit `require_admin`;
  `bill/check` prüft eine Abrechnung im Formular vor dem Speichern; `permissions` liefert
  dem Panel is_admin/can_record_readings und Namen der Erfasser.
- `sensor.py` – Sensoren pro Zähler (Zählerstand ohne state_class!, Verbrauch, Prognose,
  Abrechnung, Letzte Abrechnung). `binary_sensor.py` – „Ablesung fällig“ pro Zähler.
- `config_flow.py` – Panel-Optionen, AI-Task-Entität, Erinnerungsoptionen (Options-Flow).
- `frontend/energy-tracker-panel.js` – Web Component ohne Build/Bibliotheken, eigene SVG-Charts.
- `frontend/price-format.js` – reine Funktionen ct↔€, Parsing, Plausibilität, Sortierung/Status,
  Gas-Faktor (`factorFromGasValues`, `gasValueIssues`), `suggestConsumption`,
  `contractForPeriod`, `providerSuggestions`.
- `frontend/photo-utils.js` – reine Funktionen EXIF-Datum, Fotodatum, Plausibilität Foto-Zeilen,
  Zustand des Prüfablaufs (Schritte bestätigt/übersprungen/gespeichert, Zusammenfassung),
  Foto-Auswahl vor der Erkennung (`fileKey`, `addToSelection`, `removeFromSelection`, `sortSelection`).
- Panel importiert die Module mit `?v=<manifest-version>` (Cache); Test prüft die Version.

## 2. Datenmodell (Store `energy_tracker.data`, **STORAGE_VERSION = 4**)

- **meters**: id, name, type (electricity/gas/water/heat/oil/other), unit (kWh/MWh/m³/L), number,
  profile, annual_estimate, billing_day/billing_month (Stichtag, Std. 30.09.),
  forecast_method (`last_year` | `average`).
- **readings**: id, meter_id, date (Stand am Ende des Tages), value, reset (Zählerwechsel), note,
  source (`manual` | `bill`), photo (media-source-ID, falls per Foto erfasst),
  created_by (User-ID des Erfassers, optional ohne Formatänderung, ab 0.7.4).
  Hinweis: per Foto erfasste Stände haben derzeit `source = manual` + Feld `photo`.
- **contracts**: Startpreise unit_price (€/Abrechnungseinheit), base_price (€/Monat),
  conversion_factor (+ optional calorific_value, z_number), advance_payment, payments_per_year (11|12),
  payment_day, first_payment,
  `price_changes` [{date, unit_price?, base_price?, conversion_factor?, calorific_value?, z_number?, note}]
  (leer = unverändert),
  `advance_changes` [{date, amount}]; gespeichert aufsteigend nach Datum.
- **bills**: Zeitraum, kind (annual|interim|final|None = Vorschlag), provider (None = aus Vertrag), consumption
  (+ consumption_unit meter|billing), total_cost, advances_paid,
  balance (+ = Erstattung), new_advance(+_from), reading_start/end (+ reading_end_estimated),
  unit_price/base_price/conversion_factor (+ calorific_value, z_number; nur Info), note.
  kind, calorific_value, z_number (0.7.2) und provider (0.7.3) sind optional, ohne Formatänderung.
- Separater Store `energy_tracker.reminder`: {reminded: {meter_id: date}, shown: [meter_ids]}.
- **Regel: Jede Formatänderung des Stores = STORAGE_VERSION erhöhen + Migration in
  `store.migrate()` + Test.** Neue optionale Daten möglichst ohne Formatänderung lösen.

## 3. Fachliche Entscheidungen (nicht ändern ohne Rücksprache)

- Abrechnungsjahr pro Zähler: Tag nach Stichtag bis Stichtag (Std. 30.09.), unabhängig vom
  Vertragsbeginn; Label „2025/26“. Zählerstand am Stichtag per Saisonprofil interpoliert.
- Abrechnungen laufen von Ablesung zu Ablesung; Tage ohne Tarif bis 45 Tage vor/nach einer
  Abrechnung werden mit deren Preis bewertet (Arbeits-/Grundpreis der Rechnung, sonst
  Gesamtkosten/Verbrauch), Quelle `bill_extrapolated`. Tarif hat Vorrang.
- Erfasste Abrechnung hat Vorrang vor eigener Berechnung; mehrere Abrechnungen mit Enddatum im
  Abrechnungsjahr werden summiert (fehlende Angaben → `result_incomplete`).
- Abschläge/Ergebnis eines Zählers nur zusammen mit dessen Kosten anzeigen/summieren.
- Umrechnungsfaktor einer Abrechnung (`calc.bill_conversion_factor`, gemeinsam für
  `bill_plausibility`, `compare_bill`, `costs.bill_days`): Faktor der Rechnung → Tarif mit
  explizitem Faktor (≠ 1) nahe der Rechnungsmitte → 1 bei gleichen Einheiten, sonst None.
  Ohne Faktor bei verschiedenen Einheiten: nicht prüfbar (`no_conversion_factor`), nie mit Faktor 1.
- Plausibilität: > 25 % Abweichung = Warnung (nur bei ≥ 80 % gemessen). Einheit verwechselt
  (Wert passt zur anderen Einheit, ±25 %, auch über Zählerstände der Rechnung) → `unit_mismatch`
  mit Vorschlag statt Warnung. Mehrere Rechnungen eines Abrechnungsjahres: Summe ≤ 25 % →
  keine Warnung an Einzelrechnungen, neutraler Hinweis `combined`.
- Abrechnungsübersicht pro Abrechnungsjahr: alle Rechnungen mit Enddatum im Jahr, Summen wie
  costs.py (`bills_summary`, `result_incomplete`), Vergleich auf Jahresebene (Summe).
- Art der Abrechnung: gespeichert oder vorgeschlagen; nächster Vertrags-/Rechnungsbeginn
  ≤ 14 Tage nach Ende mit anderem Anbieter → final; sonst < 300 Tage → interim; sonst annual.
  Abschläge bei Teilrechnungen nur vergleichen, wenn im Zeitraum Abschläge fällig waren.
- Sensor „Letzte Abrechnung“ = letztes abgeschlossenes Abrechnungsjahr (Summe seiner Rechnungen),
  Attribut `providers`.
- Kosten-, Abschlags- und Ergebnisvergleich (Einzelrechnung und Jahr) nur bei
  cost_coverage ≥ 0,99, sonst None; Panel „Kein Kostenvergleich – Tarif deckt nur x % …“.
- Versorger einer Rechnung: Feld `provider`, sonst Vertrag mit größter Überdeckung des
  Zeitraums (abgeleitet, kursiv); Formular füllt ihn beim Anlegen/Ändern des Zeitraums vor.
  Schlussrechnung: nächste Rechnung oder nächster Vertrag (≤ 14 Tage) mit anderem Versorger.
- Gas: Faktor direkt oder Brennwert × Zustandszahl; `conversion_factor` ist maßgeblich,
  Brennwert/Zustandszahl nur Info. Rückfrage bei Brennwert ∉ 8–13, Z ∉ 0,80–1,05, Faktor ∉ 7–14.
- Kosten nur für Tage mit Tarif/Abrechnung; Lücken nie als 0 € (gap: no_data/no_tariff),
  `cost_coverage` überall ausweisen. Aufteilung Arbeits-/Grundpreis unbekannt → `split_known=False`.
- Fehlen ≤7 Tage am Jahresanfang/-ende: mit Nachbar-Tagesdurchschnitt schätzen, Jahr bleibt complete.
- Preise intern €/Einheit; Panel zeigt/erfasst bei Abrechnungseinheit kWh in ct/kWh
  (Rückfrage < 1 oder > 100 ct/kWh bzw. < 0,10 oder > 20 €/Einheit).
- Prognose Standard `last_year`: gemessener Verbrauch der letzten 365 Tage, saisonal gewichtet;
  `average` (2 Jahre) bleibt wählbar. Wenig Daten → Mischung mit Referenzwert (30 Tage Gewicht).
- Energie-Dashboard nur über externe Statistiken `energy_tracker:<meter_id>_consumption` und
  `_cost` (stündlich, keine Zukunft); Kosten = dieselben Tageskosten wie Kostenentwicklung.
  Neuberechnung ab erstem geänderten Tag; Zählerstand-Sensor hat bewusst keine state_class.
- Erinnerung: fällig wenn letzte Ablesung älter als X Tage (> X); ein persistent_notification
  für alle Zähler + optional notify (Aktion mit url/clickAction oder Entität via send_message);
  Wiederholung erst nach Intervall; Zustand im eigenen Store (kein Doppel-Push nach Neustart).
- Fotos: EXIF-Datum vor dem Verkleinern lesen; eine Anfrage pro Foto; nie ungefragt speichern;
  Archiv `media/energy_tracker/<träger>/<jahr>/<monat>/<yyyymmdd>-<träger>[-zähler].jpg`.
- Foto-Upload: erst Auswahl prüfen (Raster, Entfernen, Anhängen ohne Duplikate per Name/Größe/
  lastModified, sortiert nach Aufnahmedatum), Erkennung erst mit „Jetzt auswerten“. Jede Datei nur
  einmal verkleinert (1600 px für Erkennung/Zoom, ~240 px Vorschau); Objekt-URLs werden freigegeben.
- Rechte: Option `reading_permission` admins (Std.) | all | selected (+ `reading_users`); Admins
  immer, System-Benutzer nie. Freigegeben nur neue Ablesung (`reading/save` ohne reading_id),
  `reading/save_batch` (ersetzen nur Admins → `already_exists`), `photo/discard`, Foto-Endpunkt.
  Alles andere `require_admin`; Prüfung immer serverseitig. Service `add_reading` unverändert.
- Foto-Prüfung: ein Foto pro Schritt (object-fit contain, Zoom), Zusammenfassung, erst dort
  „Alle speichern“. Zoom auf das Zählwerk per KI-Bounding-Box bewusst nicht umgesetzt (unzuverlässig).

## 4. Arbeitsweise

- Vor jedem Commit grün: `pytest -q`, `node --check` für alle `frontend/*.js`,
  `node --test tests/js/*.test.mjs` (läuft auch über pytest), `ruff check` + `ruff format`.
- Versionsnummer bei jedem Release in `manifest.json` **und** `const.VERSION` erhöhen und die
  Import-Versionen im Panel (`price-format.js?v=…`, `photo-utils.js?v=…`) anpassen.
- Reine Logik ohne HA-Abhängigkeit in eigene Module (calc, costs, importer, Frontend-Utils)
  mit Unit-Tests; HA-Teile mit pytest-homeassistant-custom-component testen.
- Testdaten im Format des iOS-Exports (Strom/Gas/Wasser 2024–2026, **synthetisch**, keine echten
  Werte): `tests/fixtures/energy_tracker_ios`. Repo ist öffentlich: keine persönlichen Daten
  (Zählerstände, Zählernummern, Namen, Versorger, Preise) ins Repo.
- UI-Änderungen in einer lokalen HA-Instanz mit Playwright prüfen (Desktop + 390 px).
- Nie auf dem Produktivsystem des Nutzers arbeiten; nur Branch `claude/intelligent-goodall-226m7n`.

## 5. Backlog (offen)

- Erinnerung: mehrere notify-Ziele (Mehrfachauswahl, alte Einzelauswahl migrieren,
  Fehler pro Ziel nur loggen).
- Foto-Upload: Plausibilität auch zwischen Fotos desselben Uploads; Hinweis „ungewöhnlich“
  bei Wasser (ganze m³) und kurzen Abständen entschärfen.
- Ablesungen per Foto mit eigener Quelle `source = "photo"` kennzeichnen (derzeit `manual`
  + Feld `photo`); erfordert Migration.
- Neue Zeile bei Preis-/Abschlagsänderungen oben statt unten einfügen.
- PDF-Import von Abrechnungen: bewusst zurückgestellt.

## 6. Versionsverlauf

- 0.1.0 Grundintegration: Zähler, Ablesungen, Auswertung Tag/Woche/Monat/Jahr, Verträge, Panel.
- 0.2.0 Zählerstand per Foto (AI Task) mit Zuordnung über Zählernummer.
- 0.3.0 Energie-Dashboard (externe Statistiken), Fotoarchiv, CSV-Export, Admin-Rechte.
- 0.4.0 CSV-Import der iOS-App „Energy Tracker“ mit Vorschau.
- 0.5.0 Abrechnungsjahr/Stichtag, historische Tarife, Abrechnungen, Abschlagsplan, Prognose last_year.
- 0.6.0 Preisänderungen im Vertrag, erweiterte Abrechnungen, Reiter „Kosten“ (Kostenentwicklung).
- 0.6.1 Randlücken ≤7 Tage, Kostenstatistik = Abrechnungskosten, split_known, source bill.
- 0.6.2 Mehrere Abrechnungen pro Jahr, 45-Tage-Hochrechnung, Plausibilitätsprüfung Abrechnung.
- 0.6.3 Panel: Preise in ct/kWh, beliebig viele Änderungszeilen, neueste zuerst, Badges.
- 0.7.0 Ablese-Erinnerung + binary_sensor, Mehrfach-Foto-Upload, Summenkorrektur, Device-API.
- 0.7.1 Foto-Upload: Prüfung Schritt für Schritt (großes Foto mit Zoom) + Zusammenfassung; Foto bleibt
  bei fehlgeschlagener Erkennung erhalten.
- 0.7.2 Abrechnungen: Einheiten-Verwechslung erkennen + umstellen, Prüfung im Formular (`bill/check`),
  Verbrauchsvorschlag, gemeinsame Plausibilität pro Jahr; mehrere Rechnungen pro Abrechnungsjahr
  mit Summen und Art (Jahres-/Zwischen-/Schlussrechnung); Gas-Faktor aus Brennwert × Zustandszahl.
- 0.7.3 Kostenvergleich nur bei vollständiger Tarifabdeckung; Versorger an jeder Abrechnung
  (Feld, Vorbelegung aus Vertrag, Anzeige „Versorger · Art“, Erkennung Schlussrechnung, Sensor).
- 0.7.4 Foto-Auswahl mit Vorschau vor der Erkennung; Zählerstände erfassen auch ohne Admin-Rechte
  (Option admins/all/selected, Prüfung serverseitig, `permissions`-Befehl, `created_by`).
