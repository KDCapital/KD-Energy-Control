# Plan: Deye hybride omvormer toevoegen aan KD Energy Control

**Status:** plugin geïmplementeerd; hardwarevalidatie (Phase 0/4) nog open
**Doel:** één Deye-plugin die meerdere 3-fase LV/HV-modellen en firmwareversies
ondersteunt — eerst read-only, daarna gecontroleerd besturen via Remote Mode.
**Uitgangspunt:** behoud de bestaande pluginarchitectuur; geen tweede contract
naast `Adapter`.

De plugin is in deze repository geïmplementeerd (read-only standaard,
besturing opt-in). Wat nog moet gebeuren is de hardwarevalidatie op de echte
omvormer: `Allow_Remote`, Remote Mode, watchdog en de zero-export-limiter.

Dit plan is herzien na het officiële Deye-protocol
`MODBUS RTU三相储能通信规约 V105.4` en na de antwoorden op de eerdere vragen:

1. de plugin moet zo breed mogelijk zijn; model/firmware worden uit de
   Modbus-registers gelezen;
2. zowel Solarman V5 als Modbus TCP worden ondersteund;
3. batterijspecificaties vult de eindgebruiker in;
4. de CT-rol zet de eindgebruiker expliciet aan;
5. de actieve modus is leidend; standaard staat de omvormer op zero export;
6. de eindgebruiker krijgt de instructie om de WiFi-logger te verwijderen
   wanneer voor de bekabelde Modbus-route wordt gekozen.

## 0. Wat het officiële protocol verandert

De officiële V105.4-doc geeft meer en andere informatie dan het Gemini-document.
De belangrijkste punten:

| Onderwerp | Officiële doc | Gevolg voor de plugin |
|---|---|---|
| Identiteit | registers 000–059: device type, protocolversie, SN, firmware, rated power, MPPT/fases, batterij-ingangen, generatie, serie | één plugin kan de familie en capabilities zelf bepalen |
| Device type | 0x0300 1-fase, 0x0400 micro, 0x0500 3-fase LV, 0x0600/0601 3-fase HV, 0x0800 PCS, 0x0900 balcony | familieprofiel kiezen op register 000 |
| Firmware | 010–019 (MCU, control panel, comm panel) | lezen en tonen; niet als harde drempel gebruiken |
| Remote mode | 1100: 0=uit, 1/2/3=remote mode 1/2/3 | standaard 1; op hardware verifiëren |
| Watchdog | 1101: 10–18000 s, 0xFFFF=uit | 120 s gebruiken |
| Battery side | 1104=1; 1105=2 power, 3 SOC, 4 V+I, 5 power+SOC | 2 voor hold, 5 voor charge/discharge |
| Power/SOC | 1109 −1200..+1200 (0,1%), 1110 0..1000 (0,1%) | zoals gepland; het tabelbereik [0,3] bij 1105 lijkt een typefout |
| Allow_Remote | register 228, bits 14–15: 11=enable, 10=disable | **verplichte preflight-check**; zonder dit wordt Remote Mode mogelijk genegeerd |
| Netrelais | 552 bit2 = grid relay | betrouwbare off-grid-detectie |
| Accu-stroomlimieten | 212=charge current limiting, 213=discharge current limiting (1 A); 218/219 off-grid | optioneel als extra bovengrens; niet 211/212 hardcoden |
| 32-bit AC | 622–625/633–636/650–653 zijn low words; 687–699 high words | voor brede/HV-modellen 32-bit decoderen, met fallback |
| HV/LV-schaal | battery power 590: LV 1 W, HV 10 W; spanning 587: LV 0,01 V, HV 0,1 V | per familieprofiel |
| Werkmodus | 141 energy management, 142 limit control (0 sell, 1 built-in CT, 2 external CT), 145 solar sell, 146 TOU | alleen lezen; niet schrijven in v1 |

