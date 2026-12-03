# Plan: Weheat warmtepomp koppelen aan KD Energy Control

**Status:** geïmplementeerd (fase 1–4); validatie op echte pomp nog open
**Doel:** monitoring van Weheat-warmtepompen (Blackbird, Sparrow, Flint) via de
Weheat-cloud-API: vermogen, COP, temperaturen, bedrijfsstatus en energie in het
grootboek, op de dashboardkaarten en in een eigen warmtepomppaneel.
**Uitgangspunt:** de bestaande pluginarchitectuur; geen tweede contract naast
`Adapter`; geen nieuwe Python-afhankelijkheden.

De Weheat-API is **alleen-lezen**. Deze koppeling meet de warmtepomp, maar kan
hem niet aansturen. Dat is een bewuste keuze voor v1, geen tussenstap die al
half geïmplementeerd wordt: schrijfondersteuning komt er alleen als Weheat die
zelf in de API aanbiedt (zie §8).

Besluiten uit het overleg:

1. v1 is monitoring-only. Als Weheat ooit SG-Ready of een schrijf-API levert,
   moet besturing een geïsoleerde toevoeging zijn (capabilities plus een
   controlmodule), geen herontwerp van de plugin.
2. Authenticatie verloopt via eenmalig inloggen in de setupwizard met het
   Weheat-account. Daarna werkt de koppeling uitsluitend met tokens; het
   wachtwoord wordt nooit opgeslagen.
3. Het gemeten warmtepompverbruik telt mee in de baseload-forecast zolang de
   pomp niet bestuurbaar is. Anders plant de MPC alsof de pomp niets verbruikt.
4. Naast de generieke dashboardkaarten komt er een eigen warmtepomppaneel.
5. Dit plan staat in `docs/PLAN-WEHEAT.md`.
6. Accountgegevens worden **uitsluitend** in de setupwizard ingevoerd. Geen
   omgevingsvariabelen, geen configuratiebestand, geen fallback voor
   ontwikkelaars in de productieroute.
7. Alle Weheat-modellen worden ondersteund, ook modellen die nu nog niet
   bestaan. Geen model-specifieke code: het model, de velden en de status komen
   uit de API en onbekende waarden degraderen netjes in plaats van te falen.
8. De koppeling blijft een plugin. Alles wat een tweede merk opnieuw nodig
   heeft, komt in merkloze gedeelde bouwstenen; de wizard en het paneel worden
   manifest-gestuurd in plaats van met `plugin.id === "weheat"`-branches in de
   frontend.

## 0. Wat de API wel en niet kan

Er zijn twee routes naar dezelfde gegevens, met een andere basis-URL en een
andere authenticatie:

| | Community-route | Third-party-route |
|---|---|---|
| Basis-URL | `https://api.weheat.nl` | `https://api.weheat.nl/third_party` |
| Authenticatie | Keycloak password grant, client `WeheatCommunityAPI` (publiek, geen secret) | OAuth2-client van Weheat support (zoals Home Assistant) |
| Token-endpoint | `https://auth.weheat.nl/auth/realms/Weheat/protocol/openid-connect/token` | zelfde realm |
| Status | In gebruik door de Homebridge- en Domoticz-koppelingen; niet officieel gedocumenteerd | Officieel gedocumenteerd; vereist een client-ID/secret en een geregistreerde redirect |
| Geschikt voor v1 | Ja: geen supportticket, werkt achter elke NAT | Optioneel: dezelfde plugin, andere opties |

De derde-partij-route geeft met een community-token `403`. De basis-URL en
client-ID zijn daarom adapter-opties, geen constanten in de code.

Beschikbare operaties (allemaal `GET`; geverifieerd tegen de gegenereerde
OpenAPI-client van Weheat):

| Endpoint | Levert |
|---|---|
| `/api/v1/heat-pumps?page=1&pageSize=1000&state=3` | pompen van het account: id, serienummer, model, firmware, DHW- en boilertype |
| `/api/v1/heat-pumps/{id}` | modelgegevens (nominaal toerental voor compressorpercentage) |
| `/api/v1/heat-pumps/{id}/logs/latest` | laatste logregel: status, vermogen in/uit, temperaturen, toerental, flows, `isOnline`, tijdstempel |
| `/api/v1/heat-pumps/{id}/logs?startTime=&endTime=&interval=FifteenMinute` | geaggregeerde historie (15-minutenbakken, tot een maand terug) |
| `/api/v1/energy-logs/{id}/total` | levenslange kWh, gesplitst naar verwarmen, tapwater, standby, koelen en ontdooien, plus de binnenunit |
| `/api/v1/users/me` | authcontrole |

Relevante logvelden (camelCase in JSON): `timestamp`, `interval`, `isOnline`,
`state`, `tWaterIn`, `tWaterOut`, `tWaterHouseIn`, `tAirIn`, `tAirOut`, `tRoom`,
`tRoomTarget`, `tThermostatSetpoint`, `t1`, `t2`, `dhwTargetTemperature`,
`dhwControlMethod`, `rpm`, `cmMassPowerIn`, `cmMassPowerOut`,
`centralHeatingFlow`, `dhwFlow`, `onOffThermostatState`,
`controlBridgeStatusDecoded*`, `cooling*`.

