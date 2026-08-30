import json
from pathlib import Path

from ssdcheck.grade import compute_grade
from ssdcheck.smart import parse_smart
from ssdcheck.types import LongResult, QuickResult

FIX = Path(__file__).parent / "fixtures"


def _smart(name):
    return parse_smart(json.loads((FIX / name).read_text()))


def test_healthy_scores_high_and_ok():
    g = compute_grade(
        _smart("smart_healthy.json"),
        _smart("smart_healthy.json"),
        QuickResult(True),
        LongResult(True, 1, 0, False),
    )
    assert g.score >= 9 and g.verdict == "PASS" and g.repairability == "OK"


def test_quick_fail_scores_low_and_no_long():
    g = compute_grade(
        _smart("smart_failed.json"), None, QuickResult(False, ["SMART-health = FAILED"]), None
    )
    assert g.score <= 3 and g.verdict == "FAIL"


def test_pending_cleared_after_rewrite_is_repaired():
    before = _smart("smart_pending.json")  # pending = 8
    after = _smart("smart_pending.json")
    after.pending_sectors = 0
    after.reallocated_sectors = 8  # netjes herverdeeld
    g = compute_grade(before, after, QuickResult(True), LongResult(True, 1, 0, False))
    assert g.repairability == "GEREPAREERD"


def test_persistent_uncorrectable_is_defect():
    before = _smart("smart_pending.json")
    after = _smart("smart_failed.json")  # blijft fout
    g = compute_grade(before, after, QuickResult(True), LongResult(False, 1, 5, False))
    assert g.repairability == "DEFECT" and g.verdict == "FAIL"


def test_surviving_pending_after_test_is_defect():
    before = _smart("smart_healthy.json")  # schoon vooraf
    after = _smart("smart_healthy.json")
    after.pending_sectors = 4
    g = compute_grade(before, after, QuickResult(True), LongResult(True, 1, 0, False))
    assert g.repairability == "DEFECT" and g.verdict == "FAIL"
    assert any("pending" in n.lower() for n in g.notes)


def test_wear_critical_only_is_defect():
    s = _smart("smart_healthy.json")
    s.percent_life_remaining = 5  # < WEAR_CRITICAL_PCT
    g = compute_grade(s, s, QuickResult(True), LongResult(True, 1, 0, False))
    assert g.repairability == "DEFECT" and g.verdict == "FAIL"


def test_clean_drive_stays_ok_not_repaired():
    s = _smart("smart_healthy.json")
    g = compute_grade(s, s, QuickResult(True), LongResult(True, 1, 0, False))
    assert g.repairability == "OK"


def test_score_deductions_included_in_notes():
    s = _smart("smart_healthy.json")
    s.power_on_hours = 40000
    s.reallocated_sectors = 20
    s.percent_life_remaining = 70
    g = compute_grade(s, s, QuickResult(True), LongResult(True, 1, 0, False))
    assert g.score < 10
    assert any("POH" in n for n in g.notes)
    assert any("realloc" in n for n in g.notes)
    assert any("wear" in n for n in g.notes)