**Belangrijk:** `0x0500` is de device-type code van de 3-fase LV-familie. Een
1100-read die `0500` teruggeeft is dus geen betrouwbare "niet ondersteund"-
marker. De plugin gebruikt de identiteit en een gecontroleerde probe, niet die
waarde als gate.

## 1. Uitgangspunten

- **Breedte:** één plugin, familieprofielen per platform, optionele
  modeloverlays. Niet één YAML per SKU.
- **Transporten:** `solarman_v5` (pysolarmanv5, poort 8899) en `modbus_tcp`
  (pymodbus, poort 502). Beide met FC16 en dezelfde profiel-/controllerlaag.
- **Batterijspecs:** verplicht door de eindgebruiker in te vullen; geen
  verborgen aannames.
- **CT:** standaard uit; alleen aanzetten na bevestiging dat de CT op de
  hoofdvoeding zit.
- **Werkmodus:** de plugin leest 141/142/145/146 en laat ze ongemoeid. De
  standaard zero export blijft de lokale regeling.
- **Geen persistente writes:** geen 108/109/128/130/141/142/145/146/148–177.
- **Besturing standaard uit:** eerst read-only; daarna control met een
  expliciete opt-in.

## 2. Eén plugin, veel modellen

### 2.1 Identiteit uit registers 000–059

De plugin leest bij `start()` en in `preview()` één blok 0–59 en decodeert:

| Register | Betekenis | Gebruik |
|---|---|---|
| 000 | device type | familie kiezen |
| 001 | Modbus-adres | diagnose |
| 002 / 008 | protocolversie | compatibiliteitswaarschuwing |
| 003–007 | SN, 10 ASCII-tekens | binden/diagnose |
| 010 | MCU board version | firmwarediagnose |
| 011 | assistent/bootloader | firmwarediagnose |
| 012 | AFCI-versie | firmwarediagnose |
| 013 | slave MCU | firmwarediagnose |
| 014 / 015 | control panel firmware | firmwarediagnose |
| 016–018 | comm panel firmware | firmwarediagnose |
| 019 | safety type | diagnose |
| 020–021 | rated power, 0,1 W | schaal en limieten |
| 022 | MPPT-aantal/fases | PV-punten conditioneel |
| 023 | rated power code | alleen diagnose |
| 024 | batterij-ingangen | battery2-punten conditioneel |
| 025 | 3-fase/split-phase | puntselectie |
| 026 | EU/UL/JP | diagnose |
| 028 | generatie (1=SG01, 2=SG02, …) | modelreeks |
| 029 | serieletter | diagnose |

De **exacte marketing-SKU** staat niet als één string in de registers. De plugin
leidt een label af uit `device_type + generatie + rated power + MPPT/fases +
batterij-ingangen`. Voorbeeld: `0x0500`, generatie 5, 12 000 W, 2 MPPT,
3 fases, 1 batterij-ingang → `SUN-12K-SG05LP3 (LV)`. Is de combinatie ambigu
(bijvoorbeeld SG04 versus SG05), dan toont de plugin
`Deye 3-fase LV 12 kW (SG04/SG05)` en gebruikt hij het familieprofiel. Dat is
voor de besturing voldoende; de registers zijn familiegebonden, niet SKU-gebonden.

Sommige RS485-naar-TCP-gateways byte-swappen elk 16-bit register; dan leest
device type `0x0005` in plaats van `0x0500`. De plugin probeert beide
interpretaties, controleert het nominale vermogen en corrigeert alle registers
als de gateway inderdaad byte-swapt. Wijkt alleen het device type af, dan wordt
alleen de familie hersteld.

### 2.2 Familieprofielen

```
hems/plugins/deye/profiles/
  families/
    deye_3ph_lv.yaml      0x0500, 3-fase LV
    deye_3ph_hv.yaml      0x0600/0x0601, 3-fase HV
    deye_1ph_lv.yaml      0x0300, 1-fase (toekomst; apart protocol nodig)
  models/
    sun_12k_sg05lp3.yaml  optionele overlay voor label/afwijkende punten
```

