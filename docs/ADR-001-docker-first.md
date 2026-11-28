# ADR-001 — Docker-first, Home Assistant App-ready

**Status:** geaccepteerd
**Datum:** 2026-11-28

## Context

Het HEMS moet een MILP-solver, een ML-voorspeller, meerdere hardwareprotocollen en een
tijdreeksgrootboek continu draaien. Home Assistant biedt drie inbeddingen:

1. een Custom Integration in het HA Core-proces;
2. een Home Assistant App (voorheen Add-on) als geïsoleerde container;
3. een losstaand programma buiten Home Assistant.

Een Custom Integration deelt het Python-proces, de afhankelijkheden en de musllinux-wheels
van HA Core. Een solver die vastloopt, een geheugenlek of een HA Core-update raakt dan de
hele domotica. Zware wetenschappelijke pakketten (CVXPY, HiGHS, SciPy, scikit-learn,
PVLib) zijn bovendien slecht te verenigen met de packagingregels van Core.

## Beslissing

We bouwen één gecontaineriseerde service met een eigen FastAPI-backend en
webinterface. Dezelfde image draait:

* zelfstandig via `docker compose` op elke Linux-host, NAS of mini-pc;
* als Home Assistant App met een dunne verpakkingslaag (`config.yaml`, Ingress-poort,
  `/data`-persistentie).

Kritieke protocollen (DSMR P1, OCPP, Modbus) koppelen rechtstreeks op de container. Home
Assistant is een optionele gebruikersinterface en bridge voor minder kritieke apparaten.
Een eventuele Custom Integration is later alleen nodig om sensoren naar het
HA-energiedashboard te spiegelen; de kern blijft erbuiten.

## Gevolgen

**Positief**

* Een vastgelopen solver of adapter raakt HA Core niet.
* Vrije keuze van Python-versie, solvers, database en OS-pakketten.
* Testbaar met pytest en Docker Compose, zonder HA-objecten te mocken.
* Dezelfde code draait op een NAS, in HA OS en in een CI-image.
* Duidelijke API-contracten tussen UI, optimizer en grootboek.

**Negatief / mitigatie**

* Extra container om te beheren → App-verpakking en Compose-bestand.
* HA-entiteiten zijn niet direct beschikbaar → optionele REST-bridge.
* Ingress- en `/data`-conventies moeten worden gerespecteerd → relatieve paden,
  entrypoint, stage-script en documentatie.
* USB-apparaten in HA OS vereisen een device-mapping → P1-over-IP aanbevolen.

## Afgewezen alternatieven

* **Pure Custom Integration:** te kwetsbaar voor zware solvers en HA-updates; packaging
  van binaire wheels is onpraktisch.
* **Alleen losse Docker zonder App-verpakking:** onvoldoende "one-click" voor
  HA-gebruikers en geen Ingress/panel-integratie.
* **Alles in Home Assistant-automatiseringen:** geen MPC, geen sluitend grootboek en geen
  reproduceerbare kostentoerekening.
