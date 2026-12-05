# Plan: Marstek-accu's in KD Energy Control

**Status:** plugin geïmplementeerd en getest met gesimuleerde Open API/Modbus;
hardwarevalidatie op een echte Venus E 3.0 en de uitbreiding naar alle
Marstek-modellen staan nog open.

**Doel:** alle Marstek Venus-accu's lokaal aansturen, met de Venus E 3.0 als
referentiemodel, meerdere units tegelijk en een expliciete fase per unit voor
de bewaking van de netaansluiting.

## 1. Wat er nu is gebouwd

### Plugin

```
hems/plugins/marstek/
├── plugin.py      manifest, discovery, preview, configure_config
├── adapter.py     levenscyclus, poll, health, diagnostics, apply
├── openapi.py     Open API (UDP) + discovery
├── modbus.py      Modbus TCP/RTU + registerprofielen
├── control.py     SET_POWER → Passive/forced, lease, release, mode-watch
├── models.py      modeldetectie en statusnormalisatie
├── profiles.py    Gen2/Gen3-registerkaarten
└── README.md
```

- **Open API (UDP, primair):** `ES.GetStatus`, `ES.GetMode`, `Bat.GetStatus`,
  `Sys.GetInfo`, `ES.SetMode` met signed power en `cd_time`.
- **Modbus TCP/RTU (secundair):** Gen2- en Gen3-profielen, forceregisters
  42000/42010/42020/42021, release en werkmodusherstel.
- **Besturing:** `SET_POWER` > 0 laden, < 0 ontladen, 0/self_consumption
  release. Lease op het apparaat (Open API) of in de adapter (Modbus).
- **Veiligheid:** write guard, SOC-grenzen, vermogensplafonds, mode-drift,
  drie fouten → `DEGRADED`, nooit persistente instellingen schrijven.
- **Netaansluiting:** `hems` (standaard), `marstek_ct` (alleen lezen/terugval)
  en `hybrid` (experimenteel).
- **Meerdere units:** één adapter per unit; de kern bundelt ze tot één
  batterijgroep.
- **Fase:** `AssetConfig.phase` (L1/L2/L3), fase in de wizard en in
  `AssetState`.

### Kern

- `BatteryConfig.asset_ids`, `grid_control`, `on_control_loss`.
- `BatteryState`-aggregatie over meerdere units (capaciteit, gewogen SOC,
  somvermogen, online-status).
- `BatteryGroupController` verdeelt een geaggregeerd setpoint over de units op
  basis van SOC-ruimte, vermogen en faseplafond.
- De veiligheidslus is fasebewust: bij een overbelaste fase worden alleen de
  units op die fase aangesproken; de correctie rekent met 230 V per
  enkelfase-unit.
- Zero-export regelt standaard op het totale netvermogen; per-fase zero-export
  is een opt-in (`battery.zero_export_per_phase`) en niet nodig zolang tussen
  fasen gesaldeerd mag worden.
- Dead-man stuurt alle units in de groep naar 0 W.

### Tests

- `tests/test_marstek.py`: modeldetectie, Open API-parsing, UDP-protocol,
  discovery, controller/lease/release, adapter read/apply, read-only,
  batterijgroep, faseverdeling, fase-DLB, `marstek_ct`.
- `tests/test_api.py`: Marstek zichtbaar in de setupwizard.
- Bestaande suite blijft groen.

## 2. Wat nog moet gebeuren om het op echte hardware werkend te maken

### 2.1 Hardwarevalidatie Venus E 3.0 (eerst)

Nodig: Venus E 3.0 op LAN, firmware ≥ 150, Open API aan, vast IP.

Te verifiëren:

1. **Open API discovery en status:** `Marstek.GetDevice`, `ES.GetStatus`,
   `ES.GetMode`, `Bat.GetStatus`, `Sys.GetInfo`; kloppen SOC, teken van
   `bat_power`, capaciteit en temperatuur?
2. **Passive-besturing:** `ES.SetMode` met positief en negatief vermogen;
   volgt de accu het setpoint binnen ~30 s?
3. **Lease:** wat gebeurt er na afloop van `cd_time`? Gaat de accu terug naar
   Auto, blijft hij passief op 0 W, of blijft het laatste setpoint staan?
   Dit bepaalt de veilige `on_control_loss`-stand.
4. **SOC-grenzen:** stopt de accu zelf bij 100% / de ingestelde DOD, of moet
   de HEMS dat bewaken?
5. **800/2500-selector:** welke waarde staat in de app, wat meldt
   `Sys.GetInfo.max_charge_power`, en wordt een setpoint boven de selector
   afgekapt?
6. **Modbus TCP:** één verbinding, 150 ms, Gen3-registers (30000/34002/33000);
   reageert de unit op 42000=0x55AA, 42010, 42020/42021? Wat gebeurt er bij
   release (42000=0x55BB) en bij een crash tijdens forced mode?
