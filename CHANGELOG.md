# Changelog

Alle noemenswaardige wijzigingen aan KD Energy Control. Opzet volgens
[Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en semantische versienummering.

## [1.1.0] — 2026-11-28

### Toegevoegd

- Geleide **prijsbron-wizard** in Instellingen → Contract & tarief:
  prijsbron → leverancier → kwartier/uur → controle.
- Catalogue van 34 epexprijzen.nl-leveranciers met naam, product, standaardinterval,
  vastrecht en teruglevercomponent (gecontroleerd 2026-11-28). Alle waarden zijn in de
  reviewstap aanpasbaar.
- `setup_completed`-status: de optimizer wacht op een expliciete bron- en
  leverancierskeuze. Het dashboard toont een setupmelding en de wizard opent automatisch.
- **CHANGELOG.md** en versienummer 1.1.0.

### Gewijzigd

- epexprijzen.nl is de enige dynamische prijsbron; de all-in API-prijs wordt één op één
  gebruikt en voor weergave uitgesplitst.
- Handmatige tarieven zijn alleen beschikbaar voor een **vast** contract.
- Een oude EnergyZero/ENTSO-E-configuratie wordt gemigreerd maar blijft setup-plichtig;
  de gebruiker bevestigt de nieuwe bron in de wizard.
- De webinterface toont de bron, leverancier, het interval en de teruglevercomponent
  vóór opslaan.

### Verwijderd

- EnergyZero- en ENTSO-E-providers, bijbehorende configuratievelden, UI-opties en
  documentatie.
- Vrije contracttypekeuze in de wizard; het type volgt uit de bron en het interval.

## [1.0.2] — 2026-11-28

### Toegevoegd

- epexprijzen.nl open API als prijsbron (kwartier- en uurprijzen, per leverancier).
- `epexprijzen_provider`, configureerbare API-URL en all-in prijsverwerking zonder
  dubbele energiebelasting of leveranciersopslag.

### Opgelost

- Webinterfacepad bij een non-editable installatie (`/app/web`) en expliciete
  `HEMS_WEB_DIR` in de Docker-images.

## [1.0.1] — 2026-11-28

### Opgelost

- Webmap werd in de container in `site-packages/web` gezocht; nu worden bronmap,
  werkmap en `/app/web` geprobeerd.

## [1.0.0] — 2026-11-28

### Toegevoegd

- Eerste release: MPC/MILP-optimizer, Nederlandse tariefmotor, 1s-veiligheidslus,
  DSMR/OCPP/Modbus/HA-bridge-adapters, SQLite/PostgreSQL-grootboek, EV/MID/ERE-declaratie,
  FastAPI-API, webinterface, Docker-image en self-contained Home Assistant App.