Wat de API **niet** doet:

- geen setpoint, aan/uit, boost of SG-Ready-stand schrijven;
- geen lokale toegang: alles loopt via de Weheat-cloud, dus met 1–2 minuten
  vertraging en afhankelijk van de internetverbinding;
- geen netmeting: het vermogen is dat van de warmtepomp, niet van de woning.

Beperkingen die we respecteren: Home Assistant en Homebridge pollen de laatste
log elke 2 minuten per pomp en de energietotalen elke 30 minuten. Wij volgen
die pacing en behandelen `429` met de meegegeven wachttijd.

## 1. Uitgangspunten

- **Alleen meten.** De plugin geeft `MEASURE_POWER`, `MEASURE_ENERGY` en
  `READ_TEMPERATURE`, geen `SET_*`. De bestaande capability-poorten in de
  engine houden de optimizer en de dead-man daardoor automatisch weg van deze
  pomp.
- **Alle modellen, geen modelcode.** Het modelnummer uit de pomplijst bepaalt
  alleen het label en een optionele nominaalwaarde. Onbekende modelnummers,
  ontbrekende velden en onbekende statuscodes zijn geldige invoer: het paneel
  toont wat er is en laat de rest weg. Er is geen lijst die een nieuwe
  Weheat-variant tegenhoudt.
- **Cloud, geen discovery.** De pomp staat niet op het LAN; de plugin doet niet
  aan mDNS of subnet-scans. De wizard is de enige route.
- **Eén pomp per adapter.** Heeft een account meerdere pompen, dan voegt de
  gebruiker de plugin per pomp toe. Dat houdt adapter-ID's, tokens en
  assets eenduidig.
- **Metingstijd is leidend.** `AssetState.ts` is de tijdstempel uit de
  Weheat-log, niet `now`. Het grootboek integreert vermogen over de tijd; zo
  enten we geen verzonnen energie tussen twee polls.
- **Geen nieuwe dependencies.** `httpx` is er al. De `weheat`-PyPI-client
  (aiohttp + python-keycloak + een 130 kB gegenereerd DTO-model) nemen we niet
  over; we parseren alleen de velden die we gebruiken.
- **Accountgegevens alleen via de wizard.** Het Weheat-wachtwoord bestaat
  alleen in het geheugen tijdens de login-aanroep en wordt daarna weggegooid.
  Tokens staan in een apart bestand met mode `0600`, nooit in `config.json`,
  nooit in diagnostiek, nooit in logs. Er is geen env- of configvariabele die
  dit omzeilt.
- **Maximaal modulair.** Merklogica staat in de pluginmap; gedeelde
  warmtepompbouwstenen staan in een merkloos `_common`-pakket; de wizard en het
  paneel lezen hun velden uit het manifest, zodat een tweede merk geen
  kernwijziging en geen `app.js`-branch nodig heeft.
- **Nederlands in de UI**, Engels in de code, zoals de rest van de repository.

## 2. Pluginopbouw en modulariteit

### 2.1 Pluginmap

```
hems/plugins/
├── _common/              gedeeld en merkloos; niet als plugin geladen
│   ├── heatpump.py       COP, PWM -> m³/h, statuslabels, veroudering
│   └── tokens.py         tokenbestand 0600, atomair, verversen met marge
└── weheat/
    ├── __init__.py
    ├── plugin.py         manifest, preview(), default_assets(), configure_config()
    ├── auth.py           tokenmanager: login, refresh, 401-retry, 429-backoff
    ├── client.py         GET-wrappers met injecteerbare httpx-transport
    ├── models.py         JSON -> getypeerde waarden, statussen, COP, flow
    ├── adapter.py        poll-lus, cache, health, diagnostiek
    └── README.md         installatie, beperkingen, pacing
```

`_common` krijgt een leidend streepje en wordt door de registry overgeslagen
(§6). Zo kan een tweede warmtepompmerk dezelfde bouwstenen gebruiken zonder ze
te kopiëren, en zonder een plugin te zijn die de UI als merk aanbiedt.

Manifest:

```python
PluginManifest(
    id="weheat",
    name="Weheat warmtepomp",
    vendor="Weheat",
    version="1.0.0",
    description="Weheat Blackbird, Sparrow en Flint via de Weheat-cloud-API (alleen lezen).",
    kinds=(AssetKind.HEAT_PUMP,),
    categories=(DeviceCategory.HEAT_PUMP,),
    models=[...],                # labels; geen validatielijst
    capabilities=(
        Capability.MEASURE_POWER,
        Capability.MEASURE_ENERGY,
        Capability.READ_TEMPERATURE,
    ),
    discovery=False,
    connection="cloud",          # nieuw veld; zie §6
    setup={...},                 # wizardvelden en loginactie; zie §2.4
    display={"panel": "heat_pump", "vocabulary": "heatpump-v1"},
    option_schema={...},
)
```