Een familieprofiel bevat:

- `device_types`, `phases`, `battery_inputs`;
- `identity`-adressen (000–059, 228, 552);
- `points` met `address`, `high_address` (32-bit), `data_type`, `scale`,
  `word_order`, `requires` (bijv. `mppt_min: 3`, `battery_inputs_min: 2`);
- `control`-blok (1100/1101/1104/1105/1109/1110);
- `limits` (212/213, 218/219, 108/109) als optionele, geverifieerde bron;
- `read_blocks`-configuratie.

De loader filtert conditionele punten op basis van de identiteit. Zo krijgt een
12K met 2 MPPT geen PV3/PV4, en een enkele batterij geen battery2-punten.

### 2.3 Firmware

- De plugin leest 010–019 en toont de raw waarden en hex in diagnostics.
- `protocol_version` (002/008) wordt gebruikt voor een compatibiliteits-
  waarschuwing, niet als harde blokkade.
- Remote Mode wordt niet op een firmwarenummer gegate; de **probe** en
  `Allow_Remote` zijn leidend. Community-cijfers zoals "vanaf 1151" zijn
  indicatief, niet officieel.

## 3. Transporten

### 3.1 Solarman V5

- `pysolarmanv5`, poort 8899, `logger_serial` verplicht.
- Framing/CRC en de dubbele-nul-quirk zitten in de library; niet nabouwen.
- Eén verbinding, één master. Cloud uitzetten.
- Geschikt als de dongle blijft zitten; minder robuust voor 24/7 sturing.

### 3.2 Modbus TCP

- `pymodbus`, poort 502, RS485-naar-TCP-gateway (Elfin EW11, Waveshare, enz.).
- Aanbevolen productieroute.
- **WiFi-logger verwijderen:** de dongle en de gateway kunnen op dezelfde
  RS485-bus/cloud conflicteren. De installatie-instructie zegt expliciet:
  verwijder de WiFi-dongle wanneer je voor de bekabelde Modbus-route kiest.
- Gateway-instellingen: 9600 8N1, unit-id 1, geen protocolconversie (TCP→RTU).

### 3.3 Gedeelde transportregels

- FC16 (`write_multiple_holding_registers`) is de standaard; FC06 alleen als
  fallback bij "illegal function", niet bij een timeout.
- Eén `asyncio.Lock` voor alle I/O.
- Blokreads van maximaal 16 registers; 32-bit paren waar nodig.
- Retry: één keer; daarna health `OFFLINE` en backoff.
- Nooit twee masters; nooit cloud en lokaal tegelijk.

## 4. Contract

### 4.1 `SET_POWER` blijft de enige batterijopdracht

- `value > 0`: laden.
- `value < 0`: ontladen.
- `value == 0`: hold.
- `valid_until`: na verloop → hold.
- Safety-commando's krijgen voorrang.

De zes Gemini-modi blijven een **interne vertaling**:

| EMS | Deye |
|---|---|
| `SET_POWER > 0` | 1104=1, 1105=5, 1110=max_soc, 1109=−pct |
| `SET_POWER < 0` | 1104=1, 1105=5, 1110=reserve, 1109=+pct |
| `SET_POWER == 0` | 1105=2, 1109=0 (wiggle) |
| release | 1109=0, 1100=0 |

"Selfconsumption" is geen commando; dat is release naar de lokale regeling.

### 4.2 Capability-gestuurde kern

De kern plant en stuurt alleen wat het asset kan:

- `Capability.SET_POWER` op de batterij → anders `battery_enabled=False`.
- `Capability.CURTAIL` op PV → anders `allow_curtailment=False`.
- `BatteryState.online is False` → geen batterij plannen.
- Geen commando naar een offline adapter.

Dit voorkomt warnings en denkbeeldige batterij-energie in het grootboek.

## 5. Registerprofiel

### 5.1 Telemetrie (3-fase LV)

