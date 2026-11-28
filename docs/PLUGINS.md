# Device-plugins

KD Energy Control heeft één plugincontract voor alle hardware. De optimizer kent
geen fabrikanten of protocollen; hij ziet alleen `AdapterSnapshot`, `MeterReading`,
`AssetState` en `CommandResult`. Een plugin is de enige laag die een apparaat
detecteert, leest en — waar van toepassing — bestuurt.

## Waarom plugins

- **Toevoegen** = een map onder `hems/plugins/<id>/` met een `plugin.py` en
  `PLUGIN`. De registry vindt de map automatisch.
- **Verwijderen** = de map verwijderen. Er is geen centrale `type -> class`-map
  meer die aangepast moet worden.
- **Isolatie** = een plugin mag niet importeren uit `hems.runtime` of `hems.api`.
  Zo kan één kapotte plugin de MPC- of veiligheidslus niet binnendringen.
- **UI** = de plugin levert een manifest met naam, leverancier, versie,
  apparaattypen, capabilities, discovery en een optieschema.

## Contract

```text
hems/plugins/
├── contract.py          PluginManifest, DiscoveredDevice, PairingResult
├── registry.py          automatische discovery van pluginmappen
├── discovery.py         DiscoveryManager voor alle plugins
├── legacy.py            dunne wrapper voor bestaande adapters
├── homewizard_p1/       volledige plugin (discovery, pairing, adapter)
│   ├── plugin.py
│   ├── discovery.py
│   ├── adapter.py
│   ├── client.py
│   ├── models.py
│   └── homewizard-ca.pem
├── simulator/plugin.py
├── dsmr_p1/plugin.py
├── ocpp/plugin.py
├── modbus/plugin.py
├── ha_bridge/plugin.py
└── sg_ready/plugin.py
```

Een plugin implementeert:

| Onderdeel | Functie |
|---|---|
| `manifest` | Naam, versie, apparaattypen, capabilities, docs en optieschema. |
| `discover(context)` | mDNS/SSDP/subnet-scan; retourneert `DiscoveredDevice`-objecten. |
| `pair(...)` | Optioneel: token of credentials verkrijgen (HomeWizard v2). |
| `build_adapter(...)` | Maakt de canonieke `Adapter` voor de configuratie. |
| `default_assets(...)` | Optioneel: voorstel voor een `AssetConfig`. |
| `options_for(...)` | Discovery-resultaat omzetten naar adapteropties. |

Bestaande adapters zijn als dunne `LegacyAdapterPlugin`-wrappers opgenomen. Hun
protocolcode staat nog in `hems/adapters/`; de registratie loopt volledig via de
pluginlaag. Nieuwe plugins horen zelfstandig in hun eigen map te staan.

## Discovery

De runtime start bij het opstarten een achtergrondscan en herhaalt die elke vijf
minuten. De webinterface kan handmatig scannen via **Apparaten & adapters →
Apparaat toevoegen**.

```http
GET  /api/plugins
GET  /api/discovery
POST /api/discovery/scan      {"subnet": "192.168.1.0/24"}
POST /api/discovery/pair      {"plugin_id":"homewizard_p1","host":"192.168.1.50"}
POST /api/discovery/add       {"plugin_id":"homewizard_p1", ..., "token":"..."}
```

Discovery voegt **nooit** automatisch een meter toe. De gebruiker bevestigt de
kaart in de UI. Zo kan een bestaande DSMR-meter niet stilzwijgend worden
vervangen. In de testconfiguratie blijft de simulator voor PV/accu/EV beschikbaar;
de productieconfiguratie bevat geen simulator.

Een adapter bewerken kan met **Bewerken** op de adapterkaart; de wizard wordt
vooraf ingevuld. Wijzigingen worden live herladen. Verwijderen kan met
**Verwijderen**. De API-endpoints zijn
`DELETE /api/adapters/{id}` en `DELETE /api/assets/{id}`. Na verwijderen is een
herstart nodig.

### Netwerk in Docker en Home Assistant

mDNS is multicast en werkt niet altijd door een Docker-bridge of HA App-netwerk.
Daarom biedt de UI drie routes:

1. **mDNS** — automatisch, service `_hwenergy._tcp` (v1) en
   `_homewizard._tcp` (v2).
2. **Handmatig IP** — altijd beschikbaar; gebruik het IP uit de router.
3. **Subnet-scan** — expliciet, maximaal een `/24`, alleen voor apparaten met een
   HomeWizard P1-certificaat op poort 443.

## Deye hybride omvormers

De Deye-plugin is profielgestuurd. Python bevat geen model-specifieke registers;
een model of familie staat in `hems/plugins/deye/profiles/*.yaml`.

Ondersteunde transporten:

| Transport | Gebruik |
|---|---|
| `solarman_v5` | Solarman Wi-Fi/LAN-dongle, TCP 8899 |
| `modbus_tcp` | RS485-naar-TCP-gateway, TCP 502 |

Het eerste profiel is **SUN-12K-SG05LP3-EU-SM2**. Het is read-only en
experimenteel tot de waarden tegen de omvormer zijn gecontroleerd. De plugin
maakt PV- en batterij-assets aan.

Met de optie **externe CT-klemmen** (alleen na bevestiging dat ze direct na de
hoofdzekeringen op L1/L2/L3 zijn geplaatst) levert Deye ook een netmeter met
totaal- en fasewaarden. Die krijgt voorrang boven de HomeWizard P1 en voedt ook de veiligheidslaag. De
P1 blijft als fallback als de CT tijdelijk wegvalt. Zonder CT blijft de P1 de
netmeter.

Een nieuw Deye-model toevoegen is een YAML-profiel toevoegen, niet de adapter
aanpassen. De wizard toont de beschikbare profielen en de transportkeuze.

## RAEDIAN NEO/NEX

De RAEDIAN-plugin volgt het lokale Modbus-protocol dat evcc gebruikt. Drie
transporten zijn beschikbaar: Modbus TCP, Modbus RTU over TCP (voor een
RS485-naar-Ethernet-adapter zonder protocolconversie) en RS485 via een
USB/seriële adapter. De plugin leest status, vermogen, energie, stromen en
spanningen en kan max. stroom, start/stop en 1P/3P-fasekeuze schrijven.

De EV-lader wordt als EV-asset toegevoegd; de ingebouwde meter is geen netmeter.
Zie [`hems/plugins/raedian/README.md`](../hems/plugins/raedian/README.md).

## Alfen Eve

De Alfen-plugin gebruikt Modbus TCP. Voor externe aansturing moet **Active Load
Balancing** op de lader zijn geactiveerd en als databron **Energy Management
System** zijn gekozen. Een Eve Double heeft twee Modbus-unit-ID's: 1 en 2.

De plugin leest status, vermogen, energie, stromen en spanningen en kan
laadstroom en 1P/3P-fasekeuze schrijven. Er is een heartbeat van 25 seconden,
zoals Alfen vereist. Zie `hems/plugins/alfen/`.

## HomeWizard P1-plugin

De plugin ondersteunt beide lokale HomeWizard-API's:

| API | Transport | Authenticatie | Gebruik |
|---|---|---|---|
| v1 | HTTP | geen token; Lokale API aanzetten in de HomeWizard-app | Eenvoudig testen op het lokale netwerk |
| v2 | HTTPS | Bearer-token via de fysieke knop | Aanbevolen, met CA-validatie |

De discovery toont beide; als v1 beschikbaar is, kun je die direct toevoegen.
Voor v2 is een eenmalige koppeling nodig.

### v1 koppelen

1. Open de HomeWizard-app → **Instellingen → Meters → je P1-meter → Lokale API**.
2. Zet **Lokale API** aan.
3. Open **Instellingen → Apparaten & adapters → Apparaat toevoegen** en scan.
4. Kies de kaart met **API 1** en klik **Voeg toe als slimme meter**.
5. De adapter start direct; een herstart is niet nodig.

Als de v1-kaart niet verschijnt (bijvoorbeeld door een VLAN of mDNS-filter),
vul je bij **Apparaat toevoegen** het IP-adres in, kies je **v1** en klik je op
**Koppel / voeg toe**. Je krijgt dan een v1-kaart die je kunt toevoegen.

v1 is HTTP zonder token en alleen bedoeld voor je vertrouwde lokale netwerk.
Gebruik op termijn v2.