### 2.2 Alle modellen, geen modelcode

De API levert per pomp een modelnummer, serienummer, firmware en een log met
optionele velden. De plugin doet daar niets modelspecifieks mee:

| Situatie | Gedrag |
|---|---|
| Bekend model (`0`–`5`) | label uit de tabel (P80, P60, Sparrow, Flint) |
| Onbekend modelnummer | label `Weheat warmtepomp`, serienummer en UUID blijven leidend |
| Veld ontbreekt in de log | dat gegeven wordt weggelaten, niet als 0 getoond |
| Onbekende statuscode | `onbekend (<code>)`; vermogen en temperaturen blijven bruikbaar |
| Nieuwe firmware met extra velden | onbekende velden worden in de diagnostiek bewaard |
| Model zonder tapwater | DHW-velden en -tegel verdwijnen; de rest werkt |

Er is dus geen `if model == ...` in de meet- of weergavelogica. De enige
modelspecifieke waarde is een optionele hint (nominaal toerental voor het
compressorpercentage); ontbreekt die, dan tonen we het ruwe toerental.

Acceptatiecriterium: een test met een logfixture van een verzonnen model (`6`)
en zonder tapwatervelden moet slagen zonder warning en zonder exception.

### 2.3 Gedeelde bouwstenen voor andere merken

De Weheat-API dekt alleen Weheat-hardware; een ander merk heeft zijn eigen API,
Modbus- of HA-route. Wat wél herbruikbaar is, gaat naar `_common`:

| Bouwsteen | Functie |
|---|---|
| `heatpump.py` | COP met tekencorrectie, PWM → m³/h, statuslabels, leeftijd en health-drempels |
| `tokens.py` | tokenbestand met mode `0600`, atomaire schrijfactie, verversen met marge |

Een tweede merk toevoegen is dan: map `hems/plugins/<merk>/` met `plugin.py`,
`client.py`, `models.py`, `adapter.py`, fixtures en tests. Geen wijziging in
`hems/core`, `hems/runtime`, `hems/api` of `web/static/app.js`. In
`docs/PLUGINS.md` komt een checklist "warmtepompmerk toevoegen" met die
stappen, zodat dit aantoonbaar is en niet alleen beweerd.

Het gedeelde extra-vocabulaire is bewust hetzelfde als wat `ThermalState` al
gebruikt (`indoor_temp_c`, `outdoor_temp_c`, `buffer_temp_c`, `dhw_temp_c`,
setpoints, `cop`, `power_w`). Elk merk vult die sleutels in waar het kan; het
paneel toont wat aanwezig is. Zo is er één paneel voor alle warmtepompen in
plaats van een paneel per merk.

### 2.4 Manifest-gestuurde wizard en paneel

De huidige wizard bevat branches per plugin-id (`isDeye`, `isHomeWizard`, ...).
Voor Weheat komt er een generiek "account"-pad dat zijn velden uit het manifest
leest. Bestaande lokale plugins blijven voorlopig op hun eigen pad; nieuwe
cloudmerken gebruiken het generieke pad vanaf dag één.

Manifest van het accountpad:

```json
"setup": {
  "mode": "account",
  "fields": [
    {"key": "account", "type": "email", "label": "Weheat-e-mailadres", "required": true},
    {"key": "password", "type": "password", "label": "Wachtwoord", "secret": true, "required": true},
    {"key": "poll_interval_s", "type": "number", "label": "Pollinterval (s)", "default": 120, "minimum": 60}
  ],
  "action": {"id": "login", "label": "Inloggen bij Weheat"},
  "selection": {"source": "pumps", "key": "heat_pump_id", "label": "Kies de warmtepomp"}
}
```

De frontend rendert deze velden generiek, roept bij de actie
`POST /api/setup/preview` aan en toont de teruggegeven pomplijst als keuze.
`setup/complete` schrijft daarna de gekozen pomp weg. Het veld met
`"secret": true` wordt na de actie geleegd en nooit teruggelezen.

Het paneel is generiek voor `kind = heat_pump`: het leest het gedeelde
vocabulaire uit `state.extra` en toont alleen wat gevuld is. `display.panel`
bepaalt welk paneeltype gebruikt wordt; `display.show_extra` (standaard waar)
zet onbekende sleutels in een "overige meetwaarden"-tabel. Een merk zonder
paneel krijgt de generieke kaarten.

### 2.5 Contractmethoden en adapter-opties

Contractmethoden:

| Methode | Gedrag |
|---|---|
| `preview(options)` | Logt eenmalig in, haalt de pomplijst op en de laatste log van de gekozen pomp. Geeft `ok`, `model`, `pumps` en een klein `values`-overzicht terug. Slaat niets op. |
| `default_assets(device)` | Eén `HEAT_PUMP`-asset met de metadata van de gekozen pomp (naam, model, serienummer, UUID). |
| `configure_config(config, options, adapter_id)` | Vult `heat_pump.max_power_w` en `heat_pump.cop` met verantwoorde defaults als de gebruiker ze niet heeft ingevuld; laat `sg_ready_enabled` op `false`. |
| `options_for()` | Niet gebruikt: er is geen discovery. |

