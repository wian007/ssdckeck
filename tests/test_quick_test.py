import json
from pathlib import Path

from ssdcheck import quick_test as qt_mod
from ssdcheck.quick_test import evaluate_quick
from ssdcheck.smart import parse_smart

FIX = Path(__file__).parent / "fixtures"


def _smart(name):
    return parse_smart(json.loads((FIX / name).read_text()))


def test_healthy_passes_quick():
    assert evaluate_quick(_smart("smart_healthy.json")).passed is True


def test_failed_health_fails_quick():
    r = evaluate_quick(_smart("smart_failed.json"))
    assert r.passed is False and any("health" in x.lower() for x in r.reasons)


def test_unknown_health_fails_quick():
    s = _smart("smart_healthy.json")
    s.health_passed = None
    r = evaluate_quick(s)
    assert r.passed is False and any("onbekend" in x.lower() for x in r.reasons)


def test_uncorrectable_fails_quick():
    s = _smart("smart_healthy.json")
    s.uncorrectable = 3
    assert evaluate_quick(s).passed is False


def test_pending_sectors_fails_quick():
    r = evaluate_quick(_smart("smart_pending.json"))
    assert r.passed is False and any("pending" in x.lower() for x in r.reasons)


def test_run_quick_test_dd_failure(monkeypatch):
    healthy = _smart("smart_healthy.json")
    monkeypatch.setattr(qt_mod, "read_smart", lambda dev: healthy)

    def fake_run(cmd, capture_output, text, timeout, check=False):
        class Result:
            stdout = ""
            stderr = ""
            returncode = 1 if cmd[0] == "dd" else 0

        return Result()

    monkeypatch.setattr(qt_mod.subprocess, "run", fake_run)
    result, smart = qt_mod.run_quick_test("/dev/sda")
    assert result.passed is False
    assert any("dd" in x.lower() for x in result.reasons)
    assert smart is healthy
