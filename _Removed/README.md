# _Removed — Deye-integratie

Deze map bevat de backup van alles wat in **v1.28.0 (2026-12-02)** uit KD Energy
Control is verwijderd: de complete Deye-integratie. De bestanden staan op hun
oorspronkelijke relatieve pad, zodat terugzetten een kwestie van kopiëren is.

- **Uitgangspunt:** commit `1c71f66` (v1.27.0) plus de working tree van 2 december 2026.
- **Volledige patch:** `deye-removal.diff` (`git diff HEAD`, exclusief deze map).
- **Git-historie:** alle bestanden staan ook nog in eerdere commits; deze map is een
  leesbare kopie, geen vervanging van de historie.

## Wat er functioneel weg is

- de Deye-plugin (`deye`) met modelprofielen en de Solarman V5- en
  Modbus TCP-transports;
- de Deye CT-netmeter-rol (de P1 blijft de netmeter);
- de Deye-velden in de setupwizard (`logger_serial`, `profile`,
  `ct_as_grid_meter`, `inverter_*`);
- de Deye-limieten in de veiligheidslaag en de optimizer;
- `POST /api/diagnostics/{adapter_id}/registers` (registerblok uitlezen) en de
  bijbehorende knop in de diagnostiek;
- de dependency `pysolarmanv5`;
- alle Deye-tests en de Deye-documentatie.

De plugin was sinds v1.27.0 al read-only; v1.28.0 verwijdert ook de leesintegratie.

## Bestanden

### Verwijderd

| Pad | Inhoud |
|---|---|
| `hems/plugins/deye/__init__.py` | package |
| `hems/plugins/deye/plugin.py` | pluginmanifest en manifestmetadata |
| `hems/plugins/deye/adapter.py` | reader/adapter |
| `hems/plugins/deye/profiles.py` | profielmodel en loader |
| `hems/plugins/deye/profiles/deye-sun-12k-sg05lp3-eu-sm2.yaml` | enige modelprofiel |
| `hems/plugins/deye/transports.py` | Solarman V5 en Modbus TCP |
| `hems/plugins/deye/transport/__init__.py` | leeg overblijfsel |
| `TODO/DEYE_PLUGIN.md` | openstaande Deye-werkzaamheden |

### Gewijzigd (hier staat de versie van vóór de verwijdering)

`hems/api/app.py`, `hems/adapters/base.py`, `hems/core/domain.py`,
`hems/core/limits.py`, `hems/core/optimizer/milp.py`, `hems/runtime/engine.py`,
`hems/runtime/safety.py`, `web/static/app.js`, `web/static/styles.css`,
`tests/test_plugins.py`, `tests/test_runtime.py`, `docs/PLUGINS.md`,
`docs/CONFIGURATION.md`, `docs/API.md`, `README.md` (als `README.md.orig`,
om deze README vrij te houden), `pyproject.toml`, `CHANGELOG.md`,
`ha-app/config.yaml`.

`ha-app/src/` is een gegenereerde kopie van de root-bron en wordt met
`scripts/sync_ha_app_src.sh` opnieuw opgebouwd; die kopie is daarom niet
aparte geback-upt.

## Terugzetten

1. Kopieer de gewenste bestanden terug naar hun pad (voorbeeld:
   `cp -a _Removed/hems/plugins/deye hems/plugins/deye`).
2. Zet de dependency terug in `pyproject.toml` (`"pysolarmanv5>=3.0",`) en voer
   `uv lock` uit.
3. Draai `scripts/sync_ha_app_src.sh`.
4. Draai `uv run ruff check hems tests`, `uv run mypy hems` en
   `uv run pytest -q`.

Let op: `_Removed` is uitgesloten van ruff en mypy en wordt niet als package
gebouwd of door pytest verzameld. Haal de uitsluiting niet weg zolang deze map
bestaat.

## Let op bij bestaande installaties

Een `config.json` met een adapter van het type `deye` start niet meer: de
registry slaat onbekende plugintypes over met een waarschuwing in het log.
Verwijder zulke adapters en hun bijbehorende assets via **Instellingen →
Apparaten & adapters**, of haal ze handmatig uit `config.json`.
