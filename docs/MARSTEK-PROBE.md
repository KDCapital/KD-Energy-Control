# Marstek hardwareprobe — checklist

Doel: vóór productie vastleggen hoe een echte Marstek-unit reageert. Vul per
getest model in en werk daarna de standaardwaarden in `models.py` en
`control.py` bij.

## Opstelling

- Model:
- Serienummer/MAC:
- Firmware (EMS/VNS/BMS):
- Transport: Open API / Modbus TCP / Modbus RTU
- IP of seriële poort:
- Fase (L1/L2/L3):
- Aantal units in de groep:
- Marstek-CT aanwezig: ja/nee

## Open API

| Controle | Verwacht | Gemeten | Ok? |
|---|---|---|---|
| `Marstek.GetDevice` | model, firmware, MAC | | |
| `ES.GetStatus` | SOC, `bat_power` (teken), `bat_cap` | | |
| `ES.GetMode` | mode | | |
| `Bat.GetStatus` | temperatuur, energietellers | | |
| `Sys.GetInfo` | `max_charge_power`, DOD | | |
| `Passive` +500 W | accu laadt, SOC stijgt | | |
| `Passive` −500 W | accu ontlaadt, SOC daalt | | |
| `Passive` 0 W | accu stopt | | |
| `cd_time` verlopen | wat doet de accu? Auto / 0 W / laatste setpoint | | |
| release naar Auto | CT/auto neemt over | | |
| 800/2500-selector | setpoint boven selector wordt gecapt | | |
| SOC 100% / DOD | accu stopt zelf of HEMS moet stoppen | | |
| Mode-wijziging in app | plugin detecteert drift en herstelt | | |

## Modbus TCP

| Controle | Verwacht | Gemeten | Ok? |
|---|---|---|---|
| Verbinden poort 502 | één verbinding | | |
| 31000 modelnaam | `VNSE3-0` | | |
| 30000/30001/30006 | spanning, batterijvermogen, AC-vermogen | | |
| 34002 | SOC (0,1%) | | |
| 33000/33002 | energietellers | | |
| 44002/44003 | max laad-/ontlaadvermogen | | |
| 42000 = 0x55AA | control mode aan | | |
| 42010 = 1 + 42020 | laden | | |
| 42010 = 2 + 42021 | ontladen | | |
| 42010 = 0 | stoppen | | |
| 42000 = 0x55BB | terug naar Auto | | |
| Crash tijdens forced mode | wat blijft staan? | | |
| 150 ms pacing | geen time-outs | | |

## Netwerk en inbedding

| Controle | Verwacht | Gemeten | Ok? |
|---|---|---|---|
| UDP-broadcast vanuit Docker | units gevonden | | |
| Handmatig IP | werkt altijd | | |
| HA App Ingress | wizard en polling werken | | |
| Herstart HEMS | geen gevaarlijk blijvend setpoint | | |
| Twee units zelfde fase | DLB grijpt beide aan | | |
| Units op L1/L2/L3 | alleen overbelaste fase wordt gecorrigeerd | | |
| Eén unit offline | groep werkt door met de rest | | |
| Fase-check (500 W laden) | juiste fasecurrent stijgt | | |

## Uitkomst

- Aanpassingen aan defaults:
- Aanpassingen aan registers/profiel:
- Openstaande punten:
