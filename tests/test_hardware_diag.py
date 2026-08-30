from ssdcheck.hardware_diag import (
    check_safe_mode,
    diagnose_hardware,
    parse_hardware_attributes,
)


def test_check_safe_mode_detects_satafirm():
    is_safe, desc = check_safe_mode("SATAFIRM S11", 0)
    assert is_safe is True
    assert "PS3111" in desc or "Safe-Mode" in desc


def test_check_safe_mode_detects_sm2258():
    is_safe, desc = check_safe_mode("SM2258AB-20-00", 0)
    assert is_safe is True
    assert "Silicon Motion" in desc


def test_check_safe_mode_healthy_drive_returns_false():
    is_safe, desc = check_safe_mode("Samsung SSD 860 EVO 500GB", 500107862016)
    assert is_safe is False
    assert desc is None


def test_parse_hardware_attributes_extracts_crc_and_fails():
    raw = {
        "ata_smart_attributes": {
            "table": [
                {"id": 199, "raw": {"value": 15}},  # CRC errors
                {"id": 171, "raw": {"value": 3}},  # Program fails
                {"id": 172, "raw": {"value": 1}},  # Erase fails
                {"id": 5, "raw": {"value": 20}},  # Realloc
            ]
        },
        "ata_smart_error_log": {"summary": {"count": 2}},
    }
    attrs = parse_hardware_attributes(raw)
    assert attrs["phy_crc_errors"] == 15
    assert attrs["program_fail_count"] == 3
    assert attrs["erase_fail_count"] == 1
    assert attrs["reallocated_sectors"] == 20
    assert attrs["ata_error_count"] == 2


def test_diagnose_hardware_identifies_root_causes():
    raw = {
        "ata_smart_attributes": {
            "table": [
                {"id": 199, "raw": {"value": 12}},
                {"id": 197, "raw": {"value": 8}},
            ]
        }
    }
    rep = diagnose_hardware("/dev/sda", raw, 500107862016, "Samsung SSD 860", "SN123")
    assert any("SATA PHY/CRC" in f for f in rep.fault_summary)
    assert any("BAD SECTORS" in f for f in rep.fault_summary)
    assert rep.phy_crc_errors == 12


def test_diagnose_dmesg_lines_decodes_kernel_errors():
    from ssdcheck.hardware_diag import diagnose_dmesg_lines

    lines = [
        "[ 120.45] sd 0:0:0:0: [sda] Sense Key : Medium Error [current]",
        "[ 121.00] usb 4-2: reset SuperSpeed USB device number 2",
        "[ 122.10] Buffer I/O error on dev sda, logical block 1024, async page read",
        "[ 123.50] ata1.00: hard resetting link",
        "[Sun Aug 30 15:14:30 2026] sd 0:0:0:0: [sda] Unsupported sector size 12698.",
    ]
    faults = diagnose_dmesg_lines(lines, target_device="sda")
    assert len(faults) >= 4
    titles = [f.title for f in faults]
    assert any("Medium Error" in t for t in titles)
    assert any("Reset" in t for t in titles)


def test_evaluate_usb_current_classifies_faults():
    from ssdcheck.hardware_diag import evaluate_usb_current

    # 0 mA -> Zekering
    t, sev, _exp, _act = evaluate_usb_current(0)
    assert "Zekering" in t and sev == "KRITIEK"

    # 45 mA -> PMIC
    t, _sev, _exp, _act = evaluate_usb_current(45)
    assert "PMIC" in t or "Buck" in t

    # 140 mA -> ROM Boot / Panic
    t, _sev, _exp, _act = evaluate_usb_current(140)
    assert "ROM Boot" in t or "Safe-Mode" in t

    # 350 mA -> OK
    t, sev, _exp, _act = evaluate_usb_current(350)
    assert "Normaal" in t and sev == "INFO"

    # 950 mA -> Kortsluiting
    t, sev, _exp, _act = evaluate_usb_current(950)
    assert "Kortsluiting" in t and sev == "KRITIEK"


def test_diagnose_hardware_incorporates_usb_current():
    rep = diagnose_hardware("/dev/sda", {}, 0, "Unknown", "SN000", usb_current_ma=120)
    assert rep.usb_current_ma == 120
    assert any("STROOMVERBRUIK (120 mA)" in f for f in rep.fault_summary)
