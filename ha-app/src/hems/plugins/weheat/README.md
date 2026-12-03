# Weheat (via Home Assistant)

Weheat geeft geen selfservice-API-clients uit. Deze plugin gebruikt daarom de
officiële **Home Assistant-integratie** en verschijnt in de wizard als merk
**Weheat**.

## Setup

1. Zorg dat de Weheat-integratie in Home Assistant is ingesteld en entiteiten
   levert.
2. Maak in Home Assistant een langlevend toegangstoken aan.
3. **Instellingen → Apparaten & adapters → Apparaat toevoegen**.
4. Kies **Warmtepomp → Weheat**. De modelstap wordt overgeslagen.
5. Vul de HA-URL en het token in en klik **Weheat-apparaten ophalen**.
6. Je ziet alleen apparaten uit de Weheat-integratie; kies je pomp.
7. Controleer de herkende velden en sla op.

## Wat je krijgt

Alleen-lezen warmtepomp met vermogen in/uit, COP (actueel en seizoen), water-,
lucht-, kamer- en tapwatertemperaturen, setpoints, compressor, flows en
energietotalen. Het verbruik gaat naar het grootboek en de baseload-forecast;
de optimizer plant de pomp niet.

## Filteren

De plugin filtert op het integratiedomein `weheat` uit de Home Assistant
entity-registry. Andere integraties worden niet getoond. De mapping gebruikt de
stabiele `translation_key` van de Weheat-integratie en valt pas daarna terug op
entity-ID of naam.
