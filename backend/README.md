# Ledenbeheer

Ledenbeheersysteem voor sportstudio's en personal trainers, gebouwd op de creditpool-engine.
Drie ingangen: `/beheer` (medewerkers), `/app` (leden, werkt op de telefoon) en `/widget` (rooster en
proeflessen op je eigen website).

## Starten

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Uitproberen met voorbeeldgegevens (aparte database)
export DATABASE_URL=sqlite:///./demo.db
python scripts/setup.py --demo
uvicorn app.server:app            # open http://localhost:8000

# Echt gebruik: DATABASE_URL weglaten en je eigen account aanmaken
python scripts/setup.py
```

Zet de demodatabase nooit online: de wachtwoorden zijn openbaar. Draai met één worker; de beveiliging
tegen dubbele boekingen en dubbele factuurnummers werkt binnen één proces.

Losse demo in één HTML-bestand, zonder server: `python demo/build.py demo.html`. Die gebruikt de echte schermen
met een vereenvoudigde, nagebootste server (`demo/mock.js`).

## Instellingen (omgevingsvariabelen)

| Variabele | Waarvoor |
|---|---|
| `PUBLIC_URL` | Webadres, bijv. `https://leden.jouwstudio.nl`. Nodig voor uitnodigingen, Mollie en veilige cookies |
| `DATABASE_URL` | Standaard `sqlite:///./creditpool.db`. Maak hier dagelijks een back-up van |
| `MOLLIE_API_KEY` | Zet online betalen en automatische incasso aan. Begin met een `test_`-sleutel |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | E-mail versturen (STARTTLS, standaard poort 587) |

## Belangrijke regels

- Elke 5 minuten: facturen en credits voor nieuwe periodes, hervatten na pauze, rooster 8 weken vooruit,
  incasso's, herinneringen en e-mail.
- De eerste online betaling van een abonnement legt de incassomachtiging vast; latere facturen worden
  automatisch geïncasseerd. Een mislukte incasso herhaal je zelf via Financiën.
- Een bestelling in de app wordt pas geleverd na betaling; een verkoop door de studio direct.
- Een onbeperkt abonnement gaat vóór losse credits. Credits van een gepauzeerd abonnement zijn geblokkeerd.
- Leden melden zich af tot 12 uur (club) of 24 uur (PT) vooraf en krijgen een credit van 7 of 14 dagen terug,
  ook als het oorspronkelijke credit langer geldig was. Annuleert de studio, dan blijft de oude geldigheid
  staan, met minimaal 14 dagen.
- De wachtlijst schuift automatisch door, behalve binnen de afmeldtermijn: dan krijgt iedereen bericht.
- Trainers zien geen facturen, omzet of instellingen.

## Code

- `app/services.py`: regels van het ledenbeheer; `app/engine.py`: creditregels
- `app/server.py`: API en rechten; `app/auth.py`: inloggen; `app/integrations.py`: Mollie en SMTP
- `static/leden/`: schermen, zonder buildstap
- `python -m pytest`: alle tests

`app/main.py` en `static/index.html` zijn het oude testprototype. Dat heeft **geen login**: zet het nooit online.

---

# Creditpool Engine (prototype — Stap 1)

Backend die uitsluitend de businesslogica uit sectie 2 van
`requirements-jeroensport-apps.md` implementeert: credits toekennen,
verbruiken bij boeken, teruggeven bij op tijd afmelden, automatisch laten
vervallen, en overboeking voorkomen. Geen UI.

## Draaien

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Unit tests (alle businessregels)
python -m pytest -v

# Stap 2 — testscenario's voor de randgevallen, met pass/fail per scenario
python scenarios/run_scenarios.py

# Stap 3 — dummy-CSV importeren in creditpool.db
python scripts/import_csv.py data/dummy_customers.csv

# Stap 4 — API + testschermpje samen starten, open daarna http://localhost:8000/ui/
uvicorn app.main:app --reload
```

## Structuur

- `app/models.py` — datamodel (Customer, Trainer, Session, Credit, Booking)
- `app/engine.py` — **alle businessregels uit sectie 2**, puur en los van HTTP
- `app/errors.py` — typed exceptions per regelovertreding
- `app/main.py` — dunne FastAPI-laag rond `engine.py`
- `tests/` — één testbestand per regelgroep, draait rechtstreeks tegen `engine.py`
- `scenarios/run_scenarios.py` — Stap 2: de 7 afgesproken randgeval-scenario's
  tegen de echte HTTP-API, met duidelijke pass/fail-uitkomst per scenario
- `app/csv_import.py` — Stap 3: importeert klanten + resterende credits uit
  een CSV in het datamodel van Stap 1
- `data/dummy_customers.csv` — voorbeeld-CSV met dummy-klantdata (12 rijen,
  waaronder één rij met een ontbrekend product om de foutafhandeling te
  demonstreren)
- `scripts/import_csv.py` — CLI om een CSV te importeren in `creditpool.db`
- `static/index.html` — Stap 4: dun testschermpje, rechtstreeks tegen deze
  API aan (geen mockdata), geserveerd door FastAPI zelf onder `/ui/`

Zie de sessie-samenvatting voor het volledige datamodel en de gemaakte
aannames.
