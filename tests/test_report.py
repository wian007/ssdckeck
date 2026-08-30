import json

from ssdcheck.report import save_report
from ssdcheck.types import (
    DiskIdentifiers,
    DiskResult,
    Grade,
    LongResult,
    QuickResult,
    SmartInfo,
)


def _result():
    ids = DiskIdentifiers(serial="SN123", wwn=None, fs_uuids=["abc-uuid"], ptuuid="pt-1")
    smart = SmartInfo("m", "SN123", None, 1, True, 10, 0, 0, 0, 99)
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


def test_save_report_writes_json_with_uuids(tmp_path):
    path = save_report(_result(), out_dir=tmp_path)
    data = json.loads(path.read_text())
    assert data["identifiers"]["serial"] == "SN123"
    assert data["identifiers"]["fs_uuids"] == ["abc-uuid"]
    assert data["grade"]["score"] == 9
    assert path.name.startswith("SN123")
    txt_path = path.with_suffix(".txt")
    assert txt_path.exists()
    assert "Redenen/Aftrek:" in txt_path.read_text()


def test_load_report_reconstructs_disk_result(tmp_path):
    from ssdcheck.report import load_report

    path = save_report(_result(), out_dir=tmp_path)
    loaded_recomputed = load_report(path, recompute=True)
    assert loaded_recomputed.identifiers.serial == "SN123"
    assert loaded_recomputed.grade.score == 10
    assert loaded_recomputed.wiped is True

    loaded_original = load_report(path, recompute=False)
    assert loaded_original.grade.score == 9


def test_save_report_with_img_saves_png(tmp_path):
    from PIL import Image

    dummy_img = Image.new("1", (100, 100), 1)
    path = save_report(_result(), out_dir=tmp_path, img=dummy_img)
    assert path.with_suffix(".png").exists()
