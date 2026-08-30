#!/usr/bin/env python3
"""Script om een label van een eerder testresultaat opnieuw te printen."""

import argparse
import sys
from pathlib import Path

from ssdcheck import config
from ssdcheck.label_render import render_label
from ssdcheck.report import load_report


def find_reports(query: str | None = None) -> list[Path]:
    """Zoek rapporten in de reports/ map, gesorteerd van nieuw naar oud."""
    report_dir = config.REPORT_DIR
    if not report_dir.exists():
        return []

    files = sorted(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not query:
        return files

    # Check of query een direct bestandspad is
    direct_path = Path(query)
    if direct_path.is_file() and direct_path.suffix == ".json":
        return [direct_path]

    # Zoek op serienummer of bestandsnaam (case-insensitive)
    query_lower = query.lower()
    matches = [f for f in files if query_lower in f.name.lower()]
    return matches


def list_available_reports() -> None:
    """Print een overzicht van de meest recente opgeslagen testrapporten naar de console."""
    reports = find_reports()
    if not reports:
        print(f"Geen rapporten gevonden in {config.REPORT_DIR}")
        return
    print(f"Beschikbare rapporten in {config.REPORT_DIR}:")
    for i, path in enumerate(reports[:15], 1):
        try:
            result = load_report(path, recompute=True)
            g = result.grade
            reasons = f" ({', '.join(g.notes)})" if g.notes else ""
            print(
                f"  [{i}] {result.identifiers.serial:16} | {result.smart_before.model[:22]:22} | "
                f"Cijfer: {g.score}/10 {g.verdict:4} | {result.timestamp}{reasons}"
            )
        except Exception as e:
            print(f"  [{i}] {path.name} (kon niet laden: {e})")


def main() -> None:
    """CLI entrypoint voor het zoeken en opnieuw afdrukken van testlabels."""
    ap = argparse.ArgumentParser(description="Herprint een label van een vorig testresultaat.")
    ap.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Serienummer, bestandsnaam of pad naar het .json rapport (standaard: meest recente)",
    )
    ap.add_argument(
        "--dry-run",
        "--preview",
        action="store_true",
        help="Niet printen via Bluetooth, maar opslaan als PNG-afbeelding",
    )
    ap.add_argument(
        "--list", action="store_true", help="Toon een lijst met eerdere testrapporten en sluit af"
    )
    ap.add_argument(
        "--keep-original-grade",
        action="store_true",
        help="Behoud oorspronkelijke beoordeling i.p.v. herberekend met nieuwste regels",
    )
    args = ap.parse_args()

    if args.list:
        list_available_reports()
        return

    matches = find_reports(args.target)
    if not matches:
        if args.target:
            print(f"Geen rapport gevonden voor: '{args.target}'")
        else:
            print(f"Geen rapporten gevonden in {config.REPORT_DIR}")
        print("\nGebruik '--list' om alle beschikbare rapporten te bekijken.")
        sys.exit(1)

    target_path = matches[0]
    if len(matches) > 1 and args.target:
        print(
            f"Meerdere rapporten gevonden voor '{args.target}'. Meest recente gekozen: {target_path.name}"
        )
    else:
        print(f"Rapport geladen: {target_path.name}")

    recompute = not args.keep_original_grade
    try:
        result = load_report(target_path, recompute=recompute)
    except Exception as e:
        print(f"Fout bij laden van {target_path}: {e}")
        sys.exit(1)

    g = result.grade
    print("\nGegevens voor label:")
    print(f"  Serienummer : {result.identifiers.serial}")
    print(f"  Model       : {result.smart_before.model}")
    print(f"  Cijfer      : {g.score}/10 ({g.verdict}, {g.repairability})")
    if g.notes:
        print(f"  Redenen     : {', '.join(g.notes)}")
    print(f"  Datum test  : {result.timestamp}")

    img = render_label(result)

    if args.dry_run:
        out_path = config.REPORT_DIR / f"reprint_{result.identifiers.serial}.png"
        img.save(out_path)
        print(f"\n[Dry-run] Label succesvol gerenderd en opgeslagen in:\n  {out_path}")
    else:
        print("\nBezig met verzenden naar labelprinter...")
        from ssdcheck.printer import print_label

        try:
            print_label(img)
            print("✓ Label succesvol afgedrukt!")
        except Exception as e:
            fallback = config.REPORT_DIR / f"reprint_{result.identifiers.serial}.png"
            img.save(fallback)
            print(f"FOUT bij printen: {e}")
            print(f"Het label is als afbeelding opgeslagen in: {fallback}")
            sys.exit(1)


if __name__ == "__main__":
    main()
