# Changelog

Alle noemenswaardige wijzigingen aan KD Energy Control. Opzet volgens
[Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en semantische versienummering.

## [1.74.1] — 2026-12-05

### Opgelost

- **De knop "Accu/omvormer toevoegen" op de batterijpagina toonde alleen
  hybride omvormers** (Deye). De pagina filtert nu op zowel `battery` als
  `hybrid_inverter`, zodat ook thuisbatterijen zoals Marstek in de wizard
  verschijnen.

## [1.74.1] — 2026-12-05

### Opgelost

- De **zon**-legenda ontbrak nog in de volledige vermogensgrafiek; de lijn was
  wel getekend. Bij geen PV-forecast staat hij vlak op 0.

## [1.74.0] — 2026-12-05

### Gewijzigd

- **Per-fase zero-export is nu opt-in** (`battery.zero_export_per_phase`,
  standaard `false`). Zero-export regelt standaard op het totale netvermogen;
  tussen fasen salderen blijft mogelijk. De veiligheidslus blijft per fase
  bewaken.
- Het faseplafond in de setpointverdeler gebruikt nu dezelfde
  veiligheidsmarge als de DLB (`fuse_a − safety.fuse_margin_a`), zodat planner
  en veiligheidslaag niet met verschillende zekeringwaarden rekenen.

## [1.74.0] — 2026-12-05

### Toegevoegd

- **Verwachte PV-opbrengst** als aparte lijn in het kleine en volledige
  vermogensplan, met eigen legenda-item en kleur. De waarde komt uit
  `pv_w` van het plan; bij geen PV-configuratie is de lijn vlak op 0.

## [1.73.0] — 2026-12-05

### Toegevoegd

- **Marstek Venus-plugin** voor de lokale Open API (UDP) en Modbus TCP/RTU.
  Leest SOC, vermogen, capaciteit, temperatuur en energietellers en kan de accu
  via Passive/forced mode aansturen. De Venus E 3.0 is het referentiemodel; de
  plugin heeft defaults voor de hele Venus-familie.
- **Meerdere batterijen** als één batterijgroep: `battery.asset_ids`,
  geaggregeerde `BatteryState`, setpointverdeling over de units en een
  dead-man die alle units release't.
- **Fase per batterij** (`AssetConfig.phase`): de veiligheidslus en de
  zero-export grijpen per fase in; een enkelfase-unit op L1 wordt niet langer
  als drie fasen behandeld.
- **Netregelingkeuze** `battery.grid_control`: `hems` (standaard),
  `marstek_ct` of `hybrid`, met `on_control_loss` voor de veilige terugval.
- Marstek-velden in de setupwizard: fase, batterijspecificaties, besturing en
  netregeling.

### Gewijzigd

- De veiligheidslus rekent batterijcorrecties per unit en per fase in plaats
  van met één batterij en `phases × 230 V`.
- De zero-exportregelaar kan bij meerdere units per fase bijsturen.
- De dead-man stuurt alle batterij-assets in de groep naar 0 W.

## [1.54.2] — 2026-12-03

### Gewijzigd

- De duur van de **12 kW-test** is instelbaar van 5 seconden tot 5 minuten
  (standaard 30 s), via het veld **12 kW duur (s)** in de Deye-diagnostiek.

## [1.73.0] — 2026-12-05

### Opgelost

- Het dynamische laaddoel werd bij **Maximale zelfconsumptie** automatisch
  ingeschakeld, ook wanneer de instelling uit stond. Het is nu volledig
  afhankelijk van **Dynamisch laaddoel → Inschakelen**.
- Een verlopen laaddoel (eindtijd al voorbij) wordt niet meer in de
  planningsstatus getoond.

## [1.72.0] — 2026-12-05

### Gewijzigd

- **Prijs- en vermogensgrafieken tonen nu de volledige geldige horizon** in
  plaats van de eerste 96 kwartieren. Ze lopen door tot de laatste echte
  marktprijs; alleen een fallbackgat vóór die laatste prijs blijft zichtbaar.
- Het kleine vermogensplan toont de volledige planhorizon in plaats van alleen
  de eerste 24 uur.

## [1.71.0] — 2026-12-05

### Verwijderd

- **`optimizer.horizon_h` is volledig verwijderd** uit het instellingenscherm,
  het configuratiemodel en de documentatie. De planner plant tot de laatst
  bekende marktprijs met een interne veiligheidslimiet van 48 uur.
- Oude configuraties met `horizon_h` blijven gewoon laden; de waarde wordt bij
  het laden genegeerd en bij de volgende opslag verwijderd.

## [1.70.0] — 2026-12-05

### Gewijzigd

- **De planningshorizon stopt nu bij de laatst bekende marktprijs** in plaats
  van altijd de ingestelde horizon vol te plannen met terugvalprijzen. Vóór de
  publicatie plant hij tot middernacht; zodra de prijzen van morgen bekend
  zijn, schuift de horizon automatisch door. De ingestelde horizon blijft het
  maximum.

## [1.69.0] — 2026-12-05

### Toegevoegd

- **Handmatige batterijmodi** op de planningspagina: **Auto**, **Laden (max.)**
  en **Ontladen (max.)**. Ze overrulen tijdelijk de planner, gebruiken het
  maximale laad-/ontlaadvermogen en stoppen automatisch op max.-SOC of
  reserve-SOC. Alleen beheerders kunnen ze inschakelen; de veiligheidslaag
  blijft actief. Na een herstart staat de modus weer op Auto.

## [1.68.0] — 2026-12-05

### Gewijzigd

- Het dynamische laaddoel krijgt nu een minimale **laadtijd van één uur**
  vóór de start van het dure venster. Een venster dat over één of twee
  kwartieren begint wordt niet meer als doel gekozen.
- De waarde van het laaddoel is verhoogd van 0,02 naar 0,10 €/kWh, zodat de
  accu binnen de goedkope kwartieren daadwerkelijk wordt gevuld in plaats van
  op een lage SOC te blijven. De prijsgrens tegen duur laden blijft actief.

## [1.67.0] — 2026-12-05

### Opgelost

- **Het dynamische laaddoel koos een duur venster dat al bijna begon.** Daardoor
  werd een onhaalbaar doel opgelegd en laadde de accu maar heel kort. De planner
  kiest nu alleen een doelvenster waarvoor vóór de start voldoende kwartieren
  beschikbaar zijn om de accu op het doel te laden. Bestaat zo'n venster niet,
  dan wordt geen onhaalbaar doel opgelegd.

## [1.66.1] — 2026-12-05

### Opgelost

- **`renderBatteryStatus is not defined`** na het hernoemen van de
  plannerstatusfunctie.
- De plannerstatus toont nu **lokaal eigen verbruik · CT-loop** wanneer de
  Deye in lokale zero-exportmodus staat, in plaats van ten onrechte “hold”.

## [1.66.0] — 2026-12-05

### Gewijzigd

- De Systeemstatus toont nu de **planner-modi** in plaats van de losse
  batterijregel en het batterijplan: **Planner batterij**, **Planner EV** en
  **Planner warmtepomp**, met het geplande vermogen en de planreden. De
  batterijregeling blijft zichtbaar voor de controllerstatus.

## [1.65.0] — 2026-12-05

### Opgelost

- **Day-aheadprijzen werden na de publicatie niet opnieuw opgehaald.** De
  prijzen werden alleen bij de start geladen. De MPC-lus ververst nu elke
  5 minuten zolang er terugvalprijzen zijn (anders volgens het normale
  optimizerinterval), zodat nieuwe prijzen tussen 13:00 en 15:00 snel
  beschikbaar komen.
- **Terugvalprijzen zijn nu grijs** in de kwartierprijsgrafiek, met een
  legenda-item en tooltip. Ze zien er niet meer uit als geldige goedkope of
  dure marktprijzen.

## [1.64.0] — 2026-12-05

### Toegevoegd

- **Lezers- en beheerdersrol.** Zonder beheerderslogin is de app volledig
  leesbaar: dashboard, planning, kosten, laadsessies en warmtepomp. De
  instellingen-tab is verborgen en alle schrijfacties (configuratie, plannen,
  EV-aansturing, batterij, diagnosetests) worden door de API met `403`
  geweigerd.
- **Beheerderslogin** via de knop **Beheerder** in de topbalk. De beheerderscode
  komt uit `HEMS_AUTH_TOKEN` (Docker) of de nieuwe HA-optie `admin_password`.
- De HA-App heeft weer `panel_admin: false`, zodat gewone HA-gebruikers de data
  kunnen lezen; zij kunnen niets wijzigen. Home Assistant-Ingress geeft geen
  gebruikersidentiteit door, daarom is de beheerdersrol een aparte code.

## [1.63.0] — 2026-12-05

### Gewijzigd

- De Home Assistant App is nu **alleen zichtbaar voor HA-beheerders**
  (`panel_admin: true`). Gewone HA-gebruikers kunnen de app niet openen en dus
  geen instellingen wijzigen.
- De losse toegangscode blijft alleen bestaan voor standalone/Docker. Voor de
  HA-App is geen apart account nodig; Home Assistant regelt de toegang.

## [1.62.0] — 2026-12-04

### Opnieuw gebouwd

- **Kosten-tab** met periodekeuze **Dag / Week / Maand / Jaar**, vooruit/terug
  navigeren, datumpicker en vergelijking met de vorige periode.
- Nieuwe KPI's voor netto totaal, energie, vaste kosten, eigen zon en verschil
  met de vorige periode.
- Kostenverloop met klikbare balken, metric-keuze (netto/import/export),
  vergelijkingslijn en hover-details.
- Verdeling per apparaat, inzichten (duurste/goedkoopste periode, grootste
  kostenpost) en een sorteerbare periodetabel met doorklik naar dagdetail.
- Dagdetail met duurste kwartieren en toerekening per apparaat.
- Benchmark en tariefopbouw verplaatst naar **Analyse**.
- Nieuwe API's `GET /api/ledger/overview` en `GET /api/ledger/day`.

## [1.61.0] — 2026-12-04

### Verwijderd

- De tijdelijke **Sessies samenvoegen**-knop, het bijbehorende API-endpoint,
  de merge-module en de test zijn na de eenmalige opschoning weer verwijderd.

## [1.60.0] — 2026-12-04

### Tijdelijk toegevoegd

- **Sessies samenvoegen** op de laadsessiepagina: voegt gefragmenteerde
  sessies van dezelfde lader samen wanneer ze maximaal 10 minuten uit elkaar
  liggen en de meterstand doorloopt. Dit is een eenmalige opschoonactie; de
  knop, het endpoint en de merge-module worden na gebruik weer verwijderd.

## [1.59.0] — 2026-12-04

### Opgelost

- **RAEDIAN-laadsessies splitsten bij elke afwijkende statuscode.** Alleen
  status `0x00` (idle/losgekoppeld) beëindigt nu de sessie; pauze-, afgerond- en
  onbekende statussen houden dezelfde sessie open. Een sessie wordt dus pas
  afgerond wanneer de lader echt losgekoppeld is.

## [1.58.0] — 2026-12-04

### Gewijzigd

- **Warmtepomp-dagkWh** worden nog steeds uit de vermogensentiteit berekend.
  Daarnaast gebruikt de API nu de cumulatieve `electricity_used`-entiteit als
  controle: de dagwaarde is het verschil tussen de laatste stand en de stand om
  lokale middernacht. De Weheat-teller hoeft dus **niet** gereset te worden.
  Bij een teller-reset of onmogelijke waarde valt de app terug op de
  vermogensreeks.

## [1.57.0] — 2026-12-04

### Opgelost

- **Warmtepomp-dagkosten en -kWh konden onmogelijk hoog uitvallen** (bijv.
  honderden euro's en 1300 kWh op één dag). De API controleert nu of het
  dagverbruik boven het fysieke maximum van de pomp ligt; zo ja, dan worden
  kWh en kosten opnieuw berekend uit de gemeten vermogensreeks en de
  kwartierprijzen. Ook de dag-COP gebruikt nu alleen de metingen van vandaag.

## [1.56.0] — 2026-12-04

### Opgelost

- **Dynamisch laaddoel laadde tegen vrijwel elke prijs.** De target-penalty was
  0,50 €/kWh en domineerde daarmee de echte energieprijs en het
  rendementsverlies; daardoor kon de accu vlak vóór een duur kwartier nog tegen
  90-100 ct worden volgeladen. De penalty is nu een zachte 0,02 €/kWh.
- **Targetladen is begrensd tot de goedkoopste kwartieren** die nodig zijn om
  het doel te halen, rekening houdend met laadvermogen en kwartierduur. Zijn er
  onvoldoende goedkope kwartieren, dan blijft het doel onvervuld en wordt het
  verbruik in de dure periode geaccepteerd in plaats van duur ingekocht.

## [1.55.0] — 2026-12-04

### Gewijzigd

- **Home Assistant-configuratie opgeruimd**: alleen `log_level` en
  `safe_mode` blijven over. Alle energie-instellingen horen in de app-wizard;
  de oude HA-opties werden na de eerste installatie toch genegeerd.
- **Veilige modus** (`safe_mode`): de app leest en plant wel, maar blokkeert
  alle schrijfcommando's — batterij, EV, warmtepomp, Remote Mode,
  diagnosetests en noodfallbacks. De status verschijnt als **veilige modus ·
  alleen lezen** in de Systeemstatus.

## [1.54.1] — 2026-12-03

### Opgelost

- De knop **Test 12 kW (30 s)** in de Deye-diagnostiek was niet aan de
  click-handler gekoppeld en deed daarom niets.

## [1.54.0] — 2026-12-03

### Verwijderd

- De tijdelijke **testzekering/Testgrens**-functie is verwijderd; de fysieke
  zekering en veiligheidslaag blijven zoals ze waren.

### Toegevoegd

- **Test 12 kW (30 s)** in de Deye-diagnostiek. De omvormer laadt 30 seconden
  met het aangevraagde vermogen (tot 12 kW, begrensd door het Deye-maximum en
  de SOC-grenzen), ook wanneer Remote Mode/batterijbesturing actief is. Daarna
  wordt het setpoint weer op 0 gezet; de veiligheidslaag blijft actief.

## [1.52.1] — 2026-12-03

### Toegevoegd

- **Acknowledge-knop (×) bij planwaarschuwingen** op de planningspagina.
  Weggeklikte planmeldingen blijven verborgen zolang dezelfde melding
  terugkomt; verdwijnt de melding, dan wordt de onthouding gewist.

## [1.52.0] — 2026-12-03

### Gewijzigd

- **Dynamisch-laaddoelwaarschuwingen staan niet meer in de systeembanner.**
  Ze horen bij het plan en verschijnen nu in een apart waarschuwingsblok op de
  planningspagina. Zo blijven operationele storingen in de banner staan.
- **Weggeklikte systeemwaarschuwingen blijven weg** na een herlaadbeurt of
  update zolang dezelfde waarschuwing actief is; verdwijnt hij, dan wordt de
  onthouding gewist. Nieuwe waarschuwingen verschijnen weer.

## [1.51.2] — 2026-12-03

### Toegevoegd

- **Hover-tooltips op de planningsgrafieken** met tijd, inkoop-/verkoopprijs,
  net, batterij, EV, warmtepomp, zon, baseload, SOC en planreden. Zo kun je de
  exacte waarden van elk kwartier lezen zonder de tabel te openen.

## [1.51.1] — 2026-12-03

### Gewijzigd

- De verwachte **batterij-SoC** is nu ook zichtbaar in het kleine
  vermogensplan (paarse lijn) en beide grafieken tonen de begin- en eind-SoC
  als label. De legenda vermeldt SoC expliciet.

## [1.51.0] — 2026-12-03

### Toegevoegd

- **Stroomprijs in de planningsgrafieken**: een gestippelde prijslijn met
  rechteras in ct/kWh, plus legenda-item. Zo kun je in één oogopslag zien of
  laden, ontladen en export op de juiste prijsmomenten vallen.

## [1.50.1] — 2026-12-03

### Gewijzigd

- De generieke zero-exportregelaar is een **aparte module** en draait alleen
  als hij is ingeschakeld én de batterij geen lokale CT-lus gebruikt. Staat hij
  uit of gebruikt de omvormer zijn eigen zero-export, dan is er geen
  achtergrondtaak en geen rekenwerk. Bij het live wijzigen van de instelling
  start/stopt de taak automatisch.

## [1.50.0] — 2026-12-03

### Toegevoegd

- **Generieke battery-zero-exportregeling** (`battery.zero_export_enabled`)
  voor batterijen zonder eigen CT/zero-exportlus. De regelaar leest de
  P1-meter, corrigeert het batterijsetpoint met een dode band en gain, en is
  alleen actief in kwartieren zonder geplande export of netlading. SOC- en
  vermogensgrenzen blijven leidend; Deye met lokale self-consumption slaat de
  generieke regelaar over.

## [1.49.0] — 2026-12-03

### Gewijzigd

- **Maximale zelfconsumptie exporteert de batterij niet meer.** De strategie had
  alleen een exportboete; bij hoge prijzen kon de accu alsnog verkopen. Nu geldt
  een harde grens: alleen PV-overschot mag naar het net, de accu niet. PV-over-
  schot kan dus nog steeds worden teruggeleverd.
- **Maximale zelfconsumptie gebruikt automatisch het dynamische laaddoel** om
  vóór een dure periode in de goedkoopste uren bij te laden. Dat gebeurt alleen
  als netladen is toegestaan en de fiscale bevestiging aan staat; met een
  maximale laadprijs kun je duur netladen begrenzen.

## [1.48.0] — 2026-12-03

### Opgelost

- **Een degraded Deye-controller werd niet opnieuw opgebouwd.** Alleen een
  ontbrekende controller werd hersteld; een controller in `degraded`/`offline`
  bleef staan tot een handmatige herstart. Zolang de controller niet
  beschikbaar is, wordt de identiteit opnieuw gelezen en wordt de controller
  vers aangemaakt.

### Toegevoegd

- **Batterijregeling** in de Systeemstatus: `besturing uit`, `niet gereed` met
  reden, `degraded` met fout, of `gereed`. Zo zie je meteen of de batterij
  überhaupt aangestuurd kan worden.

## [1.47.0] — 2026-12-03

### Toegevoegd

- **Batterijstatus en batterijplan** in de Systeemstatus op het dashboard:
  werkelijke laad-/ontlaadstand met SOC, en wat de planner voor het huidige
  kwartier stuurt. Bij meer dan 200 W verschil staat er **wijkt af**, anders
  **komt overeen**. Zo zie je direct of de omvormer het plan volgt.

## [1.46.4] — 2026-12-03

### Opgelost

- **Na een update bleef de Deye-besturing soms weg tot een handmatige
  herstart.** De identiteit werd 60 seconden gecacht; als de eerste meting na
  de update nog geen gesloten netrelais zag, werd de controller niet aangemaakt
  en pas na de cacheperiode opnieuw geprobeerd. Zolang de controller ontbreekt,
  wordt de identiteit nu bij elke poll opnieuw gelezen, zodat Remote Mode
  meteen aansluit zodra de omvormer klaar is.

## [1.46.3] — 2026-12-03

### Gewijzigd

- Dezelfde gegroepeerde opbouw als Thuisbatterij nu ook voor **Woning en net**,
  **Laadpaal**, **Optimizer** en **Voorspelling**: kop met uitleg, apparaatkaarten
  bovenaan waar van toepassing, daarna groepen met korte toelichting.
- Warmtepomp en PV hebben nu dezelfde kopstijl.

## [1.46.2] — 2026-12-03

### Gewijzigd

- **Thuisbatterij-instellingen gegroepeerd**: eerst de apparaatkoppeling, daarna
  **Batterijgedrag**, **Terugleveren en netladen** en **Dynamisch laaddoel**.
- Het dynamische laaddoel klapt pas open als het is ingeschakeld; de velden
  voor venster, marge, maximumprijs en EV zijn anders verborgen.
- Kortere, duidelijkere labels en extra uitleg over reserve-SOC, netladen en
  terugleveren.

## [1.46.1] — 2026-12-03

### Gewijzigd

- De instellingentab **EV-laden** heet nu **Laadpaal**.

## [1.46.0] — 2026-12-03

### Gewijzigd

- **Apparaten toevoegen per tab** in plaats van via een aparte
  Apparaten & adapters-ingang: netmeter/slimme stekkers onder Algemeen,
  accu/omvormer onder Batterij, laadpaal onder EV-laden, warmtepomp onder
  Warmtepomp en PV-omvormers zonder accu onder de nieuwe tab **PV**.
- Elke tab gebruikt dezelfde “huidige setup”-kaart en wizard als Contract &
  tarief: de categoriestap vervalt en de wizard opent direct bij merk/verbinding.
- **Apparaten & adapters** staat niet meer in het menu; handmatige adapters en
  ruwe diagnostiek zijn bereikbaar via **Geavanceerd** onder Algemeen.
- PV met een accu hoort onder **Batterij**; dat staat ook als uitleg in de PV-tab.

## [1.45.1] — 2026-12-03

### Opgelost

- **Een plan zonder batterij werd niet automatisch herzien.** Als de eerste
  optimalisatie draaide voordat Deye `SET_POWER` beschikbaar was, bleef dat plan
  tot de volgende 15-minutenrun staan. De runtime onthoudt nu dat de batterij
  ontbrak en probeert binnen 60 seconden opnieuw zodra de besturing beschikbaar
  is.

## [1.45.0] — 2026-12-03

### Toegevoegd

- **Automatische 1/3-fasewissel** (`ev.auto_phases`) voor PV, PV+min en Snel.
  De lader kiest 3 fase zodra het PV-overschot de 3-fase minimumstroom haalt en
  valt daaronder terug op 1 fase, zodat ook bij weinig zon geladen kan worden.
  Slim blijft de handmatige/fallback-fase gebruiken omdat het plan met vaste
  fase rekent.

### Gewijzigd

- De DLB-graceperiode is verhoogd van 3 naar **8 seconden**: de lader krijgt
  langer de tijd om een stroomverlaging te volgen voordat de batterijlaadstroom
  wordt verlaagd.

## [1.44.0] — 2026-12-03

### Toegevoegd

- **DLB-terugkoppeling op de EV-lader.** De veiligheidslaag controleert na een
  EV-verlaging of de lader daadwerkelijk volgt. Volgt hij niet binnen
  `safety.ev_throttle_grace_s` (standaard 3 s), dan wordt eerst de
  **batterijlaadstroom** verlaagd; pas daarna worden niet-kritieke lasten
  afgeschakeld en als laatste redmiddel de batterij ontladen. Zo blijft de
  hoofdzekering beschermd zonder dat de batterij onnodig wordt leeggetrokken.

## [1.43.3] — 2026-12-03

### Opgelost

- **Na een update/start kon de batterij buiten de planning vallen.** De eerste
  optimalisatie wachtte alleen op een online batterij, niet op een beschikbare
  `SET_POWER`-besturing (Deye Remote Mode). De planner maakte dan een plan
  zonder batterij; de omvormer ging lokaal self-consumen. De start wacht nu op
  de besturing en een plan zonder batterij wordt binnen 60 seconden opnieuw
  geprobeerd. Ook verschijnt een waarschuwing als de batterij om deze reden
  niet in het plan zit.

## [1.43.2] — 2026-12-03

### Gewijzigd

- De auto-wizard maakt onderscheid tussen **Doel-SoC fallback** (stap 1) en de
  optionele **Target-SoC-sensor** (stap 2). Een verse HA-target overschrijft de
  fallback; ontbreekt of veroudert de sensor, dan blijft de fallback gelden.

## [1.43.1] — 2026-12-03

### Gewijzigd

- De HA-entiteiten in de auto-wizard zijn nu **dropdowns** in plaats van
  tekstvelden. De lijst wordt gevoed door de HA-bridge (82 entiteiten in de
  praktijk) en is per veld gefilterd: `%`/battery voor SoC en target, `km`/
  distance voor range, binary sensors voor de stekker. Een bestaande of
  afwijkende entiteit blijft als “Huidig”-optie selecteerbaar.

## [1.43.0] — 2026-12-03

### Toegevoegd

- **Auto-profielen onder Instellingen → Auto's**, met een wizard voor naam,
  capaciteit, doel-SoC, HA-entiteiten (SoC/range/target/stekker) en een
  weekschema per dag. Werkdagen en weekend zijn met één knop te vullen.
- **Actieve auto** in de EV-tab; bij een geconfigureerde stekker-entiteit wordt
  de auto automatisch actief zodra hij aangesloten is.
- **Laadplan op het Laden-dashboard**: laadvenster, verwachte kosten, verwachte
  opbrengst (E-Flux + ERE-schatting) en het tijdstip waarop het laden klaar is.
- **Direct laden/stop**-knop: schakelt tijdelijk naar `fast` en terug naar de
  vorige modus.

### Gewijzigd

- Auto-specifieke velden zijn uit **EV-laden** verplaatst naar **Auto's**; de
  bestaande losse velden migreren automatisch naar één profiel.

## [1.42.0] — 2026-12-03

### Gewijzigd

- **HA-App-opties gelden alleen nog bij de allereerste installatie.** Daarna is
  `/data/config.json` (de webinterface) leidend. Een update of herstart
  overschrijft de gekozen strategie, `battery_allow_grid_charge`,
  batterijcapaciteit, EV-target en andere UI-instellingen niet meer. Dit
  voorkomt dat een update de planner weer in een andere modus zet of netladen
  uitschakelt.
- De oude marker `options.applied.json` is niet meer nodig.

### Opgelost

- **Planning leek niet optimaal na een update** doordat App-optiedefaults
  (zoals `battery_allow_grid_charge=false`) de UI-instellingen overschreven.
  Re-enable netladen eenmalig in de webinterface; volgende updates laten het
  staan.

## [1.41.1] — 2026-12-03

### Toegevoegd

- **Actieradius en target-SoC uit Home Assistant.** Naast de SoC-entiteit kun
  je nu een range-entiteit (km) en een target-SoC-entiteit (%) opgeven. De
  actieradius verschijnt op de EV-kaart; de target-SoC uit HA wordt gebruikt
  voor het laaddoel en het stoppen bij doel-SoC. Ontbrekende of ongeldige
  optionele entiteiten laten de SoC-lezing intact.

### Gewijzigd

- Versie 1.41.1.

## [1.41.0] — 2026-12-03

### Opgelost

- **Na een update bleef de gekozen strategie niet actief / de planner startte
  niet direct.** De HA-App-optie `strategy` werd bij een herstart opnieuw
  toegepast en overschreef de in de UI gekozen strategie. Strategie is nu
  volledig UI-beheerd en geen App-optie meer.
- **De eerste planning wacht nu op de adapters.** Bij het starten wacht de
  runtime maximaal 30 seconden op de eerste meter- en batterijmeting; mislukt
  de eerste optimalisatie, dan volgt binnen 60 seconden een nieuwe poging in
  plaats van pas na 15 minuten.

### Toegevoegd

- **Auto-SoC via de Home Assistant-bridge** (`ev.soc_source =
  "home_assistant"`). Je kiest een HA-entiteit (bijvoorbeeld de Tibber-auto-
  SoC); de waarde wordt elke 5 minuten gelezen en als vers beschouwd zolang
  `soc_max_age_s` niet is overschreden. De planner en de laadmodi gebruiken de
  SoC voor doel-SoC/vertrek; bij een verouderde waarde stoppen ze niet blind.
- De Laden-tab toont de SoC-bron, laatste update en een verouderd/ foutmelding.

## [1.40.3] — 2026-12-03

### Toegevoegd

- **Herbereken**-knop in het sessiedetail. Bestaande sessies die vóór de
  MID-fix zijn afgerond, kunnen zo alsnog de E-Flux-vergoeding krijgen.

## [1.40.2] — 2026-12-03

### Opgelost

- **RAEDIAN-sessies kregen geen E-Flux-vergoeding.** Het energieregister
  `0x801E` werd als gewone meter gemarkeerd, waardoor de MID-vereiste de
  vergoeding op nul zette. De RAEDIAN-adapter markeert dit register nu als
  MID-meter (`raedian_mid`), standaard aan en uitschakelbaar in de
  adapterconfiguratie (`mid_meter`).

## [1.40.1] — 2026-12-03

### Opgelost

- **Actieve sessies tonen nu ook hun kosten en vergoeding.** De kostprijs van
  een actieve sessie wordt elke minuut bijgewerkt (zonder de sessie af te
  ronden), zodat de Laden-tab tijdens het laden al kosten, E-Flux en netto
  laat zien.

## [1.40.0] — 2026-12-03

### Opgelost

- **Actieve laadsessies van de RAEDIAN-laadpaal werden niet gezien.** De
  RAEDIAN-adapter leest Modbus en verstuurde geen OCPP-sessie-events. Hij maakt
  nu zelf een sessie aan bij aansluiten, werkt de MeterValues bij en rondt de
  sessie af bij loskoppelen of adapterstop. Daardoor verschijnen actieve en
  afgeronde sessies in het grootboek en in de Laden-tab.

### Toegevoegd

- **Geschatte ERE-opbrengst per sessie** op basis van het Joulo-jaartotaal
  (ERE-credits per kWh en verwachte opbrengst per kWh). De schatting staat in
  de kolom **ERE***, in het sessiedetail en in het recente totaal; ERE blijft
  een jaarlijkse, portfoliobrede verrekening en is geen exacte sessieboeking.

### Gewijzigd

- Versie 1.40.0.

## [1.39.1] — 2026-12-03

### Gewijzigd

- **Laden-tabblad** toont nu de actuele/laatste sessie met kosten, E-Flux-
  laadvergoeding en netto resultaat, een sessietabel en een ERE-jaaroverzicht
  (uitbetaald, verwacht, nog te verkopen en marktprijs).
- De handmatige **declaratiegenerator** (werkgever, maandperiode, CSV/PDF) is
  uit het tabblad verwijderd; de vergoeding en ERE worden automatisch
  bijgehouden. De configuratie blijft onder **Instellingen → Laadvergoeding &
  ERE**.
- Versie 1.39.1.

## [1.39.0] — 2026-12-03

### Toegevoegd

- **Vijf EV-laadmodi** (`ev.mode`): `off`, `pv`, `min_pv`, `fast` en `smart`.
  `pv`, `min_pv` en `fast` worden door een realtime loadpointcontroller
  aangestuurd (standaard elke 5 s), met start/stop-hysterese, een begrensde
  stroomramp en bewaking van de hoofdzekering en DLB.
- **PV + min**: minimumlaadstroom uit het net plus al het PV-overschot.
- **PV-prioriteit** (`ev.pv_priority`): EV eerst of thuisaccu eerst.
- **Laden-tabblad** met modeschakelaar, actuele laadstroom/vermogen/SoC en de
  reden waarom er wel of niet geladen wordt.
- API `PUT /api/ev/mode`; de modus wordt direct toegepast en bij `smart` start
  een nieuwe planning.

### Gewijzigd

- De optimizer plant de EV alleen nog in de modus `smart`; in de andere modi
  stuurt de loadpointcontroller.
- Versie 1.39.0.

## [1.38.1] — 2026-12-03

### Opgelost

- **Dure periode (uur)** accepteerde geen 3 uur doordat het invoerveld een
  stap van 0,5 vanaf 0,25 gebruikte (geldig: 2,75 en 3,25). De stap is nu 0,25,
  zodat elk kwartier als vensterduur werkt.

## [1.38.0] — 2026-12-03

### Toegevoegd

- **Dynamisch laaddoel** (`battery.dynamic_target`): de optimizer berekent elke
  run een zacht SOC-doel voor de duurste aaneengesloten periode van
  `target_window_h` uur (standaard 4). Het doel dekt de verwachte baseload, de
  bestuurbare warmtepomp en optioneel de EV (`target_include_ev`, standaard
  uit), minus de verwachte PV, plus de veiligheidsmarge `target_margin_pct`
  (standaard 15%).
- Netladen voor het doel is alleen toegestaan onder
  `max_charge_price_eur_kwh` (0 = geen grens) en uiteraard alleen met
  `allow_grid_charge` en de fiscale bevestiging.
- **Planning → Dynamisch laaddoel** toont het berekende percentage, kWh en
  starttijd; bij een tekort verschijnt een waarschuwing in het plan.
- `battery_target` in `/api/status` met doel, venster, verwachte load/PV,
  warmtepomp- en EV-aandeel en het tekort.

### Gewijzigd

- Versie 1.38.0.

## [1.37.1] — 2026-12-03

### Opgelost

- **Kwartierdispatcher werd door de command-gate tegengehouden.** Een MPC-run
  vlak vóór de kwartiergrens stuurde nog een opdracht voor het aflopende
  kwartier; de nieuwe kwartieropdracht viel binnen de dertigseconden-throttle
  en werd geweigerd, waarna de batterij op hold bleef. De dispatcher forceert de
  gate nu op de kwartiergrens, en de MPC-run slaat opdrachten over die binnen
  30 seconden verlopen.

## [1.37.0] — 2026-12-03

### Opgelost

- **Batterij bleef enkele minuten op hold na een kwartiergrens.** De laatste
  opdracht liep tot het einde van het kwartier; de volgende MPC-run startte
  door drift pas enkele minuten later. Een kwartierdispatcher past nu op elke
  kwartiergrens het plan voor dat kwartier toe, zonder op de MPC-run te
  wachten. De batterij schakelt daardoor direct om (bijv. 1 kW → 10,5 kW).

### Toegevoegd

- **Read-only werkmodusdiagnostiek voor Deye**: registers 141 (energy
  management), 142 (limit control), 145 (solar sell) en 146 (TOU) worden
  uitgelezen en getoond in **Ruwe data → work_mode**, inclusief het label
  `sell` / `zero export to load` / `zero export to CT`. De plugin schrijft deze
  registers nooit.

## [1.36.0] — 2026-12-03

### Toegevoegd

- **`battery.local_self_consumption`**: in kwartieren waarin de planner niet
  laadt, exporteert, curt of de EV laadt, laat de Deye-adapter Remote Mode los.
  De omvormer volgt dan met zijn lokale zero-export/self-consumptionregeling het
  werkelijke huisverbruik in plaats van het voorspelde wattage. Laad- en
  exportvensters blijven door de planner bepaald.
- **Recency-weging in de baseload-forecast**: de training en het terugvalprofiel
  wegen recente kwartieren zwaarder (halfwaardetijd 10 dagen). Zo volgt de
  voorspelling gedragswijzigingen sneller; de data komt uit de bestaande
  grootboekintervallen.

### Gewijzigd

- Versie 1.36.0.

## [1.35.0] — 2026-12-03

### Toegevoegd

- **`battery.allow_export`** (standaard `true`). Staat dit uit, dan mag de accu
  alleen eigen verbruik dekken; uitsluitend PV-overschot gaat naar het net. De
  optimizer kiest nog steeds het gunstigste kwartier om te ontladen, maar kan
  geen accu-energie verkopen. Instelbaar via **Thuisbatterij → Batterij mag
  terugleveren**.

### Gewijzigd

- De planning kan hiermee geen 10,5 kW-exportmomenten meer plannen puur om de
  accu leeg te verkopen; die energie blijft beschikbaar voor eigen verbruik.
- Versie 1.35.0.

## [1.34.2] — 2026-12-03

### Gewijzigd

- **Deye Remote Mode-cleanup bij start** is nu een eenmalige diagnostische
  melding (zichtbaar in **Ruwe data → startup_notice** en in het log) in plaats
  van een blijvende adapterwaarschuwing. De automatische reset naar de lokale
  regeling blijft ongewijzigd; alleen de melding blijft niet meer als banner
  hangen tot de gebruiker hem wegklikt.

## [1.34.1] — 2026-12-03

### Opgelost

- **Dry-run ging niet uit**: `optimizer.dry_run` stond twee keer in het
  instellingenformulier (Woning en netaansluiting én Optimizer). Het tweede,
  verborgen veld bleef aangevinkt en overschreef bij opslaan de wijziging,
  waarna de UI de oude waarde weer toonde. Er is nu één veld; dubbele
  configuratievelden worden genegeerd met een consolewaarschuwing.
- Test toegevoegd die controleert dat `dry_run=false` via `PUT /api/config`
  bewaard blijft.

## [1.34.0] — 2026-12-03

### Toegevoegd

- **Netladen via de optimizer voor Deye.** Als in de batterijconfiguratie
  zowel `allow_grid_charge` als `grid_charge_tax_ack` aan staan, plant de
  optimizer laden tijdens goedkope uren en geeft de Deye-adapter die
  toestemming per `SET_POWER` mee. De controller schakelt dan de zero-export-
  laadlimiter uit; SOC- en maximumlaadgrenzen blijven actief.
- De Deye-setup overschrijft de globale netlaadvlaggen niet meer.
- De omvormer moet zelf netladen toestaan (register 130) en een voldoende
  netlaadstroom (128) hebben; de plugin wijzigt die registers niet.

### Opgelost

- De productiecontroller kon netladen niet uitvoeren doordat de laadlimiter
  elke laadopdracht bij netimport terugregelde naar 0.

## [1.33.9] — 2026-12-03

### Opgelost

- Na het wisselen van strategie werd het bestaande plan niet opnieuw
  berekend. Daardoor bleef het plan van de vorige strategie staan; bij
  terugwisselen leek het alsof de oorspronkelijke strategie geen export meer
  plande. De UI start nu direct een nieuwe optimalisatie en laadt daarna het
  nieuwe plan.

## [1.33.8] — 2026-12-03

### Gewijzigd

- Batterijvensters in de kwartierprijzengrafiek gebruiken nu blauw (laden) en
  oranje (ontladen) in plaats van groen/rood. Daardoor zijn ze niet meer te
  verwarren met de groene/rode prijsstaven (goedkoop/duur).

## [1.33.7] — 2026-12-03

### Gewijzigd

- De kwartierprijzengrafiek toont geplande laad-/ontlaadvensters nu ook als
  groene/rode achtergrondbanden, zodat ze ook zonder de batterijlijn opvallen.
- Als het plan geen batterijacties bevat, meldt de grafiek expliciet
  "geen batterijactie in plan". Dat maakt zichtbaar wanneer de batterij niet
  in de optimalisatie zit (bijvoorbeeld doordat Batterijbesturing uit staat).

## [1.33.6] — 2026-12-03

### Toegevoegd

- De kwartierprijzengrafiek markeert nu geplande batterij-acties: een groene
  rand betekent laden, een rode rand ontladen. De tooltip toont het geplande
  batterijvermogen en de SOC. Zo is in één oogopslag te zien wanneer de
  optimizer een laad- of ontlaadvenster plant.

## [1.33.5] — 2026-12-03

### Opgelost

- **Salderen op dynamische contracten was niet te activeren via de UI.** De
  instelling `tariffs.saldering_applies_dynamic` bestond wel, maar was niet
  zichtbaar. Er is nu een checkbox in de tariefinstellingen.
- De actuele-prijskaart toont bij saldering nu **salderen** in plaats van
  **terugleveren**, met de toelichting dat dit tot het jaarnetverbruik geldt.
  Het overschot valt onder de terugleververgoeding.

## [1.33.4] — 2026-12-03

### Opgelost

- De watchdogtest via de UI werd door de API-validatie geweigerd met
  "Input should be greater than or equal to 50", omdat de knop `power_w=0`
  meestuurt. `DeyeTestRequest` staat nu `power_w=0` toe; de watchdogtest
  gebruikt dat veld niet.

## [1.33.3] — 2026-12-03

### Opgelost

- De Deye-trapstest is begrensd op maximaal 3 stappen met 5 s settle en 10 s
  meetvenster per stap, zodat de test binnen de HA-proxytijd blijft. De
  afzonderlijke hold-/laad-/ontlaadtests kunnen wel langere vensters gebruiken.

## [1.33.2] — 2026-12-03

### Gewijzigd

- Deye-tests meten nu met een **settletijd** en een **meetvenster** in plaats
  van één meting direct na het setpoint. Het resultaat bevat gemiddelde,
  minimum, maximum en het aantal samples. Dit maakt de invloed van de
  Deye-ramp en zero-export/load-following zichtbaar.
- Nieuwe invoervelden **Settletijd (s)** en **Meetvenster (s)** in de
  Deye-diagnostiek; het testvermogen is instelbaar tot 3000 W.
- De trapstest doet per stap settle + gemiddelde meting en rapportteert
  dezelfde statistieken.
- De Deye-tests staan SOC **10-95%** toe in plaats van 15-85%, zodat ook
  testen rond 90% SOC mogelijk zijn.
- API: `settle_s` toegevoegd aan `POST /api/diagnostics/{adapter_id}/deye-test`.

## [1.33.1] — 2026-12-03

### Toegevoegd

- Deye-diagnostiek uitgebreid met:
  - **Test watchdog** — activeert Remote Mode met een korte watchdog, stopt de
    heartbeat en controleert dat 1100 na afloop automatisch 0 wordt;
  - **Traptest laden** en **Traptest ontladen** — drie oplopende stappen met
    hold ertussen, met per stap target/applied/measured;
  - invoervelden voor **testvermogen** en **duur per stap**.
- API-acties uitgebreid met `watchdog`, `ramp_charge` en `ramp_discharge`.

## [1.33.0] — 2026-12-03

### Toegevoegd

- **Apparaatnamen in de wizard**: de stap **Controleren** toont per asset dat
  wordt aangemaakt een naamveld. Dezelfde velden verschijnen bij **Bewerken →
  Controleren**, zodat een bestaand apparaat later hernoemd kan worden.
- `POST /api/setup/assets` levert de voorgestelde assets (id, naam, type) zodat
  de wizard de velden kan tonen vóór het apparaat bestaat.
- `setup/complete` past de ingevulde namen nu toe (ook bij een afwijkende
  asset-id, zoals `heat_pump_2`).

### Gewijzigd

- Versie 1.33.0.

## [1.32.0] — 2026-12-03

### Toegevoegd

- **Merk Weheat in de wizard**: de plugin `weheat` verschijnt onder
  **Warmtepomp → Weheat**, slaat de modelstap over en vraagt direct de
  Home Assistant-URL en een token.
- **Filter op de Weheat-integratie**: de wizard toont alleen apparaten met
  integratiedomein `weheat` uit de HA-registry; andere integraties worden
  verborgen.
- **Automatische mapping** van de Weheat-entiteiten (translation_key, daarna
  entity-ID/naam) naar het warmtepompvocabulaire.

### Gewijzigd

- De generieke Home Assistant Bridge blijft bestaan voor andere integraties,
  maar staat niet meer onder Warmtepomp.
- Versie 1.32.0.

## [1.31.2] — 2026-12-03

### Opgelost

- **HA-bridge op poort 80**: een URL zonder poort kreeg altijd 8123. De bridge
  probeert nu beide standaardpoorten (8123 en 80) en respecteert een expliciet
  schema of poort. `http://10.0.10.10` betekent poort 80;
  `10.0.10.10` probeert eerst 8123 en daarna 80.

## [1.31.1] — 2026-12-03

### Opgelost

- **HA-bridge-preview kreeg een leeg token**: de API overschreef het token uit
  de wizardopties met het lege top-level `token`-veld. Daardoor bleef
  "Integraties ophalen" melden dat URL en token ontbraken.
- **URL zonder schema/poort**: `10.0.10.10` wordt nu `http://10.0.10.10:8123`
  (http zonder poort krijgt de HA-standaard 8123; https blijft ongemoeid).
  De genormaliseerde URL wordt ook als adapteroptie opgeslagen.

## [1.31.0] — 2026-12-03

### Verwijderd

- **Directe Weheat-plugin** inclusief OAuth-login, client-check, probe en het
  bijbehorende plan. Weheat heeft de gedeelde API-client gesloten en geeft geen
  selfservice-clients uit; de officiële route loopt via Home Assistant.

### Toegevoegd

- **Home Assistant-discovery in de bridge**: de wizard vraagt alleen de HA-URL
  en een token, toont daarna de integraties/apparaten (bijvoorbeeld Weheat) en
  mapt de entiteiten automatisch. Mapping gebeurt eerst op de stabiele
  `translation_key`, daarna op entity-ID of naam, zodat hernoemde entiteiten
  blijven werken.
- **Volledige warmtepompdata via HA**: vermogen in/uit, COP (actueel en
  seizoen), water-, lucht-, kamer- en tapwatertemperaturen, setpoints,
  compressor, flows en energietotalen in het warmtepomppaneel en het grootboek.
- **Efficiënter pollen**: bij veel entiteiten haalt de bridge alle staten in één
  `GET /api/states` op in plaats van per entiteit.

### Gewijzigd

- `manifest.setup` is nu generiek voor plugins met eigen setupvelden; de
  host/poort-eis vervalt voor die plugins.
- Versie 1.31.0.

## [1.30.3] — 2026-12-03

### Toegevoegd

- **Client vooraf controleren**: `POST /api/setup/auth/check` en de knop
  **Client controleren** in de wizard. Zonder inloggen is nu te zien of Weheat
  de client-ID/secret accepteert (`invalid_grant`) of niet (`invalid_client`),
  en of de grant is toegestaan (`unauthorized_client`).

### Documentatie

- Vastgelegd dat Weheat geen selfservice/Open API heeft: een eigen client van
  Weheat support is nodig voordat een nieuwe integratie met de API mag praten.

## [1.30.2] — 2026-12-03

### Opgelost

- De setupwizard toonde bij Weheat toch **IP-adres en poort** in plaats van de
  OAuth-velden: de nieuwe modus `oauth` werd niet als accountpad herkend. Elke
  cloudplugin (`connection = "cloud"`) gebruikt nu altijd het accountpad.
- De instellingenkaart van Weheat toont **client ID** in plaats van het
  vervallen accountveld.

## [1.30.1] — 2026-12-03

### Opgelost

- **Weheat-login werkte niet**: Weheat heeft de gedeelde client
  `WeheatCommunityAPI` gesloten, waardoor het token-endpoint `invalid_client`
  teruggaf. De plugin gebruikt nu uitsluitend de officiële third-party-route
  met een eigen client van Weheat support.

### Gewijzigd

- **OAuth in plaats van wachtwoord**: de gebruiker logt in op de Weheat-pagina
  zelf. Voorkeur is de apparaatcode (werkt achter HA Ingress, geen
  redirect-URI); anders autorisatiecode met PKCE in een popup en een geplakte
  terugkeer-URL. Het Weheat-wachtwoord komt niet meer in de app.
- Nieuwe endpoints `POST /api/setup/auth/start`, `/complete` en `/poll`; het
  plugincontract kreeg `auth_start`, `auth_complete` en `auth_poll`.
- De wizard vraagt om **client ID + client secret** van Weheat support in plaats
  van e-mail en wachtwoord; het secret wordt alleen in het tokenbestand
  (mode `0600`) bewaard.
- `scripts/weheat_probe.py` verwijderd; die werkte alleen met de gesloten
  gedeelde client.

## [1.30.0] — 2026-12-03

### Toegevoegd

- **Weheat-warmtepomp-plugin** (alleen lezen): Blackbird P80/P60, Sparrow P60,
  Flint P40 en toekomstige modellen via de Weheat-cloud-API. Vermogen, COP
  (actueel en seizoen), temperaturen, flows, compressorpercentage,
  bedrijfsstatus en energietotalen; `heat_pump_kwh` en kosten in het grootboek.
- **Warmtepomppaneel** met KPI's, temperaturen, dag- en seizoenscijfers en een
  24-uursgrafiek; de kaart op het overzicht toont nu ook COP.
- **Generieke accountwizard**: cloudplugins beschrijven hun velden, loginactie
  en apparaatkeuze in `manifest.setup`; de frontend rendert die zonder
  plugin-specifieke branch. `manifest.connection` bepaalt of een host nodig is.
- **Gedeelde bouwstenen** in `hems/plugins/_common/` (COP, flow, statuslabels,
  tokenbestand met mode `0600`). De registry slaat `_`-mappen over.
- `GET /api/heatpump` voor het paneel: actuele staat, dag- en seizoenscijfers en
  een 24-uursreeks.
- Tests voor parsing, model-agnostische degradatie, tokenverversing, 401-retry,
  429, setup zonder host, geheimstriping en de warmtepomp-API.

### Gewijzigd

- `ThermalState` wordt gevuld zodra een `HEAT_PUMP`-asset bestaat, ook als
  `heat_pump.enabled` uit staat. Meten staat daarmee los van besturen.
- De optimizer plant een warmtepomp alleen nog als het asset `SET_ON_OFF` heeft;
  de dead-man stuurt alleen `SG_READY` bij een passende capability.
- Een alleen-lezen warmtepomp telt mee in de baseload-forecast, zodat de MPC
  niet plant alsof ze niets verbruikt.
- Weheat-accountgegevens komen uitsluitend uit de wizard; het wachtwoord wordt
  nooit opgeslagen, tokens staan in `data/weheat-<adapter>.json`.

## [1.29.9] — 2026-12-02

### Gewijzigd

- `Allow_Remote` (register 228) is definitief alleen diagnostisch. De plugin
  blokkeert Remote Mode er niet meer op, toont geen waarschuwing meer in de
  preview en de knop **Allow_Remote aanzetten** is uit de UI verwijderd.
  De testmethoden forceren 228 niet meer.
- De API-actie `allow_remote` en de probe-optie `--set-allow-remote` blijven
  beschikbaar voor firmware waar 228 wél nodig is, maar zijn niet meer nodig
  voor normaal gebruik.

## [1.29.8] — 2026-12-02

### Opgelost

- Deye: wanneer register 24 twee batterij-ingangen meldt maar er maar één
  accu hangt, zijn `battery2_soc` en `battery2_voltage` nul. De adapter middelde
  die nul toch mee, waardoor de dashboard-SOC werd gehalveerd (65% werd 32%).
  De tweede accu wordt nu alleen meegeteld als er een geldige spanning of SOC
  is.

## [1.29.7] — 2026-12-02

### Opgelost

- Deye-laadtest: vóór 1109 wordt nu de SOC-grens (1110) op de maximale SOC
  gezet. Sommige firmware bewaart de laatst gezette grens; stond die nog op de
  reserve-SOC van een eerdere ontlaadtest, dan weigerde de omvormer te laden.
- De losse laadtest vraagt 600 W en 15 s en omzeilt de zero-export-laadlimiter,
  zodat de test niet vastloopt op de conservatieve 300 W-startstap.
- Het testresultaat toont nu ook `grid_charge_current` (128),
  `max_charge_current` (108) en `charge_current_limit` (212). Is 128 nul, dan
  meldt de test dat netladen daardoor niet kan.

## [1.29.6] — 2026-12-02

### Toegevoegd

- Deye-diagnostiek heeft nu losse knoppen **Test hold**, **Test laden** en
  **Test ontladen** in plaats van één gecombineerde test. Elke test duurt
  ongeveer 10 seconden, doet automatisch hold/release en toont het gemeten
  batterijvermogen, PV, netvermogen en `grid_charge_enable`.
- API: `action` ondersteunt naast `allow_remote` en `cycle` nu ook `hold`,
  `charge` en `discharge`.

## [1.29.5] — 2026-12-02

### Opgelost

- Deye Remote Mode: de arm-sequentie schrijft nu eerst 1100 en daarna
  opnieuw 1101/1104/1105/1109. Sommige firmware negeert 1104/1105/1109
  zolang 1100 nog 0 is; daardoor kon de batterij naar lokale regeling
  terugvallen ondanks een geslaagde `SET_POWER`.
- De Deye-test leest na elke stap de registers direct uit in plaats van de
  poll-cache, zodat de gemeten laad-/ontlaadwaarde bij de stap hoort.
- Deye gebruikt nu `1105=2` (pure vermogenssturing) voor laden en ontladen in
  plaats van `1105=5` (power+SOC). De SOC-bewaking gebeurt in software; op de
  geteste firmware bleek mode 5 laadopdrachten niet betrouwbaar toe te passen.
- `Allow_Remote` (228) is niet langer een harde blokkade. De plugin probeert
  1100 altijd en laat de effectiviteitsmonitor het resultaat bewaken.
- De Deye-diagnostiek leest nu ook `130` (netladen aan/uit) en `128`
  (netlaadstroom). De test meldt wanneer een laadtest niet kan omdat er geen
  PV-overschot is en netladen uit staat.

## [1.29.4] — 2026-12-02

### Toegevoegd

- Deye-diagnostiek heeft nu twee knoppen:
  - **Allow_Remote aanzetten** leest register 228, zet bits 14-15 op `11`,
    behoudt de lagere bits en leest terug.
  - **Test laden/ontladen** doet een korte hold/laad/ontlaadtest (300 W,
    8 s per stap) met automatische release en toont het resultaat als JSON.
- API: `POST /api/diagnostics/{adapter_id}/deye-test` met
  `action: allow_remote|cycle`.
- De test gebruikt een tijdelijke controller en vereist dat
  `control_enabled` uit staat. De test mag 1100 proberen ook als 228 (nog) op
  `10` staat; de productiebesturing blijft intussen geblokkeerd.

## [1.29.3] — 2026-12-02

### Opgelost

- Deye: de temperatuurregisters 540 (DC-transformator/omvormer) en 586
  (batterij) gebruiken een offset van 1000. De plugin decodeert nu
  `(raw / 10) - 100`, zodat 1250 als 25,0 °C en 1190 als 19,0 °C verschijnt in
  plaats van 125 °C en 119 °C.

### Toegevoegd

- Deye-probe: `--set-allow-remote` zet register 228 bits 14-15 gecontroleerd op
  `11` en leest terug; `--cycle` doet een laad- en ontlaadtest achter elkaar.
  Met `--force` kan een test zonder de 228-controle worden gedaan.

## [1.29.2] — 2026-12-02

### Opgelost

- Deye: `Allow_Remote` (register 228) is nu een voorwaarde, geen harde
  blokkade wanneer het register niet leesbaar is. Is 228 leesbaar en staat het
  op `10`, dan weigert de plugin nog steeds. Is 228 niet leesbaar, dan probeert
  de plugin `1100` alsnog en bewaakt de effectiviteitsmonitor het resultaat.
  Hiermee werkt Remote Mode ook op firmware/gateways waar 228 niet uitleesbaar
  is. `1100` blijft de daadwerkelijke Remote-Mode-activatie.

## [1.29.1] — 2026-12-02

### Opgelost

- Deye: gateways die elk 16-bit register byte-swappen (device type `0x0005`
  in plaats van `0x0500`) worden automatisch gedetecteerd en gecorrigeerd.
  De plugin controleert het nominale vermogen voordat zij de transportlaag
  omzet; wijkt alleen het device type af, dan wordt alleen de familie hersteld.
  Hierdoor wordt de SUN-12K-SG05LP3 ook via zo'n gateway als 3-fase LV
  herkend.

## [1.29.0] — 2026-12-02

### Toegevoegd

- Deye-plugin voor 3-fase LV- en HV-hybride omvormers. De plugin leest de
  identiteit uit registers 000-059 (device type, protocolversie, serienummer,
  firmware, rated power, MPPT/fases, batterij-ingangen en generatie) en kiest
  automatisch het familieprofiel. Eén plugin dekt daarmee meerdere modellen en
  firmwareversies.
- Byte-swap-detectie: gateways die elk 16-bit register byte-swappen (device type
  `0x0005` in plaats van `0x0500`) worden automatisch gecorrigeerd.
- Beide transporten: Modbus TCP (RS485-gateway, 502) en Solarman V5 (dongle,
  8899).
- Setupwizardvelden voor batterijcapaciteit, max. laad-/ontlaadvermogen,
  SOC-grenzen, reserve-SOC, Deye-CT als netmeter en optionele
  batterijbesturing.
- Read-only diagnostiek met registerblokken via
  `POST /api/diagnostics/{adapter_id}/registers`.
- Remote-Mode-controller (opt-in) met watchdog, heartbeat, write-whitelist,
  SOC-/vermogensclamps, zero-export-laadlimiter en effectiviteitsmonitor.
- Generieke capability-gating in de runtime: de optimizer plant alleen
  batterij/EV/warmtepomp/PV-curtailment als de adapter dat nu echt kan.
- Een offline batterij wordt niet meer in de optimalisatie gebruikt.

### Belangrijk

- Deye-besturing staat standaard uit. Zet `Allow_Remote` (register 228, bits
  14-15) in het omvormermenu aan voordat je `control_enabled` inschakelt.
- De plugin schrijft geen TOU- of configuratieregisters en doet in deze versie
  geen netladen.
- Voor de bekabelde Modbus TCP-route moet de WiFi-dongle verwijderd worden.
  Bij Solarman V5 is de dongle de transportlaag; zet dan de cloud uit.
- De Deye-CT mag alleen als netmeter worden gebruikt als hij op de hoofdvoeding
  zit; anders blijft de P1 de netmeter.

## [1.28.0] — 2026-12-02

### Verwijderd (breaking)

- De volledige Deye-integratie is verwijderd: plugin, modelprofielen,
  Solarman/Modbus-transports, de CT-netmeter-rol, de Deye-velden in de
  setupwizard, de Deye-limieten in de veiligheidslaag en de Deye-tests. Sinds
  1.27.0 was de plugin al read-only; nu is ook de leesintegratie weg.
- API: `POST /api/diagnostics/{adapter_id}/registers` en de Deye-specifieke
  setupvelden (`logger_serial`, `profile`, `ct_as_grid_meter`, `inverter_*`)
  bestaan niet meer.
- Dependency `pysolarmanv5` verwijderd.

### Verplaatst

- Het project staat vanaf nu op `https://github.com/KDCapital/KD-Energy-Control`.
  De oude repository blijft voorlopig bestaan, maar nieuwe installaties en
  updates gebruiken de nieuwe URL.

### Belangrijk

- Een bestaande `config.json` met een adapter van het type `deye` start niet
  meer: de registry slaat onbekende plugintypes over met een waarschuwing.
  Verwijder zulke adapters en hun assets via **Instellingen → Apparaten &
  adapters**.
- De verwijderde bestanden staan als backup in `_Removed/`, inclusief README en
  de volledige diff. De git-historie bevat ze ook.

## [1.27.0] — 2026-12-01

### Verwijderd

- Alle Deye-aansturing is verwijderd:
  - Remote Mode;
  - native batterijmodi;
  - TOU-schrijfacties;
  - mode-test-API's en testknoppen;
  - optimizer-koppeling naar Deye-modi.
- De Deye-plugin en het profiel zijn weer **read-only**.

### Behouden

- pluginstructuur, modelprofielen, transports en adaptercontract;
- volledige metingen van PV, net, load, batterij en temperatuur;
- registerblok uitlezen in de diagnostiek.

Een nieuwe communicatielaag tussen planner en plugin wordt apart opgebouwd.

## [1.26.1] — 2026-12-01

### Opgelost

- TOU-ontlading gebruikt nu `142 = 2` (Zero Export to CT) en de actieve
  TOU-slotflag `172 = 34` (Sell). Met `142 = 0` negeert de Deye de
  TOU-ontlaadprogramma’s.
- Hold probeert register `166` niet meer te wijzigen. De Deye accepteert die
  SOC-waarde niet; hold gebruikt `109 = 0`, TOU-power 0 en de actieve slotflag.
- De mode-test geeft nu readbacks van `109`, `127`, `128`, `130`, `142`,
  `146`, `154`, `166` en `172`.
- Na een test wordt 6 seconden gewacht voordat self-consumption wordt gemeten.

## [1.26.0] — 2026-12-01

### Gewijzigd

- Deye-batterijsturing heeft nu exact zes modi:
  - `self_consumption`
  - `hold`
  - `max_charge`
  - `charge`
  - `max_discharge`
  - `discharge`
- De modi gebruiken het actieve TOU-tijdslot en laten de overige vijf zoveel
  mogelijk staan.
- `charge`/`max_charge` schrijven `108`, `128`, `127`, `130` en de actieve
  TOU-slot-power/SOC/charge-enable.
- `discharge`/`max_discharge` schrijven `109`, `142=0`, de actieve
  TOU-slot-power en floor-SOC.
- De optimizer kiest automatisch tussen de zes modi op basis van plan,
  EV-vloer en batterijreserve.
- De losse testknoppen in de diagnostiek gebruiken de nieuwe modi en geven per
  test JSON met gemeten batterijvermogen.

## [1.25.6] — 2026-12-01

### Gewijzigd

- De charge-test laat de bestaande TOU-power (`154–159`) nu ongemoeid. Alleen
  `146 = 0` schakelt TOU tijdens laden uit.
- De test wacht nu op het gevraagde vermogen in plaats van op het eerste
  positieve/negatieve meetpunt. Daardoor wordt hij niet meer voortijdig
  hersteld voordat de Deye kan doorrampen.
- Na de test gaat de Deye nog steeds naar self-consumption; daarbij worden
  TOU-power en TOU-enable bewust op 0 gezet om oude 11 kW-vensters te neutraliseren.

## [1.25.5] — 2026-12-01

### Opgelost

- `charge_to_soc` zet nu `172 = 1` (grid charge enable voor TOU-slot 1).
  Je oude waarde `172 = 2` schakelde alleen generator-laden in, waardoor
  netladen niet startte.
- De charge- en TOU-tests controleren nu ook of het gemeten vermogen
  minimaal 50% van het gevraagde vermogen haalt. Een TOU-test van 2 kW
  slaagt dus niet meer bij −721 W.
- Na een test wordt `172` teruggezet naar de snapshotwaarde.

## [1.25.4] — 2026-12-01

### Opgelost

- Modustests wachten nu echt op het batterijvermogen in plaats van één meting
  na 8 seconden. De Deye heeft enkele seconden nodig voordat een mode zichtbaar
  wordt.
- `hold_discharge` wacht tot ontladen stopt; charge/TOU wachten op het
  verwachte teken van het batterijvermogen.
- Na elke test gaat de Deye expliciet naar **self-consumption**:
  `142=2`, `141=1`, `145=1`, `130=0`, `146=0`, TOU-power 0 en `109=max`.
- `normal` betekent nu echt self-consumption; de oude snapshot wordt alleen
  via **Herstel** of bij stoppen teruggezet.

## [1.25.3] — 2026-12-01

### Opgelost

- Deye TOU-tijden worden op 5 minuten afgerond. De inverter slaat `1757`
  bijvoorbeeld op als `1755`; de readback faalt daardoor niet meer.
- `hold_discharge` zet nu ook de TOU-ontlaadpower (`154–159`) op 0. De
  bestaande TOU-windows met 11 kW forceerden anders ontlading ondanks
  `109 = 0`.
- `charge_to_soc` zet TOU-ontlading uit en zero't `154–159` voordat grid-laden
  wordt gestart.
- De losse modustests controleren nu het werkelijke batterijvermogen en
  readback per modus.

## [1.25.2] — 2026-12-01

### Gewijzigd

- De volledige sweep-knop is vervangen door losse testknoppen:
  - **Test normaal**
  - **Test hold**
  - **Test laden**
  - **Test TOU-ontladen**
  - **Herstel**
- Elke test heeft een instelbare duur en vermogen en geeft één JSON-resultaat.
- De test herstelt automatisch na afloop.
- Nieuwe API: `POST /api/diagnostics/{adapter_id}/mode-test`.

## [1.25.1] — 2026-12-01

### Opgelost

- De volledige Deye-sweep gebruikt nu de juiste controllervelden
  `test_progress` en `test_result`. De UI bleef eerder op “starten” staan
  omdat zij nog naar `full_test_*` zocht.
- De voortgangsfase wordt nu correct getoond tijdens snapshot, normal,
  hold, charge, TOU en restore.

## [1.25.0] — 2026-12-01

### Herbouwd

- Deye-plugin opgesplitst in een schone **adapter** en **batterijcontroller**.
- Alle Remote-Mode-code is verwijderd. Er blijft één native controller over:
  - `normal`
  - `hold_discharge`
  - `charge_to_soc`
  - `tou_discharge`
- Eén gedeelde Modbus-lock voorkomt races tussen pollen en schrijven.
- Snapshot/restore omvat nu ook work mode en het volledige TOU-blok.
- Profiel staat op read/write; schrijven blijft per adapter opt-in.
- Eén **Volledige Deye-sweep** test profiel, verbinding, snapshot, normal,
  hold, charge, TOU en herstel.
- Oude Remote-Mode-API's en testknoppen zijn verwijderd.

### Belangrijk

- Geen externe watchdog.
- TOU/work-mode blijft coarse en moet op hardware worden gevalideerd.
## [1.24.2] — 2026-12-01

### Opgelost

- De volledige Deye-sweep wordt nu via `/diagnostics/{id}` gevolgd in plaats
  van `/native-status`; daardoor verdwijnt het valse “duurt te lang” nadat de
  test al klaar is.
- De sweep publiceert nu een voortgangsfase: `snapshot`, `normal`,
  `hold_discharge`, `charge`, `tou_discharge`, `restore`, `done`.
- De UI toont de actieve fase tijdens het wachten.

## [1.24.1] — 2026-12-01

### Toegevoegd

- Eén knop **Volledige Deye-sweep** in de diagnostiek.
- De sweep test achtereenvolgens:
  - profiel read/write;
  - verbinding en snapshot;
  - normal;
  - hold_discharge;
  - charge_to_soc;
  - TOU-ontlading;
  - herstel van alle registers.
- Het resultaat is één JSON-object met per test `ok`, readbackwaarden en
  gemeten batterijvermogen.

## [1.24.0] — 2026-12-01

### Toegevoegd

- Deye TOU-ontlading in kostenminimalisatie:
  - work mode `142 = 0` (Selling First / Export First);
  - TOU-venster met `148/149`, power `154` en floor-SoC `166`;
  - max. ontlaadstroom blijft via `109` begrensd;
  - na het venster worden work mode en TOU-snapshot hersteld.
- De optimizer kiest bij export-discharge in kostenminimalisatie voor deze
  TOU-modus in plaats van Remote Mode.
- Deye-profiel staat nu op `read_only: false`; schrijven blijft per adapter
  opt-in via **Profiel read/write · native batterijsturing**.
- Remote-Mode-ontlaadtest is uit de UI verwijderd; gebruik de TOU-regeling.

### Belangrijk

- TOU schrijft naar flash: alleen bij een gewijzigd venster.
- Zonder externe watchdog kan een crash tijdens een exportvenster de work mode
  en TOU actief laten.
- TOU-vensters moeten op echte hardware worden gevalideerd.
## [1.23.1] — 2026-12-01

### Opgelost

- De Remote-Mode-activatie wacht nu op de Deye in plaats van direct
  `1100` terug te lezen. Een readback van `0` is niet meer fataal; het
  werkelijke batterijvermogen bepaalt of de ontlaadtest slaagt.
- De ontlaadtest probeert het setpoint ook als `1100` kortstondig `0`
  teruggeeft.

## [1.23.0] — 2026-12-01

### Gewijzigd (breaking)

- **Laadvergoeding en ERE zijn nu volledig gescheiden.**
  - Nieuwe configuratiesectie `compensation` met `enabled`, `mode`,
    `rate_eur_kwh`, `dynamic_surcharge_eur_kwh`, `dynamic_surcharge_pct`,
    `dynamic_interval`, `backup_rate_eur_kwh` en `require_mid_meter`.
  - `ere` bevat alleen nog de Joulo-koppeling (`provider`, `api_token`,
    `base_url`, `price_url`, `refresh_interval_s`).
  - Bestaande configuratie wordt bij het laden automatisch gemigreerd; oude
    `ere.*`-velden (inclusief `dynamic_vat_pct`) verhuizen naar
    `compensation.*`.
- Grootboek en database: `ev_sessions.ere_eur` wordt `compensation_eur` en
  `ere_credits` wordt `compensation_credits`. Bestaande SQLite- en
  PostgreSQL-data wordt bij het openen omgedoopt; waarden en rijen blijven
  behouden.
- API: `POST /api/ere/compensation` is nu `POST /api/compensation/preview`.
  De declaratieparameter `apply_ere` is `apply_compensation`; sessies en
  declaraties leveren `compensation_eur` in plaats van `ere_eur`.
- UI: de laadvergoeding staat nu vóór de ERE-koppeling en heeft eigen labels.
  De declaratie toont **Laadvergoeding** in plaats van ERE.
- Home Assistant App-opties `ere_rate` en `ere_enabled` heten nu
  `compensation_rate` en `compensation_enabled`.

### Belangrijk

- Dit is een breaking change voor externe API-consumenten en voor
  `config.json`-velden. De app migreert bestaande configuratie en databases
  automatisch; maak voor de zekerheid een back-up van `config.json` en de
  database.
- De ERE-koppeling met Joulo leest alleen positie, openstaande verkopen en
  marktprijs. Zij beïnvloedt de laadvergoeding niet meer.

## [1.22.3] — 2026-12-01

### Opgelost

- De ontlaadtest gebruikt nu de bewezen Deye Remote-Mode-volgorde:
  `1105 = 2`, `1101 = 3600`, `1100` vroeg in de reeks en daarna `1109`.
  De vorige volgorde (`1105 = 5`, `1110 = 0`) activeerde de ontlading niet.
- `1109` wordt bij het herstellen via een korte wiggle (`1 → 0`) vrijgegeven.
- De test controleert na enkele seconden het werkelijke batterijvermogen en
  rapporteert nu **pass/fail** in plaats van alleen “test gestart”.
- De UI pollt de teststatus en toont het eindresultaat.

## [1.22.2] — 2026-12-01

### Gewijzigd

- Het ERE-vergoedingsveld **Btw op vergoeding (%)** heet nu
  **Toeslagpercentage (%)**. De berekening blijft
  `(marktprijs + vaste toeslag) × (1 + toeslagpercentage)`.
- Het configuratieveld `ere.dynamic_vat_pct` is hernoemd naar
  `ere.dynamic_surcharge_pct`. Een bestaande opgeslagen waarde wordt bij het
  laden automatisch omgezet.
- Het standaardpercentage is nu `0` in plaats van `21`, zodat een nieuwe
  installatie zonder toeslagpercentage start.
- De preview-API `POST /api/ere/compensation` geeft `surcharge_pct` terug in
  plaats van `vat_pct`.

## [1.22.1] — 2026-12-01

### Toegevoegd

- Twee Deye-testknoppen in de diagnostiek:
  - **Test laden 1 min** met de maximale ingestelde grid-laadstroom.
  - **Test ontladen 1 min** met de maximale ingestelde ontlaadstroom.
- De ontlaadtest gebruikt Deye Remote Mode met register `1109`
  (0,1%-eenheden van het nominale vermogen); daarna wordt de native snapshot
  hersteld.
- Nieuw endpoint `POST /api/diagnostics/{adapter_id}/native-test`.

### Opmerking

- De test duurt standaard 60 seconden en herstelt daarna automatisch.
- Zonder externe watchdog blijft een harde crash tijdens de test een risico.

## [1.22.0] — 2026-12-01

### Toegevoegd

- Deye native batterijsturing met drie modi:
  - `normal`
  - `hold_discharge`
  - `charge_to_soc`
- De optimizer kiest voor een Deye-batterij nu een native modus in plaats van
  een niet-ondersteund exact vermogen.
- EV-instelling **Batterij-ontlaadvloer voor EV (%)**: de EV mag de batterij
  gebruiken tot deze SOC; daaronder wordt ontladen geblokkeerd.
- Snapshot/restore van Deye-registers `109`, `127`, `128`, `130` en `146`.
- Diagnostiek-API en UI voor native modus, status en herstel.
- Native sturing is per Deye-adapter opt-in en standaard uit.

### Belangrijk

- Er is nog **geen externe watchdog**. Bij een harde crash kan de laatste
  native modus actief blijven. Schakel dit daarom alleen in als je dat risico
  bewust accepteert.
- De Deye-plugin blijft zonder native opt-in volledig read-only.

## [1.21.3] — 2026-11-29

### Toegevoegd

- In de laadvergoedingswizard staat nu een **actuele vergoeding** per kWh.
- De preview gebruikt de marktprijs van het huidige uur of kwartier en werkt
  direct met nog niet opgeslagen invullingen.
- Toont bij dynamisch: marktprijs, toeslag, btw-factor en of het back-uptarief
  actief is.
- Nieuw endpoint `POST /api/ere/compensation`.

## [1.21.2] — 2026-11-29

### Gewijzigd

- ERE-koppeling en laadvergoeding zijn nu twee aparte setups:
  - **ERE via Joulo**: Verbinden → Toegang → Status.
  - **Laadvergoeding**: Model → Controleren.
- Beide hebben een eigen **Huidige setup**-kaart en **Wijzig**-knop.
- De ERE-samenvatting toont geen vergoedingsvelden meer; de vergoeding heeft
  een eigen samenvatting.

## [1.21.1] — 2026-11-29

### Gewijzigd

- De toegangscode-optie is uit de Home Assistant App verwijderd en de App leest
  `auth_token` niet meer uit de App-opties. Een oude optiewaarde veroorzaakt
  daardoor geen loginprompt meer. `HEMS_AUTH_TOKEN` blijft optioneel beschikbaar
  voor Docker.
- E-Flux-vergoeding heeft nu een expliciete marktprijsinterval-keuze
  (**per uur** of **per kwartier**).
- De ERE-uitleg maakt duidelijk dat de marktprijs exclusief btw/opslag is, waar
  de vaste toeslag en btw voor dienen, en wanneer het back-uptarief wordt
  gebruikt.

## [1.21.0] — 2026-11-29

### Toegevoegd

- **Vergoedingen & ERE** vervangt de oude ERE/declaratie-ingang.
- E-Flux-vergoedingsmodel:
  - vast tarief per kWh;
  - dynamisch: (uurmarktprijs + vaste toeslag) × (1 + btw);
  - vast back-uptarief bij ontbrekende of nul marktprijs;
  - negatieve marktprijs = €0 energiedeel, toeslag en btw blijven gelden.
- Vergoeding wordt per EV-sessie tijdsgewogen berekend en als ERE-credit
  opgeslagen.
- Wizardstap **Vergoeding** toegevoegd; de samenvatting toont het gekozen model.

## [1.20.8] — 2026-11-29

### Gewijzigd

- Na een geslaagde Joulo-koppeling toont de ERE-pagina nu dezelfde
  **Huidige setup**-kaart als de contractwizard.
- De wizard wordt ingeklapt zodra een token is opgeslagen; **Wijzig setup**
  opent hem weer.
- De samenvatting toont de automatische koppeling en het automatische boekjaar.

## [1.20.7] — 2026-11-29

### Opgelost

- **Test & ververs** slaat nu eerst de configuratie op, zodat een nieuw
  ingevulde Joulo-token direct wordt gebruikt. Voorheen werd de oude,
  opgeslagen token getest.
- **Opslaan** blijft alleen opslaan; **Test & ververs** doet opslaan +
  ophalen in één actie.

## [1.20.6] — 2026-11-29

### Opgelost

- **Test & ververs** verstuurt nu een POST naar `/api/ere/refresh`; de knop
  gaf eerder “Method Not Allowed”.
- De ERE-status toont ook geblokkeerde ERE en de reden.
- De Joulo-koppeling is end-to-end getest met de echte API: positie, energie
  en config-tokenredactie werken.

## [1.20.5] — 2026-11-29

### Gewijzigd

- De aparte **Test Joulo**-knop is samengevoegd met **ERE verversen** tot
  **Test & ververs**. Eén actie controleert de token en haalt direct de
  ERE-positie, energie en marktprijs op.
- Het overbodige `/api/ere/test`-endpoint is verwijderd.

## [1.20.4] — 2026-11-29

### Gewijzigd

- Het ERE-boekjaar wordt automatisch bepaald op het huidige kalenderjaar.
  Het handmatige boekjaarveld is uit de wizard verwijderd.
- Bestaande boekjaarwaarden worden bij opslaan op `null` gezet.

## [1.20.3] — 2026-11-29

### Opgelost

- De Joulo-client gebruikte de basis-URL met een absolute pad; daardoor werd
  `/functions/v1/api` weggekapt en gingen requests naar de verkeerde URL.
  De volledige API-URL wordt nu correct opgebouwd.
- ERE is altijd ingeschakeld; de verplichte checkbox is verwijderd. Bestaande
  configuraties worden bij opslaan automatisch op `enabled = true` gezet.
- `Bearer `-tokens en `jpt_`-tokens werken beide.

## [1.20.2] — 2026-11-29

### Opgelost

- Joulo-tokens worden genormaliseerd: zowel `jpt_...` als
  `Bearer jpt_...` werkt. Voorheen werd `Bearer` dubbel toegevoegd.
- De ERE-status haalt nu ook de Joulo-energietotalen op (MID-kWh, totaal-kWh
  en ERE-credits).

## [1.20.1] — 2026-11-29

### Gewijzigd

- De ERE-pagina is omgebouwd naar dezelfde wizardstijl als de contractwizard:
  **Verbinden → Toegang → Status**.
- De handmatige ERE-tariefinvoer en handmatige providerkeuze zijn uit de UI
  verwijderd. De bestaande `rate_eur_kwh` blijft alleen als compatibiliteitsveld
  bestaan en wordt bij opslaan op `0` gezet.
- De ERE-status toont nu of Joulo gekoppeld is en de ERE-wizard heeft een
  eigen opslaan/test/ververs-flow.

## [1.20.0] — 2026-11-29

### Toegevoegd

- **Joulo ERE-integratie**: persoonlijke API-token, ERE-position, marktprijs,
  token-test en verversen.
- Instellingenpagina **ERE en declaratie** met Joulo-token, API-URL,
  verversinterval en boekjaar.
- API: `/api/ere`, `/api/ere/refresh`, `/api/ere/test`, `/api/ere/price`.
- De Joulo-token wordt door de config-API geredigeerd; een lege token bij
  opslaan behoudt de bestaande token.

### Opmerking

- De ERE-data wordt op verzoek en met cache opgehaald; er is nog geen
  periodieke achtergrondtaak.
- Het ERE-tarief en de declaratieberekening blijven de bestaande lokale
  configuratie gebruiken.

## [1.19.4] — 2026-11-29

### Opgelost

- De Deye-preview in de setupwizard toont nu **alle** meetwaarden in plaats van
  alleen de eerste 12.
- Load L1/L2/L3-spanning, -vermogen en afgeleide -stroom zijn nu zichtbaar in
  het testvenster.

## [1.19.3] — 2026-11-29

### Toegevoegd

- Deye loadport-registers: loadvermogen L1/L2/L3 (`650–652`), loadspanning
  L1/L2/L3 (`644–646`) en afgeleide loadstromen per fase.
- `TODO/DEYE_PLUGIN.md` met alle resterende werkzaamheden voor de Deye-plugin.

### Opmerking

- De loadregisters moeten nog tegen het display worden gecontroleerd.
- Per-fase loadlimiet-handhaving volgt nadat de metingen zijn gevalideerd.

## [1.19.2] — 2026-11-28

### Toegevoegd

- Effectieve netlimiet als minimum van de netbeheerder-aansluiting en de
  inverter netingang.
- Per-fase handhaving in de veiligheidsregelaar gebruikt nu de effectieve
  limiet; de status toont `inverter_limit_a` en `effective_limit_a`.
- De planner gebruikt de inverter netingang als extra totale import/exportcap.

### Nog niet actief

- Loaduitgangslimiet: alleen configuratie, omdat per-fase loadmetingen nog
  ontbreken.
- AC-side regeling en batterijsuppletie blijven uitgeschakeld tot de
  regelaar en externe fallback zijn gebouwd.

## [1.19.1] — 2026-11-28

### Gewijzigd

- Deye-velden eenduidig hernoemd:
  - `inverter_grid_fuse_a`
  - `inverter_grid_limit_a`
  - `inverter_load_fuse_a`
  - `inverter_load_limit_a`
  - `inverter_load_phases`
- Dubbele `grid_phases` en `voltage_v` uit de Deye-opties verwijderd;
  netfasen/spanning blijven in de siteconfiguratie.
- Diagnostiek gebruikt nu `inverter_limits` in plaats van `site_limits`.
- Oude 1.19.0-optienamen worden nog gelezen voor bestaande configuraties.

## [1.19.0] — 2026-11-28

### Toegevoegd

- Deye-setupvelden voor **netzekering**, **netlimiet**, **loadzekering** en
  **loadlimiet** per fase, plus net-/loadfasen en fasespanning.
- De effectieve limieten mogen niet boven de bijbehorende zekering liggen.
- `site_limits` in de Deye-diagnostiek met per-fase vermogenslimieten.
- API-velden voor setup en update van deze waarden.

### Opmerking

- Dit is de configuratie- en planningsbasis. De AC-side regelaar en
  per-fase handhaving moeten nog worden gekoppeld en getest.

## [1.18.0] — 2026-11-28

### Verwijderd

- Alle tijdelijke Deye Remote-Mode-experimenten zijn uit de adapter, API en
  diagnostiek verwijderd: 60-secondentest, heartbeat, setpoint, mode 1/3/5,
  sweep, fallback, directe EMS-test en grid-side-test.
- De Deye-diagnostiek behoudt alleen **Ruwe data**, **registerblok uitlezen**
  en **Remote Mode uitschakelen**.

### Resultaat

- De werkende Remote-Mode-registers zijn gedocumenteerd in de gesprekshistorie:
  `1100`, `1101`, `1104=1`, `1105=5`, `1109`, `1110`, `130`, `172`.
- De native watchdog is tijdens actief laden niet betrouwbaar gebleken; een
  externe fallback blijft nodig.
- Volgende stap: TOU/ERE, in overleg met de gebruiker.

## [1.17.4] — 2026-11-28

### Opgelost

- De fallback-test zet nu **vóór** Remote Mode een tijdelijke `108 = 6 A`
  maximum laadstroom. Met `108 = 0` weigerde de inverter de charge-modus te
  activeren, waardoor de test nooit bij de watchdog kwam.
- De oorspronkelijke `108`-waarde wordt na de test hersteld.

## [1.17.3] — 2026-11-28

### Opgelost

- Deye-writes worden nu met korte tussenpozen verstuurd. De OpenEMS-praktijk
  laat zien dat Deye snelle opeenvolgende writes kan negeren; dit kan de
  watchdog-write hebben beïnvloed.
- De fallback-test wacht expliciet tussen `108`, `172` en de laatste
  `1101`-watchdogwrite.

## [1.17.2] — 2026-11-28

### Opgelost

- De fallback-test armeert de watchdog nu **na** de laatste charge-writes
  (`108`, `172`). Eerdere writes kunnen `1101` resetten, waardoor de watchdog
  niet aftelde tijdens actief laden.

## [1.17.1] — 2026-11-28

### Opgelost

- De fallback-test gebruikt nu dezelfde +2%-doel-SOC als de werkende sweep en
  probeert Remote Mode bij een mislukte eerste activatie nog één keer na een
  korte reset. De vorige test stopte vóór de eigenlijke watchdogtest.

## [1.17.0] — 2026-11-28

### Toegevoegd

- **Fallback-test**: start 300 W laden met `108 = 6 A` als harde stroomcap,
  stopt de heartbeat opzettelijk en wacht 65 seconden. Daarna worden `1100`,
  `172`, `130`, `108` en het batterijvermogen gecontroleerd en direct
  opgeruimd.
- API: `POST /api/diagnostics/{adapter_id}/remote-fallback-test`.

### Veiligheid

- De test detecteert een charge-lek (`172/130` blijven actief) en herstelt
  daarna alle waarden.
- De noodstop kan de fallback-test voortijdig stoppen en opruimen.

## [1.16.2] — 2026-11-28

### Opgelost

- Remote Mode wordt nu **eerst** uitgeschakeld en pas daarna worden
  `172`, `130`, `1108`, `1105`, `1110` en `1111` gereset. Tijdens mode 5 kon
  Deye de charge-enable anders opnieuw actief maken.
- Als `1100` niet direct nul wordt, blijven de herhaalpogingen behouden.

## [1.16.1] — 2026-11-28

### Opgelost

- De noodstop schakelt nu ook `172` (charge enable) uit. Zonder die write kon
  Remote Mode na een laadsessie actief blijven.
- De sweepstatus onderscheidt nu “laden waargenomen maar stoppen mislukt” van
  “geen laden waargenomen”.

## [1.16.0] — 2026-11-28

### Toegevoegd

- **Setpoint-sweep** in mode 5: 0, 300, 600, 1000 en 0 W, elk ongeveer
  10 seconden. Per segment worden samples, steady-state, minimum en maximum
  opgeslagen.
- API: `POST /api/diagnostics/{adapter_id}/remote-charge-sweep`.

### Veiligheid

- Alleen bij SOC 25–96%, target-SOC +2%.
- Na de sweep worden setpoint, target-SOC, charge-enable, mode, Remote Mode en
  watchdog hersteld.

## [1.15.2] — 2026-11-28

### Opgelost

- De noodstop zet nu ook `1110` (target-SOC) op 0. Een achtergebleven
  mode-5-target verhinderde het uitschakelen.
- De batterij-laadtest schrijft nu ook `172 = 3` (grid + PV charge enable).
  Dit is de laad-enable die in de directe EMS-route wordt gebruikt.
- De observatietijd is verlengd naar 15 seconden, omdat de batterij in de
  vorige test pas na afloop leek te laden.

## [1.15.1] — 2026-11-28

### Opgelost

- De noodstop zet nu ook `1111` op 0. Een achtergebleven grid-setpoint
  verhinderde het uitschakelen van Remote Mode na de grid-side-test.
- De grid-side-test is uit de UI/API verwijderd.
- **Batterij-laadtest mode 5** toegevoegd met een negatief `1109`-setpoint.
  Dit is de gedocumenteerde Power+SOC-methode; de signed encoding uit 1.15.0
  maakt dit nu voor het eerst echt testbaar.

## [1.15.0] — 2026-11-28

### Opgelost

- Deye signed registers worden nu als **unsigned two’s-complement** geschreven.
  De fout “value not allowable” kwam van de Python Modbus-library, die
  negatieve waarden vóór verzending weigerde. `-125` wordt nu `65411`
  (`0xFF83`), `-25` wordt `65511` (`0xFFE7`).
- Hierdoor kan Remote Mode met negatieve `1109`- en `1111`-setpoints eindelijk
  op de inverter worden getest.

## [1.14.1] — 2026-11-28

### Toegevoegd

- **Grid-side-test** met `1104 = 2`, `1106 = 0`, een negatief `1111`-setpoint
  (standaard ongeveer 1,5 kW import), `1115 = 999` en
  `166`/`172`/`130` voor laden. Remote Mode wordt na 10 seconden uitgeschakeld
  en alle waarden worden hersteld.
- API: `POST /api/diagnostics/{adapter_id}/grid-side-test`.

### Verwijderd

- De directe EMS-laadtest is uit de UI/API verwijderd; de grid-side-test is de
  volgende onderzoeksrichting.

## [1.14.0] — 2026-11-28

### Toegevoegd

- **Directe Deye-laadtest** met beperkte laadstroom via de EMS-registers:
  `108`, `128`, `130`, `141`, `142`, `166`, `172` en `178`. De test gebruikt
  6 A, een target-SOC van +2% en duurt 10 seconden.
- De noodstop stopt nu ook een actieve directe laadopdracht en herstelt de
  oorspronkelijke EMS-waarden.

### Verwijderd

- De oude Remote-Mode-experimenten voor setpoint, mode 1, mode 3, mode 5,
  SOC+stroom en Power+SOC zijn uit de diagnostiek en API verwijderd. Alleen de
  heartbeat-test, de directe laadtest en de noodstop blijven over.

## [1.13.6] — 2026-11-28

### Opgelost

- Mode 5 (Power+SOC) schrijft `1110` nu altijd expliciet, ook als de target-SOC
  al gelijk was. Zonder die write werd Remote Mode niet actief.
- De write-log toont de geforceerde target-SOC-write.

## [1.13.5] — 2026-11-28

### Toegevoegd

- **Power+SOC-test**: `1105 = 5`, `1110` op +2% SOC en een **positief**
  `1109`-setpoint van ongeveer 300 W. Dit test of mode 5 een positief setpoint
  als laadrichting gebruikt wanneer de doel-SOC boven de huidige SOC ligt.
- API: `POST /api/diagnostics/{adapter_id}/remote-power-soc-test`.

### Veiligheid

- Testduur 5 seconden, maximaal 300 W setpoint.
- Noodstop schakelt eerst grid charge, stroom, power en mode uit.

## [1.13.4] — 2026-11-28

### Veiligheid en werking

- SOC-mode laadt op vol vermogen (waargenomen 7–10,7 kW). De SOC-test combineert
  nu `1105 = 3` met een stroombegrenzing `1108 = 57` (5,7 A) om het laadvermogen
  te beperken.
- De noodstop schrijft nu eerst `130 = 0`, `1108 = 0`, `1109 = 0` en `1105 = 2`
  voordat Remote Mode wordt uitgeschakeld. Dit stopt een actieve laadopdracht
  direct.
- Instellingen worden pas na het uitschakelen van Remote Mode hersteld.

## [1.13.3] — 2026-11-28

### Toegevoegd

- **SOC-laadtest**: `1105 = 3` (battery-side SOC mode), `1110` op ongeveer
  2% boven de huidige SOC, `1109 = 0`. Hiermee kan Deye zelf naar de doel-SOC
  laden zonder een negatief `1109`-setpoint.
- API: `POST /api/diagnostics/{adapter_id}/remote-soc-charge-test`.

### Veiligheid

- Alleen bij SOC boven 25%, doel-SOC boven de huidige SOC.
- Na afloop worden `1105`, `1110`, `130`, Remote Mode en watchdog hersteld.

## [1.13.2] — 2026-11-28

### Opgelost

- De laadstroomtest schakelt nu tijdelijk **grid charge** (`130 = 1`) in.
  Zonder deze enable werd `1108 = 57` alleen als stroomlimiet gebruikt en bleef
  de batterij ontladen.
- `130` wordt vóór de overige waarden teruggezet, zodat laden direct stopt.
- De test rapporteert de oorspronkelijke en herstelde `130`-waarde.

## [1.13.1] — 2026-11-28

### Toegevoegd

- **Laadstroomtest in mode 1**: `1105 = 1`, `1108 = 57` (5,7 A),
  `1110 = 1000`, `1109 = 0`. Dit omzeilt het door de firmware geweigerde
  negatieve `1109`-setpoint.
- API: `POST /api/diagnostics/{adapter_id}/remote-current-charge-test`.

### Veiligheid

- Laadstroomtest alleen 0,1–10 A, 5–15 seconden, SOC tussen 25% en 98%.
- Na afloop worden `1105`, `1108`, `1110`, setpoint, Remote Mode en watchdog
  hersteld.

## [1.13.0] — 2026-11-28

### Toegevoegd

- **Deye laadtest in mode 5** (`Power + SOC`) via de diagnostiek. De test zet
  tijdelijk `1105 = 5`, `1110 = 1000` en `1109 = -25` (ongeveer 300 W laden)
  voor 10 seconden, meet het batterijvermogen en herstelt daarna de
  oorspronkelijke mode en target-SOC.
- API: `POST /api/diagnostics/{adapter_id}/remote-charge-test`.

### Veiligheid

- Laadtest alleen tussen 1 en 300 W, 5–15 seconden, SOC tussen 25% en 98%.
- Na afloop worden setpoint, target-SOC, batterijmode, Remote Mode en watchdog
  hersteld.

## [1.12.4] — 2026-11-28

### Opgelost

- De heartbeat- en setpointtests schreven ook registers die al de juiste
  waarde hadden. Vooral het opnieuw schrijven van `1105`/`1109` kon Remote Mode
  direct weer uitschakelen. Ongewijzigde registers worden nu overgeslagen,
  net als in de werkende 60-secondentest.
- De teststatus bevat nu de daadwerkelijk uitgevoerde writes.

## [1.12.3] — 2026-11-28

### Opgelost

- Bij het uitschakelen van Remote Mode wordt nu ook `1104` teruggezet naar
  `0`. Een achtergebleven `1104 = 1` verhinderde op deze firmware dat een
  nieuwe Remote-Mode-sessie werd geactiveerd.
- De noodstop reset daarmee `1100`, `1101`, `1104` en `1109`.

## [1.12.2] — 2026-11-28

### Opgelost

- Bij het uitschakelen van Remote Mode wordt nu ook de watchdogwaarde
  (`1101`) teruggezet naar `65535`. Een achtergebleven waarde zoals `60` kon
  verhinderen dat een volgende Remote-Mode-sessie werd geactiveerd.
- De noodstop controleert en reset daarmee de volledige Remote-Mode-status.

## [1.12.1] — 2026-11-28

### Opgelost

- Remote Mode wordt nu met herhalingen uitgeschakeld en na elke poging
  gecontroleerd. De vorige test rapporteerde `passed` voordat de uitschakeling
  was bevestigd.
- **Remote Mode uitschakelen**-knop toegevoegd als noodstop.
- Heartbeat- en setpointtests rapporteren nu `remote_disabled`, de
  foutmeldingen en de waarde van `1100` vóór en na het uitschakelen.
- De setpointtest controleert na afloop opnieuw of Remote Mode echt uit is.

## [1.12.0] — 2026-11-28

### Toegevoegd

- **Remote Mode-heartbeattest**: houdt Remote Mode 2 minuten actief met
  setpoint `0`, ververst de 60-secondenwatchdog elke 10 seconden en controleert
  dat Remote Mode actief blijft.
- **Remote Mode-setpointtest**: tijdelijke test van +300 W laden of −300 W
  ontladen gedurende 10 seconden, met batterijvermogen-samples en automatische
  uitschakeling.
- Deye-profielveld `rated_power_w` (12 kW voor het SG05LP3-profiel) voor de
  setpointberekening.
- Veiligheid: setpointtest alleen tussen 1 en 300 W, 5–15 seconden, SOC boven
  25%, en altijd setpoint 0 + Remote Mode uit na afloop.

## [1.11.2] — 2026-11-28

### Opgelost

- De Remote-Mode-test leest de registers na het schrijven opnieuw tot de
  nieuwe waarde zichtbaar is. Voorheen kon de status de oude waarden tonen
  terwijl Remote Mode al actief was.
- De teststatus toont nu ook de resterende watchdogtijd en rapporteert de
  watchdogwaarde in `final_registers`.

## [1.11.1] — 2026-11-28

### Opgelost

- De Deye Remote-Mode-test schrijft nu eerst met Modbus **FC16** en valt
  daarna terug op **FC6**. Sommige Deye-firmware weigert FC6 met een
  `AcknowledgeError`.
- Ongewijzigde Remote-Mode-registers worden overgeslagen.
- Foutmeldingen bevatten nu het registeradres en beide schrijfmethoden.

## [1.11.0] — 2026-11-28

### Toegevoegd

- **Deye Remote Mode watchdog-test** in de diagnostiek. De test schrijft
  tijdelijk Remote Mode in met setpoint `0` en een watchdog van 60 seconden,
  wacht daarna op de automatische uitschakeling en herstelt Remote Mode als dat
  nodig is. Er wordt geen batterijvermogen aangestuurd.
- API: `POST /api/diagnostics/{adapter_id}/remote-mode-test` en
  `GET /api/diagnostics/{adapter_id}/remote-mode-test`.

### Veiligheid

- De test weigert als Remote Mode al actief is.
- Bij fouten of het stoppen van de adapter wordt setpoint 0 en Remote Mode uit
  geschreven.
- De test kan alleen handmatig vanuit **Ruwe data** worden gestart, na
  bevestiging.

## [1.10.2] — 2026-11-28

### Opgelost

- De diagnostiekmodal ververste elke 3 seconden en reset daarbij het
  registeradres, het aantal en het resultaat. Automatisch verversen staat nu
  standaard uit en is handmatig in te schakelen.
- Registervelden en het uitgelezen blok blijven bewaard bij verversen.

## [1.10.1] — 2026-11-28

### Toegevoegd

- **Registerblok-uitlezing** in de Deye-diagnostiek. Met **Ruwe data** kan een
  bereik zoals `1100–1163` of `146–177` worden uitgelezen, inclusief decimale en
  hexadecimale waarden.
- `POST /api/diagnostics/{adapter_id}/registers` voor read-only diagnostiek.
- Hiermee kunnen Remote-Mode- en TOU-registers vóór implementatie worden
  gecontroleerd.

## [1.10.0] — 2026-11-28

### Toegevoegd

- **Alfen Eve-plugin** voor Modbus TCP, inclusief status, vermogen, energie,
  L1–L3-stromen/spanningen, laadstroom, aan/uit en 1P/3P-fasekeuze.
- Alfen heartbeat en dubbele Eve Double-ondersteuning via unit-ID 1/2.
- De lader verschijnt onder **EV-lader → Alfen Eve** in de generieke wizard.

### Opmerking

- Zaptec is nog niet toegevoegd. De EVCC Zaptec-koppeling gebruikt een
  cloud-OAuth-API met accountgegevens en is zonder hardwarevalidatie niet
  betrouwbaar te implementeren. Zaptec-laders die OCPP ondersteunen kunnen via
  de bestaande OCPP-adapter worden gekoppeld.

## [1.9.2] — 2026-11-28

### Opgelost

- De CT-melding werd ook bij niet-Deye-apparaten getoond. Voor RAEDIAN en
  andere plugins verschijnt nu geen “geen CT-registers”-melding meer.

## [1.9.1] — 2026-11-28

### Opgelost

- RAEDIAN ondersteunt nu **Modbus RTU over TCP**, naast Modbus TCP en seriële
  RS485. Dit is de “Netwerk + RS485 + RTU”-variant uit EVCC, voor een
  RS485-naar-Ethernet-adapter die geen Modbus TCP levert.
- De wizard toont drie transporten: Modbus TCP, Modbus RTU over TCP en Modbus
  RTU via USB/RS485.

## [1.9.0] — 2026-11-28

### Toegevoegd

- **RAEDIAN NEO/NEX EV-laderplugin** volgens het lokale Modbus-protocol dat evcc
  gebruikt.
- Transporten: Modbus TCP (poort 502) en RS485/USB (standaard 9600 8N1).
- Lezen van status, vermogen, geladen energie, L1–L3-stromen en spanningen.
- Schrijven van max. laadstroom, start/stop en 1P/3P-fasekeuze.
- De EV-lader verschijnt in de generieke wizard onder **EV-lader → RAEDIAN** en
  wordt als EV-asset aan de app toegevoegd.

## [1.8.0] — 2026-11-28

### Toegevoegd

- **Bewerken** per adapter: dezelfde wizard wordt vooraf ingevuld met de huidige
  host, poort, transport, unit ID, logger-serial, model/profiel, token/API-versie,
  CT-optie en actief-status.
- `PUT /api/setup/devices/{adapter_id}` werkt een bestaande adapter bij zonder
  een dubbele adapter of dubbele assets aan te maken.
- De CT-optie kan later weer worden uitgezet; de Deye-CT-gridasset wordt dan
  verwijderd en de P1 blijft als netmeter.
- Wijzigingen worden live herladen; geen herstart nodig.

### Nog niet

- De **werkmodus van de Deye-omvormer** is geen app-instelling en blijft
  read-only. Schrijven naar werkmodus/TOU wordt pas toegevoegd na validatie op
  echte hardware.

## [1.7.0] — 2026-11-28

### Toegevoegd

- **Ruwe-data-inspecteur** per adapter: knop **Ruwe data** op de adapterkaart.
- `GET /api/diagnostics` en `GET /api/diagnostics/{adapter_id}` met een veilige,
  geredigeerde technische momentopname.
- Deye toont registeradressen, ruwe registers, gedecodeerde waarden, transport en
  profiel; HomeWizard toont de ruwe meetpayload en API-versie.
- De inspecteur ververst automatisch elke 3 seconden en heeft een kopieerknop
  voor de volledige JSON.
- Tokens, wachtwoorden en API-keys worden nooit in diagnostiek getoond.

## [1.6.0] — 2026-11-28

### Toegevoegd

- **Deye externe-CT-netmeter**: in de Deye-wizard kan de gebruiker bevestigen dat
  de drie CT-klemmen direct na de hoofdzekeringen zijn geplaatst. De plugin leest
  dan het Deye-gridvermogen (totaal en L1/L2/L3) en levert een echte
  `MeterReading` met fasecurrenten.
- De Deye-CT krijgt voorrang boven de HomeWizard P1 en voedt de veiligheidslaag.
  De P1 blijft fallback als de CT tijdelijk wegvalt.
- De CT-poll gebruikt een korter interval en een kortere stale-time zodat de
  veiligheidslaag tijdig terugvalt op de P1.
- De wizard toont na de test of de CT-registers gevonden zijn.

### Gewijzigd

- Deye-profiel uitgebreid met grid L1/L2/L3-vermogen (622–624) en
  netspanningen (598–600).
- Adapterprioriteit: een adapter kan een netmeter met hogere prioriteit leveren.

## [1.5.1] — 2026-11-28

### Opgelost

- De device-wizard bleef op “Laden…” staan wanneer de browser nog een oude
  `app.js` uit de cache gebruikte. Statische assets krijgen nu een versie-URL en
  `Cache-Control: no-cache, must-revalidate`.
- Als `/api/setup/categories` toch mislukt, toont de wizard nu de foutmelding in
  plaats van eindeloos te laden.

## [1.5.0] — 2026-11-28

### Toegevoegd

- **Deye hybride-omvormerplugin** met profielgestuurde modelondersteuning.
  Eerste profiel: `SUN-12K-SG05LP3-EU-SM2`, read-only en experimenteel.
- Transporten voor **Solarman V5-dongle** (TCP 8899) en **Modbus TCP /
  RS485-gateway** (TCP 502).
- Deye maakt PV- en batterij-assets aan; de P1 blijft de netmeter.
- **Generieke device-setupwizard**: apparaattype → merk → model → verbinding →
  controleren → toevoegen.
- HomeWizard P1 en Deye gebruiken dezelfde wizardmetadata; nieuwe merken kunnen
  zonder UI-wijziging worden toegevoegd.
- Declaratieve Deye-profielen onder `hems/plugins/deye/profiles/`.

### Gewijzigd

- Het apparaatoverzicht heeft een primaire wizard; ruwe adapters staan onder
  **Geavanceerd**.
- Nieuwe dependency: `pysolarmanv5` voor de Solarman-dongle.

## [1.4.3] — 2026-11-28

### Opgelost

- Een oude adapterwaarschuwing zoals “nog geen HomeWizard-meting” bleef in de
  systeemstatus staan nadat de meter al wel data leverde. Adapterwaarschuwingen
  worden nu per meetcyclus vervangen en verdwijnen automatisch zodra de meting
  succesvol is.
- De dashboardbanner toont daardoor geen verouderde metingswaarschuwing meer.

## [1.4.2] — 2026-11-28

### Gewijzigd

- Adapters en apparaten worden nu **live herladen** na toevoegen, verwijderen of
  wijzigen. Een herstart van de App is niet meer nodig.
- Voor het herladen worden schrijfbare apparaten eerst in een veilige stand
  gezet; daarna worden oude adapters gestopt en nieuwe gestart.
- `restart_required` is na een normale configuratiewijziging `false`; de UI toont
  geen herstartbanner meer.
- De API past `PUT /api/config`, `POST /api/discovery/add`, `DELETE /api/adapters`
  en `DELETE /api/assets` direct toe.

## [1.4.1] — 2026-11-28

### Toegevoegd

- Handmatige v1-toevoeging: kies bij **Apparaat toevoegen** een IP-adres en
  **API v1**; er is geen token of mDNS-detectie nodig.
- v2-certificaatdetectie probeert nu ook de bekende HomeWizard-hostnamen met
  volledige CA-validatie als de eerste certificaatleesactie geen bruikbare naam
  oplevert.

### Gewijzigd

- De handleiding beschrijft zowel de v1- als v2-koppelroute.

## [1.4.0] — 2026-11-28

### Toegevoegd

- **HomeWizard API v1** als tijdelijke/testroute naast API v2. v1 werkt via
  HTTP zonder token en vereist dat **Lokale API** in de HomeWizard-app aan staat.
- Discovery luistert naar zowel `_hwenergy._tcp` (v1) als `_homewizard._tcp` (v2)
  en toont de API-versie op de apparaatkaart.
- v1-apparaten kunnen met één klik worden toegevoegd; v2 behoudt de token- en
  certificaatflow.

### Gewijzigd

- De adapterkeuze ondersteunt nu expliciet `api_version` (`1` of `2`).
- De v2-certificaathostnaam wordt nog steeds automatisch uit het certificaat
  gelezen; v1 slaat TLS volledig over.

## [1.3.3] — 2026-11-28

### Opgelost

- HomeWizard-certificaatvalidatie leest nu de **werkelijke CN/SAN uit het
  certificaat** en gebruikt die exacte hostnaam voor de gevalideerde verbinding.
  De plugin is daardoor niet meer afhankelijk van de productnaam `HWE-P1` of
  `p1dongle` en werkt ook na een firmwarewijziging van HomeWizard.
- De koppeling zonder mDNS-serial is nu ook certificaat-gevalideerd: eerst wordt
  alleen de certificaatnaam gelezen, daarna gaat de tokenaanvraag over een
  verbinding die met de HomeWizard-CA en de juiste hostnaam is gevalideerd.

## [1.3.2] — 2026-11-28

### Toegevoegd

- **Verwijderknop** per adapter en per apparaat in **Instellingen → Apparaten & adapters**.
  Verwijderen gebeurt met bevestiging; de configuratie wordt opgeslagen en de App
  vraagt om een herstart.
- `DELETE /api/adapters/{id}` en `DELETE /api/assets/{id}`.

### Gewijzigd

- De standaardconfiguratie bevat geen lege DSMR-, OCPP-, Modbus-, HA-bridge- of
  SG-Ready-placeholders meer. Alleen de HomeWizard P1-plugin wordt nu gebruikt.
- Bij een upgrade worden uitgeschakelde placeholder-adapters zonder assets
  automatisch opgeruimd. Een echt geconfigureerde adapter blijft staan.
- De simulator en alle bijbehorende demo-assets blijven test-only.

## [1.3.1] — 2026-11-28

### Opgelost

- HomeWizard P1 gebruikte de API-productnaam `HWE-P1` als TLS-hostnaam, terwijl
  het certificaat `appliance/p1dongle/<serial>` gebruikt. De plugin normaliseert
  nu altijd naar `p1dongle`, inclusief bestaande configuraties en de
  koppelingsflow. Dit verhelpt de fout `Hostname mismatch` / `CERTIFICATE_VERIFY_FAILED`
  bij het uitlezen van de P1-meter.

## [1.3.0] — 2026-11-28

### Gewijzigd

- De productieconfiguratie start **zonder simulatiedevices**: alleen een lege
  woning, prijsdashboard en de uitnodiging om de HomeWizard P1 te koppelen.
- De simulator is nu een **test-only plugin**. Hij blijft voor automated tests en
  lokale ontwikkeling bestaan, maar wordt niet meer in de standaardconfiguratie
  of discovery-UI gebruikt.
- Bij een upgrade worden een bestaande simulator-adapter en alle bijbehorende
  assets (demo-grid, PV, batterij, EV, warmtepomp) automatisch verwijderd. Echte
  adapters en assets blijven staan.
- Zonder apparaten staat de runtime in **dry-run** en toont het dashboard een
  duidelijke “nog geen apparaat gekoppeld”-status.
- De HA App-optie `demo` is verwijderd; prijsbron en apparaten worden via de UI
  ingesteld.

## [1.2.0] — 2026-11-28

### Toegevoegd

- **Modulair device-pluginframework** met `PluginManifest`, `DiscoveredDevice`,
  `PairingResult` en automatische discovery van pluginmappen. Er is geen centrale
  adaptermap meer.
- **HomeWizard P1-plugin** voor de lokale API v2: mDNS-detectie, handmatig IP,
  optionele `/24`-subnet-scan, eenmalige tokenkoppeling met de fysieke P1-knop,
  certificaatvalidatie via de gebundelde HomeWizard CA en 1s-polling.
- Discovery-API en UI onder **Apparaten & adapters → Apparaat toevoegen**, met
  expliciete bevestiging voordat een meter wordt toegevoegd.
- Achtergronddetectie bij het opstarten en iedere vijf minuten.
- `docs/PLUGINS.md` en plugin-specifieke README.

### Gewijzigd

- Alle bestaande adapters (simulator, DSMR P1, OCPP, Modbus, HA-bridge, SG-Ready)
  worden via dunne built-in plugins geregistreerd.
- Een nieuwe slimme meter neemt bij een demo-installatie de bestaande
  simulator-`grid`-asset over; de simulator blijft voor PV/accu/EV beschikbaar.
- Home Assistant App-opties bevatten geen contract- of tariefvelden meer; die
  lopen via de prijsbron-wizard.

### Beveiliging en betrouwbaarheid

- HomeWizard-tokens en -metingen blijven lokaal; er is geen cloudkoppeling.
- De P1-plugin is read-only en levert bij een verouderde meting geen
  `MeterReading`; de dead-man's switch blijft actief.
- API v1 van HomeWizard wordt niet ondersteund; alleen v2 (HTTPS + token).

## [1.1.0] — 2026-11-28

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
