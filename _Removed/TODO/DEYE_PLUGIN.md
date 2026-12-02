# Deye-plugin — read-only

De Deye-plugin is bewust **read-only**. Alle eerdere aansturing (Remote Mode,
native modi, TOU-schrijfacties en testknoppen) is verwijderd. De plugin levert
alleen metingen en diagnose.

## Wat behouden blijft

- modelprofielen en transports;
- uitlezen van PV, net, load, batterij en temperatuur;
- registerblok uitlezen via diagnostiek;
- pluginstructuur en adaptercontract.

## Volgende stap

Een nieuwe, aparte communicatielaag tussen planner en plugin ontwerpen. Pas
daarna per merk een controle-implementatie toevoegen, zonder de bestaande
read-only plugin te vermengen met experiments.

## Open vragen voor Deye-support

- officiële ondersteuning voor externe batterijsturing;
- geldige work modes en TOU-semantiek per firmware;
- watchdog/fail-safe bij communicatieverlies;
- write-endurance van TOU/instelregisters.