| Key | Adres | Type | Schaal | Opmerking |
|---|---|---|---|---|
| pv1_power / pv2_power | 672 / 673 | uint16 | 1 W | |
| pv3_power / pv4_power | 674 / 675 | uint16 | 1 W | alleen bij MPPT ≥ 3/4 |
| grid_power | 625 + 690 | int32 | 1 W | high word optioneel; fallback int16 |
| grid_l1..l3_power | 622–624 + 687–689 | int32 | 1 W | |
| grid_l1..l3_voltage | 598–600 | uint16 | 0,1 V | |
| load_power | 653 + 699 | int32 | 1 W | |
| load_l1..l3_power | 650–652 + 696–698 | int32 | 1 W | |
| load_l1..l3_voltage | 644–646 | uint16 | 0,1 V | |
| output_power | 636 + 694 | int32 | 1 W | |
| battery_soc | 588 | uint16 | 1 % | |
| battery_power | 590 | int16 | 1 W (LV), 10 W (HV) | + = ontladen → EMS-teken omdraaien |
| battery_voltage | 587 | uint16 | 0,01 V (LV), 0,1 V (HV) | |
| battery_current | 591 | int16 | 0,01 A | |
| battery_temperature | 586 | int16 | 0,1 °C | |
| battery2_soc/power/voltage/current | 589, 595, 593, 594 | | | alleen bij 2 batterijen |
| inverter_temperature | 540 | int16 | 0,1 °C, offset −100 | DC-transformator |
| grid_relay | 552 | uint16 | bit2 | 1 = netrelais dicht |
| allow_remote | 228 | uint16 | bits 14–15 | 11 = enable |

- 32-bit: probeer low+high; als de high-read faalt, gebruik int16 low. Dit is
  nodig voor HV/modellen boven 32 kW en voorkomt verkeerde waarden bij
  negatieve stromen.
- `grid_power`-teken: + import, − export.
- `battery_power`-teken: Deye + = ontladen; de plugin draait het om naar
  EMS-conventie (+ = laden).

### 5.2 Control-blok

```yaml
control:
  enabled_register: 1100
  remote_mode_value: 1
  watchdog_register: 1101
  side_register: 1104
  strategy_register: 1105
  power_register: 1109
  soc_register: 1110
  side_battery: 1
  strategy_power: 2
  strategy_power_soc: 5
  watchdog_s: 120
  heartbeat_s: 30
  power_full_scale: 1000   # 1109 = -W / P_rated * 1000
  soc_scale: 10            # 1110 = SOC% * 10
  allow_remote_register: 228
  grid_relay_register: 552
  verified: false
```

- 1115 wordt niet geschreven (alleen relevant voor AC/grid-side).
- 1106/1111/1112–1114 worden niet gebruikt in v1.
- 108/109/128/130/141/142/145/146/148–177 worden niet geschreven.

## 6. Veiligheidsontwerp

### 6.1 Preflight

Voor de eerste write:

1. Lees 000–059 en 228; bepaal familie en `Allow_Remote`.
2. Als `Allow_Remote` (228 bits 14–15) niet `11` is: **geen controle**.
   De eindgebruiker moet Remote Control in het omvormermenu aanzetten.
3. Lees 552; als bit2 (grid relay) open is: off-grid → geen writes.
4. Lees 141/142/145/146 en toon de werkmodus. Standaard zero export blijft
   ongewijzigd.
5. Lees 020/021 en vergelijk met het familieprofiel; bij afwijking geen
   controle.
6. Controleer of de gekozen batterijspecs plausibel zijn.

### 6.2 Write-whitelist

Alleen: 1100, 1101, 1104, 1105, 1109, 1110. Alles daarbuiten → `ValueError`,
geen buswrite. Register 80 (deep standby) is geblokkeerd. Geen schrijf-API voor
ruwe registers.

### 6.3 Volgorde

**Armen:**

