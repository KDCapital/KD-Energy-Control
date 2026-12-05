# Configuratie

De configuratie staat in `/data/config.json` (Docker: `./data/config.json`) en is via de
webinterface onder **Instellingen** te wijzigen. De configuratie wordt bij elke wijziging
gevalideerd met Pydantic. Adapter- of assetwijzigingen vragen een herstart; tarief-,
strategie- en optimizerwijzigingen werken direct.

Omgevingsvariabelen (prefix `HEMS_`):

| Variabele | Standaard | Betekenis |
|---|---|---|
| `HEMS_DATA_DIR` | `./data` (image: `/data`) | Config, database, logs, exports. |
| `HEMS_DATABASE_URL` | `sqlite:///<data>/hems.db` | SQLite of `postgresql://...`. |
| `HEMS_HOST` / `HEMS_PORT` | `0.0.0.0` / `8099` | Webinterface. |
| `HEMS_AUTH_TOKEN` | leeg | Beheerderscode; zonder login is de app alleen-lezen. |
| `HEMS_SAFE_MODE` | `false` | Alleen lezen: blokkeert alle schrijfcommando's. |

In de Home Assistant App wordt de beheerderscode via de optie `admin_password` gezet. Zonder code is iedereen beheerder (legacy); met code kunnen gebruikers lezen en alleen de beheerder wijzigen.
| `HEMS_TRUST_INGRESS` | `true` | Vertrouw HA Ingress-headers. |
| `HEMS_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `HEMS_DEMO` | leeg | Alleen voor tests: forceer simulator aan/uit. Productie start zonder simulator. |
| `HEMS_OPTIONS_FILE` | leeg (HA App: `/data/options.json`) | HA App-opties; alleen bij de eerste installatie toegepast. |

## Woning en net

```json
{
  "site": {"name": "Mijn woning", "timezone": "Europe/Amsterdam"},
  "grid": {
    "operator": "liander",
    "connection": "3x25",
    "phases": 3,
    "fuse_a": 25,
    "voltage_v": 230,
    "safety_margin_a": 1.0,
    "max_import_w": null,
    "max_export_w": null
  }
}
```

De veiligheidslus gebruikt `fuse_a − safety_margin_a` als harde grens per fase. Bij
`3×25 A` is dat standaard 24 A. De optimizer gebruikt dezelfde grens.
`safety.ev_throttle_grace_s` (standaard 8 s) bepaalt hoe lang de lader krijgt om een
stroomverlaging te volgen voordat de batterijlaadstroom wordt verlaagd.

## Eerste installatie: prijsbron-wizard

Bij een nieuwe installatie en na een update van een oude EnergyZero/ENTSO-E-configuratie
opent **Instellingen → Contract & tarief** met een wizard:

1. **Prijsbron** — `epexprijzen.nl` (dynamisch) of `manual` (vast).
2. **Leverancier** — bij epexprijzen.nl een van de 34 catalogusvermeldingen.
3. **Interval** — 15 minuten of 1 uur; de standaardkeuze volgt de leverancier.
4. **Controleren** — alle tariefvelden zijn vooraf ingevuld en blijven aanpasbaar.

De wizard zet `setup_completed` op `true` zodra je opslaat. Zolang dat niet is gebeurd,
maakt de optimizer geen plan en toont het dashboard een setup-melding. Een oude
configuratie met EnergyZero of ENTSO-E wordt gemigreerd naar de nieuwe structuur, maar
blijft `setup_completed: false` houden: je moet de bron dus expliciet bevestigen.

De catalogus is een momentopname van epexprijzen.nl (gecontroleerd 2026-11-28) met
leveranciersnaam, standaardinterval, vastrecht en de teruglevercomponent. De actuele
importprijs komt altijd live uit de API. Controleer de teruglever- en vastrechtvelden
tegen je eigen tariefkaart.

## Contract en tarief

| Veld | Betekenis |
|---|---|
| `contract_type` | `dynamic_quarter`, `dynamic_hour` (epexprijzen) of `fixed` (handmatig). |
| `price_source` | `epexprijzen` of `manual`. |
| `epexprijzen_provider` | Leveranciersslug voor epexprijzen.nl, bijvoorbeeld `energyzero`, `zonneplan`, `frank-energie`, `tibber`. |
| `epexprijzen_api_url` | Basis-URL van de open API (standaard `https://epexprijzen.nl/api/v1`). |
| `supplier_markup_eur_kwh` | Inkoopopslag excl. btw; wordt bij `epexprijzen` niet opgeteld omdat de API-opslag al in de all-in prijs zit. |
| `purchase_fee_eur_kwh` | Extra inkoopkosten excl. btw (niet gebruikt bij epexprijzen). |
| `export_fee_eur_kwh` | Vaste terugleververgoeding (excl. btw). |
| `export_fee_pct_of_supply` | Optioneel percentage van het kale leveringstarief. |
| `teruglever_kosten_eur_kwh` | Kosten die van de terugleververgoeding afgaan. |
| `fixed_import_eur_kwh` / `fixed_export_eur_kwh` | All-in tarieven bij handmatig/vast. |
| `tax_year` | `2026`, `2027` of `null` (automatisch per lokale datum). |
| `saldering_enabled` | Saldering toepassen tot 1 januari 2027 00:00 lokaal. |
| `enforce_export_minimum` | Wettelijke minimumondergrens toepassen. |
| `saldering_applies_dynamic` | Saldering ook op dynamische contracten toepassen. In 2026 is salderen jaarlijks; de app benadert dit per kwartier. Zet dit aan als je per saldo meer afneemt dan teruglevert; bij netto export kan de app de waarde overschatten. |
| `standing_charge_eur_day` | Optionele vaste dagvergoeding. |

