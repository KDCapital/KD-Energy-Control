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

1. **Instellingen → Apparaten & adapters → Apparaat toevoegen**.
2. Kies **Warmtepomp → Weheat**.
3. Vul het e-mailadres en wachtwoord van het Weheat-portaal in en klik
   **Inloggen bij Weheat**.
4. Kies de pomp als het account er meer dan één heeft.
5. Sla op. De adapter start direct.

Het wachtwoord wordt eenmalig gebruikt voor de tokenruil en daarna weggegooid.
Alleen tokens blijven bewaard, in `data/weheat-<adapter>.json` met mode `0600`.
Bij een ingetrokken sessie toont de adapter **opnieuw inloggen vereist**; via
**Bewerken** log je opnieuw in zonder de pomp opnieuw toe te voegen.

## Echte API valideren

`scripts/weheat_probe.py` vraagt interactief om e-mail en wachtwoord (niets
wordt bewaard), toont de pompen, de laatste log, de energietotalen en test het
verversen van het token. Met `--dump` schrijft het ontsmette fixtures naar
`tests/fixtures/weheat-live/` voor eigen tests.

## Opties

| Optie | Default | Betekenis |
|---|---|---|
| `poll_interval_s` | 120 | seconden tussen twee logmetingen (min. 60) |
| `energy_interval_s` | 1800 | seconden tussen energietotalen (min. 300) |
| `api_base` | `https://api.weheat.nl` | community-API; `.../third_party` voor een eigen client |
| `client_id` | `WeheatCommunityAPI` | aanpasbaar voor de third-party-route |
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
