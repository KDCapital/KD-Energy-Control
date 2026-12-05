# KD Energy Control

**Modulair Nederlands Home Energy Management System** — Docker-first en Home Assistant App-ready.

KD Energy Control plant en stuurt huishoudelijke energie elke 5–15 minuten opnieuw met
Model Predictive Control (MPC). De optimizer minimaliseert netto euro's onder Nederlandse
tarieven: EPEX-kwartierprijzen, energiebelasting, btw, terugleververgoeding,
terugleverkosten en het einde van de salderingsregeling op 1 januari 2027. Een aparte
veiligheidslus van 1 seconde bewaakt de hoofdzekering, onafhankelijk van de solver.

![Overzicht van het dashboard](docs/images/overview.png)

## Kernfuncties

| Laag | Wat het doet |
|---|---|
| **Prijzen** | epexprijzen.nl open API, 15-minuten- en uurcontracten, of handmatig vast; 2026/2027-belastingtabellen, saldering t/m 2026, terugleververgoeding en terugleverkosten. |
| **MPC / MILP** | CVXPY + HiGHS met 96 kwartieren, batterij-SoC, EV-minimumstroom (binair), warmtepomp, zekeringgrens, curtailment en vier strategieën. Heuristische fallback als de solver faalt. |
| **Veiligheid** | 1s Dynamic Load Balancing op P1-fasestromen, write-throttling tegen EEPROM-slijtage, dead-man's switch en veilige OCPP/SG-Ready-terugval. |
| **Grootboek** | SQLite (optioneel PostgreSQL), kwartierallocatie naar net/zon/batterij, kosten per apparaat, dag- en maandrapportages. |
| **EV, laadvergoeding & ERE** | OCPP 1.6J-sessies met MID-meterstanden, integrale kostprijs, E-Flux-laadvergoeding en een Joulo-ERE-jaaroverzicht. |
| **Hardware** | HomeWizard P1 (lokale API v1 of v2), RAEDIAN NEO/NEX en Alfen Eve via Modbus, Deye 3-fase LV/HV hybrides via Solarman V5 of Modbus TCP, Marstek Venus-accu's via Open API (UDP) of Modbus TCP/RTU, DSMR 5.0 P1 (serieel of TCP), OCPP 1.6J Central System, Modbus TCP, Home Assistant REST-bridge en SG-Ready. De simulator is alleen voor tests. |
| **Plugins** | Alle apparaatkoppelingen zijn pluginmodules met manifest, discovery en eigen map; toevoegen/verwijderen is een map toevoegen/verwijderen. |
| **Inbedding** | Eén container met webinterface, `docker compose`, en dezelfde image als Home Assistant App met Ingress. |

## Snel starten met Docker

```bash
git clone <deze-repo> kd-energy-control
cd kd-energy-control
cp .env.example .env          # optioneel: stel HEMS_AUTH_TOKEN in
docker compose up -d --build
```

Open <http://localhost:8099>. De app start zonder apparaten: eerst doorloop je de
prijsbron-wizard, daarna voeg je je HomeWizard P1-meter toe via **Apparaten &
adapters → Apparaat toevoegen**. Zonder meter blijft de app een prijs- en
monitoringdashboard; de simulator is alleen voor tests beschikbaar.

```bash
docker compose logs -f hems
docker compose down
```

Gegevens staan in `./data` (`config.json`, `hems.db`, `logs/`, `exports/`). Maak hier een
back-up van.

## Home Assistant App

De repository is een **self-contained Home Assistant App-repository**: er is geen
registry-image nodig. Home Assistant bouwt de App lokaal uit `ha-app/src`, inclusief de
volledige broncode. Zo werkt “repository toevoegen → zoeken → installeren” direct.

### Installeren via de Add-on Store

1. Zorg dat de repository **publiek** op GitHub staat:
   <https://github.com/KDCapital/KD-Energy-Control>.
2. Open Home Assistant → **Instellingen → Add-ons → Add-on Store**.
3. Klik rechtsboven op **⋮ → Repositories**.
4. Voeg toe: `https://github.com/KDCapital/KD-Energy-Control`.
5. Sluit het venster en zoek in de store naar **KD Energy Control**.
6. Klik **Installeren**. Supervisor bouwt de image lokaal; de eerste build duurt
   doorgaans 5–15 minuten (CVXPY, SciPy, scikit-learn, PVLib).