Adapter-opties (in `config.json`, zonder geheimen):

| Optie | Default | Betekenis |
|---|---|---|
| `heat_pump_id` | — | UUID van de pomp |
| `serial` | — | serienummer, voor de adapter-ID en de weergave |
| `model` | — | modelnaam uit de pomplijst |
| `account` | — | e-mailadres, alleen voor weergave |
| `api_base` | `https://api.weheat.nl` | community- of third-party-basis |
| `client_id` | `WeheatCommunityAPI` | aanpasbaar voor de third-party-route |
| `poll_interval_s` | `120` | minimum 60 |
| `energy_interval_s` | `1800` | minimum 300 |
| `token_file` | leeg | overschrijft het standaardpad |
| `max_power_w` | modelspecifiek | voor `AssetLimits` en het paneel |

## 3. Authenticatie en tokenopslag

De wizard is de **enige** plek waar accountgegevens binnenkomen. Er is geen
omgevingsvariabele, geen configuratiesleutel en geen verborgen fallback; wie de
inloggegevens niet invult, krijgt geen koppeling.

### 3.1 Wizardflow

1. De gebruiker kiest **Warmtepomp → Weheat** en vult e-mailadres en
   wachtwoord in (velden uit `manifest.setup`, zie §2.4).
2. De backend doet één `POST` naar het token-endpoint:

   ```
   grant_type=password
   client_id=WeheatCommunityAPI
   username=<e-mail>
   password=<wachtwoord>
   scope=openid offline_access
   ```

3. Het antwoord bevat `access_token`, `refresh_token` en `expires_in`
   (Keycloak: doorgaans 300 s). De backend bewaart beide tokens en het
   accountlabel, en gooit het wachtwoord direct daarna weg.
4. De backend haalt de pomplijst op. Bij één pomp gaat de wizard door; bij
   meerdere kiest de gebruiker welke pomp deze adapter wordt.
5. `setup/complete` schrijft de adapter en het asset; het tokenbestand is dan
   al geschreven.

### 3.2 Tokenbestand

`data/weheat-<adapter_id>.json`, mode `0600`, atomair geschreven
(`.tmp` + `replace`):

```json
{
  "version": 1,
  "account": "gebruiker@example.com",
  "client_id": "WeheatCommunityAPI",
  "client_secret": null,
  "api_base": "https://api.weheat.nl",
  "access_token": "…",
  "access_expires_at": "2026-12-03T12:00:00Z",
  "refresh_token": "…",
  "updated_at": "2026-12-03T11:55:00Z"
}
```

`client_secret` staat alleen gevuld bij de third-party-route; ook dat geheim
komt dus nooit in `config.json`. De rest van het bestand is nodig om zonder
wachtwoord te kunnen verversen.

### 3.3 Vernieuwen en fouten

| Situatie | Gedrag |
|---|---|
| Access-token verloopt bijna (60 s marge) | `grant_type=refresh_token`, één keer per minuut maximaal |
| `401` op een API-call | Token verversen en de call één keer herhalen; daarna `OFFLINE` met inlogmelding |
| `400 invalid_grant` bij verversen | Health `OFFLINE` met de melding **Opnieuw inloggen bij Weheat**; de adapter blijft zichtbaar |
| `429` | Wachten volgens `Retry-After`, minimaal 60 s, daarna exponentiële backoff tot 6 uur |
| `5xx` of netwerkfout | Backoff 5 min → 1 uur; laatste meting blijft zichtbaar maar veroudert |

Het refresh-token wordt bij het verversen vervangen als Weheat een nieuw
teruggeeft. Bij het verwijderen van de adapter wordt het tokenbestand
verwijderd.

### 3.4 Third-party-route

Dezelfde code, andere waarden voor `api_base` en `client_id`, en een
`client_secret` als Weheat dat eist. Die drie komen uit hetzelfde wizardscherm
(uitklapbaar "eigen API-client") en belanden in het tokenbestand, niet in
`config.json`. Omdat de officiële route een redirect-URI vereist, krijgt die
route in v1 geen volledige OAuth-flow; een code-plak kan later als aparte stap
worden toegevoegd zonder de adapter te raken (zie §9, fase 5).

## 4. Datamapping

| `AssetState` | Bron | Opmerking |
|---|---|---|
| `power_w` | `cmMassPowerIn` | 0 als de pomp offline is |
| `temperature_c` | `tWaterOut` | aanvoertemperatuur |
| `energy_kwh` | som van alle `totalEIn*` en `totalEInIU*` | cumulatief, nooit mee rekenen als differentieel meterstand |
| `ts` | `timestamp` uit de log | UTC |
| `online` | `isOnline` en de leeftijd van de meting | |

`extra` (voor het paneel en de thermische state):