7. **Netwerk:** werkt UDP-broadcast vanuit de Docker-container/HA-App, of is
   handmatig IP of host-network nodig?

Leg de uitkomsten vast in `docs/MARSTEK-PROBE.md` en werk zo nodig de
standaardwaarden in `models.py`/`control.py` bij.

### 2.2 Meerdere units en drie fasen

- Twee of drie Venus E 3.0's op L1/L2/L3 (of twee op één fase) aansluiten.
- Controleer dat de batterijgroep de capaciteit en het vermogen sommeert.
- Test de DLB: belast één fase boven de zekering en controleer dat alleen de
  unit op die fase reageert.
- Test de zekeringbewaking per fase: belast één fase boven de grens en
  controleer dat alleen de units op die fase ingrijpen. Test optioneel
  `zero_export_per_phase` als je die bewust aanzet.
- Test één offline unit: de groep moet met de resterende units doorwerken.
- Voer de **fase-check** uit: laad 500 W en kijk welke fasecurrent stijgt;
  verwissel zo nodig L1/L2/L3 in de configuratie.

### 2.3 Modellen

De plugin heeft profielen/defaults voor de hele Venus-familie, maar alleen de
Venus E 3.0 (Gen3) en Venus E (Gen2) zijn registermatig uitgewerkt. Nog te
doen:

- **Venus E 4.0:** nieuw; controleer of de Gen3-registers en de Open API
  hetzelfde zijn.
- **Venus A / D:** DC-PV-inputs; aparte registerprofielen en optionele
  PV-telemetrie.
- **Venus C / E Mini / E Pro / E Max:** modeldetectie, capaciteit en
  vermogensgrenzen op echte hardware bevestigen.
- **Venus G / Mars I Plus:** installateursmodellen met waarschijnlijk een ander
  protocol; buiten de huidige scope.
- **Jupiter C Plus:** apart Modbus-profiel (zie evcc).

### 2.4 Productie- en UI-afwerking

- Docker/HA-App: UDP-poort 30000 en broadcast documenteren; eventueel
  `host_network` of handmatig IP als standaardadvies.
- Wizard: faseveld, batterijspecificaties en netregeling zijn toegevoegd;
  controleer de flow in de browser en voeg een fase-check-knop toe aan de
  diagnostiek.
- Voeg een `marstek`-sectie toe aan `docs/CONFIGURATION.md` met een
  voorbeeldconfiguratie.
- Release: versie, `CHANGELOG.md`, `README.md` en `docs/PLUGINS.md` bijwerken.

### 2.5 Optionele vervolgstappen

- **Per-fase planning:** de planner is nu geaggregeerd; een MILP met
  fasevariabelen en per-fase basislastvoorspelling is een grotere stap.
- **CT-vergelijking:** toon de Marstek-CT naast de P1 in de diagnostiek en waarschuw
  bij structurele afwijkingen (fase-/bekabelingsfout).
- **Automatische fase-detectie:** laad kort en detecteer de stijgende fase.
- **Venus A/D PV-telemetrie** als apart PV-asset.
- **UDP-push/streaming** als de firmware dat ondersteunt; nu is polling
  voldoende.

## 3. Risico's

| Risico | Beheersing |
|---|---|
| Passive-semantiek/firmware wijkt af | hardwareprobe; Modbus-fallback; documenteren |
| Lease verloopt anders dan verwacht | `on_control_loss` en release expliciet testen |
| Modbus forced mode blijft hangen na crash | adapter-lease, doel-SOC, expliciete opt-in |
| 800/2500-selector | grens lezen en setpoint cappen |
| CT-loop onbetrouwbaar | HEMS-P1 is standaard; CT alleen optioneel |
| Fase verkeerd geconfigureerd | fase-check en duidelijke wizard |
| UDP-broadcast in Docker | handmatig IP of host-network |
| Regressie in single-battery pad | bestaande tests blijven groen; groep van 1 valt terug op de oude route |

## 4. Acceptatiecriteria

- Eén Venus E 3.0: SOC/vermogen/energie/temperatuur kloppen; setpoint volgt
  binnen 30 s; release komt veilig terug.
- Twee/drie units: groepscapaciteit en -vermogen kloppen; DLB grijpt alleen op
  de juiste fase in; één offline unit stopt de groep niet.
- `grid_control=hems`: HEMS-P1 regelt zero-export; Marstek-CT is uit.
- `grid_control=marstek_ct`: HEMS stuurt geen setpoints; accu blijft in Auto.
- Herstart van de HEMS: geen blijvend gevaarlijk setpoint.
- Modbus en Open API geven dezelfde status en hetzelfde setpointgedrag.