De motor kiest de belastingtabel per lokaal jaar. Een override voor energiebelasting en
btw is beschikbaar via `energy_tax_override_eur_kwh_incl_vat` en `vat_override_pct`.
De top-level instelling `setup_completed` blokkeert de optimizer tot de wizard is
afgerond.

### Deye (`deye`)

Eén adapter voor de 3-fase LV/HV-families. De plugin leest de identiteit en het
familieprofiel zelf; `profile` mag op `auto` blijven. Beide transporten worden
ondersteund.

```json
{
  "id": "deye_192_168_1_50",
  "type": "deye",
  "enabled": true,
  "options": {
    "host": "192.168.1.50",
    "transport": "modbus_tcp",
    "port": 502,
    "unit_id": 1,
    "profile": "auto",
    "ct_as_grid_meter": false,
    "battery_capacity_kwh": 10.0,
    "battery_max_charge_w": 5000,
    "battery_max_discharge_w": 5000,
    "battery_min_soc_pct": 10,
    "battery_max_soc_pct": 100,
    "battery_reserve_soc_pct": 10,
    "control_enabled": false,
    "interval_s": 5,
    "timeout_s": 5,
    "watchdog_s": 120
  }
}
```

| Optie | Betekenis |
|---|---|
| `transport` | `modbus_tcp` (RS485-gateway, 502) of `solarman_v5` (dongle, 8899). |
| `logger_serial` | Verplicht bij Solarman V5; staat op de dongle. |
| `profile` | `auto`, `deye_3ph_lv` of `deye_3ph_hv`. |
| `ct_as_grid_meter` | Alleen aanzetten als de CT op de hoofdvoeding zit. |
| `battery_*` | Verplicht voor besturing; gebruikt voor `AssetLimits` en alle clamps. |
| `control_enabled` | Standaard `false`. Vereist `Allow_Remote` in het omvormermenu. |
| `watchdog_s` | Remote-Mode-watchdog; standaard 120 s. |

De plugin schrijft geen TOU- of configuratieregisters. Netladen is opt-in via
`battery.allow_grid_charge` en `battery.grid_charge_tax_ack`; de omvormer moet
zelf netladen toestaan (register 130) en voldoende netlaadstroom (128) hebben.
Zie [`PLUGINS.md`](PLUGINS.md) voor de transport- en WiFi-loggerkeuze.

### Marstek-adapter

```json
{
  "id": "marstek_192_168_1_60",
  "type": "marstek",
  "enabled": true,
  "options": {
    "transport": "openapi",
    "host": "192.168.1.60",
    "port": 30000,
    "phase": 1,
    "control_enabled": true,
    "grid_control": "hems",
    "on_control_loss": "idle",
    "battery_capacity_kwh": 5.12,
    "battery_max_charge_w": 2500,
    "battery_max_discharge_w": 2500,
    "battery_min_soc_pct": 10,
    "battery_max_soc_pct": 100,
    "battery_reserve_soc_pct": 10,
    "poll_interval_s": 15,
    "request_gap_s": 2.5
  }
}
```