| Sleutel | Bron |
|---|---|
| `indoor_temp_c` | `tRoom` |
| `outdoor_temp_c` | `tAirIn` |
| `buffer_temp_c` | `tWaterOut` |
| `dhw_temp_c` | `t1` (tapwater boven) |
| `setpoint_c` | `tRoomTarget` |
| `buffer_setpoint_c` | `tThermostatSetpoint` |
| `dhw_setpoint_c` | `dhwTargetTemperature` |
| `on` | status is heating, DHW, legionella, cooling of defrosting |
| `cop`, `power_out_w` | `cmMassPowerOut / cmMassPowerIn`, met tekencorrectie voor koelen en ontdooien |
| `cop_seasonal` | `totalEOut* / totalEIn*` uit de energietotalen |
| `state`, `state_code` | gedecodeerde status |
| `rpm`, `compressor_pct` | `rpm` en nominaal toerental per model |
| `water_in_c`, `water_out_c`, `water_house_in_c`, `air_in_c`, `air_out_c` | respectievelijke velden |
| `dhw_top_c`, `dhw_bottom_c` | `t1`, `t2` |
| `ch_flow_m3h`, `dhw_flow_m3h` | PWM → m³/h (0 bij ≤ 5, 255 = uit) |
| `measured_at`, `age_s` | tijdstempel en leeftijd van de meting |
| `model`, `serial`, `firmware` | pomplijst |
| `energy_heat_kwh`, `energy_by_mode` | energietotalen |

Modelnamen: `0` Blackbird P80, `1` Blackbird P60, `2–4` Sparrow P60,
`5` Flint P40. Statussen: standby, verwarmen, tapwater, legionella, zelftest,
handmatig, koelen, ontdooien, bijwerken, offline.

De thermische state (`ThermalState`) wordt gevuld met `indoor_temp_c`,
`outdoor_temp_c`, `buffer_temp_c`, `dhw_temp_c`, de drie setpoints, `on` en
`power_w`. Daarmee werkt het bestaande RC-model zonder wijziging.

## 5. Adaptergedrag

- **Poll-lus**: elke `poll_interval_s` één ophaalactie per pomp, sequentieel;
  energietotalen elke `energy_interval_s`. Geen parallelle requests.
- **`read()` doet geen I/O.** De runtime leest ongeveer één keer per seconde
  (veiligheidslus); de adapter geeft de laatst bekende momentopname terug.
- **Veroudering**: ouder dan 3× het pollinterval → `DEGRADED` met de leeftijd in
  de melding; `isOnline=false` → `OFFLINE`.
- **Geen writes**: `apply()` blijft de veilige afwijzing van de basisklasse.
  Elke poging wordt als waarschuwing zichtbaar, niet als crash.
- **Diagnostiek** (`GET /api/diagnostics/{id}`): ruwe laatste log (zonder
  tokens), accountlabel, laatste poll, leeftijd, tokenvervaltijd,
  achtergrondtaakstatus en de laatste fout. Geen wachtwoord, geen tokens.
- **Events**: bij een statuswissel (bijvoorbeeld standby → verwarmen) één
  `state`-event, zodat het grootboek en de tijdlijn een spoor hebben.

## 6. Kernwijzigingen buiten de plugin

| Bestand | Wijziging | Waarom |
|---|---|---|
| `hems/plugins/contract.py` | `PluginManifest.connection: Literal["local", "cloud"]`; `setup`-descriptor (velden, actie, keuze) en `display` (paneeltype) | wizard en paneel kunnen generiek blijven |
| `hems/plugins/registry.py` | submappen met een leidend streepje (`_common`) overslaan bij het laden | gedeelde code mag geen plugin zijn en geen foutlog geven |
| `hems/plugins/_common/` | nieuwe merkloze modules `heatpump.py` en `tokens.py` | tweede merk bouwt hierop voort |
| `hems/api/app.py` | host optioneel voor `connection="cloud"`; generieke account-setup die `setup`-velden uit het manifest volgt; adapter-ID uit serienummer of UUID; metadata meegeven aan `default_assets`; tokenbestand nooit in `/api/config`; nieuw `GET /api/heatpump` | cloudplugin heeft geen IP; geen plugin-specifieke backendcode |
| `hems/runtime/engine.py` | `ThermalState` bouwen zodra een `HEAT_PUMP`-asset bestaat, onafhankelijk van `heat_pump.enabled`; `_apply_plan` alleen een pompcommando maken als de capability aanwezig is | meten moet kunnen zonder besturen |
| `hems/runtime/manager.py` | `safe_defaults()` stuurt alleen `SG_READY` als het asset die capability heeft | geen loze commando's naar een alleen-lezen pomp |
| `hems/core/forecasting/baseload.py` | trainingsdoel wordt `baseload_kwh + heat_pump_kwh` zolang de pomp niet bestuurbaar is | anders plant de MPC zonder warmtepomplast |
| `hems/config.py` | helper `heat_pump_is_controllable(config)`; wizarddefaults voor `max_power_w` en `cop` | één definitie van "bestuurbaar" |
| `web/index.html`, `web/static/app.js`, `web/static/styles.css` | generiek accountpaneel uit `manifest.setup`, opnieuw-inloggen-knop, generiek warmtepomppaneel uit `display`; **geen `plugin.id === "weheat"`** | nieuwe cloudmerken zonder frontendwerk |
| `docs/PLUGINS.md`, `docs/CONFIGURATION.md`, `README.md`, `CHANGELOG.md`, versie | documentatie, checklist "warmtepompmerk toevoegen", release | repositoryconventie |

