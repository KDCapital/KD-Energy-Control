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
├── _common/             gedeelde, merkloze bouwstenen (geen plugin)
│   ├── heatpump.py      COP, PWM -> m³/h, statuslabels, veroudering
│   └── tokens.py        tokenbestand mode 0600, atomair
├── weheat/              warmtepomp via de Weheat-cloud (alleen lezen)
│   ├── plugin.py
│   ├── auth.py
│   ├── client.py
│   ├── models.py
│   └── adapter.py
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

## Weheat warmtepomp

De Weheat-plugin leest Blackbird P80/P60, Sparrow P60, Flint P40 en toekomstige
modellen via de Weheat-cloud-API. De koppeling is **alleen-lezen**: er is geen
setpoint, aan/uit of SG-Ready-stand. De optimizer ziet de pomp als vaste last en
de veiligheidslus kan hem niet afschakelen.

Kenmerken:

- **Model-agnostisch.** Het modelnummer is alleen een label. Onbekende modellen,
  ontbrekende velden en onbekende statuscodes degraderen naar "onbekend" zonder
  warning of exception.
- **OAuth, geen wachtwoord in de app.** De gebruiker logt in op de
  Weheat-pagina zelf. De plugin gebruikt bij voorkeur de apparaatcode
  (werkt achter HA Ingress) en anders autorisatiecode met PKCE en een popup.
  Een eigen client ID en secret van Weheat support zijn nodig; die horen bij de
  app, niet bij het account.
- **Alleen tokens op schijf.** Client-secret, access- en refresh-token staan in
  `data/weheat-<adapter>.json` (mode `0600`), nooit in `config.json`.
- **Rustig pollen.** Standaard elke 120 s per pomp (minimum 60). `429` wordt met
  `Retry-After` gerespecteerd, `5xx` met backoff; een `401` ververst het token
  één keer, daarna vraagt de adapter om opnieuw in te loggen.
- **Meetwaarden.** Vermogen in/uit, COP (actueel en seizoen), aanvoer/retour,
  buiten, kamer met setpoint, tapwater boven/onder, flows,
  compressorpercentage, bedrijfsstatus en de energietotalen per modus.
- **Grootboek en paneel.** `heat_pump_kwh` en kosten per kwartier, een
  dashboardkaart en een eigen paneel met 24-uursgrafiek.

Opties: `client_id` (van Weheat support), `poll_interval_s` (120),
`energy_interval_s` (1800), `api_base` (`https://api.weheat.nl/third_party`),
`token_file` en `max_power_w`. Het client-secret wordt in het tokenbestand
bewaard, niet in de configuratie.

Zie [`hems/plugins/weheat/README.md`](../hems/plugins/weheat/README.md) en
[`docs/PLAN-WEHEAT.md`](PLAN-WEHEAT.md).

## Deye hybride omvormers

Eén plugin voor de 3-fase LV- en HV-families. De plugin leest bij het starten de
identiteit uit de registers 000-059 (device type, protocolversie, serienummer,
firmware, rated power, MPPT/fases, batterij-ingangen en generatie) en kiest
daarna het juiste familieprofiel. Daardoor is er geen aparte plugin of YAML per
model nodig.

Sommige RS485-naar-TCP-gateways wisselen de bytes van elk 16-bit register. Dan
leest device type `0x0005` in plaats van `0x0500`. De plugin detecteert dat,
corrigeert alle registers en werkt daarna normaal. Wijkt alleen het device type
af, dan herstelt de plugin alleen de familie en laat de rest ongemoeid.

| Transport | Gebruik |
|---|---|
| `modbus_tcp` | RS485-naar-TCP-gateway, poort 502. Aanbevolen productieroute. |
| `solarman_v5` | Solarman Wi-Fi/LAN-dongle, poort 8899. |

De plugin leest PV, net, load, batterij, SOC, spanning, stroom, temperaturen,
werkmodus en de remote-control-registers. De Deye-CT kan optioneel als
netmeter worden gebruikt; standaard blijft de P1 de netmeter. De CT-optie mag
alleen aan als de CT direct na de hoofdzekering op L1/L2/L3 zit.

### Setupwizard

De wizard vraagt om:

- host, transport en poort;
- de Solarman-loggerserie (alleen bij Solarman V5);
- batterijcapaciteit, max. laad-/ontlaadvermogen en min./max./reserve-SOC;
- of de Deye-CT als netmeter wordt gebruikt;
- of batterijbesturing via Remote Mode aan staat (standaard uit).

### Besturing

Batterijbesturing is opt-in en gebruikt Remote Mode (1100-1110), niet de
TOU-registers. De plugin schrijft uitsluitend 1100, 1101, 1104, 1105 en 1109
en zet de watchdog vóór het activeren. `Allow_Remote` (register 228, bits
14-15) wordt als diagnostische waarde gelezen, maar is geen harde blokkade: de
plugin probeert `1100` altijd en bewaakt met de effectiviteitsmonitor of de
batterij het setpoint volgt. `1100` blijft de daadwerkelijke
Remote-Mode-activatie; `228` is alleen de toestemmingsbit.