| Optie | Betekenis |
|---|---|
| `transport` | `openapi` (UDP 30000, aanbevolen), `modbus_tcp` (502) of `modbus_rtu` (RS-485). |
| `phase` | Fase waarop deze enkelfase-unit is aangesloten: 1, 2 of 3. |
| `control_enabled` | Schakelt `SET_POWER` in; standaard aan. |
| `grid_control` | `hems`, `marstek_ct` of `hybrid`. |
| `on_control_loss` | `idle`, `auto_ct` of `last_setpoint`. |
| `battery_*` | Specificaties; leeg laten betekent: modeldefault en gemeten grens. |
| `poll_interval_s` | Pollinterval; standaard 15 s (Open API) of 5 s (Modbus). |
| `request_gap_s` | Stilte tussen Open API-requests; standaard 2,5 s. |

Eén adapter beheert één unit. Voeg elke unit apart toe en geef de juiste fase op.
Zie [`hems/plugins/marstek/README.md`](../hems/plugins/marstek/README.md).

### Apparaatplugins

Adaptertypen worden niet meer centraal in de configuratie geregistreerd. Zie
[`PLUGINS.md`](PLUGINS.md) voor de pluginlijst, discovery en het toevoegen of
verwijderen van een plugin. De HomeWizard P1-adapter gebruikt
`type: homewizard_p1` met `host`, `port`, `serial`, `token` en optioneel
`tls_hostname`.

### epexprijzen.nl als prijsbron

`price_source: epexprijzen` gebruikt de open API
`https://epexprijzen.nl/api/v1/prices/{leverancier}/quarterly` (of `/hourly`). De API
levert een **all-in consumentenprijs** inclusief btw, energiebelasting en
leveranciersopslag, plus de gebruikte `energy_tax` en `provider_charge`. De tariefmotor
neemt de all-in prijs één op één over en splitst haar voor de weergave weer uit. Daardoor
worden belasting en opslag niet dubbel opgeteld. De geconfigureerde
`supplier_markup_eur_kwh` en `purchase_fee_eur_kwh` worden bij deze bron niet toegepast;
de leveranciersopslag zit immers al in de API-prijs.

De provider is configureerbaar; de meeste Nederlandse dynamische leveranciers hebben een
eigen slug. Zonder geldige slug valt de app terug op de statische terugvalprijs, met een
waarschuwing in het dashboard. De keuze `manual` is alleen voor een vast contract en
gebruikt de handmatig ingevoerde all-in tarieven.

### Prijsopbouw

Bij epexprijzen.nl is de importprijs de **all-in API-prijs**; de motor splitst die voor
weergave in markt, leveranciersopslag, energiebelasting en btw. Bij `manual` zijn
`fixed_import_eur_kwh` en `fixed_export_eur_kwh` de volledige consumentenprijzen.

De uitsplitsing staat per kwartier in `components` (markt, opslag, inkoopkosten,
energiebelasting, btw, terugleververgoeding, terugleverkosten, saldering).

## Batterij

```json
{
  "battery": {
    "enabled": true,
    "asset_id": "battery",
    "asset_ids": ["battery", "battery_2"],
    "capacity_kwh": 10.24,
    "max_charge_w": 5000,
    "max_discharge_w": 5000,
    "efficiency": 0.95,
    "min_soc_pct": 5,
    "max_soc_pct": 100,
    "reserve_soc_pct": 10,
    "degradation_cost_eur_kwh": 0.02,
    "allow_export": true,
    "local_self_consumption": false,
    "grid_control": "hems",
    "on_control_loss": "idle",
    "zero_export_per_phase": false,
    "allow_grid_charge": false,
    "grid_charge_tax_ack": false,
    "dynamic_target": false,
    "target_window_h": 4.0,
    "target_margin_pct": 15.0,
    "target_include_ev": false,
    "max_charge_price_eur_kwh": 0.0
  }
}
```

Netladen gebeurt alleen als **beide** vlaggen waar zijn. Zonder vrijstelling zijn
energiebelasting en btw op net-naar-net handel niet terugvorderbaar; de optimizer rekent
die kosten dus gewoon mee.

