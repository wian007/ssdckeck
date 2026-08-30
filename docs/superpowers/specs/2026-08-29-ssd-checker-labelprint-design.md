# SSD-checker met automatische labelprint — Ontwerp

**Datum:** 2026-08-29
**Status:** Goedgekeurd, klaar voor implementatieplan

## Doel

Een stapel losse SSDs één voor één controleren via een USB-naar-SATA-kabel
(ASMedia ASM1153-bridge) en per schijf automatisch een label uit de 123inkt
LW650 Bluetooth-labelprinter laten komen. Het testen is bewust **destructief**:
de schijven worden in dezelfde handeling getest én gewist zodat ze klaar zijn
voor hergebruik/verkoop.

## Uitgangspunten en context

- **Werkomgeving:** Linux, alles in **Python** (één runtime; `python3` aanwezig).
- **USB-SATA:** ASMedia ASM1153-bridge, verschijnt als USB-blokapparaat (`sda`,
  transport `usb`). Interne schijf is een NVMe (`nvme0n1`) — die mag het script
  **nooit** aanraken.
- **Printer:** 123inkt LW650, een Labelife/Aimo-Quyin BLE-labelprinter (meldt
  zich als `Icon: printer`). Praat TSPL II over BLE GATT. Geen standaard
  CUPS-driver. Het Bluetooth-adres wordt **niet** in de repo vastgelegd, maar via
  omgevingsvariabele `SSDCHECK_PRINTER_ADDRESS` meegegeven (of via BLE-scan
  autogedetecteerd).
- **Labels:** 28×89 mm (adreslabel), printresolutie 203 dpi → ≈ 224×711 px.
- **Rechten:** ruwe schijftoegang en `smartctl` vereisen sudo/root.

### Referenties voor het BLE-printgedeelte

- `pyphomemo` (Phomemo M110, zelfde Aimo/Quyin TSPL II-familie, Python + Bleak) —
  basis om op voort te bouwen.
- `thermal-label/labelife` (TypeScript) — autoritatieve referentie voor de
  LW650-specifieke details (device-key `LW650XL_PRO`, TSPL II bitmap-framing).
- `0xMH/fichero-printer` (Python + Bleak) — tweede reverse-engineering-referentie.

## Workflow (per schijf, volautomatisch)

1. **Detecteer** een nieuw ingeklikte USB-SATA-schijf: poll `lsblk` en reageer op
   een USB-apparaat dat verschijnt met grootte > 0.
2. **Veiligheidsguard (kritiek):** ga alleen door als het apparaat
   USB-transport heeft, **niet** de interne NVMe/bootschijf is, en niet gemount
   is. Anders: hard stoppen, nooit wissen.
3. **SMART-basismeting** (`smartctl -a`, met `-d sat`/`-d sat,auto` fallback voor
   de ASM1153-bridge): model, serienummer, capaciteit, health, power-on hours,
   herverdeelde/pending sectoren, wear level, media errors.
4. **Identifiers vastleggen (vóór wipen!):** serienummer, WWN en bestaande
   filesystem-/partitie-UUID's via `blkid`/`lsblk`. Deze worden in het rapport
   bewaard omdat de destructieve test de UUID's vernietigt.
5. **Snelle test** (niet-destructief, om schijven uit te sluiten): SMART-health,
   kritieke attributen (herverdeeld/pending/uncorrectable) op 0, korte zelftest
   (`smartctl -t short`) en een steekproef-leestest. Zakt de schijf → **FAIL-label**,
   klaar (geen destructieve test).
6. **Lange test** (destructief, alleen als snelle test slaagt): één
   `badblocks -w`-pass over de héle schijf (wist de data, test elke cel en
   betrapt nep-capaciteit). Daarna SMART opnieuw uitlezen: nieuwe fouten of
   herverdelingen? Aantal passes is instelbaar (default 1, SSD-slijtagevriendelijk).
7. **Grade:** combineer SMART (vóór + ná) en testresultaten → een **cijfer 1–10**,
   een **repareerbaarheid-verdict** en PASS/FAIL, met wear% en power-on hours ter
   info. Zie sectie "Scoring en repareerbaarheid".
8. **Label renderen** (PIL, 28×89 mm @ 203 dpi): model + capaciteit,
   serienummer, QR-code van het serienummer, **cijfer 1–10**, PASS/FAIL,
   **reparabel/niet-reparabel**, wear/uren, datum + "gewist".
9. **Printen** via BLE naar de LW650.
10. **Rapport loggen:** JSON + leesbaar tekstlog per schijf, weggeschreven naar
    disk, gekoppeld op serienummer.
11. Meld "schijf verwijderen", wacht op verwijdering, ga door naar de volgende.

## Componenten

Kleine, los-testbare units met heldere interfaces:

| Unit | Verantwoordelijkheid | Afhankelijkheden |
|------|----------------------|------------------|
| `disk_watch` | Insert/remove-events van de USB-SATA-schijf leveren (iterator) | `lsblk` |
| `disk_guard` | **Kritieke veiligheidscheck**: USB-transport, niet de bootschijf, niet gemount. Raiset bij onveilig. | `lsblk`, mount-info |
| `smart` | `smartctl` draaien en parsen naar een dataclass (identiteit + attributen); identifiers (serial/WWN/UUID) verzamelen | `smartctl`, `blkid` |
| `quick_test` | Screeninglogica → pass/fail + redenen | `smart`, `smartctl -t short`, leestest |
| `long_test` | Destructieve schrijf+verify met voortgang → resultaat | `badblocks` |
| `grade` | SMART (vóór+ná) + tests combineren tot cijfer 1–10, repareerbaarheid en PASS/FAIL | — |
| `label_render` | Pure functie: resultaat → 28×89 mm PNG (met QR, cijfer, reparabel-status) | `pillow`, `qrcode` |
| `printer` | **Risicovol:** BLE-transport naar LW650, gerenderd label sturen | `bleak` |
| `report` | JSON + tekstlog per schijf persistent opslaan | — |
| `main` | Orchestrator-loop die alles bekabelt; volautomatisch | alle bovenstaande |

