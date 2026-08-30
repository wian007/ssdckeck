# Handover — ssdcheck

Stand per 2026-08-29. Alles op `master`, werkboom schoon, **60 tests groen**
(`. .venv/bin/activate && pytest -q`).

## Wat dit is

CLI-tool die losse SATA-SSDs via een USB-SATA-kabel test (destructief: de
schijf wordt overschreven en dus gewist) en per schijf een 28×89 mm label uit
een 123inkt LW650 BLE-labelprinter laat komen, met cijfer 1–10, PASS/FAIL en
reparabel-status.

Ontwerp: `docs/superpowers/specs/2026-08-29-ssd-checker-labelprint-design.md`
Plan: `docs/superpowers/plans/2026-08-29-ssd-checker-labelprint.md`

## Status: implementatie compleet

Alle modules gebouwd via TDD, elk apart spec- en kwaliteits-gereviewd.

| Module | Doet |
|---|---|
| `disk_watch.py` | insert/remove-detectie van USB-schijven (poll `lsblk`) |
| `disk_guard.py` | **veiligheidscheck**: weigert bootschijf, niet-USB, gemount |
| `smart.py` | SMART lezen/parsen (met `-d sat` bridge-fallback) + identifiers |
| `quick_test.py` | niet-destructieve screening (pure `evaluate_quick` + IO-runner) |
| `long_test.py` | destructieve `badblocks -w` + output-parser |
| `grade.py` | cijfer 1–10, `OK`/`GEREPAREERD`/`DEFECT`, PASS/FAIL |
| `label_render.py` | label → PNG met QR van het serienummer |
| `printer.py` | BLE naar de LW650 (TSPL II) + printerscan |
| `report.py` | JSON + tekstrapport naar `reports/` |
| `main.py` | orchestrator, CLI (`--once`, `--dry-run`, `--scan`) |

## Eerste echte run: geslaagd tot dusver

Op 2026-08-29 draaide de eerste volledige run op een **SATA SSD (1 TB)** (`sda`):

```
sudo SSDCHECK_PRINTER_ADDRESS=... .venv/bin/python -m ssdcheck.main --once sda
```

Guard gepasseerd, snelle test geslaagd (SMART werd via de bridge gelezen), en
`badblocks -w -s -t random -p 0 /dev/sda` liep met een constante **204 MB/s**.
Nog niet geverifieerd: of het eindlabel er daadwerkelijk uit komt na afloop.

Gebruik:
```bash
sudo .venv/bin/python -m ssdcheck.main --once sda --dry-run   # wist niets
sudo .venv/bin/python -m ssdcheck.main --once sda             # DESTRUCTIEF
sudo .venv/bin/python -m ssdcheck.main                        # hele stapel
```
Draai altijd eerst de dry-run en controleer de uitvoer voordat je wist.

### Verbeterpunt: voortgang is onzichtbaar

`long_test.run_long_test` roept `badblocks` aan met `capture_output=True`,
waardoor de `-s`-voortgangsindicator wordt opgeslokt. Op een schijf van 1 TB
staart de gebruiker uren naar niets. Een run duurt ruwweg 2× de schijfgrootte
gedeeld door de doorvoer (schrijfronde + verify-leesronde).

Tussentijds is de voortgang wel af te leiden uit de kernel-teller — let op de
**kolomnummers**, veld 3 is `sectors read` en veld 7 is `sectors written`
(elk 512 bytes):

```bash
awk '{print "geschreven GB:", $7*512/1e9, " gelezen GB:", $3*512/1e9}' /sys/block/sda/stat
```

Betere oplossing: `badblocks` regel voor regel meelezen (`stdout=PIPE`,
`bufsize=1`) en de voortgang doorgeven, in plaats van de uitvoer te bufferen.

## Kritieke kennis (niet opnieuw uitzoeken)

### LW650 BLE-protocol — empirisch gemeten, leidend boven documentatie

| | |
|---|---|
| characteristic | `00000000-0000-0000-0000-00000000ff02` (service `ff00`) |
| protocol | TSPL II, **ongecomprimeerde** `BITMAP …,0,` |
| resolutie | 203 dpi |
| printkop | 28 mm = 224 dots → label wordt 90° gedraaid geprint |
| x-offset | 16 dots (linkerrand valt buiten de printbare zone) |
| lengte | 700 dots (gemeten ~710 bruikbaar van theoretisch 711) |
| bit-polariteit | 0 = zwart |
| chunks | 180 bytes, 20 ms pauze |

⚠️ De `labelife`-driver kent een `LW650XL_PRO`, maar dat is een **ander model**
(300 dpi, 109 mm kop, verplichte LZO-compressie). Die waarden werken hier niet.

Herkalibreren voor andere hardware: draai `spikes/spike_ble_print.py`,
`spike_calibrate.py`, `spike_offset.py`, `spike_ycal.py` op volgorde en zet de
uitkomsten in `config.py`. De labelbreedte moet een 8-voud zijn — `printer.py`
weigert anders de job.

### Valkuilen die al zijn opgelost (niet opnieuw introduceren)

- **`sudo` wist de omgeving.** Daarom leest `config.py` ook een `.env`
  (gitignored). Een echte omgevingsvariabele wint; `.env` vult aan.
- **`smartctl`/`badblocks` staan in `/usr/sbin`**, wat niet in de gebruikers-
  PATH zit. Zonder `smartctl` zou élke schijf onterecht FAIL krijgen, dus
  `main.py` doet een preflight-check met PATH-hint.
- **TOCTOU:** de kernel hergebruikt namen als `sda`. `assert_safe_to_wipe`
  draait daarom twee keer: bij binnenkomst én vlak vóór de destructieve test.
- **Label na een crash:** als de lange test klapt is de schijf al overschreven,
  dus er wordt hoe dan ook een rapport + label geproduceerd.
- **Terugval-PNG staat in `REPORT_DIR`, niet `/tmp`** (bevat schijf-ID's, en
  /tmp gaf permissiefouten).
- **Pending sectoren die de destructieve rewrite overleven ⇒ `DEFECT`**, niet
  "OK" — een volledige herschrijf hoort ze op te lossen.

## Afspraken met de gebruiker

- **Nederlands** in code, commits, comments en gesprek.
- Git-identiteit: `wian <info@renosoft.nl>`.
- **Niet in de repo:** printer-Bluetooth-adres (via `.env`) en echte schijf-ID's
  (`reports/` is gitignored). E-mailadres in commits mag wél.
- README draagt een **vibecode-disclaimer**; de repo gaat mogelijk naar GitHub.
- Werkwijze: superpowers-skills (brainstorming → writing-plans →
  subagent-driven-development), TDD, kleine commits.

## Bekend, niet opgelost

- `disk_guard._load_tree` gooit `JSONDecodeError` in plaats van
  `UnsafeDeviceError` als `lsblk` faalt (faalt wel veilig: stopt de boel).
- `run_quick_test` start `smartctl -t short` fire-and-forget; de uitslag wordt
  niet uitgelezen. De echte controle is de lange test.
- Een schijfnaam die tussen twee polls wordt hergebruikt is niet te
  onderscheiden — vandaar de dubbele guard.
- De adapter meldde zich ooit als `gUerneS ot` (byte-swapped "Ugreen Sto"), een
  bekende eigenaardigheid van sommige USB-SATA-bruggen.
