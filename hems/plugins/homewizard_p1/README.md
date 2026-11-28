# HomeWizard P1-plugin

Lees de HomeWizard Wi-Fi P1-meter via de lokale **API v2** (HTTPS + token).

- Discovery: mDNS `_homewizard._tcp`, handmatig IP of `/24`-subnet-scan.
- Koppelen: `POST /api/user`, daarna één keer op de knop van de meter drukken.
- Polling: standaard 1 seconde; minimaal 0,5 seconde.
- Alleen lezen: geen `ControlCommand`-ondersteuning.
- Certificaat: gebundelde `homewizard-ca.pem`, hostnaam
  `appliance/p1dongle/<serial>`.

Zie [`docs/PLUGINS.md`](../../../docs/PLUGINS.md) voor de volledige uitleg.
