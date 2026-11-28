# Installatie als Home Assistant App

De App-verpakking staat in [`../ha-app/`](../ha-app/). Dezelfde container draait ook
zelfstandig via Docker Compose; de App voegt Ingress, App-opties, persistentie in `/data`
en de Supervisor-levenscyclus toe.

## Vereisten

* Home Assistant OS of Supervised, met de Advanced SSH & Web Terminal add-on (of een
  andere manier om bestanden in `/addons` te plaatsen).
* Architectuur `amd64` of `aarch64`.
* Voor OCPP: een laadpaal die naar de HA-host kan verbinden op poort 9000.
* Voor P1: bij voorkeur P1-over-IP. USB-serieel vereist een device-mapping in de
  App-configuratie en is niet standaard ingeschakeld.

## Route A — lokaal bouwen (zonder registry-image)

1. Kopieer de repository naar de HA-host:

   ```bash
   git clone <deze-repo> /tmp/kd-energy-control
   cd /tmp/kd-energy-control
   ```

2. Stage de App naar `/addons`:

   ```bash
   scripts/stage_ha_app.sh /addons/kd_energy_control
   ```

   Het script:

   * kopieert `ha-app/config.yaml`, `Dockerfile`, `icon.png`, `logo.png`;
   * kopieert `hems/`, `web/`, `pyproject.toml`, `uv.lock` en de entrypoint;
   * verwijdert de `image:`-regel, zodat Supervisor lokaal bouwt;
   * verwijdert `__pycache__`-bestanden.

3. In Home Assistant: **Instellingen → Add-ons → Add-on store → ⋮ → Check for updates**.
   Onder **Local add-ons** verschijnt **KD Energy Control**.

4. Kies **Installeren**. De eerste build duurt enkele minuten (CVXPY, SciPy,
   scikit-learn, PVLib). Daarna: **Start**.

5. Open de App via het zijpaneel (Ingress) of via **Open webinterface**.

6. Stel eventueel de App-opties in bij **Configuratie** en herstart. De webinterface is
   daarna de primaire plek voor contract-, batterij-, EV- en adapterinstellingen.

### Updaten

```bash
cd /tmp/kd-energy-control
git pull
scripts/stage_ha_app.sh /addons/kd_energy_control
```

Daarna in de Add-on Store **Check for updates** en de App bijwerken. `/data` blijft
bewaard.

## Route B — repository met gepubliceerde image

1. Publiceer de repository op GitHub.
2. De workflow `.github/workflows/docker.yml` bouwt bij een tag of push naar `main`
   multi-arch images naar GHCR.
3. Pas in `ha-app/config.yaml` de `image:` aan naar uw eigen pad, bijvoorbeeld:

   ```yaml
   image: ghcr.io/mijn-gebruikersnaam/kd-energy-control:1.0.0
   ```

4. Voeg in Home Assistant de repository-URL toe:
   **Instellingen → Add-ons → Add-on store → ⋮ → Repositories**.
5. Installeer **KD Energy Control** uit de repository.

De image moet publiek of voor de HA-host toegankelijk zijn. Bij een private GHCR-image
moet u in Supervisor eerst een registry-referentie configureren.

## App-opties

De opties worden bij de eerste start en na wijziging toegepast. Daarna blijven
UI-wijzigingen in `/data/config.json` behouden. Zie
[`CONFIGURATION.md`](CONFIGURATION.md) voor de velden.

```yaml
demo: true
strategy: cost_minimization
contract_type: dynamic_quarter
grid_operator: liander
fuse_a: 25
tax_year: 2027
battery_capacity_kwh: 10
ev_target_soc: 80
ev_departure_time: "07:30"
pv_kwp: 4
latitude: 52.3676
longitude: 4.9041
dry_run: false
```

## Poorten en netwerk

| Poort | Gebruik |
|---|---|
| `8099/tcp` | Webinterface; via Ingress niet rechtstreeks nodig. |
| `9000/tcp` | OCPP 1.6J Central System voor de laadpaal. |

De App gebruikt **geen host-netwerk** en is niet privileged. P1-over-IP en Modbus gaan
via gewone TCP-verbindingen. Publiceer poort 9000 niet naar internet.

### USB-P1 in Home Assistant OS

De standaardconfiguratie bevat geen device-mapping, omdat een ontbrekend device de App
kan laten weigeren te starten. Gebruik P1-over-IP (aanbevolen), of voeg in een eigen
App-variant toe:

```yaml
devices:
  - /dev/ttyUSB0:/dev/ttyUSB0
```

en kies in de webinterface `dsmr_p1` met `mode: serial`. Controleer het device-pad in
Home Assistant (Hardware → Systeemhardware).

## Ingress en relatieve paden

De webinterface laadt CSS/JS via `static/...` en roept `api/...` relatief aan. Daardoor
werkt zij onder `/api/hassio_ingress/<token>/`. De API vertrouwt Ingress-requests wanneer
`trust_ingress` aan staat (standaard). Zonder Ingress en met `auth_token` is een login
nodig.

## Probleemoplossing

| Symptoom | Oorzaak/oplossing |
|---|---|
| App start niet | Controleer het Supervisor-log; meestal een build- of poortfout. |
| Geen gegevens | Staat `demo` uit en is er geen echte adapter actief? Activeer DSMR/Modbus/HA. |
| OCPP-laadpaal verbindt niet | Controleer `ws://<host>:9000/ocpp/<id>`, subprotocol `ocpp1.6` en firewall. |
| Verkeerde tarieven | Controleer contracttype, `tax_year`, opslag en terugleverkosten. |
| Geen ERE | MID-meter ontbreekt of `ere.require_mid_meter` staat aan. |
| Wijziging niet actief | Adapterwijzigingen vereisen een herstart; tarief/strategie niet. |
| Database beschadigd | Herstel de back-up van `/data/hems.db`; SQLite gebruikt WAL-bestanden. |

## Verwijderen

Verwijder de App via Supervisor. `/data` wordt dan verwijderd; maak eerst een back-up van
`/data` (config, database, exports).