`allow_export` bepaalt of de accu mag terugleveren. Staat hij op `false`, dan dekt de
accu alleen eigen verbruik en mag uitsluitend PV-overschot naar het net. De optimizer
kiest nog steeds het gunstigste kwartier om te ontladen, maar kan geen energie uit de
accu verkopen.

`asset_ids` bepaalt welke batterij-assets samen één logische batterij vormen.
Leeg betekent: alle batterij-assets. Bij meerdere units worden capaciteit en
vermogen gesommeerd en wordt de SOC met capaciteit gewogen. De setpointverdeler
respecteert per unit de SOC-ruimte, het maximale vermogen en het faseplafond.

`grid_control` bepaalt wie de netaansluiting regelt: `hems` (de P1-lus,
aanbevolen), `marstek_ct` (de CT van de accu; HEMS stuurt geen setpoints) of
`hybrid` (HEMS voor arbitrage, Auto/CT voor zelfconsumptie). `on_control_loss`
bepaalt de veilige stand als de HEMS wegvalt: `idle`, `auto_ct` of
`last_setpoint` (alleen Modbus).

`zero_export_per_phase` staat standaard op `false`. Zero-export regelt dan op het
totale netvermogen; tussen fasen salderen is toegestaan. De harde grens blijft
per fase: de veiligheidslus en de setpointverdeler rekenen met
`fuse_a − safety.fuse_margin_a` per fase. Zet de optie alleen aan als je bewust
elke fase apart op nul wilt regelen.

`local_self_consumption` laat de omvormer het restvermogen regelen in kwartieren
waarin de planner niet laadt, exporteert of curt. De Deye-adapter laat dan Remote
Mode los, zodat de lokale zero-export/self-consumptionregeling het werkelijke
huisverbruik volgt in plaats van een voorspeld wattage. Voorwaarde is dat de
omvormer lokaal op zero export/self-consumption staat. De planner blijft de
laad- en exportvensters bepalen.

`dynamic_target` berekent elke MPC-run een zacht laaddoel voor de duurste
aaneengesloten periode van `target_window_h` uur (standaard 4). Het doel dekt de
verwachte baseload, de warmtepomp (als die door de optimizer bestuurbaar is) en
optioneel de EV (`target_include_ev`, standaard uit), minus de verwachte PV. De
veiligheidsmarge is `target_margin_pct` (standaard 15%). Het doel wordt als
slack in de MILP opgenomen; `max_charge_price_eur_kwh` begrenst netladen
(0 = geen grens). Als het doel niet haalbaar is, verschijnt een waarschuwing met
het tekort.

## EV en auto's

