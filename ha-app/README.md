# KD Energy Control — Home Assistant App

Deze map is de complete, self-contained Home Assistant App. Home Assistant bouwt de image
lokaal uit `src/`; er is geen registry-image nodig.

## Installeren via de repository

1. **Instellingen → Add-ons → Add-on Store → ⋮ → Repositories**.
2. Voeg toe: `https://github.com/KDCapital/KD-Energy-Control`.
3. Zoek **KD Energy Control** en kies **Installeren**.
4. Start de App en open hem via het zijpaneel (Ingress).

De eerste build duurt 5–15 minuten. Daarna blijven `/data` en de configuratie bewaard bij
updates.

## Optioneel lokaal stagen

```bash
scripts/stage_ha_app.sh /addons/kd_energy_control
```

Daarna verschijnt de App onder **Local add-ons**.

## Poorten

| Poort | Gebruik |
|---|---|
| 8099 | Webinterface (via Ingress; niet rechtstreeks nodig) |
| 9000 | OCPP 1.6J Central System voor de laadpaal |

## Data

`/data` bevat `config.json`, `hems.db`, `logs/` en `exports/`. Maak hier een back-up van.