1. `1101 = 120` (watchdog eerst).
2. `1104 = 1`, `1105 = 2`, `1109 = 0`.
3. `1100 = 1`.
4. 1 s wachten; `1100` lezen (0/1/0xFFFF; niet-nul = actief).
5. `1104=1`, `1105=2`, `1109=0` nogmaals (voor firmware die writes vóór 1100
   negeert).
6. Loggen.

**Hold:** `1109=0` (wiggle 1→0 als vorige ≠ 0), daarna `1105=2`.

**Charge:** `1105=5`, `1110=max_soc*10`, `1109=−round(W/P*1000)`.

**Discharge:** `1105=5`, `1110=reserve*10`, `1109=+round(W/P*1000)`.

**Release:** `1109=0` (wiggle), `1100=0`. Geen `1101=65535`, geen `1104=0`,
geen TOU.

### 6.4 Watchdog en heartbeat

- Watchdog 120 s; heartbeat elke 30 s: `1101=120`.
- Heartbeat stopt bij release/stop/offline.
- Als `1100` na 2 polls 0 is terwijl control actief is: één keer opnieuw
  armeren; daarna `DEGRADED`.
- Als `1101` niet aftelt: loggen, vertrouwen op de heartbeat; geen fatale
  toggle tenzij de firmware dit expliciet ondersteunt.
- Test: heartbeat stoppen → na 130 s moet `1100=0` en de batterij terug naar
  lokaal.

### 6.5 Clamps

- `P_rated` uit 020/021; 1109 absoluut ≤ 1000 (100%).
- `abs(W) ≤ min(user max_charge_w/max_discharge_w, P_rated)`.
- Optioneel: `min(..., 212/213 * batterijspanning)` als die registers plausibel
  zijn; anders alleen de gebruikersspecs.
- SOC: laden stopt bij `max_soc − 0,5`; ontladen stopt bij `reserve + 0,5`.
- Off-grid: geen writes.
- Temperatuur: loggen; geen harde stop tenzij een betrouwbare batterijtemperatuur
  beschikbaar is.

### 6.6 Zero export en de laadlimiter

De standaardwerkmodus is zero export. Een statische `-grid_power`-clamp werkt
daar niet: bij zero export is het netvermogen ≈ 0, ook als er PV-overschot is.
Daarom gebruikt de plugin een **gesloten laadlimiter**:

- Meet `grid_power` (625 + 690) elke poll.
- Is de aanvraag `> 0` (laden) en `grid_power > +100 W` gedurende 2 polls:
  verlaag het toegepaste laadvermogen met 500 W (of 20%) tot minimaal 0.
- Is de aanvraag `> 0` en `grid_power < −100 W` en is het toegepaste vermogen
  lager dan de aanvraag: verhoog met 500 W.
- Bij `grid_power ≈ 0`: houd het toegepaste vermogen vast.
- Dit werkt zowel bij zero export als bij export/selling.
- Als `grid_power` ontbreekt of stale is: laadvermogen = 0 (conservatief).
- `CommandResult.message` vermeldt het toegepaste vermogen en de reden.

Zo voorkomt de plugin netladen zonder de zero-exportregeling van de omvormer te
hoeven wijzigen.

### 6.7 CT-rol

- `ct_as_grid_meter` staat standaard uit.
- Alleen aanzetten na bevestiging dat de CT op de hoofdvoeding zit.
- Controleer register 142: `2` = external CT, `1` = built-in CT, `0` = sell
  enabled. Bij `ct_as_grid_meter=true` verwacht de plugin `142=2`; anders
  waarschuwing.
- Vergelijk de Deye-CT (625/690) 24 uur met de P1. Bij >5% afwijking of een
  tegengesteld teken: CT-rol uitzetten; P1 blijft de netmeter.
- Zonder CT-rol blijft de Deye `grid_power` bruikbaar voor de laadlimiter.

### 6.8 Effectiviteitsmonitor

