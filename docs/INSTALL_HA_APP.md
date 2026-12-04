# Installatie als Home Assistant App

De repository is een complete Home Assistant App-repository. Home Assistant bouwt de App
lokaal uit de broncode in `ha-app/src`; er is **geen vooraf gepubliceerde image nodig**.
Daardoor werkt installeren via **repository toevoegen → zoeken → installeren**.

## Vereisten

* Home Assistant OS of Home Assistant Supervised.
* De GitHub-repository moet **publiek** zijn:
  <https://github.com/KDCapital/KD-Energy-Control>. Een private repository kan Supervisor
  niet zonder extra credentials klonen.
* Architectuur `amd64` of `aarch64`.
* Internet tijdens de eerste build (PyPI, GitHub Container Registry voor het uv-image).
* Voor OCPP: een laadpaal die de HA-host op poort 9000 kan bereiken.
* Voor P1: bij voorkeur P1-over-IP. USB-serieel vereist een device-mapping en is niet
  standaard ingeschakeld.

## Route A — repository toevoegen (aanbevolen)

1. Open Home Assistant.
2. Ga naar **Instellingen → Add-ons → Add-on Store**.
3. Klik rechtsboven op **⋮ → Repositories**.
4. Plak de URL en klik **Toevoegen**:

   ```
   https://github.com/KDCapital/KD-Energy-Control
   ```

5. Sluit het venster. Ververs de Add-on Store indien nodig
   (**⋮ → Check for updates**).
6. Zoek naar **KD Energy Control** en open de App.
7. Klik **Installeren**. Supervisor clone't de repository en bouwt de image lokaal.
   De eerste build duurt doorgaans 5–15 minuten (CVXPY, HiGHS, SciPy, scikit-learn,
   PVLib).
8. Na de build: **Start**. Open de App via het zijpaneel (Ingress) of via
   **Open webinterface**.

De App-map `ha-app/` bevat:

```
config.yaml            App-manifest, opties, Ingress, poorten
Dockerfile             lokale build uit src/
src/hems/              volledige HEMS-bron
src/web/               webinterface
src/pyproject.toml     dependencies
src/uv.lock            lockfile
docker/entrypoint.sh   privilege-drop en /data-voorbereiding
```

Er staat bewust **geen `image:`** in `config.yaml`. Daardoor bouwt Supervisor lokaal in
plaats van een niet-bestaande registry-image te pullen.

### Updaten

1. Push een nieuwe commit naar `main`.
2. **Instellingen → Add-ons → Add-on Store → ⋮ → Check for updates**.
3. Open **KD Energy Control** en kies **Bijwerken**.
4. Supervisor bouwt opnieuw. `/data` (config, database, logs, exports) blijft bewaard.

### Eerste configuratie

De App opent na de eerste start automatisch de **prijsbron-wizard** onder
**Instellingen → Contract & tarief**:

1. kies **epexprijzen.nl** of **handmatig vast**;
2. kies de leverancier (34 epexprijzen.nl-vermeldingen) of vul je vaste tarief in;
3. kies 15 minuten of 1 uur;
4. controleer de vooraf ingevulde tariefvelden en sla op.

Daarna ga je naar **Instellingen → Apparaten & adapters** om een slimme meter te
koppelen. HomeWizard P1 wordt via mDNS gevonden; in een bridged App werkt multicast
soms niet, gebruik dan het handmatige IP-adres of een `/24`-subnet-scan. De meter
vraagt eenmalig om op de fysieke knop te drukken voor de API v2-token. Voor
API v1 zet je **Lokale API** aan in de HomeWizard-app en voeg je de kaart met
**API 1** toe; dat werkt zonder token. Activeer
daarna DSMR P1, OCPP, Modbus of de Home Assistant-bridge waar nodig. Koppel bij
**Apparaattoewijzing** elk apparaat aan de juiste adapter. Adapters worden live
herladen; een herstart is niet nodig.

Zie [`PLUGINS.md`](PLUGINS.md) voor de pluginarchitectuur en het toevoegen van
HomeWizard P1.

De webinterface is de primaire plek voor contract, batterij, EV, optimizer en adapters.
De Supervisor-opties zijn een startpunt en worden bij wijziging toegepast.

## Route B — lokale App zonder GitHub

Als de repository privé is of je wilt ontwikkelen zonder te pushen:

```bash
git clone https://github.com/KDCapital/KD-Energy-Control.git /tmp/kd-energy-control
cd /tmp/kd-energy-control
scripts/stage_ha_app.sh /addons/kd_energy_control
```