Over de forecast: de bestaande baseload is expliciet het verbruik **zonder**
door de optimizer bestuurde apparaten. Zodra de warmtepomp alleen meet, is zij
geen bestuurd apparaat meer en hoort haar verbruik dus in de vaste last. De
koplabels in de UI blijven verschillen: de dashboardtegel `baseload` is
huisverbruik exclusief warmtepomp, de forecastreeks is de totale vaste last.
Dat wordt in het paneel en in de documentatie benoemd.

Bekende beperking: het baseloadmodel gebruikt een vaste temperatuur in zijn
features, dus het leert geen koudere dagen. De warmtepomplast wordt daardoor
als gemiddeld dagsprofiel meegenomen, niet als weersafhankelijke piek. Fase 5
kan dat verbeteren met een fysische warmtepompvoorspelling op basis van het
bestaande `ThermalModel`.

## 7. Dashboard en warmtepomppaneel

**Kaarten** (bestaande apparatenoverzicht): statusbadge, vermogen,
COP, aanvoer/retour, buitentemperatuur, leeftijd van de meting en een
"alleen lezen"-label. De generieke kaart leest `state.extra`; er is geen
nieuwe kaartcomponent per merk.

**Paneel** (`Warmtepomp` in de navigatie) is één component voor elk merk met
`display.panel = "heat_pump"`. Het rendert alleen de sleutels die aanwezig
zijn en laat de rest weg. Inhoud:

- kop: status, online/leeftijd, model en serienummer;
- KPI's: elektrisch vermogen, warmtevermogen, COP nu, COP seizoen,
  compressorpercentage, CV-flow;
- temperaturen: aanvoer, retour, huis-in, buiten, kamer met setpoint,
  tapwater boven/onder met setpoint;
- energie vandaag: kWh elektrisch, kWh warmte, kosten uit het grootboek,
  dag-COP;
- grafiek 24 uur: vermogen en COP;
- "overige meetwaarden" voor sleutels die het paneel niet kent;
- voetnoot: **Alleen meten — de Weheat-API is alleen-lezen. De optimizer kan
  deze pomp niet aansturen en de veiligheidslus kan hem niet afschakelen.**

`GET /api/heatpump` levert:

```json
{
  "asset": {"id": "heat_pump", "name": "Weheat Blackbird", "read_only": true},
  "state": {"power_w": 1240, "temperature_c": 38.5, "ts": "…", "online": true},
  "extra": {"cop": 3.4, "state": "heating", "…": "…"},
  "health": "online",
  "today": {"electric_kwh": 4.21, "heat_kwh": 12.9, "cost_eur": 1.23, "cop": 3.06},
  "season": {"electric_kwh": 5717.4, "heat_kwh": 27152.2, "cop": 4.75},
  "series": {"ts": [], "power_w": [], "cop": []},
  "warnings": []
}
```

Bronnen: de laatste `AssetState` plus `extra`, `allocations_between(start, now,
asset_id)` en `energy_intervals` voor vandaag, `asset_samples_between` voor de
24-uursreeks, en de energietotalen voor het seizoen. Bij een ontbrekende pomp
geeft het endpoint een lege maar geldige respons.

## 8. Toekomst: besturing via SG-Ready of een schrijf-API

De plugin is zo gebouwd dat besturing later een toevoeging is, geen verbouwing:

| Route | Wat er nodig is |
|---|---|
| Weheat levert schrijf-endpoints | `SET_ON_OFF`/`SET_POWER` in het manifest, een `control.py` met write-whitelist, write-throttle, minimale looptijd en een effectiviteitsmonitor. De engine en veiligheidslus werken al capability-gestuurd. |
| SG-Ready-relais (via HA of GPIO) | De bestaande `sg_ready`-adapter naast de Weheat-adapter: Weheat meet, SG-Ready stuurt. Omdat `read()` en `apply()` gescheiden zijn, kunnen twee adapters hetzelfde asset niet delen; de gebruiker kiest dan één adapter voor het asset en de andere levert alleen metingen. Dat vereist een kleine uitbreiding: een meet-only adapter zonder asset, of een asset met `adapter` plus een tweede meetbron. Dit is een aparte ontwerpvraag voor later. |

Belangrijk: bij besturing moet de warmtepomp uit de baseload-forecast verdwijnen
(`heat_pump_is_controllable` wordt dan waar) en moet de dead-man een veilige
stand kunnen zetten. Beide hangen aan dezelfde capability, dus dit volgt
automatisch.

## 9. Implementatiefasen

### Fase 0 — Probe en fixtures (0,5 dag)