- Na een setpointwijziging: na 10 s het gemeten batterijvermogen vergelijken.
- `|gemeten − target| > max(300 W, 30%)` gedurende 3 polls → `DEGRADED`,
  Remote Mode uit, warning.
- Gedeeltelijke levering (0 < gemeten < target) door zero export/exportlimiet:
  loggen, niet direct degraderen.
- Dit voorkomt dat de plugin blijft schrijven naar een firmware die niets doet.

### 6.9 Fallback

- Stop/disable/crash: `1109=0`, `1100=0`; watchdog als achtervang.
- Lokale fallback moet vóór ingebruikname gevalideerd zijn:
  self-consumption/zero-export, geen actief TOU-schema dat de batterij
  leegtrekt.
- Deadman: 0 W → hold; heartbeat stopt bij procesdood → watchdog → lokaal.
- Geen snapshot/restore van persistente registers; alleen een audit-snapshot.

## 7. Installatie en eindgebruiker

De plugin moet de volgende tekst in de setupwizard en docs tonen:

> **Bekabelde Modbus-route (aanbevolen):** verwijder de Deye WiFi-dongle en
> sluit een RS485-naar-TCP-gateway aan op de Modbus-poort. De dongle en de
> gateway kunnen anders om dezelfde bus/cloud concurreren.
>
> **Solarman V5-route:** de dongle is dan de transportlaag. Zet de Solarman-
> cloud uit; de logger accepteert meestal maar één master.
>
> **CT:** alleen omzetten naar netmeter als de CT direct na de hoofdzekering op
> L1/L2/L3 zit. Anders blijft de P1 de netmeter.
>
> **Batterijspecs:** capaciteit, max laden/ontladen en SOC-grenzen zijn
> verplicht. Zonder deze gegevens gaat de plugin niet in control.

## 8. Implementatiefasen

### Phase 0 — Protocol- en Remote Mode-probe (go/no-go)

**Doel:** op de echte omvormer bewijzen dat de identiteit leesbaar is,
`Allow_Remote` aanstaat, Remote Mode werkt en de zero-export-limiter werkt.

**Deliverables:**

- `scripts/deye_probe.py`: read-only dump van 0–59, 500–683, 687–709,
  1100–1115, 228, 142, 552; identity-tabel; optionele hold/charge/discharge-
  test met `--confirm`; auto-release; weigert bij SOC buiten 30–70%, off-grid,
  `Allow_Remote` uit of een niet-idle batterij.
- `docs/deye/REMOTE-MODE-PROBE.md`: procedure en acceptatie.

**Stappen:**

1. Lees en decodeer de identiteit; print device type, generatie, rated power,
   MPPT/fases, batterij-ingangen, firmware raw, protocolversie, SN.
2. Lees 228; controleer bits 14–15.
3. Lees 552; controleer bit2.
4. Lees 141/142/145/146 en print de werkmodus.
5. Arm; hold 5 min.
6. Laad 600 W (alleen als de netto grid/export-situatie dit toelaat); meet
   batterijvermogen en netvermogen.
7. Ontlaad 600 W; meet.
8. Watchdog 30 s zonder heartbeat; controleer dat 1100=0 en de batterij
   terugvalt.
9. Release; controleer de lokale modus.

**Acceptatie:** batterijvermogen volgt het setpoint binnen 20% na 10 s;
watchdog grijpt in; release werkt; geen persistente writes; zero-export-limiter
voorkomt netimport tijdens laden.

**Stopcriterium:** geen effect, `Allow_Remote` niet aan te zetten, of 1100
blijft 0 zonder batterijrespons → geen controle in de app; read-only blijven;
Deye-support/firmware.

### Phase 1 — Brede read-only plugin

**Files:**

- `hems/plugins/deye/identity.py` — `DeyeIdentity`, `read_identity`,
  `select_family`, `derive_model_label`.
- `hems/plugins/deye/profiles.py` — family loader, conditionele punten,
  32-bit/16-bit fallback, blokread-builder.
