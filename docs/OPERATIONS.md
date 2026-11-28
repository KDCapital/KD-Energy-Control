# Bedrijf en onderhoud

## Back-up en herstel

Alle persistente data staat in `/data` (Docker: `./data`):

```
/data/config.json          configuratie
/data/hems.db              SQLite-grootboek (WAL-bestanden horen erbij)
/data/logs/hems.log        roterende logbestanden
/data/exports/             gegenereerde declaraties
/data/options.applied.json marker voor HA-app-opties
```

Maak een consistente back-up:

```bash
docker compose stop hems
tar -czf kd-energy-$(date +%F).tar.gz data/
docker compose start hems
```

Of met SQLite online:

```bash
sqlite3 data/hems.db ".backup 'data/hems-backup.db'"
```

Herstel: stop de container, vervang `hems.db` (en verwijder `-wal`/`-shm`), start weer.
De configuratie is een gewoon JSON-bestand en kan apart worden bewaard.

## Logging

* Standaard naar stdout en `/data/logs/hems.log` (5 MB, 3 rotaties).
* `HEMS_LOG_LEVEL=DEBUG` voor adapters en solverdiagnose.
* De webinterface toont de laatste warnings en recente commando's.
* `GET /api/commands` laat zien welk commando wanneer naar welk apparaat ging en of het
  slaagde.

## Gezondheid

```bash
curl -s http://localhost:8099/api/health | jq
docker inspect --format '{{.State.Health.Status}}' kd-energy-control
```

`degraded` betekent meestal een adapter die offline is of een prijsbron die tijdelijk
niet bereikbaar was. De veiligheidslus blijft onafhankelijk doorwerken.

## Veilige standen

* **Handmatig:** `POST /api/safety/safe` of de knop in de webinterface.
* **Dead-man:** automatisch na `safety.deadman_timeout_s` zonder besturingscyclus.
* **Bij afsluiten:** de container zet EV op 0 A, batterij passief en SG-Ready op normaal, en stopt de adapters.
* **Laadpaal:** OCPP TxDefaultProfile blijft lokaal als terugval actief.

## Write-throttling

Omvormers en batterijen kunnen last krijgen van EEPROM/flash-slijtage bij frequente
moduswijzigingen. De `CommandGate` schrijft alleen bij een gewijzigde waarde, buiten de
hysterese, met een minimuminterval en een maximum per uur. De Modbus-adapter heeft
daarnaast een eigen `WriteGuard`. Pas `safety.write_throttle_s` en de Modbus-opties alleen
aan als de fabrikant hogere schrijffrequenties expliciet toestaat.

## Databaseonderhoud

SQLite draait in WAL-modus. Normaal is geen onderhoud nodig. Voor grote installaties:

* kies PostgreSQL via `HEMS_DATABASE_URL=postgresql://...`;
* installeer de extra `postgres` (`uv sync --extra postgres` of de image met extra);
* de schema-initialisatie is idempotent en draait bij het starten.

Bewaarratio: `ledger.retention_days` (standaard 3650). Oude ruwe samples kunnen handmatig
worden opgeruimd; afgesloten kwartierintervallen zijn de financiële bron en moeten langer
worden bewaard.

## Updates

```bash
git pull
docker compose build --pull
docker compose up -d
```

Controleer na een update:

1. `/api/health` en de systeemstatus;
2. de eerstvolgende MPC-run (solver en `feasible`);
3. de veiligheidslus (fasecurrenten, geen DLB-ingrepen);
4. een testdeclaratie in de EV-tab.

## Terugval en noodprocedure

1. Zet de App/container in **dry-run** (Instellingen → Algemene → Dry-run) als plannen
   verdacht zijn.
2. Gebruik **Veilige standen** om EV, batterij en warmtepomp passief te zetten.
3. Controleer de laadpaal en omvormer lokaal; de HEMS is nooit de enige beveiliging.
4. Bij twijfel: container stoppen. De OCPP-terugval en SG-Ready-stand 2 blijven in de
   hardware actief.

## Privacy en beveiliging

* De app verstuurt alleen prijs-, weer- en PV-verzoeken naar epexprijzen.nl/EnergyZero/ENTSO-E,
  Open-Meteo, Forecast.Solar of Solcast.
* Home Assistant-tokens en API-sleutels staan in `/data/config.json`; bescherm dat bestand
  en de back-up.
* Zet `HEMS_AUTH_TOKEN` als de webinterface buiten Ingress bereikbaar is.
* Publiceer poort 9000 (OCPP) niet op internet.
* De container draait als niet-root (UID 1000) na de entrypoint.
