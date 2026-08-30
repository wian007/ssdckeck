# ssdcheck — SSD-checker met automatische labelprint & hardware-diagnose

Test een stapel losse SATA-SSDs via een USB-SATA-kabel en print per schijf een
label (28×89 mm) met een cijfer 1–10, PASS/FAIL, aftrekredenen en reparabel-status uit een
123inkt LW650 Bluetooth-labelprinter.

> ⚠️ **Vibecode-disclaimer**
>
> Dit project is "vibecoded" — grotendeels gegenereerd met een AI-assistent
> op basis van gesprek, niet regel-voor-regel met de hand
> geschreven en review. Gebruik op **eigen risico**. Er zijn geen garanties op
> correctheid, veiligheid of geschiktheid voor welk doel dan ook.
>
> 🔥 **De lange test is DESTRUCTIEF: hij overschrijft de héle schijf en wist
> alle data.** Controleer altijd zélf welk apparaat je aansluit. De ingebouwde
> veiligheidsguards zijn een hulpmiddel, geen vangnet — verkeerd apparaat =
> onherstelbaar dataverlies.

---

## ⚡ Snel starten (TUI)

Het startscript configureert automatisch de virtual environment, installeert dependencies en start de interactieve TUI met de juiste sudo-rechten:

```bash
./start.sh
```

---

## 🖥️ Alles-in-één TUI Dashboard

De TUI biedt 4 overzichtelijke tabbladen:

1. **`[1] ⚡ Live Monitor`**:
   * Automatische herkenning van aangesloten USB-SSDs (en melding bij lege 0B-adapters).
   * SMART-parameters (wear/levensduur %, power-on hours, reallocated & pending sectors).
   * **Live I/O Feedbackbox**: Real-time Gelezen/Geschreven GB, actuele doorvoersnelheid (MB/s) en visuele voortgangsbalk (`[████░░]`).
   * **Live `dmesg -w` venster**: Real-time USB/SCSI detecties en hardware-events.
   * **Applicatielog**: Volledig overzicht van lopende testen en Bluetooth-prints.
2. **`[2] 📜 Geschiedenis & Herprinten`**:
   * Doorzoek eerdere testrapporten.
   * Herprint direct een fysiek label met `[P]` of `[Enter]`.
3. **`[3] 🔬 Hardware Diagnose & Kernel Log Stream`**:
   * **Split View**: Hardware diagnose aan de linkerkant, interactieve scrollbare `dmesg -w` logstream aan de rechterkant.
   * **Controller Status**: Herkent Safe-Mode / ROM Panic (Phison SATAFIRM S11, SM2258, Realtek, Maxio, etc.).
   * **⚡ USB Stroommeting (Power Meter)**: Druk op **`[I]`** om het gemeten stroomverbruik in mA te kiezen/typen via een handige meerkeuzelijst.
   * **NAND Flash Gezondheid**: Program/Erase fails, bad blocks en celslijtage.
   * **SATA PHY / Communicatie**: UltraDMA CRC fouten (slechte/losse kabel).
   * **Live Kernel Log & Decoder**: Scroll direct door kernelberichten (`[↑/↓/PgUp/PgDn]`), zet auto-scroll aan/uit (`[Space]`), wis de buffer (`[C]`) of open de diepere dmesg foutdecoder popup met **`[D]`**.
   * **Acties**: Voer analyse uit (`[A]`), voer stroommeting in (`[I]`) of start een ATA hardware-zelftest (`[S]` / `[L]`).
4. **`[4] 🖨️ Printer Scanner & Beheer`**:
   * Scan op Bluetooth labelprinters (`[S]`).
   * Sla het adres met één druk op de knop op in `.env` (`[Enter]`).
   * Stuur een test-afdruk (`[T]`).

---

## 🛡️ Veiligheid & Foutafhandeling

* **Direct stoppen bij schijffout**: `badblocks` draait met `-e 1`. Zodra de allereerste bad block of write-error valt, stopt de test per direct om verdere slijtage te voorkomen.
* **Direct stoppen bij lostrekken van de schijf**: Wordt de USB-kabel tijdens de test losgetrokken, dan detecteert de tool dit binnen 200 ms, termineert direct het schrijfproces en reset zichzelf fris naar standby.
* **Bootschijfbescherming**: Weigert hardnekkig interne schijven (nvme, gemount, non-USB).

---

## 🛠️ Standalone CLI Tools

Naast de TUI zijn er handige standalone tools beschikbaar:

```bash
# Vorige labels herprinten via de commandline
./reprint_label.py --list
./reprint_label.py --serial <serienummer>
./reprint_label.py --latest

# Live I/O monitor voor een specifiek block-device
./monitor_sda.sh sda
```

---

## 🖨️ Printerinstellingen (123inkt LW650)

| Instelling | Waarde |
|---|---|
| GATT-characteristic | `…ff02` (service `ff00`), write-without-response |
| Protocol | TSPL II, **ongecomprimeerde** `BITMAP …,0,` |
| Resolutie | 203 dpi (8 dots/mm) |
| Labelafmetingen | 28×89 mm (700×224 px canvas, 90° geroteerd) |
| Horizontale offset | 16 dots |

---

## 🧪 Tests draaien

```bash
.venv/bin/pytest
```
*71 unit tests dekken guards, SMART-parsing, scoring, hardware diagnose, dmesg decodering, label rendering en I/O flows.*
