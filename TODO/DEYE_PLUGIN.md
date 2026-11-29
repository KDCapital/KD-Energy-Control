# Deye-plugin — openstaande werkzaamheden

Laatst bijgewerkt: 2026-11-29  
Versie: 1.19.3

Dit bestand bevat alles wat nog nodig is om de Deye-plugin productie-klaar te
maken. De plugin is nu bewust **read-only** in normaal gebruik.

## 1. Bevestigd werkende registers

### Uitlezen

| Functie | Register |
|---|---|
| PV1/PV2 | 672 / 673 |
| Netvermogen totaal | 625 |
| Netvermogen L1/L2/L3 | 622 / 623 / 624 |
| Netspanning L1/L2/L3 | 598 / 599 / 600 |
| Loadvermogen totaal | 653 |
| Loadvermogen L1/L2/L3 | 650 / 651 / 652 |
| Loadspanning L1/L2/L3 | 644 / 645 / 646 |
| Batterij-SOC | 588 |
| Batterijvermogen | 590 |
| Batterijspanning/stroom | 587 / 591 |
| Temperatuur | 540 |

### Remote Mode — experimenteel bevestigd

```text
1100 = 1       Remote Mode aan
1101 = 60      watchdog
1104 = 1       battery-side
1105 = 5       Power + SOC
1110           target-SOC (0,1%)
1109           negatief = laden, positief = ontladen
130 = 1        grid charge
172 = 3        grid + PV charge
```

Gemeten met mode 5:

```text
1109 = -25   ≈ 300 W laden
1109 = -50   ≈ 575 W laden
1109 = -83   ≈ 965 W laden
1109 = 0     stopt
```

Negatieve waarden moeten als unsigned two's-complement worden geschreven:
`-25 -> 65511 (0xFFE7)`.

## 2. Bekende blokkades

- De native `1101`-watchdog telt niet betrouwbaar af tijdens actief laden.
- Na verlies van HEMS bleven `1100`, `172`, `130` en `108` actief.
- Daarom is een **externe watchdog** verplicht voordat automatisch schrijven
  wordt ingeschakeld.
- `1104 = 0` (AC-side) en `1111` zijn nog niet betrouwbaar gevalideerd.
- Mode 5 reageert met enkele seconden vertraging.
- Deye kan snelle opeenvolgende writes negeren; houd minimaal 50–200 ms aan.
- TOU heeft geen native watchdog en schrijft naar flash.

## 3. Taken

### A. Configuratie en limieten

- [x] Provider-aansluiting (`config.grid`) gescheiden houden.
- [x] Inverter netingang-zekering/limiet per fase toevoegen.
- [x] Inverter loaduitgang-zekering/limiet per fase toevoegen.
- [x] Wizardvelden en validatie toevoegen.
- [x] Effectieve netlimiet = min(provider, inverter) in veiligheidslaag.
- [x] Planner voorzien van totale inverter netlimiet.
- [ ] Per-fase loaduitgangslimiet handhaven.
- [ ] Loadstroom L1/L2/L3 uit Deye gebruiken in veiligheidslaag.
- [ ] Duidelijk maken dat loadfasen 1/3 per installatie configureerbaar zijn.
- [ ] Fuse-instellingen meenemen in audit/status/UI.

### B. AC-side regeling

- [ ] `1104 = 0` en `1111` valideren met een kleine AC-output-setpoint.
- [ ] Vaststellen: teken, schaal, reactietijd en per-fase gedrag.
- [ ] `1115` max solar controleren.
- [ ] Per-fase AC-output begrenzen op loadzekering.
- [ ] Grid import/export begrenzen op netzekering.
- [ ] Regelaar alleen actief in kostenoptimalisatiemodus.
- [ ] Duidelijke read-only/self-consumption fallback.

### C. Batterijsuppletie en prioriteit

- [ ] Deye `apply()` voor batterijvermogen implementeren.
- [ ] Mode 5 laden/ontladen via productiepad.
- [ ] Battery reserve hard afdwingen.
- [ ] Batterij laten suppleren boven netzekering tot reserve.
- [ ] Daarna pas load shedding toepassen.
- [ ] Prioriteit: batterijreserve > EV > batterij-arbitrage > warmtepomp.
- [ ] Batterij-export alleen in kostenoptimalisatiemodus en tot reserve.
- [ ] Ramp/step-limieten en dode band.
- [ ] Reactievertraging van 3–4 seconden compenseren.

### D. Externe watchdog

- [ ] Apart proces of HA-automatisering ontwerpen.
- [ ] HEMS-heartbeat publiceren.
- [ ] Bij heartbeatverlies schrijven:
  ```text
  108 = 0
  130 = 0
  172 = 0
  1110 = 0
  1109 = 0
  1100 = 0
  ```
- [ ] Readback en alarm bij mislukken.
- [ ] Watchdog onafhankelijk van HEMS laten draaien.
- [ ] Testen met echte HEMS-crash, niet alleen gestopte heartbeat.

### E. TOU

- [ ] Schrijven van `146–177` implementeren.
- [ ] 6 slots: starttijden, power, SOC, charge-enable.
- [ ] Rolling schema iedere 3 uur.
- [ ] Planner laten bepalen hoeveel laadvensters nodig zijn.
- [ ] Flash-slijtage beperken; alleen bij echte wijziging schrijven.
- [ ] Externe fallback bij TOU (geen native watchdog).
- [ ] Gedrag bij gemengde PV/net/laden testen.

### F. Uitbreidingen

- [ ] ERE-register/administratie implementeren.
- [ ] Loadport-omschakeling van hele huis testen.
- [ ] Meerdere Deye-omvormers ondersteunen.
- [ ] Meerdere batterijen/parallelle omvormers.
- [ ] Generator-ondersteuning (nu niet aangesloten).
- [ ] Firmware/model-detectie en compatibiliteitswaarschuwing.
- [ ] Deye-supportantwoord verwerken.

### G. Tests

- [ ] Load L1/L2/L3 tegen display controleren.
- [ ] Per-fase loadlimiet met echte loadbank/loadport testen.
- [ ] AC-side setpoint sweep.
- [ ] Battery supplement bij overschrijding netzekering.
- [ ] Load shedding order.
- [ ] HEMS-crash/watchdog.
- [ ] TOU rolling schedule.
- [ ] Herstart- en configmigratietests.
- [ ] Uitgebreide UI-test van de wizard.

## 4. Openstaande vragen voor Deye-support

Zie de e-mail in de gesprekshistorie. Kernvragen:

- exacte betekenis en geldigheid van `1100–1121`;
- signed encoding van `1109`/`1111`;
- watchdoggedrag tijdens laden;
- wat `1100 = 0` precies reset;
- aanbevolen fail-safe bij communicatieverlies;
- minimum firmware voor Remote Mode;
- write-timing en FC16-eisen;
- RAM/flash en write-endurance.
