"""Orchestrator: detecteer USB-SSDs, test ze, beoordeel en print een label."""

import argparse
import datetime
import shutil
from pathlib import Path

from ssdcheck import config
from ssdcheck.disk_guard import UnsafeDeviceError, assert_safe_to_wipe
from ssdcheck.disk_watch import watch
from ssdcheck.grade import compute_grade
from ssdcheck.label_render import render_label
from ssdcheck.long_test import run_long_test
from ssdcheck.quick_test import run_quick_test
from ssdcheck.report import save_report
from ssdcheck.smart import collect_identifiers, read_smart
from ssdcheck.types import DiskResult, LongResult


def _now() -> str:
    """Geeft de huidige ISO-8601 tijdstempel als string."""
    return datetime.datetime.now().isoformat(timespec="seconds")


def _guard(device: str) -> None:
    """Valideer dat het apparaat niet op de denylist staat en veilig gewist mag worden."""
    assert_safe_to_wipe(device, denylist=config.BOOT_DISK_DENYLIST)


def _label_path(serial: str) -> Path:
    """Pad voor een niet-geprint label.

    Bewust naast de rapporten en niet in /tmp: het plaatje bevat schijf-ID's,
    /tmp is voor iedereen leesbaar, en schrijven daar botst met bestanden van
    een andere gebruiker (de tool draait als root, maar wordt door een gewone
    gebruiker gestart).
    """
    safe = "".join(c for c in serial if c.isalnum()) or "onbekend"
    config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return config.REPORT_DIR / f"label_{safe}.png"


def process_disk(name: str, *, dry_run: bool) -> DiskResult | None:
    """Voer de complete test-, beoordelings- en labelprintpijplijn uit voor een schijf."""
    device = f"/dev/{name}"
    try:
        _guard(device)
    except UnsafeDeviceError as e:
        print(f"GEWEIGERD {device}: {e}")
        return None

    identifiers = collect_identifiers(device)
    quick, smart_before = run_quick_test(device)
    smart_after, long_res, wiped = None, None, False

    if quick.passed:
        if dry_run:
            print(f"   (dry-run: destructieve test op {device} overgeslagen)")
        else:
            # TOCTOU: apparaatnamen worden hergebruikt, dus vlak voor het
            # wissen opnieuw controleren of dit nog steeds dezelfde,
            # veilige schijf is.
            try:
                _guard(device)
            except UnsafeDeviceError as e:
                print(f"AFGEBROKEN vlak voor wissen {device}: {e}")
                return None
            print(f"   destructieve test op {device} gestart ...")
            # Vanaf hier is de schijf overschreven. Ook als de test klapt moet
            # er een rapport en label komen, anders staat er een gewiste schijf
            # zonder enig spoor op de stapel.
            wiped = True
            try:
                long_res = run_long_test(device, smart_before.capacity_bytes)
            except Exception as e:
                long_res = LongResult(False, 0, 0, False, error=f"lange test afgebroken: {e}")
                print(f"   lange test klapte: {e}")
        smart_after = read_smart(device)
    else:
        print(f"   snelle test FAIL: {', '.join(quick.reasons)}")

    grade = compute_grade(smart_before, smart_after, quick, long_res)
    result = DiskResult(
        identifiers,
        smart_before,
        smart_after,
        quick,
        long_res,
        grade,
        wiped=wiped,
        timestamp=_now(),
    )

    img = render_label(result)
    saved_path = save_report(result, config.REPORT_DIR, img=img)
    if dry_run:
        print(f"   (dry-run: rapport en label opgeslagen in {saved_path.parent})")
    else:
        from ssdcheck.printer import print_label

        try:
            print_label(img)
        except Exception as e:  # printerfout mag de run niet stoppen
            print(f"   printen faalde ({e}); label blijft bewaard in {config.REPORT_DIR}")
    notes_summary = f" (aftrek/info: {', '.join(grade.notes)})" if grade.notes else ""
    print(
        f"   {identifiers.serial}: cijfer {grade.score}/10 "
        f"{grade.verdict} {grade.repairability}{notes_summary}"
    )
    return result


def check_tools(required: tuple[str, ...] = ("smartctl", "badblocks")) -> list[str]:
    """Geef de ontbrekende externe tools terug.

    Zonder smartctl leest de code geen SMART en zakt élke schijf de snelle test
    met 'health onbekend' — een gezonde schijf zou dan een FAIL-label krijgen.
    Daarom vooraf hard controleren in plaats van stilzwijgend fout labelen.
    """
    return [t for t in required if shutil.which(t) is None]


def scan_printers() -> None:
    """Zoek labelprinters en toon hoe je het adres vastlegt."""
    from ssdcheck.printer import find_printers

    print("Zoeken naar labelprinters (10s)...")
    hits = find_printers()
    if not hits:
        print("Niets gevonden. Staat de printer aan en is 'ie in bereik?")
        return
    for score, address, name in hits:
        print(f"  {address}  {name}   (zekerheid {score})")
    print(f"\nVastleggen in {config.DOTENV_PATH}:")
    print(f"  echo 'SSDCHECK_PRINTER_ADDRESS={hits[0][1]}' >> {config.DOTENV_PATH}")


def main() -> None:
    """CLI entrypoint voor de ssdcheck batch-runner en argument parser."""
    ap = argparse.ArgumentParser(description="SSD-checker met labelprint")
    ap.add_argument(
        "--dry-run", action="store_true", help="geen destructieve write, geen echte print"
    )
    ap.add_argument("--once", metavar="DEV", help="verwerk één apparaat (bv. sda) en stop")
    ap.add_argument("--scan", action="store_true", help="zoek naar labelprinters en stop")
    ap.add_argument(
        "--tui", action="store_true", help="start de interactieve Terminal User Interface (TUI)"
    )
    args = ap.parse_args()

    if args.tui:
        from ssdcheck.tui import run_tui

        run_tui()
        return

    if args.scan:
        scan_printers()
        return

    missing = check_tools()
    if missing:
        print(f"FOUT: ontbrekende tools: {', '.join(missing)}")
        print("Installeer met: sudo apt install smartmontools e2fsprogs")
        print(
            "(staan ze wel geinstalleerd? dan zit /usr/sbin niet in je PATH;"
            " draai via sudo of zet PATH=$PATH:/usr/sbin)"
        )
        raise SystemExit(1)

    if not args.dry_run and not config.PRINTER_ADDRESS:
        # Geen adres: dat mag, er wordt dan gescand. Wel even melden, want
        # scannen kost tijd bij elke schijf.
        print("Let op: geen printeradres ingesteld; de printer wordt gezocht.")
        print(
            f"Sneller: zet SSDCHECK_PRINTER_ADDRESS in {config.DOTENV_PATH}"
            " (overleeft sudo). Vind het adres met --scan."
        )

    if args.once:
        process_disk(args.once, dry_run=args.dry_run)
        return
    print("Wacht op SSDs... (Ctrl-C om te stoppen)")
    for event, name in watch():
        if event == "inserted":
            print(f"\ngedetecteerd: /dev/{name}")
            try:
                process_disk(name, dry_run=args.dry_run)
            except Exception as e:
                # Eén stukgelopen schijf mag de rest van de stapel niet blokkeren.
                print(f"   FOUT bij /dev/{name}: {e}")
            print("-> verwijder de schijf voor de volgende.")


if __name__ == "__main__":
    main()
