# KD Energy Control — Home Assistant App

Deze map is de Home Assistant App-verpakking van KD Energy Control. De App draait dezelfde
container als de Docker-first installatie, met Ingress, `/data`-persistentie en
App-opties.

## Installeren

Zie [`../docs/INSTALL_HA_APP.md`](../docs/INSTALL_HA_APP.md).

Snel:

```bash
# op de HA-host, vanuit de repository
scripts/stage_ha_app.sh /addons/kd_energy_control
```

Daarna in Home Assistant: **Instellingen → Add-ons → Add-on store → ⋮ → Check for
updates → Local add-ons → KD Energy Control → Installeren**.

Het stage-script verwijdert de `image:`-regel zodat Supervisor lokaal bouwt. Voor
installatie via een repository met gepubliceerde image: zie de documentatie.

## Poorten

| Poort | Gebruik |
|---|---|
| 8099 | Webinterface (via Ingress; niet rechtstreeks nodig) |
| 9000 | OCPP 1.6J Central System voor de laadpaal |

## Opties

De opties in `config.yaml` zijn een startpunt. Na de eerste start beheert u contract,
batterij, EV, optimizer en adapters via de webinterface. Wijzigingen in de
Supervisor-opties worden bij de volgende start toegepast.

## Data

`/data` bevat `config.json`, `hems.db`, `logs/` en `exports/`. Maak hier een back-up van.