- `hems/plugins/deye/profiles/families/deye_3ph_lv.yaml`
- `hems/plugins/deye/profiles/families/deye_3ph_hv.yaml`
- `hems/plugins/deye/profiles/models/sun_12k_sg05lp3.yaml` (optioneel)
- `hems/plugins/deye/transports.py` — Solarman V5 + Modbus TCP.
- `hems/plugins/deye/adapter.py` — poll, identity, read, diagnostics.
- `hems/plugins/deye/plugin.py` — manifest, preview, default_assets.
- `pyproject.toml` + `uv.lock` — `pysolarmanv5>=3.0`.
- `hems/adapters/base.py` — optionele `read_register_block`.
- `hems/api/app.py` — generieke `options`-passthrough;
  `POST /api/diagnostics/{id}/registers`.
- `web/static/app.js` + `web/index.html` — schema-gestuurde Deye-velden
  (host, transport, poort, logger-serial, CT, batterijspecs).
- `tests/test_plugins.py`, `tests/test_deye_identity.py`,
  `tests/test_deye_profile.py`.
- docs/CHANGELOG/README; `scripts/sync_ha_app_src.sh`.

**Acceptatie:** identiteit en familie kloppen op de echte omvormer; waarden
kloppen met display/P1; geen writes; `read()` gooit nooit een exception;
stale → offline; tests/lint/mypy groen.

### Phase 2 — Kernhygiëne

- `_apply_plan`: alleen commando's voor assets met de juiste capability;
  offline assets overslaan.
- `_optimizer_params`: `battery_enabled` alleen bij `online` + `SET_POWER`;
  `allow_curtailment` alleen bij `CURTAIL`.
- `safety.py`: batterijopdracht alleen bij `SET_POWER` en online.
- `milp.py`: `use_battery` ook op `battery.online`.
- Tests: read-only batterij krijgt geen `SET_POWER`; offline batterij wordt
  niet gepland.

### Phase 3 — Control

- `hems/plugins/deye/control.py` — `DeyeRemoteController` met state machine,
  priority queue, watchdog, clamps, zero-export-laadlimiter,
  effectiviteitsmonitor, audit.
- `adapter.py` — `control_enabled`; `apply()` → controller; `stop()` → release;
  `capabilities()`; diagnostics.
- `plugin.py` — `option_schema` voor batterijspecs, CT, control.
- `web` — control-toggle met waarschuwing; status; testknop (600 W, 30 s,
  auto-release); WiFi-loggerwaarschuwing.
- Tests: mapping, 32-bit, HV-schaal, clamps, volgorde, watchdog, release,
  off-grid, `Allow_Remote`, FC16/FC06, readback 0xFFFF, stale target,
  zero-export-limiter.

**Acceptatie:** Phase 0-tests opnieuw via de app; 24 h stabiel; geen netladen;
geen persistente writes; CT-rol apart gevalideerd.

### Phase 4 — Inbedrijfstelling

- 1 week read-only; 1 dag control dry-run (alleen loggen); hold 1 h; 600 W
  laden/ontladen 15 min; daarna MPC.
- Monitor: SOC, batterijvermogen, netvermogen, temperatuur, warnings.
- Rollback: `control_enabled=false`; release; herstart; eventueel
  Deye-display.
- Verslag in `docs/deye/COMMISSIONING-<datum>.md`.

## 9. Testplan

- **Identity:** synthetische registers voor LV 12K, HV 50K, 1-fase; generatie
  en rated power; onbekende combinatie → generiek familieprofiel.
- **Profile:** conditionele PV3/PV4 en battery2; 32-bit fallback; HV-schaal;
  blokken ≤16 registers; geen overlap.
- **Control:** 1109-formule, SOC-grenzen, `Allow_Remote`, 552 off-grid,
  watchdog, release, FC16/FC06, readback 0xFFFF.
- **Zero export:** laadlimiter verlaagt bij netimport, verhoogt bij export,
  houdt vast bij ≈0.
