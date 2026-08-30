import pytest

from ssdcheck import main as main_mod
from ssdcheck.disk_guard import UnsafeDeviceError
from ssdcheck.types import DiskIdentifiers, LongResult, QuickResult, SmartInfo

# Vastleggen vóór de autouse-fixture 'm vervangt, zodat de preflight-tests
# de echte implementatie kunnen onderzoeken.
_real_check_tools = main_mod.check_tools


def _smart(**kw):
    d = {
        "model": "m",
        "serial": "SN1",
        "wwn": None,
        "capacity_bytes": 1000,
        "health_passed": True,
        "power_on_hours": 10,
        "reallocated_sectors": 0,
        "pending_sectors": 0,
        "uncorrectable": 0,
        "percent_life_remaining": 99,
    }
    d.update(kw)
    return SmartInfo(**d)


@pytest.fixture(autouse=True)
def _tools_present(monkeypatch):
    """Tests draaien ongeacht of smartctl op deze machine staat.

    Tests die de preflight-check zelf onderzoeken overschrijven dit gewoon.
    """
    monkeypatch.setattr(main_mod, "check_tools", list)


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """Bedraad alle afhankelijkheden met mocks; geeft een call-log terug."""
    calls = {"guard": [], "long": 0, "printed": 0, "saved": []}

    def guard(device, *, denylist):
        calls["guard"].append(device)

    monkeypatch.setattr(main_mod, "assert_safe_to_wipe", guard)
    monkeypatch.setattr(
        main_mod, "collect_identifiers", lambda d: DiskIdentifiers(serial="SN1", wwn=None)
    )
    monkeypatch.setattr(main_mod, "read_smart", lambda d: _smart())
    monkeypatch.setattr(main_mod, "run_quick_test", lambda d: (QuickResult(True), _smart()))

    def long_test(device, capacity, *a, **kw):
        calls["long"] += 1
        return LongResult(True, capacity, 0, False)

    monkeypatch.setattr(main_mod, "run_long_test", long_test)
    monkeypatch.setattr(
        main_mod,
        "save_report",
        lambda r, out, *a, **kw: calls["saved"].append(r) or tmp_path / "r.json",
    )
    monkeypatch.setattr(main_mod.config, "REPORT_DIR", tmp_path)
    return calls


def test_guard_runs_twice_before_wiping(wired, monkeypatch):
    """TOCTOU: de guard moet ook vlak voor de destructieve test draaien."""
    import ssdcheck.printer as printer_mod

    monkeypatch.setattr(printer_mod, "print_label", lambda img, **kw: None)
    main_mod.process_disk("sda", dry_run=False)
    assert wired["guard"] == ["/dev/sda", "/dev/sda"]
    assert wired["long"] == 1


def test_unsafe_device_is_never_wiped(monkeypatch, tmp_path):
    def guard(device, *, denylist):
        raise UnsafeDeviceError("bootschijf")

    monkeypatch.setattr(main_mod, "assert_safe_to_wipe", guard)
    called = {"long": 0}
    monkeypatch.setattr(
        main_mod, "run_long_test", lambda *a, **kw: called.__setitem__("long", called["long"] + 1)
    )
    assert main_mod.process_disk("nvme0n1", dry_run=False) is None
    assert called["long"] == 0


def test_second_guard_failure_aborts_wipe(wired, monkeypatch):
    """Als de schijf tussen detectie en wissen verandert, niet wissen."""
    seen = {"n": 0}

    def guard(device, *, denylist):
        seen["n"] += 1
        wired["guard"].append(device)
        if seen["n"] == 2:
            raise UnsafeDeviceError("apparaat veranderd")

    monkeypatch.setattr(main_mod, "assert_safe_to_wipe", guard)
    assert main_mod.process_disk("sda", dry_run=False) is None
    assert wired["long"] == 0


def test_dry_run_does_not_wipe_or_print(wired, tmp_path, monkeypatch):
    result = main_mod.process_disk("sda", dry_run=True)
    assert wired["long"] == 0
    assert result is not None and result.wiped is False


def test_quick_fail_skips_long_test(wired, monkeypatch):
    monkeypatch.setattr(
        main_mod,
        "run_quick_test",
        lambda d: (QuickResult(False, ["SMART-health = FAILED"]), _smart(health_passed=False)),
    )
    import ssdcheck.printer as printer_mod

    monkeypatch.setattr(printer_mod, "print_label", lambda img, **kw: None)
    result = main_mod.process_disk("sda", dry_run=False)
    assert wired["long"] == 0
    assert result is not None and result.grade.verdict == "FAIL"


def test_printer_failure_does_not_crash(wired, monkeypatch):
    import ssdcheck.printer as printer_mod

    def boom(img, **kw):
        raise RuntimeError("printer offline")

    monkeypatch.setattr(printer_mod, "print_label", boom)
    result = main_mod.process_disk("sda", dry_run=False)
    assert result is not None  # run gaat door ondanks printerfout


def test_report_is_saved_for_processed_disk(wired, monkeypatch):
    import ssdcheck.printer as printer_mod

    monkeypatch.setattr(printer_mod, "print_label", lambda img, **kw: None)
    result = main_mod.process_disk("sda", dry_run=False)
    assert wired["saved"] == [result]
    assert result.wiped is True and result.smart_after is not None


