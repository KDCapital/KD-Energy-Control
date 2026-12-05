# Marstek-plugin

Deze plugin koppelt Marstek Venus-accu's aan KD Energy Control. Eén adapter
beheert één fysieke unit; meerdere units worden als aparte adapters toegevoegd
en door de kern tot één batterijgroep gebundeld.

## Ondersteunde modellen

| Model | Opslag | Vermogen | Opmerking |
|---|---:|---:|---|
| Venus E 3.0 | 5,12 kWh | 2.500 W (800 W op stopcontact) | Referentie; Gen3-registers |
| Venus E 4.0 | 5,12 kWh | 3 kVA | Nieuw; profiel nog hardwarematig verifiëren |
| Venus E / E 2.0 | 5,12 kWh | 2.500 W | Gen2-registers |
| Venus E Mini | 2,09 kWh | 1.500 W | Discovery via broadcast kan ontbreken |
| Venus E Pro | 2,08 kWh | 2.000 W | Met DC-PV |
| Venus E Max | 10 kWh | 3.600 W | |
| Venus A | 2,12 kWh/module | 1.500 W | Met DC-PV; stapelbaar |
| Venus D | 2,56 kWh/module | 2.200 W | Met DC-PV; stapelbaar |
| Venus C | 2,56 kWh | 2.500 W | Gen2-registers; CT deelt WiFi |

Onbekende firmware valt terug op conservatieve Venus-defaults. De adapter leest
de werkelijke capaciteit (`bat_cap`) en vermogensgrenzen (`max_charge_power`,
44002/44003) en cap't de setpoints daarop.

## Twee routes

### Open API (UDP, aanbevolen)

- JSON over UDP, standaard poort 30000.
- Werkt op WiFi én LAN.
- `ES.SetMode` → `Passive` met signed power en `cd_time` in minuten.
- Apparaatzijdige lease: als de HEMS wegvalt, verloopt de opdracht vanzelf.
- Zet in de Marstek-app **Local API / Open API** aan en geef de unit een vast
  IP-adres.
- De firmware heeft rust tussen requests nodig; de plugin houdt standaard
  2,5 s tussen requests en pollt elke 15 s.

### Modbus TCP (RJ45)

- Poort 502, alleen op de bekabelde RJ45-poort van de Venus E 3.0 (niet op WiFi).
- Eén TCP-verbinding; de Marstek-app of een andere master moet de verbinding
  niet tegelijk gebruiken.
- Ongeveer 150 ms tussen requests.
- Gen3: SOC op 34002 (0,1%), vermogen op 30001/30006.
- Gen2: SOC op 32104 (%), vermogen op 32202 (int32).
- Besturing via 42000 (`0x55AA` aan), 42010 (1 laden, 2 ontladen, 0 stoppen),
  42020/42021 (vermogen) en 43000 (werkmodus herstellen).
- Let op: forced mode heeft geen apparaatzijdige lease. De plugin houdt een
  adapter-side lease aan en zet bij verloop 42010 op 0. Gebruik deze route
  alleen met een expliciete keuze voor besturing.

### Modbus RTU (RS-485)

- 115200 8N1, via USB of een RS-485-naar-TCP-gateway.
- Nodig voor Gen2-units zonder RJ45 of voor een bekabelde bus.
- Zelfde registers en beperkingen als Modbus TCP.

## Besturing

De HEMS-conventie is leidend:

| HEMS | Marstek |
|---|---|
| `SET_POWER` > 0 | laden met dat vermogen |
| `SET_POWER` < 0 | ontladen met dat vermogen |
| `SET_POWER` = 0 of `self_consumption` | release naar de veilige stand |
| `valid_until` | lease (`cd_time` in minuten, of adapter-side lease) |

De plugin schrijft **geen** persistente instellingen (WiFi, DOD, LED,
vermogensversie). Hij gebruikt alleen de besturingsregisters of `ES.SetMode`.

### Netaansluiting: HEMS of Marstek-CT

- **`hems` (standaard)**: de HEMS-P1-lus regelt zero-export en de
  hoofdzekeringbewaking. De Marstek-CT is niet nodig. Dit is de aanbevolen
  route; de interne CT-loop van Marstek is in de praktijk niet altijd
  betrouwbaar.
- **`marstek_ct`**: de accu blijft in Auto en gebruikt zijn eigen CT. HEMS
  stuurt geen setpoints en de hoofdzekeringbewaking vervalt grotendeels.
  Alleen voor installaties zonder bruikbare P1.
- **`hybrid` (experimenteel)**: HEMS stuurt arbitrage; in
  zelfconsumptie-kwartieren gaat de accu terug naar Auto/CT.

Bij wegvallen van de HEMS-besturing:

- `idle` (standaard): 0 W / passief;
- `auto_ct`: terug naar Auto/Marstek-CT;
- `last_setpoint`: laatste setpoint laten staan (alleen Modbus; niet
  aanbevolen).

## Meerdere units en fasen

- Voeg elke unit als **aparte adapter** toe (eigen IP of RS-485-adres).
- Geef per unit de fase op: **L1, L2 of L3**. Bij een 1-fase-aansluiting wordt
  dit automatisch L1.
- De kern bundelt alle batterij-assets tot één batterijgroep: capaciteit en
  vermogen worden gesommeerd, SOC wordt met capaciteit gewogen.
- De setpointverdeler houdt rekening met SOC-ruimte, maximaal vermogen en het
  faseplafond.
- De veiligheidslaag grijpt per unit en per fase in: bij een overbelaste L2
  wordt alleen de unit op L2 gereduceerd of ingezet.
- Maximaal 3 Venus E 3.0 per fase (15,36 kWh); 9 units in een 3-fase-opstelling.
  Elke unit heeft voor het volle vermogen een eigen groep nodig.

## Installatie

1. Zet in de Marstek-app **Open API** aan (of kies Modbus TCP/RTU).
2. Geef de unit een vast IP-adres in de router.
3. Voeg in KD Energy Control via **Apparaten & adapters → Apparaat toevoegen**
   een Marstek-unit toe.
4. Kies de fase, de batterijspecificaties en de netregeling.
5. Herhaal dit voor elke unit.
6. Controleer in **Ruwe data** of SOC, vermogen en temperatuur kloppen.
7. Test met een korte laad- en ontlaadopdracht; controleer dat de juiste fase
   reageert.

## Diagnostiek

De adapterkaart toont:

- transport, host/poort, model en firmware;
- SOC, vermogen, temperatuur, capaciteit en energietellers;
- de controlstatus (actief/passief, laatste setpoint, lease, mode-drift);
- ruwe Open API- of Modbus-waarden.

Bij Modbus kan een registerblok worden uitgelezen via
`POST /api/diagnostics/{adapter_id}/registers`.

## Beperkingen en aandachtspunten

- Open API is niet geauthenticeerd; houd de unit op een vertrouwd netwerk.
- De firmware kan de Open API na een update uitzetten; controleer dat na een
  firmware-update.
- Op WiFi gelden grotere stiltes tussen requests; de plugin pollt daarom
  standaard 15 s.
- De Marstek-app kan de modus wijzigen; de plugin detecteert mode-drift en
  herstelt het setpoint.
- De 800/2500-selector in de app kan het werkelijke vermogen beperken; de
  plugin leest de grens en cap't het setpoint.
- Modbus TCP is slechts één verbinding; gebruik geen tweede master tegelijk.
- De plugin is nog niet op alle modellen op echte hardware gevalideerd; zie
  `docs/PLAN-MARSTEK.md` voor de resterende validatie.
