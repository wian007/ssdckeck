import json
from pathlib import Path

from ssdcheck import smart as smart_mod
from ssdcheck.smart import parse_smart

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / name).read_text())


def test_parse_healthy():
    s = parse_smart(_load("smart_healthy.json"))
    assert s.model == "Samsung SSD 860 EVO 500GB"
    assert s.serial == "S3Z1NB0K123456"
    assert s.wwn == "5 9528 123456789"
    assert s.capacity_bytes == 500107862016
    assert s.health_passed is True
    assert s.power_on_hours == 1200
    assert s.reallocated_sectors == 0
    assert s.pending_sectors == 0
    assert s.uncorrectable == 0
    assert s.percent_life_remaining == 97


def test_parse_failed_reads_error_counts():
    s = parse_smart(_load("smart_failed.json"))
    assert s.health_passed is False
    assert s.reallocated_sectors == 240
    assert s.pending_sectors == 16
    assert s.uncorrectable == 12
    assert s.percent_life_remaining == 4


def test_missing_wwn_is_none():
    s = parse_smart(_load("smart_pending.json"))
    assert s.wwn is None


def test_read_smart_falls_back_to_sat(monkeypatch):
    calls = []
    healthy = (FIX / "smart_healthy.json").read_text()

    def fake_run(cmd, capture_output, text, timeout, check=False):
        calls.append(cmd)

        class Result:
            stdout = ""
            stderr = ""
            returncode = 0

        r = Result()
        # Eerste poging zonder -d faalt (lege json), tweede met -d sat lukt
        if "-d" in cmd:
            r.stdout, r.returncode = healthy, 0
        else:
            r.stdout, r.returncode = "{}", 2
        return r

    monkeypatch.setattr(smart_mod.subprocess, "run", fake_run)
    s = smart_mod.read_smart("/dev/sda")
    assert s.serial == "S3Z1NB0K123456"
    assert any("-d" in c for c in calls)  # fallback is geprobeerd


def test_collect_identifiers_walks_lsblk_tree(monkeypatch):
    healthy = (FIX / "smart_healthy.json").read_text()
    lsblk_out = json.dumps(
        {
            "blockdevices": [
                {
                    "name": "sda",
                    "uuid": None,
                    "ptuuid": "PT-1234",
                    "children": [
                        {"name": "sda1", "uuid": "uuid-aaa", "ptuuid": None},
                        {"name": "sda2", "uuid": "uuid-bbb", "ptuuid": None},
                    ],
                }
            ]
        }
    )

    def fake_run(cmd, capture_output, text, timeout, check=False):
        class Result:
            stdout = ""
            stderr = ""
            returncode = 0

        r = Result()
        if cmd[0] == "lsblk":
            r.stdout, r.returncode = lsblk_out, 0
        else:  # smartctl
            r.stdout, r.returncode = healthy, 0
        return r

    monkeypatch.setattr(smart_mod.subprocess, "run", fake_run)
    ids = smart_mod.collect_identifiers("/dev/sda")
    assert ids.serial == "S3Z1NB0K123456"
    assert ids.fs_uuids == ["uuid-aaa", "uuid-bbb"]
    assert ids.ptuuid == "PT-1234"
