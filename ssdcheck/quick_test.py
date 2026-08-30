"""Niet-destructieve initiële screeningstest voor SSDs.

Evalueert de SMART-status, start een korte zelftest en voert een directe
leestest uit over de eerste 100 MB om defecte schijven direct uit te sluiten.
"""

import subprocess

from ssdcheck.smart import read_smart
from ssdcheck.types import QuickResult, SmartInfo


def evaluate_quick(smart: SmartInfo) -> QuickResult:
    """Evalueer SMART-gezondheid en tel kritieke attributen (uncorrectable/pending)."""
    reasons = []
    if smart.health_passed is None:
        reasons.append("SMART-health onbekend/onleesbaar")
    elif smart.health_passed is False:
        reasons.append("SMART-health = FAILED")
    for label, val in (
        ("uncorrectable", smart.uncorrectable),
        ("pending sectoren", smart.pending_sectors),
    ):
        if val and val > 0:
            reasons.append(f"{label}: {val}")
    return QuickResult(passed=not reasons, reasons=reasons)


def run_quick_test(device: str) -> tuple[QuickResult, SmartInfo]:
    """Voer de snelle screeningstest uit op het opgegeven blokapparaat."""
    smart = read_smart(device)
    result = evaluate_quick(smart)
    if not result.passed:
        return result, smart
    # Korte zelftest starten (fire-and-forget; badblocks in de lange test is de echte check).
    subprocess.run(
        ["smartctl", "-t", "short", device], capture_output=True, text=True, timeout=60, check=False
    )
    # Steekproef-leestest: eerste 100 MB moeten leesbaar zijn.
    rd = subprocess.run(
        ["dd", f"if={device}", "of=/dev/null", "bs=1M", "count=100", "iflag=direct"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if rd.returncode != 0:
        result = QuickResult(False, ["leestest (dd) faalde"])
    return result, smart
