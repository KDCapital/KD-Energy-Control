# RAEDIAN NEO/NEX-plugin

Lokale Modbus-koppeling voor de RAEDIAN NEO/NEX AC-laadpaal, gebaseerd op het
protocol dat evcc gebruikt.

## Verbindingen

| Transport | Gebruik |
|---|---|
| `tcpip` | Modbus TCP naar een RS485-naar-TCP-gateway, poort 502 |
| `rtu_tcp` | Modbus RTU over TCP naar een RS485-naar-Ethernet-adapter |
| `rs485` | USB/RS485-adapter, standaard 9600 8N1 |

De laadpaal moet als Modbus-slave zijn ingesteld; het unit-ID staat in de
EVCC-documentatie en is meestal 1.

## Registers

| Functie | Register |
|---|---|
| Status | `0x800C` |
| Stromen L1–L3 | `0x8010` |
| Spanningen L1–L3 | `0x8016` |
| Vermogen | `0x801C` |
| Geladen energie | `0x801E` |
| Max. stroom (mA) | `0x8100` |
| Fasekeuze (1/3) | `0x8102` |

De implementatie is een zelfstandige Python-adapter; het EVCC-project is alleen
als protocolreferentie gebruikt. Zie
<https://docs.evcc.io/en/nightly/chargers/raedian-neo-ac-wallbox/> en de
registerdefinitie in de EVCC Raedian-driver.