### v2 koppelen

1. Zorg dat de P1-meter en deze container in hetzelfde netwerk zitten.
2. Open **Instellingen → Apparaten & adapters → Apparaat toevoegen**.
3. Scan of vul het IP-adres in en klik **Koppel P1-meter**.
4. Druk één keer op de fysieke knop van de P1-meter.
5. Klik opnieuw op **Koppel P1-meter**. De token wordt opgeslagen in de
   adapterconfiguratie (lokaal, niet naar buiten gestuurd).
6. Klik **Voeg toe als slimme meter**; de adapter start direct.

Bij v2 leest de plugin eerst de CN/SAN uit het certificaat en gebruikt de exacte
HomeWizard-hostnaam (`appliance/.../<serial>`) voor de daaropvolgende
gevalideerde verbinding. Zo maakt het niet uit of de API `HWE-P1` of `p1dongle`
zegt, of HomeWizard de productnaam in een firmware-update wijzigt. De CA-keten
wordt altijd gevalideerd en de gevonden naam moet bij de geconfigureerde serial
horen.

Ook bij een handmatig IP is de v2-koppeling certificaat-gevalideerd: de eerste
verbinding leest alleen de certificaatnaam zonder token, daarna wordt de
tokenaanvraag met de HomeWizard-CA en de exacte hostnaam uitgevoerd.

v1 gebruikt geen TLS en geen token. De data blijft lokaal, maar gebruik v1 alleen
op een vertrouwd netwerk.

### Gegevens

De plugin leest:

- actief vermogen en fasevermogens (W)
- import-/exportstand en tariefstanden (kWh)
- fasecurrenten en -spanningen
- gasteller indien de slimme meter gas levert
- tariff, DSMR-versie, metermodel en serienummer

De adapter is **read-only**. Een `ControlCommand` wordt expliciet geweigerd.
Een meting ouder dan vijf seconden maakt de adapter offline en levert géén
`MeterReading` meer; de veiligheidslaag valt dan terug op de dead-man's switch.
De pollinterval is standaard 1 seconde en nooit korter dan 0,5 seconde, conform
de HomeWizard-richtlijn.

### Problemen oplossen

| Symptoom | Controle |
|---|---|
| Geen mDNS-resultaat | Handmatig IP gebruiken; multicast kan door Docker/HA geblokkeerd zijn. |
| `Koppelen mislukt` / 403 | Knop op de P1-meter indrukken en binnen 30 seconden opnieuw proberen. |
| Token geweigerd | Token verwijderen in de HomeWizard-app en opnieuw koppelen. |
| Certificaatfout | Klok/CA controleren; gebruik eventueel tijdelijk `verify_tls` uit in de adapteropties. |
| Geen data | Poort 443 vanaf de container testen; lokale API v2 moet actief zijn. |

## Device-setupwizard

**Instellingen → Apparaten & adapters → Apparaat toevoegen** is een progresieve
wizard:

1. apparaattype
2. merk/plugin
3. model/profiel
4. verbinding (Solarman V5, Modbus TCP of HomeWizard v1/v2)
5. controleren en toevoegen

De wizard gebruikt dezelfde pluginmetadata als de discovery. Na opslaan wordt de
adapter live geladen; een herstart is niet nodig.

## Diagnostiek

Op elke adapterkaart staat **Ruwe data**. Dit opent een live inspecteur met
adapterhealth, laatste meting, ruwe registers/payload, gedecodeerde waarden en de
volledige JSON. De plugin levert deze data via `Adapter.diagnostics()`; de kern
redigeert tokens en wachtwoorden.

## Nieuwe plugin toevoegen

1. Maak `hems/plugins/<naam>/`.
2. Voeg `plugin.py` toe met `PLUGIN = MijnPlugin()`.
3. Implementeer minimaal `manifest` en `build_adapter`.
4. Voeg optioneel `discover`, `pair` en `default_assets` toe.
5. Voeg tests toe voor parser, mapping, fouten en levenscyclus.

De registry vindt de map automatisch. Verwijder de map om de ondersteuning te
verwijderen; bestaande configuraties met dat type worden dan bij het bouwen
overgeslagen met een logregel.