- **Integratie:** plugin-registry, setup-API, diagnostics-endpoint, read-only
  asset geen commando, offline batterij.
- **Hardware:** Phase 0 en Phase 4.
- **Regressie:** bestaande tests; `ruff`; `mypy`.

## 10. Definition of done

- Read-only: plugin zichtbaar, identiteit/familie correct, waarden kloppen,
  geen writes, tests groen.
- Control: Phase 0/4 geslaagd, `Allow_Remote` aantoonbaar, watchdog
  aantoonbaar, release aantoonbaar, zero-export-limiter aantoonbaar, geen
  persistente writes, 24 h stabiel.
- CT-rol: apart gevalideerd; P1 fallback werkt.
- Docs/CHANGELOG/HA-app-sync.
- Geen Deye-specifieke code in `core/` of `runtime/`, behalve generieke
  capability- en online-checks.

## 11. Planning

- Phase 0: 1–2 dagen.
- Phase 1: 4–6 dagen (familieprofielen, identiteit, 32-bit, UI, tests).
- Phase 2: 1–2 dagen.
- Phase 3: 4–6 dagen.
- Phase 4: 3–5 dagen (kalendertijd).

Totaal ongeveer 3 weken werk, 4–6 weken kalendertijd.

## 12. Risico's en open punten

- `Allow_Remote` (228) staat niet aan → geen controle; gebruiker moet dit in
  het menu aanzetten.
- Remote Mode 1100=1/2/3 is in de officiële doc niet verder uitgelegd; de
  probe moet uitwijzen welke waarde werkt. Standaard 1.
- 32-bit high words (687–699) ontbreken op oudere firmware → fallback int16.
- HV-schaal (10 W/0,1 V) moet op echte HV-hardware worden gevalideerd; wij
  hebben alleen LV.
- 1-fase (0x0300) vereist een apart protocoldocument; familieprofiel is
  voorbereid, maar niet in v1 gevalideerd.
- Zero export + laden: de laadlimiter is een regellus; hij kan oscilleren.
  Daarom 500 W-stappen, 2-poll-hysterese en logging.
- CT niet op de hoofdvoeding → P1 blijven gebruiken.
- Meerdere omvormers → niet in v1.
- Netladen → niet in v1.
- Grid-side/AC-side sturing (1104=0/2) → niet in v1.

## 13. Wat ik van je nodig heb

- Exacte firmwareversie (display/Device Info) en of `Allow_Remote` in het menu
  zichtbaar is.
- Transportkeuze: Solarman V5 (dongle-serial) of Modbus TCP (gateway-IP/poort).
- Batterijspecs: capaciteit, max laden/ontladen, SOC-grenzen, BMS-type.
- Bevestiging dat de CT op de hoofdvoeding zit (of dat P1 de netmeter blijft).
- Bevestiging dat de standaardwerkmodus zero export is en dat de lokale
  fallback (zonder Remote Mode) veilig is.
- Mag ik Phase 0 als script + doc uitwerken?

## Bronnen

- Officiële Deye `MODBUS RTU三相储能通信规约 V105.4` (bijgevoegd).
- [Akkudoktor: Remote Control Mode Deye](https://akkudoktor.net/t/remote-control-mode-von-deye-hybrid-wr-modbusregister-1100ff/38182)
- [OpenEMS: Implementation DEYE Inverter](https://community.openems.io/t/implementation-deye-inverter-approach/2541)
- [Lua-driver deye-svk (Remote Mode-volgorde en valkuilen)](https://raw.githubusercontent.com/srcfl/device-drivers/refs/heads/main/drivers/lua/deye-svk.lua)
- [deye-modbus-ha README (FC16, device type 0x0500)](https://github.com/Developer089/deye-modbus-ha)
- [MarkLabs: Deye Modbus registerlijst](https://marklabs.pl/en/deye-modbus-complete-register-list/)
- [pysolarmanv5 API](https://pysolarmanv5.readthedocs.io/en/stable/api_reference.html)