7. Start de App en open hem via het zijpaneel (Ingress).

De repository bevat `repository.yaml` en de App-map `ha-app/` met `config.yaml`,
`Dockerfile` en `src/`. De App gebruikt geen `image:`-verwijzing, juist zodat Supervisor
lokaal bouwt.

> **Voorwaarde:** de GitHub-repository moet publiek zijn; een private repo kan Home
> Assistant niet zonder extra credentials klonen. Is de repo privé, gebruik dan de
> lokale stage-route of publiceer een image (zie
> [`docs/INSTALL_HA_APP.md`](docs/INSTALL_HA_APP.md)).

### Updaten

Na een nieuwe commit op `main`:

1. **Instellingen → Add-ons → Add-on Store → ⋮ → Check for updates**.
2. Open **KD Energy Control** en kies **Bijwerken**. Supervisor bouwt de nieuwe versie.
   `/data` blijft bewaard.

### Lokale installatie zonder GitHub

Vanaf een clone op de HA-host:

```bash
scripts/stage_ha_app.sh /addons/kd_energy_control
```

Daarna: **Add-on Store → ⋮ → Check for updates → Local add-ons → KD Energy Control**.
Dit is handig voor ontwikkeling of een private fork.

Een adapter of apparaat verwijderen kan met de **Verwijderen**-knop in
**Instellingen → Apparaten & adapters**. Adapters worden direct live herladen;
een herstart is niet nodig.

### App-opties

| Optie | Betekenis |
|---|---|
| `auth_token` | Optionele toegangscode bovenop Ingress. |
| `grid_operator`, `fuse_a` | Netbeheerder en hoofdzekering. |
| Prijsbron, leverancier en interval | Stel je in via de wizard in de webinterface, niet via App-opties. |
| `battery_*` | Capaciteit, laadvermogen, netladen (met fiscale bevestiging). |
| `ev_*` | Doel-SoC, vertrektijd, maximumstroom. |
| `pv_*`, `latitude`, `longitude` | PV-model en locatie. |
| `dry_run` | Alleen plannen, niet schakelen. |

De App-opties worden **alleen bij de allereerste installatie** toegepast. Daarna is
`/data/config.json` leidend: een update of herstart overschrijft je in de webinterface
gekozen strategie, netlaadvlaggen en andere instellingen niet meer. Wijzig instellingen
na de eerste start dus via de webinterface, niet via de Supervisor-UI.

## Architectuur in één oogopslag

```
                         ┌────────────────────────────────────────────┐
                         │  Home Assistant (optioneel)                │
                         │  Ingress → webinterface · bridge → devices │
                         └───────────────────────▲────────────────────┘
                                                 │ REST/WS
┌────────────────────────────────────────────────┴──────────────────────────────┐
│ KD Energy Control container (Docker / HA App)                                │
│                                                                               │
│  adapters/          runtime/                 core/                            │
│  DSMR P1 ───────►  1s veiligheidslus  ───►  pricing (2026/2027, DST)          │
│  OCPP 1.6J ─────►  MPC-lus 15 min     ───►  forecasting (PV, baseload)        │
│  Modbus TCP ────►  dead-man/watchdog  ───►  optimizer (CVXPY/HiGHS + fallback)│
│  HA bridge ─────►  command gate       ───►  ledger (SQLite/Postgres)          │
│  plugins ───────►  grootboeklus       ───►  EV/MID/ERE + CSV/PDF              │
│                                                                               │
│  FastAPI · Nederlandstalige webinterface · /api · /ws/status                  │
└───────────────────────────────────────────────────────────────────────────────┘
```

Diepere uitwerking: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) en
[`docs/ADR-001-docker-first.md`](docs/ADR-001-docker-first.md).

## Waarom een losse container?

Een Home Assistant Custom Integration draait in het HA Core-proces en deelt diens
Python-omgeving en musllinux-wheels. Een zware MILP-solver, een ML-model of een
Modbus-stack hoort daar niet thuis: een vastloper of geheugenlek raakt dan de hele
domotica. Deze app isoleert de optimalisatie, het grootboek en de veiligheidsregeling in
een eigen container. Home Assistant blijft een optionele UI en apparatenbrug.

