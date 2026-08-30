from ssdcheck import config
from ssdcheck.label_render import render_label
from ssdcheck.types import (
    DiskIdentifiers,
    DiskResult,
    Grade,
    LongResult,
    QuickResult,
    SmartInfo,
)


def _result():
    ids = DiskIdentifiers(serial="S3Z1NB0K123456", wwn="5 9528 1")
    smart = SmartInfo(
        "Samsung SSD 860 EVO 500GB", ids.serial, ids.wwn, 500107862016, True, 1200, 0, 0, 0, 97
    )
    return DiskResult(
        ids,
        smart,
        smart,
        QuickResult(True),
        LongResult(True, 1, 0, False),
        Grade(9, "PASS", "OK"),
        wiped=True,
        timestamp="2026-08-29T12:00:00",
    )


def test_label_has_correct_dimensions():
    img = render_label(_result())
    assert img.size == (config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX)


def test_label_render_does_not_crash_on_fail():
    r = _result()
    r.grade = Grade(2, "FAIL", "DEFECT")
    img = render_label(r)
    assert img.size == (config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX)


def test_label_handles_unknown_wear():
    r = _result()
    r.smart_before.percent_life_remaining = None
    img = render_label(r)
    assert img.size == (config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX)