`scripts/weheat_probe.py` is **ontwikkelgereedschap**, geen productroute: het
is de enige plek buiten de wizard waar ooit een wachtwoord wordt getypt, en het
slaat niets op.

- vraagt e-mail en wachtwoord interactief met `getpass`; geen
  omgevingsvariabelen, geen argumenten, geen bestand;
- logt in, toont de pomplijst, de laatste log en de energietotalen;
- test verversen door het access-token te negeren;
- schrijft met `--dump` ontsmette fixtures naar `tests/fixtures/weheat-live/`
  (tokens, UUID's en serienummers vervangen door nullen, zoals Weheat zelf in
  zijn testfixtures doet). De vaste testfixtures staan in
  `tests/fixtures/weheat/`.

Het script staat in de repository; het is bewust geen onderdeel van de app.

Jij kunt het script lokaal draaien en mij alleen de ontsmette fixtures geven;
ik zie dan geen inloggegevens. Wil je dat liever helemaal niet, dan slaan we
fase 0 over en valideren we pas via de wizard in fase 3 op basis van
leveranciersfixtures.

**DoD:** fixtures voor lijst, laatste log en energietotalen; vastgelegd welke
velden deze firmware levert; bevestigd of de energietotalen op de
community-basis werken; go/no-go voor fase 1.

### Fase 1 — Plugin, auth, client en gedeelde bouwstenen (2 dagen)

`hems/plugins/weheat/` met `plugin.py`, `auth.py`, `client.py`, `models.py`,
`README.md`; manifest met `connection`, `setup` en `display`;
`hems/plugins/_common/{heatpump,tokens}.py`; registry slaat
`_`-mappen over; tokenbestand met `0600`.

**DoD:** unit tests met `httpx.MockTransport`: login, refresh, 401-retry,
`invalid_grant` → `AUTH_REQUIRED`, 429 met `Retry-After`, 5xx-backoff,
mapping en statusdecodering; een fixture van een onbekend model (`6`) zonder
tapwatervelden levert een geldige state zonder warning.

### Fase 2 — Adapter (1 dag)

Poll-lus, cache, health, diagnostiek, events.

**DoD:** `read()` zonder netwerk; verouderingsdrempels; offline-detectie;
adapter verschijnt met live waarden in `/api/devices`; `heat_pump_kwh` in het
grootboek.

### Fase 3 — Setupwizard en instellingen (2 dagen)

Generiek accountpad in de wizard dat `manifest.setup` volgt (velden, loginactie,
pompkeuze), opnieuw-inloggen, bewerken en verwijderen zonder herstart.

**DoD:** apparaat toevoegen zonder host; geen token in `/api/config`, logs of
diagnostiek; verwijderen ruimt het tokenbestand op; accountgegevens worden na
de login niet meer opgeslagen; **geen `plugin.id === "weheat"` in de frontend**
— een testmanifest met dezelfde `setup`-vorm doorloopt hetzelfde pad.

### Fase 4 — Paneel, forecast en documentatie (1,5 dag)

`GET /api/heatpump`, generiek warmtepomppaneel uit `display`, kaarten,
thermische state, capability-poorten, baseload-aanpassing, docs, CHANGELOG,
versie 1.30.0, HA-app-sync.

**DoD:** `make check` groen; paneel toont actuele waarden, dag- en
seizoensCOP en de 24-uursgrafiek en laat ontbrekende velden weg; forecast
bevat warmtepomplast; documentatie bijgewerkt; checklist "warmtepompmerk
toevoegen" staat in `docs/PLUGINS.md`.

### Fase 5 — Optioneel (1–2 dagen)

- 30 dagen historie inladen via `/logs?interval=FifteenMinute` en als
  grootboekintervallen opnemen;
- fysische warmtepompvoorspelling op basis van `ThermalModel` en de
  buitentemperatuurvoorspelling;
- OAuth2-code-plak voor de third-party-route;
- meerdere pompen per account in één adapter;
- een tweede (fictief of echt) warmtepompmerk als bewijs dat een nieuw merk
  alleen een pluginmap plus tests kost.

## 10. Testplan

| Niveau | Wat |
|---|---|
| Unit | tokenmanager, mapping, statusdecodering, flow-PWM, COP-tekens, veroudering, backoff |
| Model-agnostisch | onbekend modelnummer, ontbrekend tapwater, ontbrekende velden, onbekende statuscode: geldige state, geen warning, geen exception |
| Integratie | pluginregistry slaat `_common` over; accountsetup zonder host; `/api/heatpump`; `/api/config` zonder tokens; diagnostiek zonder tokens |
| Modulariteit | een testmanifest met dezelfde `setup`-vorm doorloopt de generieke wizard; een fake-pluginmap met alleen een manifest verschijnt in de pluginlijst |
| Kern | thermische state bij alleen-lezen pomp; `safe_defaults` stuurt niets; baseload met en zonder bestuurbare pomp |
| Handmatig | echte pomp: 1 uur meelopen, kWh vergelijken met het Weheat-portaal, netwerk onderbreken (offline), token laten verlopen (verversen), verkeerd wachtwoord (nette fout) |