def test_once_mode_processes_single_device(wired, monkeypatch):
    seen = []
    monkeypatch.setattr(
        main_mod, "process_disk", lambda name, *, dry_run: seen.append((name, dry_run))
    )

    def no_watch(*a, **kw):
        raise AssertionError("watch() mag niet draaien in --once-modus")

    monkeypatch.setattr(main_mod, "watch", no_watch)
    monkeypatch.setattr("sys.argv", ["ssdcheck", "--once", "sda", "--dry-run"])
    main_mod.main()
    assert seen == [("sda", True)]


def test_watch_loop_processes_inserted_disks(wired, monkeypatch):
    seen = []
    monkeypatch.setattr(main_mod, "process_disk", lambda name, *, dry_run: seen.append(name))
    monkeypatch.setattr(
        main_mod,
        "watch",
        lambda *a, **kw: iter([("inserted", "sda"), ("removed", "sda"), ("inserted", "sdb")]),
    )
    monkeypatch.setattr("sys.argv", ["ssdcheck"])
    main_mod.main()
    assert seen == ["sda", "sdb"]


def test_long_test_crash_still_reports_and_labels(wired, monkeypatch):
    """Schijf is al overschreven: er moet hoe dan ook een rapport + label komen."""

    def boom(device, capacity, *a, **kw):
        raise OSError("badblocks weggevallen")

    monkeypatch.setattr(main_mod, "run_long_test", boom)
    import ssdcheck.printer as printer_mod

    monkeypatch.setattr(printer_mod, "print_label", lambda img, **kw: None)
    result = main_mod.process_disk("sda", dry_run=False)
    assert result is not None
    assert result.wiped is True  # eerlijk: data is weg
    assert result.long is not None and result.long.error is not None
    assert len(wired["saved"]) == 1  # rapport toch opgeslagen


def test_label_path_sanitises_serial(monkeypatch, tmp_path):
    monkeypatch.setattr(main_mod.config, "REPORT_DIR", tmp_path)
    p = main_mod._label_path("../../etc/pwn")
    assert p.parent == tmp_path  # blijft binnen de rapportmap
    assert "/" not in p.name.removeprefix("label_").removesuffix(".png")
    assert main_mod._label_path("!!!").name == "label_onbekend.png"


def test_watch_loop_survives_a_failing_disk(monkeypatch, capsys):
    """Een klapper op één schijf mag de stapelverwerking niet stoppen."""
    monkeypatch.setattr(
        main_mod, "watch", lambda *a, **kw: iter([("inserted", "sda"), ("inserted", "sdb")])
    )
    seen = []

    def flaky(name, *, dry_run):
        seen.append(name)
        if name == "sda":
            raise RuntimeError("kapot")

    monkeypatch.setattr(main_mod, "process_disk", flaky)
    monkeypatch.setattr("sys.argv", ["ssdcheck"])
    main_mod.main()
    assert seen == ["sda", "sdb"]  # tweede schijf toch verwerkt


def test_check_tools_reports_missing(monkeypatch):
    monkeypatch.setattr(
        main_mod.shutil, "which", lambda t: None if t == "smartctl" else "/usr/sbin/x"
    )
    assert _real_check_tools() == ["smartctl"]


def test_check_tools_empty_when_all_present(monkeypatch):
    monkeypatch.setattr(main_mod.shutil, "which", lambda t: f"/usr/sbin/{t}")
    assert _real_check_tools() == []


def test_main_aborts_when_tools_missing(monkeypatch, capsys):
    """Zonder smartctl zou elke schijf onterecht FAIL krijgen: dus hard stoppen."""
    monkeypatch.setattr(main_mod, "check_tools", lambda: ["smartctl"])
    monkeypatch.setattr("sys.argv", ["ssdcheck", "--once", "sda"])
    called = {"n": 0}
    monkeypatch.setattr(main_mod, "process_disk", lambda *a, **kw: called.__setitem__("n", 1))
    with pytest.raises(SystemExit):
        main_mod.main()
    assert called["n"] == 0  # geen schijf verwerkt
    assert "smartctl" in capsys.readouterr().out


def test_label_path_is_next_to_reports_not_tmp(monkeypatch, tmp_path):
    """Label met schijf-ID's hoort bij de rapporten, niet in het publieke /tmp."""
    monkeypatch.setattr(main_mod.config, "REPORT_DIR", tmp_path / "reports")
    p = main_mod._label_path("SN123")
    assert p.parent == tmp_path / "reports"
    assert p.parent.is_dir()  # map is aangemaakt


def test_main_warns_but_continues_without_printer_address(monkeypatch, capsys):
    """Zonder adres wordt er gescand, dus doorgaan met een waarschuwing."""
    monkeypatch.setattr(main_mod.config, "PRINTER_ADDRESS", "")
    monkeypatch.setattr("sys.argv", ["ssdcheck", "--once", "sda"])
    called = {"n": 0}
    monkeypatch.setattr(main_mod, "process_disk", lambda *a, **kw: called.__setitem__("n", 1))
    main_mod.main()
    assert called["n"] == 1
    assert "gezocht" in capsys.readouterr().out


def test_scan_flag_lists_printers_and_skips_processing(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["ssdcheck", "--scan"])
    import ssdcheck.printer as printer_mod

    monkeypatch.setattr(
        printer_mod, "find_printers", lambda *a, **kw: [(15, "AA:BB:CC:DD:EE:FF", "650")]
    )
    called = {"n": 0}
    monkeypatch.setattr(main_mod, "process_disk", lambda *a, **kw: called.__setitem__("n", 1))
    main_mod.main()
    out = capsys.readouterr().out
    assert "AA:BB:CC:DD:EE:FF" in out and "SSDCHECK_PRINTER_ADDRESS=" in out
    assert called["n"] == 0