Auto-specifieke instellingen staan in `ev.vehicles` (beheer via **Instellingen → Auto's**),
met `ev.active_vehicle` als actieve profiel. Elk profiel heeft:

| Veld | Betekenis |
|---|---|
| `id`, `name` | Unieke id en weergavenaam. |
| `capacity_kwh`, `target_soc_pct` | Accucapaciteit en gewenste SoC. |
| `soc_entity`, `range_entity`, `target_soc_entity` | HA-entiteiten voor SoC, range en target-SoC. |
| `plug_entity` | Optionele HA-stekker/charging-entiteit voor automatische activering. |
| `schedule` | Per dag (`mon`…`sun`) een `HH:MM`-vertrektijd; leeg = geen deadline. |
| `deadline_hard` | Harde of zachte vertrektijd. |

De oude velden `battery_capacity_kwh`, `target_soc_pct`, `departure_time`,
`deadline_hard`, `vehicle` en `soc_*` zijn **legacy**: bij een configuratie zonder
`vehicles` wordt daaruit automatisch één profiel gemaakt. Daarna zijn de profielen leidend.

| Veld | Betekenis |
|---|---|
| `min_current_a` / `max_current_a` | Fysieke laadgrenzen; minimum is doorgaans 6 A. |
| `phases` | 1 of 3 (handmatige/fallback-fase). |
| `auto_phases` | Automatisch 1/3-fase wisselen in PV, PV+min en Snel. |
| `charge_efficiency` | Laadverlies. |
| `mode` | `off`, `pv`, `min_pv`, `fast` of `smart` (standaard `smart`). |
| `pv_priority` | `ev_first` of `battery_first`: wie krijgt PV-overschot eerst. |
| `control_interval_s` | Regellus voor PV/min+PV/snel, 2–60 s (standaard 5). |
| `soc_refresh_s` | Verversinterval voor de HA-SoC (standaard 300 s). |
| `soc_max_age_s` | Maximale leeftijd voordat de SoC als verouderd geldt (standaard 1800 s). |
| `default_mode` | Legacyveld; gebruik `mode`. |

De optimizer kan niet onder 6 A laden: bij 3 fase is dat ongeveer 4,14 kW, bij 1 fase
1,38 kW. Daarom is de laadvariabele binair boven die drempel.

De vijf modi:

- `smart` — de MILP plant de goedkoopste kwartieren tot doel-SoC vóór vertrek;
- `pv` — alleen PV-overschot, met start/stop-hysterese;
- `min_pv` — minimumlaadstroom uit het net plus al het PV-overschot;
- `fast` — maximale laadstroom tot doel-SoC;
- `off` — laadstroom 0.

`pv`, `min_pv` en `fast` worden door de realtime loadpointcontroller aangestuurd;
`smart` door de planner. De controller begrenst altijd op de hoofdzekering en
respecteert de DLB. `pv_priority` bepaalt of PV-overschot eerst naar de auto of
eerst naar de thuisaccu gaat.

## Warmtepomp

`heat_pump.enabled`, `max_power_w`, `min_power_w`, `min_run_slots`, `min_off_slots`,
`buffer_volume_l`, `building_thermal_capacity_kwh_per_k`, `building_heat_loss_w_per_k`,
`cop`, `comfort_band_c`. De huidige modellering dekt ruimteverwarming; tapwater wordt niet
onderbroken.

`enabled` betekent "de optimizer mag deze pomp plannen". Dat kan alleen als het
asset `SET_ON_OFF` of `SG_READY` als capability heeft. Een alleen-lezen
koppeling (zoals Weheat) levert wel een `ThermalState` en dashboardwaarden,
maar krijgt geen plan en geen dead-man-commando. Zolang de pomp niet
bestuurbaar is, telt haar gemeten verbruik mee in de baseload-forecast; anders
plant de MPC alsof de pomp niets gebruikt.

Weheat loopt via de Home Assistant-integratie (plugin-id `weheat`). De wizard
vraagt alleen de HA-URL en een langlevend token; daarna zie je uitsluitend de
Weheat-apparaten en vult de plugin de entiteiten automatisch in. Adapteropties:
`url`, `token`, `entities` (automatisch), `min_interval_s` en `poll_interval_s`. Zonder poort
probeert de bridge 8123 en 80; `http://host` betekent poort 80, `https://…`
blijft ongewijzigd. Het HA-token
staat in `config.json` (zoals bij de bestaande HA-bridge) en wordt in
diagnostiek geredigeerd.

## Optimizer

| Veld | Betekenis |
|---|---|
| `interval_s` | MPC-cyclus, 60–3600 s; standaard 900. |
| `time_limit_s` | Solver-tijdslimiet. |
| `mip_gap` | Toegestane relatieve MIP-gap. |
| `use_milp` | `false` forceert de heuristiek. |
| `self_consumption_weight_eur_kwh` | Extra waarde voor eigen verbruik. |
| `peak_penalty_eur_kw` | Piekboete. |
| `allow_curtailment` | PV-curtailment toestaan. |
| `dry_run` | Alleen plannen, niet schakelen. |

## Voorspelling

`pv_provider`: `open_meteo` (PVLib + Open-Meteo), `forecast_solar`, `solcast`, `knmi`
(valt terug op Open-Meteo) of `manual`. `weather_provider`: `open_meteo`, `knmi` of
`manual` (clear-sky). Verder: `latitude`, `longitude`, `pv_kwp`, `tilt_deg`,
`azimuth_deg`, `system_loss_pct`, `solcast_api_key`, `solcast_site_id`.

De baseload wordt met een lichtgewicht `HistGradientBoostingRegressor` op historische
kwartieren voorspeld. Bij minder dan 64 datapunten gebruikt de app een vast
huishoudprofiel. Zonder netwerk gebruikt de PV-module een clear-sky-model.

## Adapters

Elke adapter heeft `id`, `type`, `enabled` en `options`. Assets verwijzen met `adapter`
naar die id. Een nieuwe productie-installatie start zonder assets; je voegt de
HomeWizard P1 toe via discovery. De simulator bestaat alleen voor tests.

### DSMR P1 (`dsmr_p1`)

```json
{
  "id": "dsmr",
  "type": "dsmr_p1",
  "enabled": true,
  "options": {
    "mode": "tcp",
    "host": "192.168.1.50",
    "port": 8089,
    "serial_port": "/dev/ttyUSB0",
    "baudrate": 115200,
    "strict_crc": true,
    "phases": 3
  }
}
```

`mode` is `tcp` of `serial`. P1-over-IP is aanbevolen in een container; USB-serieel
vereist een device-mapping.

### OCPP (`ocpp`)

```json
{
  "id": "ocpp",
  "type": "ocpp",
  "enabled": true,
  "options": {
    "host": "0.0.0.0",
    "port": 9000,
    "charge_point_id": "",
    "default_profile_a": 6,
    "max_current_a": 16,
    "min_current_a": 6,
    "phases": 3,
    "connector_id": 1
  }
}
```

De laadpaal verbindt met `ws://<hems-host>:9000/ocpp/<charge-point-id>` en subprotocol
`ocpp1.6`. Zet in de laadpaal een veilig lokaal laadprofiel als terugval. De app stuurt
bij boot een `TxDefaultProfile` van `default_profile_a` ampère.

### Modbus (`modbus`)

```json
{
  "id": "modbus",
  "type": "modbus",
  "enabled": true,
  "options": {
    "host": "192.168.1.60",
    "port": 502,
    "unit_id": 1,
    "register_map": "generic",
    "interval_s": 5,
    "write_throttle_s": 30,
    "write_hysteresis": 25,
    "max_writes_per_hour": 120,
    "read_points": [
      {"name": "battery_power", "asset_id": "battery", "address": 40000, "count": 2, "data_type": "int32", "scale": 1.0, "unit": "W"}
    ],
    "write_points": [
      {"name": "battery_setpoint", "asset_id": "battery", "address": 40002, "count": 2, "data_type": "int32", "scale": 1.0, "unit": "W"}
    ]
  }
}
```

`register_map` kan `sunspec` zijn met `sunspec_power_address`, `sunspec_soc_address` en
schaalopties, of `generic` met eigen punten. Zonder registers start de adapter wel, maar
levert geen waarden. Vul altijd de fabrikantregisters in; de app raadt ze niet.

### Home Assistant-bridge (`ha_bridge`)

```json
{
  "id": "ha",
  "type": "ha_bridge",
  "enabled": true,
  "options": {
    "url": "http://homeassistant.local:8123",
    "token": "<langlevend token>",
    "min_interval_s": 2,
    "entities": {
      "grid_power": "sensor.p1_meter_power",
      "grid_import_energy": "sensor.p1_import",
      "grid_export_energy": "sensor.p1_export",
      "pv_power": "sensor.solar_power",
      "battery_power": "sensor.battery_power",
      "battery_soc": "sensor.battery_soc",
      "ev_power": "sensor.ev_power",
      "ev_connected": "binary_sensor.ev_connected",
      "hp_power": "sensor.heat_pump_power",
      "hp_on": "switch.heat_pump"
    }
  }
}
```

`services` kan per actie een HA-service en entiteit vastleggen. Zonder mapping leidt de
adapter `number.set_value`, `input_number.set_value` of `switch.turn_on/off` af uit de
entiteit-id.

### SG-Ready (`sg_ready`)

Optioneel, voor warmtepompen met twee potentiaalvrije relais. De adapter vertaalt
`sg_ready` 1–4 naar de relaiswaarheidstabel. Dit is een zwakke koppeling zonder
terugkoppeling; verifieer de tabel met de warmtepomphandleiding.

### Simulator (`simulator`)

`seed`, `speed`, `pv_kwp`, `battery_kwh`, `household_base_w`, `cloud_cover`, `latitude`,
`longitude`. Alleen voor automated tests en lokale ontwikkeling; niet actief in de
productieconfiguratie en niet zichtbaar in de discovery-UI.

## Configuratie valideren

De API retourneert bij een fout een 422 met Pydantic-details. Veelvoorkomende fouten:

* een asset verwijst naar een niet-bestaande adapter-id;
* dubbele asset- of adapter-id;
* een hoofdzekering buiten 5–200 A;
* een vertrektijd die niet `HH:MM` is;
* een onbekende netbeheerder.

Na opslaan van adapterwijzigingen toont de interface een herstartbanner. Een
tariefwijziging of strategiewissel werkt zonder herstart.