Daarna: **Add-on Store → ⋮ → Check for updates → Local add-ons → KD Energy Control →
Installeren**. Het stage-script synchroniseert `ha-app/src` met de rootbron en kopieert
de complete App-context naar `/addons`.

## Route C — optionele registry-image

De CI-workflow `.github/workflows/docker.yml` bouwt multi-arch images naar
`ghcr.io/<owner>/kd-energy-control`. Voor snellere installaties kun je:

1. de workflow laten draaien (push naar `main` of een tag);
2. het GHCR-package openbaar maken;
3. in `ha-app/config.yaml` een `image:`-regel toevoegen, bijvoorbeeld:

   ```yaml
   image: ghcr.io/boronz/kd-energy-control:1.0.0
   ```

4. de repository opnieuw toevoegen/verversen.

Dit is optioneel; zonder image bouwt Home Assistant lokaal.

## App-opties

| Optie | Betekenis |
|---|---|
| `grid_operator`, `fuse_a` | Netbeheerder en hoofdzekering. |
| Prijsbron en leverancier | Via de wizard in de webinterface. |
| `battery_*` | Capaciteit, laadvermogen, netladen (met fiscale bevestiging). |
| `ev_*` | Doel-SoC, vertrektijd, maximumstroom. |
| `pv_*`, `latitude`, `longitude` | PV-model en locatie. |
| `dry_run` | Alleen plannen, niet schakelen. |

De opties gelden alleen als startconfiguratie bij de eerste installatie. Daarna is de
webinterface leidend; latere wijzigingen in de Supervisor-UI worden niet automatisch
toegepast. Zie [`CONFIGURATION.md`](CONFIGURATION.md) voor alle velden.

## Poorten en netwerk

| Poort | Gebruik |
|---|---|
| `8099/tcp` | Webinterface; via Ingress niet rechtstreeks nodig. |
| `9000/tcp` | OCPP 1.6J Central System voor de laadpaal. |

De App gebruikt geen host-netwerk en is niet privileged. Publiceer poort 9000 niet naar
internet.

### USB-P1 in Home Assistant OS

De standaardconfiguratie bevat geen device-mapping, omdat een ontbrekend device de App
kan laten weigeren te starten. Gebruik P1-over-IP (aanbevolen), of voeg in een eigen
App-variant toe:

```yaml
devices:
  - /dev/ttyUSB0:/dev/ttyUSB0
```

en kies in de webinterface `dsmr_p1` met `mode: serial`.

## Ingress

De webinterface gebruikt relatieve paden (`static/...`, `api/...`) en werkt daardoor
onder `/api/hassio_ingress/<token>/`. De API vertrouwt Ingress-headers wanneer
`trust_ingress` aan staat (standaard). De Home Assistant App heeft geen aparte
toegangscode meer. Voor Docker kan de API optioneel met `HEMS_AUTH_TOKEN` beveiligd
worden.

## Veilige modus

Onder **Configuratie → safe_mode** kan de App in alleen-lezen modus starten. De
App leest en plant dan wel, maar blokkeert alle schrijfcommando's, inclusief
Remote Mode, EV-sturing en diagnosetests. Dit is bedoeld om een probleem te
onderzoeken zonder dat de installatie iets aanstuurt.

## Probleemoplossing

| Symptoom | Oorzaak/oplossing |
|---|---|
| App verschijnt niet in de store | Repo-URL fout, repo privé, of `repository.yaml`/`ha-app/config.yaml` niet op `main`. |
| Installatie stopt bij pullen | Er staat nog een `image:` in `config.yaml`; verwijder die regel. |
| Build faalt op `COPY src/...` | `ha-app/src` ontbreekt; voer `scripts/sync_ha_app_src.sh` uit en push opnieuw. |
| Build duurt lang | Eerste build van wetenschappelijke wheels; latere builds zijn sneller. |
| Geen gegevens | Er is nog geen echt apparaat gekoppeld; voeg de P1-meter toe via discovery. |
| OCPP-laadpaal verbindt niet | Controleer `ws://<host>:9000/ocpp/<id>`, subprotocol `ocpp1.6` en firewall. |
| Wijziging niet actief | Adapterwijzigingen vereisen een herstart; tarief/strategie niet. |

## Verwijderen

Verwijder de App via Supervisor. `/data` wordt dan verwijderd; maak eerst een back-up van
`/data` (config, database, exports).
