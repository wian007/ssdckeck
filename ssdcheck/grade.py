"""Beoordelingslogica: berekent een cijfer 1-10, PASS/FAIL verdict en repareerbaarheidsstatus.

De score start bij 10 en kent aftrek toe voor risicofactoren zoals hoge power-on hours,
slijtage (wear level), herverdeelde sectoren en slechte blokken.
"""

from ssdcheck import config
from ssdcheck.types import Grade, LongResult, QuickResult, SmartInfo


def _score_and_deductions(after: SmartInfo, long: LongResult | None) -> tuple[int, list[str]]:
    """Bereken het cijfer (1-10) en een lijst met toelichtingen op de aftrekpunten."""
    score = 10.0
    deductions: list[str] = []

    life = after.percent_life_remaining
    if life is not None:
        if life < config.WEAR_CRITICAL_PCT:
            score -= 6
            deductions.append(f"wear <10%: {life}% (-6)")
        elif life < 100:
            pts = (100 - life) / 100 * 3  # tot -3 voor slijtage
            score -= pts
            if pts >= 0.3:
                deductions.append(f"wear {life}% (-{pts:.1f})")

    poh = after.power_on_hours or 0
    if poh > config.POH_PENALTY_START:
        pts = (poh - config.POH_PENALTY_START) / config.POH_PENALTY_PER
        score -= pts
        if pts >= 0.3:
            poh_k = round(poh / 1000)
            deductions.append(f"POH {poh_k}k u (-{pts:.1f})")

    realloc = after.reallocated_sectors or 0
    if realloc > 0:
        pts = (realloc / config.REALLOC_STEP) * config.REALLOC_PENALTY_PER
        score -= pts
        deductions.append(f"realloc {realloc} (-{pts:.1f})")

    if (after.pending_sectors or 0) > 0 or (after.uncorrectable or 0) > 0:
        score -= 5
        parts = []
        if (after.pending_sectors or 0) > 0:
            parts.append(f"pending {after.pending_sectors}")
        if (after.uncorrectable or 0) > 0:
            parts.append(f"uncorrectable {after.uncorrectable}")
        deductions.append(f"{', '.join(parts)} (-5)")

    if after.health_passed is False:
        deductions.append("SMART-health = FAILED")

    if long and (not long.passed):
        score = min(score, 2)
        deductions.append("lange test gefaald (max 2)")

    final_score = max(1, min(10, round(score)))
    return final_score, deductions


def _score(after: SmartInfo, long: LongResult | None) -> int:
    """Hulpfunctie om uitsluitend de numerieke score te berekenen."""
    score, _ = _score_and_deductions(after, long)
    return score


def _repairability(before: SmartInfo, after: SmartInfo | None, long: LongResult | None) -> str:
    """Bepaal de repareerbaarheid door SMART vóór en ná de test te vergelijken.

    Returns:
        "OK" als de schijf al gezond was.
        "GEREPAREERD" als pending sectoren na het herschrijven succesvol zijn hersteld.
        "DEFECT" als er blijvende fouten, verify-mismatches of kritieke slijtage zijn.
    """
    if after is None:  # lange test niet gedraaid (quick fail)
        return "DEFECT"
    persistent_bad = (
        (after.uncorrectable or 0) > 0
        or (after.pending_sectors or 0) > 0
        or after.health_passed is False
        or (long is not None and not long.passed)
        or (
            after.percent_life_remaining is not None
            and after.percent_life_remaining < config.WEAR_CRITICAL_PCT
        )
    )
    if persistent_bad:
        return "DEFECT"
    had_issue = (before.pending_sectors or 0) > 0 or (before.reallocated_sectors or 0) > 0
    healed = (after.pending_sectors or 0) == 0
    if had_issue and healed:
        return "GEREPAREERD"
    return "OK"


def compute_grade(
    before: SmartInfo, after: SmartInfo | None, quick: QuickResult, long: LongResult | None
) -> Grade:
    """Combineer alle testresultaten tot een definitief Grade object met cijfer en oordeel."""
    if not quick.passed:
        score = min(3, _score(before, None))
        return Grade(score=score, verdict="FAIL", repairability="DEFECT", notes=list(quick.reasons))
    target = after or before
    score, deductions = _score_and_deductions(target, long)
    repair = _repairability(before, after, long)
    verdict = "FAIL" if (repair == "DEFECT" or score <= 3) else "PASS"
    return Grade(score=score, verdict=verdict, repairability=repair, notes=deductions)
