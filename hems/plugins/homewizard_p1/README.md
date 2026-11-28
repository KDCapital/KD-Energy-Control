# HomeWizard P1-plugin

Lees de HomeWizard Wi-Fi P1-meter via de lokale **API v1** (HTTP, geen token) of
**API v2** (HTTPS + token). v1 is bedoeld om snel te testen; v2 is de aanbevolen
route.

- Discovery: mDNS `_hwenergy._tcp` (v1) en `_homewizard._tcp` (v2), handmatig IP of `/24`-subnet-scan.
- v1: Lokale API aanzetten in de HomeWizard-app; geen token nodig.
- v2: `POST /api/user`, daarna één keer op de knop van de meter drukken.
- Polling: standaard 1 seconde; minimaal 0,5 seconde.
- Alleen lezen: geen `ControlCommand`-ondersteuning.
- v2-certificaat: gebundelde `homewizard-ca.pem`; de plugin leest de exacte
  hostnaam uit het certificaat.

Zie [`docs/PLUGINS.md`](../../../docs/PLUGINS.md) voor de volledige uitleg.
