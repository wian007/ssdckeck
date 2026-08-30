from ssdcheck.types import DiskIdentifiers, DiskResult, Grade, QuickResult, SmartInfo


def test_grade_holds_score_and_repairability():
    g = Grade(score=9, verdict="PASS", repairability="OK")
    assert g.score == 9 and g.verdict == "PASS" and g.repairability == "OK"


def test_disk_result_optional_fields_default_none():
    ids = DiskIdentifiers(serial="S1", wwn=None)
    smart = SmartInfo("m", "S1", None, 1, True, 0, 0, 0, 0, 100)
    r = DiskResult(
        ids,
        smart,
        None,
        QuickResult(True),
        None,
        Grade(8, "PASS", "OK"),
        wiped=False,
        timestamp="t",
    )
    assert r.smart_after is None and r.long is None