## Tarieven en fiscale uitgangspunten

De standaardprijsbron is de open API van **epexprijzen.nl**. Die levert per leverancier
een all-in consumentenprijs inclusief btw, energiebelasting en leveranciersopslag. De
tariefmotor splitst die prijs voor de weergave weer uit, zodat niets dubbel wordt geteld.
De installatie begint met een wizard: prijsbron → leverancier → kwartier/uur → controle.
Handmatige invoer is alleen beschikbaar voor een vast contract.

De tariefmotor rekent per kwartier met:

```
inkoop  = (marktprijs excl. btw + leveranciersopslag + inkoopkosten
           + energiebelasting excl. btw) × (1 + btw)
verkoop = marktprijs + terugleververgoeding − terugleverkosten
```

* **2026:** energiebelasting stroom € 0,1108/kWh incl. btw, gas € 0,7268/m³ incl. btw.
* **2027 (voorstel, stand november 2026):** € 0,1065/kWh en € 0,7457/m³ incl. btw.
* **Saldering** stopt op 1 januari 2027 00:00 lokale tijd. Tot die grens krijgt
  teruglevering bij vaste contracten de inkoopwaarde; daarna de
  terugleververgoeding (met wettelijke minimumondergrens voor vaste contracten).
* **Terugleverkosten** worden van de verkoopprijs afgetrokken; de optimizer ziet zo het
  werkelijke netto verschil.
* **Netladen** van de accu is alleen toegestaan als zowel `battery.allow_grid_charge` als
  `battery.grid_charge_tax_ack` aan staan, vanwege niet-terugvorderbare energiebelasting
  en btw.
* **Dubbele energiebelasting** bij net-naar-net handel wordt niet weggepoetst; de
  energiebelasting zit in de inkoopprijs en de verkoopprijs bevat haar niet.

De tariefmotor werkt intern uitsluitend met UTC. Daardoor tellen de zomer- en
wintertijd dagen correct 92 respectievelijk 100 kwartieren; lokale tijd wordt alleen aan
de randen gebruikt.

## Hardware

| Apparaat | Protocol | Bijzonderheden |
|---|---|---|
| Slimme meter | HomeWizard P1 (API v2), DSMR 5.0 P1 (115200 8N1 of P1-over-IP) | Read-only; levert fasecurrenten voor de 1s-veiligheidslus. |
| EV-laadpaal | OCPP 1.6J, poort 9000 | TxDefaultProfile als veilige terugval; RemoteStart/Stop; MeterValues. |
| Batterij/omvormer | Modbus TCP (SunSpec of generiek) | Merkregisters moeten per installatie worden ingevuld; write-throttling en hysteresis. |
| Warmtepomp | Weheat via de Home Assistant-integratie, SG-Ready of Modbus | Kies in de wizard het merk Weheat; de plugin leest alleen de Weheat-apparaten uit HA en mapt de entiteiten automatisch. Sturen kan alleen via SG-Ready of Modbus. |
| Overige domotica | Home Assistant REST-bridge | Leest entiteiten en roept services aan; geen WebSocket-afhankelijkheid. |

Zie [`docs/PLUGINS.md`](docs/PLUGINS.md) voor het plugincontract, discovery en de
HomeWizard-koppeling. Zie [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) voor alle
adaptervelden. De
Modbus-adapter kan zonder ingevulde registers starten maar levert dan geen data; dat is
bewust — registers raden is gevaarlijk.

### OCPP beveiliging

De OCPP-server luistert standaard op `0.0.0.0:9000` zonder TLS. Publiceer deze poort
**niet** naar internet. Gebruik een apart VLAN of firewallregel, en configureer in de
laadpaal een veilig TxDefaultProfile. De app stuurt bij boot en bij dead-man een laag
terugvalprofiel.

## Webinterface

