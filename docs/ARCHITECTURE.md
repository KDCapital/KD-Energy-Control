# Architectuur

KD Energy Control is één gecontaineriseerde service met vier strikt gescheiden lagen.
De scheiding is niet cosmetisch: de veiligheidsregeling moet blijven werken als de
optimizer vastloopt, en de tariefmotor moet los testbaar blijven van netwerk en hardware.

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ 1. Edge control (adapters + runtime)                                         │
│    DSMR P1 · OCPP 1.6J · Modbus TCP · HA REST · SG-Ready · HomeWizard         │
│    veiligheidslus 1 s  ·  MPC-lus 5–15 min  ·  dead-man  ·  write-throttling  │
├──────────────────────────────────────────────────────────────────────────────┤
│ 2. Optimalisatie (core/optimizer)                                            │
│    MILP-formulering in CVXPY · HiGHS · Strategy Pattern · heuristische fallback│
├──────────────────────────────────────────────────────────────────────────────┤
│ 3. Boekhouding (core/ledger + storage)                                       │
│    kwartiergrootboek · herkomstallocatie · kosten · EV/MID · ERE · export     │
├──────────────────────────────────────────────────────────────────────────────┤
│ 4. Interface (api + web)                                                     │
│    FastAPI REST/WS · Nederlandstalige SPA · Ingress · HA App-verpakking       │
└──────────────────────────────────────────────────────────────────────────────┘
```

## Datastroom per kwartier

1. **Adapters** lezen meter, PV, batterij, EV en warmtepomp. Ze normaliseren alles naar
   UTC, watt en kWh en rapporteren capabilities en health.
2. De **veiligheidslus** leest elke seconde de P1-fasestromen. Bij overschrijding van de
   hoofdzekering verlaagt zij de EV-laadstroom, schakelt niet-kritieke lasten uit en
   gebruikt als laatste redmiddel de batterij. Zij wacht nooit op de solver.
3. De **MPC-lus** verse prijzen en voorspellingen, bouwt `OptimizationInput` en lost het
   MILP op in een thread. Alleen de eerste tijdstap wordt geschreven; de rest is plan.
4. De **grootboeklus** sluit afgeronde kwartieren, integreert vermogens naar energie,
   alloceert naar net/zon/batterij en schrijft kosten, EV-sessies en laadvergoedingscredits.
5. De **watchdog** controleert of de veiligheidslus recent heeft gedraaid. Zo niet, dan
   gaan OCPP, batterij en SG-Ready naar veilige standen.

## UTC-first tijd

Alle interne tijdstempels zijn timezone-aware UTC. Lokale tijd bestaat alleen aan de
randen:

* het inlezen van een lokale kalenderdag of contracttarief,
* het tonen van grafieken,
* het bepalen van de volgende vertrektijd.

Een lokale etmaal heeft daardoor 92 kwartieren (laatste zondag maart), 96 (normaal) of
100 (laatste zondag oktober). De prijsmotor en optimizer werken op een UTC-rooster en
hebben daarvoor geen speciale DST-takken nodig.

## Tariefmotor

De motor normaliseert elke marktprijs naar **exclusief btw en exclusief Nederlandse
heffingen**. Daarna:

```
dynamic_import = (market + supplier_markup + purchase_fee + energy_tax_excl) * (1 + vat)
dynamic_export = market + export_fee - teruglever_kosten
fixed_import   = geconfigureerd all-in tarief
fixed_export   = max(fixed_export, minimum_pct * kale_leveringsprijs) - teruglever_kosten
```

Tijdens de salderingsperiode (tot 1 januari 2027 00:00 lokaal) is de verkoopwaarde voor
vaste contracten gelijk aan de inkoopwaarde. Voor dynamische contracten gebeurt dat
alleen als `saldering_applies_dynamic` aan staat; de jaarlijkse netting wordt dan per
kwartier benaderd. Daarna geldt de terugleververgoeding. De wettelijke minimumondergrens van 50% van het kale
leveringstarief is configureerbaar (`enforce_export_minimum`).

Uurcontracten worden ondersteund door per lokaal klokuur de vier kwartierprijzen te
middelen; de rest van de keten blijft op 15 minuten werken. Zo blijven 96 tijdstippen
en dezelfde optimizer bruikbaar.

Belastingtabellen staan in `hems/config.py` (`TAX_TABLES`) en capaciteitstarieven in
`CAPACITY_TARIFFS`. De jaarkeuze gebeurt per lokaal tijdstip, tenzij `tax_year` is gezet.

## MPC en MILP

Per cyclus wordt één lineair MILP opgelost. De doelfunctie:

```
min  Σ_t Δt · ( import_t · c_in,t
                − export_t · c_out,t
                + degradatie · ontladen_t
                + piekboete · piek
                + boetes voor zachte comfort-/EV-tekorten )
