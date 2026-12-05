# REST- en WebSocket-API

Basispad: `/api` (relatief gebruiken onder Home Assistant Ingress). Alle antwoorden zijn
JSON, behalve de CSV/PDF-exports. Tijdstempels zijn UTC in ISO-8601 met `Z`.

## Authenticatie

Zonder `HEMS_AUTH_TOKEN` is de API open. Met een token:

* lezen (`GET`/`HEAD`) is voor iedereen toegankelijk;
* schrijven vereist een beheerderslogin via `Authorization: Bearer <token>`,
  `X-HEMS-Token: <token>` of de cookie na `POST /api/auth/login`;
* schrijfacties zonder beheerdersrol geven `403`.

Binnen Home Assistant Ingress vertrouwt de app de Supervisor-headers
(`X-Ingress-Path`/`X-Hass-Source`) wanneer `HEMS_TRUST_INGRESS=true` (standaard).
Publiceer de webinterface niet rechtstreeks op internet zonder token en firewall.

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/auth/status` | Of auth nodig is en of de request geautoriseerd is. |
| POST | `/api/auth/login` | Body `{"token": "..."}`; zet HttpOnly-cookie. |
| POST | `/api/auth/logout` | Verwijdert de cookie. |

## Status en configuratie

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/health` | Health, versie, uptime, database, adapters, auth-required. Publiek. |
| GET | `/api/status` | Volledige `RuntimeStatus`: huis, optimizer, safety, watchdog, `battery_target`, warnings. |
| GET | `/api/config` | `{config, restart_required, mode}`. |
| PUT | `/api/config` | Volledige `HemsConfig`; valideert en slaat op. |
| GET | `/api/meta` | Strategieën, belastingtabellen, netbeheerders, versie. |
| PUT | `/api/strategy` | Body `{"strategy": "..."}`; past alleen de strategie aan. |
| PUT | `/api/ev/mode` | Body `{"mode": "off"\|"pv"\|"min_pv"\|"fast"\|"smart"}`; past de laadmodus live toe. |

Adapter- en assetwijzigingen worden **live toegepast**: oude adapters worden gestopt,
nieuwe gestart en de huistoestand wordt opnieuw gelezen. `restart_required` is
daarom normaal `false`; alleen bij een mislukte herlaadactie verschijnt een
waarschuwing in de status.

## Prijzen, voorspelling en plan

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/prices?hours=48` | Prijsreeks, huidige prijs, aantal negatieve kwartieren. |
| GET | `/api/forecast` | PV-, baseload- en temperatuurvoorspelling (indien beschikbaar). |
| GET | `/api/plan` | Laatste plan en optimizerstatus. |
| GET | `/api/plan/history?limit=20` | Planmetadata. |
| POST | `/api/plan/run` | Voert direct een MPC-cyclus uit. |

## Device-setup

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/setup/categories` | Apparaattypen voor de wizard. |
| GET | `/api/setup/plugins?category=...` | Beschikbare merken/plugins voor een type. |
| GET | `/api/setup/plugins/{id}/models` | Modelprofielen en transporten. |
| POST | `/api/setup/preview` | Lees een apparaat eenmalig uit zonder op te slaan. |
| POST | `/api/setup/complete` | Voeg een apparaat toe; adapters worden live geladen. |
| PUT | `/api/setup/devices/{adapter_id}` | Bewerk een bestaande adapter, inclusief host/CT/token. |

## Diagnostiek

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/diagnostics` | Veilige technische momentopname van alle actieve adapters. |
| GET | `/api/diagnostics/{adapter_id}` | Ruwe registers/payload en gedecodeerde waarden per adapter. Tokens worden geredigeerd. |
| POST | `/api/diagnostics/{adapter_id}/registers` | Lees een registerblok (max. 125 registers) bij adapters die dit ondersteunen. Alleen lezen. |
| POST | `/api/diagnostics/{adapter_id}/deye-test` | Deye: `allow_remote`, `hold`, `charge`, `discharge` of `cycle`. Alleen met `confirm: true`. |

## Plugins en discovery

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/plugins` | Beschikbare device-plugins met manifest, capabilities en actieve status. |
| GET | `/api/discovery` | Laatste achtergronddetectie (`devices`, `scanned_at`, `error`). |
| POST | `/api/discovery/scan` | Body optioneel `{"subnet":"192.168.1.0/24"}`; mDNS + subnet-scan. |
| POST | `/api/discovery/pair` | Body `{"plugin_id","host","port","serial"}`; HomeWizard v2 koppelen. |
| POST | `/api/discovery/add` | Bevestig een gevonden apparaat; maakt adapter + asset en vraagt om herstart. |

Discovery voegt nooit automatisch een veiligheidskritieke meter toe. De UI toont
het resultaat en de gebruiker bevestigt met **Voeg toe als slimme meter**.

## Apparaten

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/devices` | Assets, laatste toestand, adapterhealth, schrijfbaarheid. |
| POST | `/api/devices/{asset_id}/command` | Handmatig commando. |

Commandobody:

```json
{
  "action": "set_current",
  "value": 10.0,
  "reason": "Handmatige test",
  "force": true
}
```

Toegestane acties: `set_power`, `set_current`, `set_on_off`, `set_charging_profile`,
`set_soc_target`, `set_phase_mode`, `curtail`, `sg_ready`, `noop`. De adapter bepaalt of
de actie fysiek wordt toegepast.

## Warmtepomp

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/heatpump` | Actuele warmtepomp, dag- en seizoenscijfers en een 24-uursreeks. |