## Data flow

```
disk_watch → device path
  → disk_guard (afbreken bij onveilig)
  → smart (basismeting + identifiers vastleggen)
  → quick_test
      ├─ fail → label_render(FAIL) → printer + report → klaar
      └─ pass → long_test (destructief)
                → smart (nameting)
                → grade
                → label_render → printer + report
```

## Scoring en repareerbaarheid

De `grade`-unit produceert per schijf drie samenhangende uitkomsten.

### Cijfer 1–10

Heuristiek (start op 10, aftrek voor risicofactoren; harde ondergrens bij echte
defecten):

- **Slijtage / wear level (life remaining):** ~100% → geen aftrek; lineair minder
  naarmate minder levensduur resteert. Onder een drempel (bv. < 10%) zwaar
  afgestraft.
- **Power-on hours:** oplopende aftrek voor sterk gebruikte schijven.
- **Herverdeelde sectoren:** aftrek per herverdeling; veel/oplopend → laag cijfer.
- **Pending / uncorrectable sectoren, media errors:** zware aftrek.
- **Uitkomst lange test (verify):** mismatch of capaciteitsmismatch → hard naar
  een 1–2 (defect).

Een schijf die de snelle test niet haalt of onherstelbare fouten heeft, eindigt
onderin (1–3). Een gezonde, weinig gebruikte schijf zonder fouten scoort 9–10.
De exacte drempels worden in het implementatieplan vastgelegd en zitten in één
configuratieblok zodat ze makkelijk te tunen zijn.

### Repareerbaarheid

Bepaald door SMART **vóór** en **ná** de destructieve `badblocks -w`-rewrite te
vergelijken (de volledige herschrijf kan pending sectoren forceren om herverdeeld
te worden):

- **Repareerbaar / gerepareerd:** er waren pending/twijfelachtige sectoren die na
  de rewrite zijn opgelost of stabiel herverdeeld, er zijn géén nieuwe
  uncorrectable errors bijgekomen, en er is nog reserveruimte (spare area)
  beschikbaar. De schijf is na de wipe weer bruikbaar.
- **Niet repareerbaar:** uncorrectable errors blijven of lopen op, SMART-health
  blijft falen, de reserveruimte is uitgeput, of de verify blijft mismatchen.
- **N.v.t.:** schijf was al gezond (geen defecten om te repareren) — het label
  toont dan simpelweg "OK".

Repareerbaarheid en cijfer worden samen op het label en in het rapport getoond.

## Foutafhandeling

- **Guard faalt** → luid afbreken, **nooit** wissen. Dit is de belangrijkste
  veiligheidsgrens.
- **SMART niet leesbaar via bridge** → `-d sat,auto` proberen; lukt het niet dan
  "SMART onbekend" → behandelen als FAIL (geen blind vertrouwen).
- **Schijf losgetrokken tijdens test / testfout** → ERROR-label + log, door naar
  de volgende.
- **BLE-print faalt** → retry; daarna PNG opslaan + pad naar console zodat de run
  niet verloren gaat (later herprinten).
- **Geen destructieve write** zonder geslaagde guard én geslaagde snelle test.

## Testen

- **Unit-tests** met opgenomen `smartctl`-fixtures voor parser + grade-logica.
- **`label_render`**: golden-PNG / dimensiechecks, draait zonder hardware.
- **`disk_guard`**: tests met nep-`lsblk`-data die bevestigen dat de bootschijf,
  gemounte apparaten en niet-USB-apparaten worden geweigerd.
- **`printer`/BLE**: handmatige spike + mock-transport; het enige deel dat echte
  hardware nodig heeft.
- **Dry-run-modus**: alles behalve de echte destructieve write en de echte
  BLE-send (rendert label naar bestand, print niet fysiek).

## Fase 0 — BLE-spike (eerst doen)

Voordat de pijplijn wordt gebouwd: één hardgecodeerd label naar de LW650 printen
over BLE (basis `pyphomemo`, LW650-details uit labelife). Dit dekt het grootste
onbekende risico af — of de Python-BLE-transport écht met deze printer praat.

## Systeemvereisten

- Systeem: `sudo apt install smartmontools e2fsprogs` (`badblocks` zit in
  `e2fsprogs`); optioneel `f3` voor nep-capaciteitsdetectie.
- Python: `bleak`, `pillow`, `qrcode`.
- Draait met sudo (ruwe schijftoegang + `smartctl`).

## Privacy / niet-lekken

- Het printer-Bluetooth-adres komt uit `SSDCHECK_PRINTER_ADDRESS`, niet uit de
  broncode.
- De map `reports/` (bevat echte serienummers, WWN's en UUID's van geteste
  schijven) staat in `.gitignore` en wordt nooit gecommit.
- Testfixtures gebruiken uitsluitend verzonnen serienummers/UUID's.
- Git-commits gebruiken bewust het e-mailadres `info@renosoft.nl` (toegestaan door
  de eigenaar). Wat níet in de repo hoort: printer-adres en echte schijf-ID's.

## Bewust buiten scope (YAGNI)

- Meerdere schijven tegelijk / meerdere kabels parallel.
- CUPS/Bluetooth-Classic-printpaden (de printer is BLE).
- ATA Secure Erase via de bridge (ASM1153 geeft ATA-securitycommando's vaak niet
  door; `badblocks -w` wist afdoende voor dit doel).
- Grafische UI — het is een terminalworkflow.