## 11. Definition of done

- `make check` (ruff, mypy, pytest) groen.
- Plugin laadt zonder bestaande plugins te beïnvloeden; verwijderen van de map
  haalt de ondersteuning weg; `_common` verschijnt niet als merk.
- Geen netwerk in `read()`, geen schrijfacties, geen geheimen in logs,
  configuratie of diagnostiek; accountgegevens alleen via de wizard.
- Grootboek bevat `heat_pump_kwh` en kosten per interval; het paneel toont
  actuele waarden, dag- en seizoensCOP en de grafiek.
- Forecast bevat de warmtepomplast zolang de pomp niet bestuurbaar is.
- Een onbekend Weheat-model werkt zonder codewijziging; ontbrekende velden
  verdwijnen uit het paneel in plaats van als nul te verschijnen.
- Geen `plugin.id === "weheat"` in de frontend; wizard en paneel komen uit het
  manifest.
- Documentatie bijgewerkt: `README.md` (hardwaretabel), `docs/PLUGINS.md`
  (inclusief checklist "warmtepompmerk toevoegen"), `docs/CONFIGURATION.md`,
  `CHANGELOG.md`; versie opgehoogd; `ha-app/src` gesynchroniseerd.
- Hardware-validatie op de echte pomp afgerond.

## 12. Planning

| Fase | Dagen |
|---|---|
| 0 — probe | 0,5 |
| 1 — plugin, auth, client, `_common` | 2 |
| 2 — adapter | 1 |
| 3 — generieke accountwizard | 2 |
| 4 — paneel, forecast, docs | 1,5 |
| **Totaal** | **7** |
| 5 — optioneel | 1–2 |

## 13. Risico's en open punten

| Risico | Mitigatie |
|---|---|
| De community-route is onofficieel en kan wijzigen of dichtgaan | basis-URL en client-ID zijn opties; third-party-route is voorbereid; fouten komen als health naar boven, nooit als crash |
| Third-party-route geeft `403` met een community-token | basis-URL per adapter instelbaar; documentatie noemt de juiste combinatie |
| Rate limits | pacing zoals Home Assistant (2 min per pomp), `Retry-After` respecteren, maximaal één refresh per minuut |
| Cloudlatentie van 1–2 minuten | alleen monitoring; de veiligheidslus blijft op de P1-meter en de DLB-belasting wordt niet beloofd |
| `cmMassPowerIn` is de buitenunit | binnenunitverbruik zit in de energietotalen; in het paneel als toelichting |
| Hybride gasboiler wordt niet gemeten | waarschuwing in het paneel als `boilerType` een boiler aangeeft |
| Token verlopen of ingetrokken | `AUTH_REQUIRED` met duidelijke knop; geen stille offlinegang |
| Firmware- en modelverschillen | onbekende velden en modellen degraderen netjes; fixtures per firmware bewaren |
| Back-up en verhuizing | tokenbestand staat in `/data` en wordt mee geback-upt; documenteren |
| Meerdere pompen | één per adapter in v1 |

Open punten:

- Merk, model en firmware van de pomp bepalen welke velden beschikbaar zijn.
- Of het account één of meer pompen heeft.
- Of Weheat de community-route op lange termijn blijft tolereren.
- Of het paneel naast actuele en seizoensCOP ook een daggemiddelde moet tonen
  (voorstel: wel, uit de kwartierintervallen).
- Andere merken dan Weheat vragen hun eigen API of protocol; de Weheat-API
  dekt alleen Weheat. De pluginstructuur en `_common` maken zo'n merk een
  toevoeging, geen verbouwing.

## 14. Wat ik van je nodig heb

- Akkoord op deze aangepaste opzet (wizard-only accountgegevens,
  model-agnostisch, generieke wizard en paneel).
- Voor fase 0: draai je `scripts/weheat_probe.py` lokaal (het vraagt zelf om
  e-mail en wachtwoord en schrijft alleen ontsmette fixtures), of sla fase 0
  over en valideer later via de wizard. In geen geval wil ik je wachtwoord in
  de chat of in een bestand in de repository.
- Merk, model en firmwareversie van de pomp.
- Later: toegang tot de installatie voor de acceptatietest.

## Bronnen

- [Weheat Backend-client (wh-python, officiële client)](https://github.com/wefabricate/wh-python)
- [Home Assistant Weheat-integratie (OAuth2, PKCE, `openid offline_access`)](https://www.home-assistant.io/integrations/weheat/)
- [homebridge-weheat (community-route, password grant en refresh)](https://www.npmjs.com/package/homebridge-weheat)
- [php-weheat-api-proxy (refresh token met offline-scope)](https://github.com/barryvdh/php-weheat-api-proxy)
- [Gladys Weheat-connector (alleen-lezen, pacing en foutafhandeling)](https://gladysassistant.com/docs/integrations/external/weheat/)
- [Weheat support: data en API-limieten](https://support.weheat.nl/s/article/Data-Management-Weheat?language=nl_NL)