| Tab | Inhoud |
|---|---|
| Overzicht | Live kaarten, kwartierprijzen, vermogensplan, komende kwartieren, systeemstatus. |
| Planning | Strategiekeuze, 24h-plan, solverstatistieken en volledige kwartiertabel. |
| Kosten | Netto kosten, netafname/teruglevering, eigen zon, per-apparaatallocatie, benchmark. |
| Laden | Laadmodi, sessies met MID-meterstanden, kostprijs, E-Flux-vergoeding en ERE-overzicht. |
| Instellingen | Contract, net, batterij, EV, optimizer, voorspelling, adapters, laadvergoeding en ERE. |

De interface gebruikt relatieve paden en werkt daardoor onder HA Ingress. Er zijn geen
externe CDN's of build-stappen nodig.

## API

Belangrijkste endpoints (volledig overzicht in [`docs/API.md`](docs/API.md)):

```
GET  /api/health                  GET  /api/status
GET  /api/config                  PUT  /api/config
GET  /api/prices                  GET  /api/plan
POST /api/plan/run                GET  /api/devices
GET  /api/ledger/summary          GET  /api/ledger/daily
GET  /api/ev/sessions             GET  /api/ev/declaration
GET  /api/ev/declaration.csv      GET  /api/ev/declaration.pdf
GET  /api/backtest                POST /api/devices/{id}/command
POST /api/safety/safe             WS   /ws/status
```

## EV-laadvergoeding en ERE

Het grootboek koppelt elke sessie aan tag/voertuig, bewaart de MID-meterstanden en
MeterValues, en berekent de integrale kostprijs: variabele stroomkosten naar herkomst
(net/zon/batterij), energiebelasting en btw, plus een naar rato aandeel vaste kosten.
De laadvergoeding staat als apart veld en verlaagt de kostprijs alleen bij integrale
kostenvergoeding, niet bij een zakelijke doorleveringsafspraak tegen marktprijs.

De ERE-koppeling met Joulo staat hier los van: die leest alleen de ERE-positie,
openstaande verkopen en marktprijs. Er worden geen ERE-boekingen automatisch uitgevoerd.

Dit is administratieve ondersteuning, geen fiscaal advies. Controleer de actuele
Belastingdienst-kaders (KG:204:2024:13, KG:204:2024:14, KG:204:2026:16) en de
ERE-voorwaarden van de inboekdienst.

## Ontwikkelen en testen

```bash
uv sync --extra dev
uv run ruff check hems tests
uv run mypy hems
uv run pytest
```

De suite dekt onder meer:

* 92/96/100-kwartierdagen en de salderingsgrens,
* de 2026/2027-belastingberekening en terugleveringsondergrens,
* MILP-accu-arbitrage, EV-minimumstroom, piekbewaking en fallback,
* DSMR-parsing/CRC, OCPP-frames, write-throttling,
* grootboekintegratie, EV-kostprijs, laadvergoeding, ERE-koppeling en PDF/CSV-export,
* API-endpoints en statische bestanden.

Lokale ontwikkelserver:

```bash
HEMS_DATA_DIR=./data/dev uv run hems
```

## Status en beperkingen

Deze versie is een productiewaardige **verticale slice**, geen afgerond consumentenproduct:

* OCPP 1.6J is ondersteund; 2.0.1 staat op de roadmap.
* Modbus-registers zijn niet merk-specifiek voorgevuld; vul `read_points`/`write_points`
  in volgens de fabrikant.
* De Home Assistant-bridge gebruikt REST-polling, geen WebSocket.
* De ERE- en Belastingdienst-regels zijn configureerbaar; wijzigingen in wet- en
  regelgeving moeten periodiek worden bijgewerkt.
* De salderingsjaarcap wordt niet per kwartier afgekapt; de engine ziet de volledige
  periode tot 1 januari 2027.
* TLS voor OCPP en gebruikersbeheer met meerdere rollen ontbreken nog.
* De warmtepomp modellering dekt ruimteverwarming; tapwater wordt niet onderbroken.

Zie [`docs/OPERATIONS.md`](docs/OPERATIONS.md) voor back-up, logging, herstart en
probleemoplossing.

## Changelog

Zie [CHANGELOG.md](CHANGELOG.md) voor de wijzigingen per versie.

## Licentie

MIT — zie [LICENSE](LICENSE).