Het antwoord bevat `asset`, `state`, `extra` (het gedeelde
warmtepomp-vocabulaire), `health`, `read_only`, `today` (kWh, warmte, kosten en
dag-COP uit het grootboek), `season` (levenslange totalen), `series` (tijd,
vermogen en COP, gedownsampled naar maximaal 480 punten) en `warnings`. Zonder
warmtepomp-asset is `asset` `null` en zijn de reeksen leeg.

## Grootboek en kosten

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/ledger/summary?period=today` | `CostSummary` met per-apparaatallocatie en capaciteitstarief. |
| GET | `/api/ledger/intervals?start=...&end=...` | Energie-intervallen en allocaties. |
| GET | `/api/ledger/daily?days=30` | Dagreeksen voor grafieken. |
| GET | `/api/ledger/overview?start=&end=&group=day` | KPI's, reeksen, apparaatverdeling, inzichten en vergelijking voor de Kosten-tab. |
| GET | `/api/ledger/day?day=2026-12-04` | Dagdetail met duurste kwartieren en toerekening. |
| GET | `/api/commands?limit=30` | Recente besturingscommando's met resultaat. |

Periodeformaten: `today`, `yesterday`, `week`, `month`, `30d`, `YYYY-MM`,
`YYYY-MM-DD` of `YYYY-MM-DD..YYYY-MM-DD`.

## EV en declaratie

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/vehicles` | Auto-profielen en actieve auto. |
| GET | `/api/vehicles/ha-entities` | Beschikbare HA-entiteiten voor SoC/range/target/plug. |
| PUT | `/api/vehicles` | Body `{vehicles: [...], active_vehicle: "..."}`; vervangt de profielen. |
| PUT | `/api/ev/vehicle` | Body `{"vehicle_id": "..."}`; kiest de actieve auto. |
| GET | `/api/ev/sessions?limit=50` | Recente laadsessies. |
| GET | `/api/ev/sessions/{id}` | Sessie plus alle MeterValues. |
| POST | `/api/ev/sessions/{id}/finalize` | Herberekent kostprijs en laadvergoeding. |
| GET | `/api/ev/declaration?period=YYYY-MM&employee=...&vehicle=...` | Declaratiemodel. |
| GET | `/api/ev/declaration.csv?...` | CSV met UTF-8 BOM, puntkomma en Nederlandse decimalen. |
| GET | `/api/ev/declaration.pdf?...` | PDF-overzicht. |

Extra queryparameters: `apply_compensation=true|false`, `market_doorlevering=true|false`.

De PDF/CSV bevatten de integrale kostprijs, de laadvergoeding als apart veld en een toelichting op de
fiscale kaders. Zij zijn administratieve ondersteuning, geen fiscaal advies.

## Laadvergoeding

| Methode | Pad | Omschrijving |
|---|---|---|
| POST | `/api/compensation/preview` | Bereken de actuele laadvergoeding per kWh voor het opgegeven model en marktprijsinterval. |

Deze berekening staat los van de ERE-koppeling met Joulo.

## Benchmark en veiligheid

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/backtest?days=7` | Perfect-optimization benchmark op historische data. |
| POST | `/api/safety/safe` | Zet alle schrijfbare assets in veilige standen. |

## ERE / Joulo

| Methode | Pad | Omschrijving |
|---|---|---|
| GET | `/api/ere` | Joulo ERE-position en laatst bekende marktprijs. Token wordt nooit teruggegeven. |
| POST | `/api/ere/refresh` | Forceer een nieuwe Joulo-opvraag. |
| GET | `/api/ere/price` | Publieke wekelijkse ERE-marktprijs. |

De persoonlijke Joulo-token wordt in de configuratie opgeslagen maar door
`GET /api/config` geredigeerd als `ere.api_token = ""` met
`ere.api_token_set`. Een lege token bij opslaan behoudt de bestaande token.

## WebSocket

`WS /ws/status` stuurt elke 2 seconden de volledige `RuntimeStatus`. Authenticatie via
cookie, `?token=...` of Ingress-headers. De webinterface gebruikt vooralsnog polling;
de WebSocket is beschikbaar voor eigen integraties.

## Foutcodes

| Code | Betekenis |
|---|---|
| 400 | Ongeldige periode of parameter. |
| 401 | Authenticatie vereist of onjuist. |
| 404 | Onbekend apparaat of sessie. |
| 422 | Pydantic-validatiefout op de configuratie. |
| 500 | Interne fout (bijvoorbeeld database niet schrijfbaar). |

## Voorbeelden

```bash
curl -s http://localhost:8099/api/status | jq '.house.meter.net_power_w'
curl -s -X POST http://localhost:8099/api/plan/run | jq '.plan.objective_eur'
curl -s -X PUT http://localhost:8099/api/strategy \
  -H 'Content-Type: application/json' \
  -d '{"strategy":"max_self_consumption"}'
curl -s "http://localhost:8099/api/ev/declaration?period=2026-11" | jq '.integral_cost_eur'
```