```

Belangrijkste variabelen en randvoorwaarden:

* `import`, `export`, `battery_charge`, `battery_discharge`, `ev_power`, `hp_power`,
  `curtail`, `peak` ≥ 0, plus binaire `ev_on`, `hp_on`, `battery_charging_mode` en
  `grid_importing`;
* vermogensbalans: `import − export + (pv − curtail) + ontladen = baseload + ev + hp + laden`;
* geen gelijktijdige import en export;
* accu-SoC tussen grenzen, eind-SoC ≥ reserve, degradatiekosten, netladen alleen met
  fiscale bevestiging;
* EV: 0 of minimaal 6 A × fase × 230 V, maximumstroom, doel-SoC vóór vertrek;
* warmtepomp: min/max vermogen, minimale aan/uit-tijden, RC-temperatuurband;
* net: netto import onder de hoofdzekering minus veiligheidsmarge;
* curtailment alleen tot de PV-productie.

HiGHS via CVXPY ondersteunt geen gemengd-integer kwadratische doelfunctie. Alle hulpvariabelen
en boetes zijn daarom lineair. De solver krijgt een tijdslimiet en MIP-gap; bij falen,
infeasibility of time-out schakelt de engine naar een deterministische heuristiek. Die
levert altijd een veilig plan en markeert `solver = "heuristic-fallback"`.

### Strategieën

| Strategie | Aanpassing |
|---|---|
| `cost_minimization` | Ongewijzigde netto kosten. |
| `max_self_consumption` | Export wordt extra ontmoedigd; eigen verbruik krijgt een voorkeurswaarde. |
| `peak_guard` | Piekvariabele met harde zekeringgrens en zware boete. |
| `comfort` | EV-doel en temperatuurband worden hard; economie is ondergeschikt. |

De strategie verandert uitsluitend coëfficiënten en hard/zacht-randvoorwaarden; er is één
MILP-kern.

## Veiligheid en besturing

De veiligheidslus draait elke seconde en gebruikt uitsluitend de actuele P1-meting en het
laatste plan:

1. hoogste fasecurrent > hoofdzekering − marge → EV-stroom verlagen of pauzeren;
2. nog te hoog → slimme stekkers/warmtepomp uitschakelen;
3. nog te hoog → batterij laten ontladen (binnen reserve-SoC);
4. anders geleidelijk herstellen richting het kwartierplan.

Bij meerdere batterijen is de stap 3 fasebewust: de lus kiest alleen de units op de
overbelaste fase, rekent met 230 V per enkelfase-unit en laat units op andere fasen
ongemoeid. De planner ziet één geaggregeerde batterij (`BatteryState`); een aparte
setpointverdeler splitst het plan over de units op basis van SOC-ruimte, maximaal
vermogen en het faseplafond.

`CommandGate` voorkomt onnodige schrijfacties: alleen bij gewijzigde waarde, buiten een
dode band, met een minimuminterval en een maximum per uur. Dit beschermt EEPROM/flash van
omvormers en batterijen. Veiligheidscommando's kunnen de gate met `force` passeren.

De dead-man's switch controleert of de veiligheidslus recent heeft gedraaid. Bij uitval:
OCPP-laadstroom naar 0 A, batterij passief, SG-Ready stand 2 (Normaal).
Daarnaast heeft de laadpaal zelf een lokaal veilig terugvalprofiel.

## Grootboek en allocatie

Per afgesloten kwartier worden opgeslagen:

* werkelijke netafname/-levering (cumulatieve meterstanden of vermogensintegratie),
* PV-productie, batterij laden/ontladen, EV- en warmtepompenergie,
* baseload,
* inkoop- en verkoopprijs,
* per-apparaatallocatie naar herkomst.

De allocatie is proportioneel of op prioriteitsreeks. Zon wordt eerst aan actieve lasten
toegewezen, daarna batterijontlading, daarna net. De som van alle toegerekende kWh sluit
aan op het gemeten verbruik. Batterijladen en export zijn systeemstromen en geen
apparaatlast; batterijverliezen en niet-toegerekende laadkosten staan als reconciliatie in
het intervaldetail.

Kosten per apparaat zijn een transparante toerekening, geen vervanging van de
meterrekening. Het dashboard toont beide naast elkaar.

## EV, MID, laadvergoeding en ERE

OCPP `StartTransaction`/`MeterValues`/`StopTransaction` worden omgezet naar
`EvSession`-events. Het grootboek bewaart:

* sessie-ID, tag, voertuig, start/eind,
* begin- en eindstand van de MID-meter (Wh → kWh),
* alle MeterValues,
* de energiekosten naar herkomst,
* vaste kosten naar rato,
* de laadvergoeding als apart veld.

De integrale kostprijs is de som van variabele kosten, energiebelasting/btw voor zover
van toepassing en het vaste-kostenaandeel. De laadvergoeding verlaagt die kostprijs bij
integrale vergoeding, maar niet bij een marktconforme doorleveringsafspraak. Zonder
MID-meter wordt bij `compensation.require_mid_meter` geen laadvergoeding toegekend.

De ERE-koppeling met Joulo staat hier los van: die leest alleen de ERE-positie,
openstaande verkopen en marktprijs en boekt niets automatisch.

## Adaptercontract

Elke adapter implementeert:

```python
async def start() -> None
async def stop() -> None
async def read() -> AdapterSnapshot        # nooit exceptions
async def apply(command) -> CommandResult  # nooit exceptions
def health() -> DeviceHealth
def drain_events() -> list[AdapterEvent]
def capabilities(asset_id) -> set[Capability]
```

`read()` en `apply()` mogen nooit een exception naar de runtime laten ontsnappen. Een
kapotte kabel of een offline laadpaal wordt een warning en een `ok=False`-resultaat.
Events zijn de enige weg waarlangs OCPP-sessies het grootboek bereiken.

## Packaging

Dezelfde image draait zelfstandig en als HA App:

* `Dockerfile` — multi-stage, non-root, healthcheck, `/data`-volume.
* `docker-compose.yml` — lokale installatie met OCPP-poort.
* `ha-app/config.yaml` — App-manifest met Ingress, opties en schema (zonder image).
* `ha-app/Dockerfile` — bouwt de App lokaal uit `ha-app/src`.
* `ha-app/src/` — versiegebonden kopie van `hems/`, `web/`, `pyproject.toml` en
  `uv.lock`, zodat de App-repository self-contained is.
* `scripts/sync_ha_app_src.sh` — houdt die kopie gelijk aan de rootbron.
* `scripts/stage_ha_app.sh` — kopieert de complete App naar `/addons` of `dist/`.

De App draait niet privileged en gebruikt geen host-netwerk. P1-over-IP, OCPP en Modbus
verlopen via gewone TCP-poorten; USB-serieel vereist in HA OS een expliciete device-mapping
(buiten deze standaardconfiguratie).
