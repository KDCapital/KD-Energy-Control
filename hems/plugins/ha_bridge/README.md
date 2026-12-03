# Home Assistant Bridge

Leest bestaande Home Assistant-integraties via de REST- en WebSocket-API en
mapt de entiteiten automatisch. Zo komt bijvoorbeeld de **Weheat**-integratie
binnen zonder dat je entity-ID's hoeft over te typen.

## Setup

1. Maak in Home Assistant een **langlevend toegangstoken** aan
   (Profiel → Beveiliging → Langlevende toegangstokens).
2. **Instellingen → Apparaten & adapters → Apparaat toevoegen**.
3. Kies **Warmtepomp → Home Assistant Bridge**.
4. Vul de HA-URL en het token in. Zonder poort probeert de bridge eerst 8123 en
   daarna poort 80; met `http://…` respecteert hij de standaardpoort van dat
   schema. Draait HA op poort 80, dan is `http://10.0.10.10` dus genoeg.
5. Klik **Integraties ophalen** en kies de integratie, bijvoorbeeld
   **Weheat · Blackbird P60 · 21 entiteiten**.
6. De wizard toont de herkende velden (vermogen, COP, aanvoer, buiten) en slaat
   de koppeling op.

## Hoe de mapping werkt

Home Assistant levert per entiteit een stabiele `translation_key`
(`power_input`, `cop`, `water_outlet_temperature`, ...). De bridge matcht daarop
en pas daarna op entity-ID of naam. Een entiteit hernoemen in HA breekt de
koppeling dus niet.

Herkende velden: vermogen in/uit, COP, water in/uit, huis-in, buiten, kamer en
setpoints, tapwater boven/onder/setpoint, compressor-RPM en -percentage,
CV- en tapwaterflow, bedrijfsstatus en de energietotalen. Ontbrekende velden
verdwijnen uit het paneel; ze worden niet als nul getoond.

## Pollen

De bridge haalt bij veel entiteiten alle staten in één `GET /api/states` op.
Standaard bepaalt de runtime de cadans (`min_interval_s` 2 s); met
`poll_interval_s > 0` komt er een eigen achtergrondpoll. Voor een
warmtepomp is 15–30 s prima.

## Beperkingen

- Alleen-lezen: de Weheat-integratie in HA stuurt niet, dus het asset krijgt
  geen schrijfcapabilities. De optimizer plant de pomp niet; het verbruik telt
  wel mee in de baseload-forecast en het grootboek.
- De bridge leest wat HA toont. Ontbreekt een entiteit in HA, dan ontbreekt zij
  ook hier.
- Het HA-token staat in `config.json` (zoals bij de bestaande HA-bridge) en
  wordt in diagnostiek geredigeerd. Gebruik een token met beperkte rechten.
