# Deye Remote Mode-probe (Phase 0)

Deze procedure bewijst op de echte omvormer of Remote Mode werkt, vóór je
`control_enabled` in de app aanzet. Het probe-script gebruikt dezelfde
transport-, profiel- en controllerlaag als de plugin, maar schrijft alleen na
`--confirm`.

## Voorwaarden

- Batterij-SOC tussen 15% en 85%, batterij bij voorkeur idle.
- Omvormer aan het net; niet in off-grid/eilandbedrijf.
- `Allow_Remote` staat aan (register 228, bits 14-15 = `11`). Zet dit in het
  omvormermenu; de plugin doet dat niet automatisch. Is 228 niet leesbaar, dan
  probeert de plugin Remote Mode alsnog; controleer in dat geval extra goed of
  1100 actief wordt en of de batterij het setpoint volgt.
- Eén Modbus-master. Zet de Solarman-cloud uit of gebruik een aparte
  RS485-gateway. Bij de bekabelde Modbus TCP-route de WiFi-dongle verwijderen.
- Geen EV die tegelijk laadt, geen grote lastwisselingen.
- Je kunt de omvormer ter plaatse uitschakelen of via het display terugzetten.

## 1. Read-only dump

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --dump
```

Of via Solarman V5:

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 \
  --transport solarman_v5 --logger-serial 1234567890 --dump
```

Controleer:

- device type (`0x0500` = 3-fase LV, `0x0600/0601` = 3-fase HV). Leest de
  gateway `0x0005`, dan byte-swapt hij; de plugin detecteert en corrigeert dat
  automatisch. Controleer in dat geval ook of de waarden kloppen; zo niet, zet
  byte/word swap in de gateway uit;
- rated power, MPPT/fases en batterij-ingangen;
- `allow_remote` en `grid_relay` (bit 2);
- PV-, net- en batterijwaarden tegen het display;
- remote-registers 1100-1110.

**Stop** als de waarden niet kloppen of `allow_remote` niet `11` is.

## Allow_Remote aanzetten (alleen als 228 leesbaar is)

`1100` is de Remote-Mode-activatie; `228` bits 14-15 is de aparte
`Allow_Remote`-toestemming. Staat 228 leesbaar op `10`, dan kun je hem met
deze eenmalige, persistente write op `11` zetten:

```bash
.venv/bin/python scripts/deye_probe.py --host 10.10.200 --confirm --set-allow-remote
```

Het script leest 228, behoudt de lagere bits, schrijft
`(oud & 0x3FFF) | 0xC000` en leest terug. Als 228 niet leesbaar is, schrijft
het script **niet** blind. Gebruik dan `--force` voor een test, of zet
`Allow_Remote` in het omvormermenu.

## 2. Hold

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --confirm --hold
```

Verwacht: batterijvermogen ≈ 0 W, huisverbruik gaat gewoon door, PV blijft
vrij. Na afloop schrijft het script 1109=0 en 1100=0.

## 3. Laden (voorzichtig)

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --confirm --charge-w 300
```

Verwacht: batterij laadt met ongeveer 300 W (EMS-teken positief). De plugin
begint bewust met een kleine laadstap en regelt daarna bij op basis van het
netvermogen. Controleer dat de netimport niet oploopt.

## 4. Ontladen

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --confirm --discharge-w 300
```

Verwacht: batterij ontlaadt met ongeveer 300 W; de netafname daalt of de
teruglevering stijgt, afhankelijk van de lokale werkmodus.

## 5. Watchdog

```bash
.venv/bin/python scripts/deye_probe.py --host 192.168.1.50 --confirm --watchdog --watchdog-s 20
```

Het script activeert Remote Mode, stopt daarna de heartbeat en wacht. Na de
watchdogperiode moet register 1100 `0` zijn en de omvormer terugvallen op zijn
lokale regeling. Dit is de belangrijkste veiligheidstest.

## 6. Cyclustest: laden en ontladen

De snelste complete test:

```bash
.venv/bin/python scripts/deye_probe.py --host 10.10.200 --confirm --cycle \
  --test-power-w 300 --cycle-duration 20
```

Het script doet achtereenvolgens hold, laden, hold, ontladen en hold. Het
rapporteert per stap het gevraagde en gemeten batterijvermogen. Een slag is
geslaagd als laden > +50 W en ontladen < −50 W meet.

Werkt 1100 wel maar staat 228 op `10`, dan kun je de test zonder de
persistente 228-write doen:

```bash
.venv/bin/python scripts/deye_probe.py --host 10.10.200 --confirm --force --cycle
```

`--force` negeert alleen de 228-controle voor deze test; het is geen
productie-instelling. Gebruik het alleen als Remote Mode eerder werkte.

## Resultaat vastleggen

Noteer per test:

- datum/tijd, firmwareversie en device type;
- SOC, batterijvermogen, netvermogen vóór en na;
- registerwaarden 1100/1101/1104/1105/1109/1110;
- pass/fail en eventuele afwijkingen.

Bewaar het resultaat in `docs/deye/COMMISSIONING-<datum>.md`. Pas daarna mag
`control_enabled` in de app aan.
