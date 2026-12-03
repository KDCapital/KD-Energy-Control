# Weheat warmtepomp

Alleen-lezen koppeling voor Weheat-warmtepompen (Blackbird P80/P60, Sparrow P60,
Flint P40 en toekomstige modellen) via de Weheat-cloud-API.

## Wat je krijgt

- elektrisch vermogen, warmtevermogen en COP (actueel en seizoen);
- aanvoer-, retour-, huis-in-, buiten- en kamertemperatuur met setpoints;
- tapwater boven/onder, CV- en tapwaterflow, compressorpercentage;
- bedrijfsstatus (verwarmen, tapwater, legionella, koelen, ontdooien, ...);
- elektrische en warmte-energie in het grootboek, met kosten per kwartier;
- een warmtepomppaneel met 24-uursgrafiek.

## Wat het niet doet

De Weheat-API is alleen-lezen. Deze plugin kan de warmtepomp **niet** aan- of
uitzetten, geen setpoint zetten en geen SG-Ready-stand schrijven. De optimizer
ziet de pomp als vaste last; de veiligheidslus kan hem niet afschakelen. Dat
staat ook zo in de UI.

## Setup

1. Vraag Weheat support om een **API-client** voor KD Energy Control
   (client ID + client secret). Vraag daarbij om de
   *device authorization grant*; dan is er geen redirect-URI nodig en werkt de
   login ook achter HA Ingress. Vraag anders een redirect-URI aan.
2. **Instellingen → Apparaten & adapters → Apparaat toevoegen**.
3. Kies **Warmtepomp → Weheat**.
4. Vul de client ID en het client secret in en klik **Client controleren**.
   Weheat accepteert de client (`invalid_grant`) of niet (`invalid_client`);
   pas daarna heeft inloggen zin.
5. Klik **Inloggen bij Weheat**.
6. Je logt in op de **Weheat-pagina zelf**:
   - met een apparaatcode: open de pagina en voer de getoonde code in;
   - met een redirect: log in de popup in en plak de terugkeer-URL.
7. Kies de pomp als het account er meer dan één heeft en sla op.

Het Weheat-wachtwoord komt nooit in deze app. Alleen tokens (en het
client-secret) worden bewaard, in `data/weheat-<adapter>.json` met mode `0600`.
Bij een ingetrokken sessie toont de adapter **opnieuw inloggen vereist**; via
**Bewerken** start je de login opnieuw.

## Opties

| Optie | Default | Betekenis |
|---|---|---|
| `poll_interval_s` | 120 | seconden tussen twee logmetingen (min. 60) |
| `energy_interval_s` | 1800 | seconden tussen energietotalen (min. 300) |
| `api_base` | `https://api.weheat.nl/third_party` | basis voor clients van Weheat support |
| `client_id` | — | OAuth-client van Weheat support |
| `token_file` | `data/weheat-<adapter>.json` | afwijkend tokenpad |
| `max_power_w` | leeg | optionele bovengrens voor de grafiek |

De third-party-route (eigen client-ID/secret van Weheat support) gebruikt
dezelfde code; het secret wordt in het tokenbestand bewaard, niet in
`config.json`.

## Beperkingen

- De cloud levert de laatste log, meestal 1–2 minuten oud. Niet geschikt voor
  regelingen die op seconden reageren.
- `cmMassPowerIn` is het verbruik van de buitenunit; het kleine verbruik van de
  binnenunit zit in de energietotalen, niet in het momentane vermogen.
- Een hybride gasboiler wordt niet gemeten; het paneel toont wel dat er een
  boiler actief is.
- Bij meerdere pompen voeg je de plugin per pomp toe.