De standaardwerkmodus is zero export. De plugin laat 141/142/145/146 ongemoeid
en gebruikt een gesloten laadlimiter op het gemeten netvermogen om netladen te
voorkomen. Netladen is in deze versie niet ondersteund. Bij een storing of
procescrash valt de omvormer via de watchdog terug op zijn lokale regeling.

### WiFi-logger

Voor de bekabelde Modbus TCP-route moet de WiFi-dongle verwijderd worden; de
dongle en de gateway kunnen anders om dezelfde RS485-bus of cloud concurreren.
Bij Solarman V5 is de dongle juist de transportlaag; zet dan de Solarman-cloud
uit, want de logger accepteert meestal maar één master.

### Diagnostiek

De adapterkaart toont het gedecodeerde profiel, de identiteit, de ruwe waarden
en de control-status. Met **Ruwe data** en
`POST /api/diagnostics/{adapter_id}/registers` kunnen registerblokken worden
uitgelezen. Er is geen schrijf-API voor ruwe registers.

In **Ruwe data** staan voor Deye drie testknoppen:

- **Test hold**, **Test laden** en **Test ontladen** — losse tests met
  automatische release. Ze vereisen dat batterijbesturing uit staat en tonen
  het resultaat als JSON, inclusief `grid_charge_enable`, `pv_power_w` en
  `grid_charge_current`.

`Allow_Remote` (228) staat alleen nog als diagnostische waarde in de ruwe
data. Er is geen harde blokkade en geen knop meer voor; de plugin probeert
1100 altijd. Voor andere firmware kan 228 via de probe
(`--set-allow-remote`) of de API nog steeds gezet worden.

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
4. verbinding (Modbus TCP/RTU, seriële poort of HomeWizard v1/v2)
5. controleren en toevoegen

De wizard gebruikt dezelfde pluginmetadata als de discovery. Na opslaan wordt de
adapter live geladen; een herstart is niet nodig.

## Diagnostiek

Op elke adapterkaart staat **Ruwe data**. Dit opent een live inspecteur met
adapterhealth, laatste meting, ruwe registers/payload, gedecodeerde waarden en de
volledige JSON. De plugin levert deze data via `Adapter.diagnostics()`; de kern
redigeert tokens en wachtwoorden.

## Nieuwe plugin toevoegen

1. Maak `hems/plugins/<naam>/` (een map met een leidend streepje, zoals
   `_common`, is gedeelde code en wordt niet als plugin geladen).
2. Voeg `plugin.py` toe met `PLUGIN = MijnPlugin()`.
3. Implementeer minimaal `manifest` en `build_adapter`.
4. Voeg optioneel `discover`, `pair` en `default_assets` toe.
5. Voeg tests toe voor parser, mapping, fouten en levenscyclus.

### Cloud- of accountplugin

Een plugin zonder lokaal IP zet `connection="cloud"` in het manifest. De API
staat dan een lege host toe en de wizard gebruikt `manifest.setup` in plaats van
host/poort:

```json
"setup": {
  "mode": "account",
  "fields": [{"key": "account", "type": "email", "label": "E-mail", "required": true},
             {"key": "password", "type": "password", "label": "Wachtwoord", "secret": true}],
  "action": {"id": "login", "label": "Inloggen"},
  "selection": {"source": "pumps", "key": "heat_pump_id", "label": "Kies het apparaat"}
}
```

Velden met `"secret": true` worden nooit in `config.json` opgeslagen; de API
stript ze vóór het opslaan. Tokens horen in een bestand met mode `0600`, via
`_common/tokens.py`. `display` kiest het paneel (bijvoorbeeld
`{"panel": "heat_pump"}`); het warmtepomppaneel leest het gedeelde
extra-vocabulaire en toont alleen wat aanwezig is.

### Checklist: warmtepompmerk toevoegen

1. Map `hems/plugins/<merk>/` met `plugin.py`, `auth.py` (of lokale
   verbinding), `client.py`, `models.py`, `adapter.py`.
2. Manifest: `kind=heat_pump`, `capabilities` alleen meten (tenzij het merk
   schrijven ondersteunt), `connection`, `setup`, `display`.
3. Map de merkvelden op het gedeelde vocabulaire (`indoor_temp_c`,
   `outdoor_temp_c`, `buffer_temp_c`, `dhw_temp_c`, setpoints, `cop`,
   `power_out_w`) en gebruik `_common/heatpump.py` voor COP, flow en statussen.
4. `adapter.read()` doet geen I/O en `apply()` blijft de veilige afwijzing.
5. Fixtures van een onbekend model en ontbrekende velden toevoegen; die moeten
   zonder warning slagen.
6. Geen wijziging nodig in `hems/core`, `hems/runtime`, `hems/api` of
   `web/static/app.js`.

De registry vindt de map automatisch. Verwijder de map om de ondersteuning te
verwijderen; bestaande configuraties met dat type worden dan bij het bouwen
overgeslagen met een logregel.
