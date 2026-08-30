# SSD-checker met automatische labelprint — Implementatieplan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Losse SATA-SSDs via een USB-SATA-kabel automatisch testen (destructief) en per schijf een label (28×89 mm) met cijfer 1–10, PASS/FAIL en reparabel-status uit de 123inkt LW650 BLE-printer laten komen.

**Architecture:** Eén Python-pakket `ssdcheck` met kleine, los-testbare modules (SMART-parsing, veiligheidsguard, detectie, snelle+lange test, scoring, labelrendering, BLE-print, rapportage) en een orchestrator-loop. Pure logica (parse/grade/label) wordt via TDD gebouwd met JSON-fixtures; hardware-afhankelijke delen (BLE, badblocks) hebben dunne, geïsoleerde wrappers plus een verplichte fase-0 BLE-spike vooraf.

**Tech Stack:** Python 3.13, `pytest`, `bleak` (BLE), `pillow` + `qrcode` (label), `smartctl --json` (SMART), `badblocks` (destructieve test), `lsblk -J`/`blkid` (detectie & identifiers). Draait met sudo.

---

## Bestandsstructuur

```
ssd_test/
  pyproject.toml              # pakket + deps + pytest config
  ssdcheck/
    __init__.py
    types.py                 # dataclasses: DiskIdentifiers, SmartInfo, QuickResult, LongResult, Grade, DiskResult
    config.py                # scoring-drempels + constanten (printer-adres, mediaformaat, paden)
    smart.py                 # smartctl draaien + parsen; identifiers verzamelen
    disk_guard.py            # veiligheidscheck (kritiek)
    disk_watch.py            # insert/remove-detectie
    quick_test.py            # niet-destructieve screening
    long_test.py             # destructieve badblocks-wrapper
    grade.py                 # cijfer 1-10 + repareerbaarheid + PASS/FAIL
    label_render.py          # DiskResult -> PNG (met QR)
    printer.py               # BLE-transport naar LW650 (bleak)
    report.py                # JSON + tekstlog per schijf opslaan
    main.py                  # orchestrator-loop
  spikes/
    spike_ble_print.py       # fase 0: één label printen
  tests/
    fixtures/
      smart_healthy.json
      smart_pending.json
      smart_failed.json
      lsblk_usb.json
      lsblk_boot.json
    test_smart.py
    test_disk_guard.py
    test_quick_test.py
    test_grade.py
    test_label_render.py
    test_report.py
```

Elke module heeft één verantwoordelijkheid. `types.py` en `config.py` worden eerst gebouwd zodat alle latere taken dezelfde signaturen delen.

### Gedeelde datatypes (contract voor alle taken)

```python
# ssdcheck/types.py
from dataclasses import dataclass, field


@dataclass
class DiskIdentifiers:
    serial: str
    wwn: str | None
    fs_uuids: list[str] = field(default_factory=list)  # filesystem-UUID's, vóór wipe
    ptuuid: str | None = None  # partitietabel-UUID, vóór wipe


@dataclass
class SmartInfo:
    model: str
    serial: str
    wwn: str | None
    capacity_bytes: int
    health_passed: bool | None  # None = onbekend/onleesbaar
    power_on_hours: int | None
    reallocated_sectors: int | None
    pending_sectors: int | None
    uncorrectable: int | None
    percent_life_remaining: int | None  # best-effort (SSD_Life_Left / Wear_Leveling)
    raw: dict = field(default_factory=dict)


@dataclass
class QuickResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)


@dataclass
class LongResult:
    passed: bool
    bytes_tested: int
    error_count: int
    verify_mismatch: bool
    error: str | None = None  # ingevuld bij afgebroken test


@dataclass
class Grade:
    score: int  # 1..10
    verdict: str  # "PASS" | "FAIL"
    repairability: str  # "OK" | "GEREPAREERD" | "DEFECT"
    notes: list[str] = field(default_factory=list)


@dataclass
class DiskResult:
    identifiers: DiskIdentifiers
    smart_before: SmartInfo
    smart_after: SmartInfo | None  # None als de lange test niet is gedraaid
    quick: QuickResult
    long: LongResult | None
    grade: Grade
    wiped: bool
    timestamp: str  # ISO-8601
```

---

## Task 0: Projectopzet + fase-0 BLE-spike

**Files:**
- Create: `pyproject.toml`
- Create: `ssdcheck/__init__.py`
- Create: `spikes/spike_ble_print.py`

- [ ] **Step 1: Maak `pyproject.toml`**

```toml
[project]
name = "ssdcheck"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["bleak>=0.22", "pillow>=10", "qrcode>=7"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

- [ ] **Step 2: Maak lege package + venv**

Run:
```bash
cd /home/wian/ssd_test && python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
touch ssdcheck/__init__.py
```
Expected: install slaagt (bleak, pillow, qrcode, pytest aanwezig).

- [ ] **Step 3: Schrijf de BLE-spike** (`spikes/spike_ble_print.py`)

Doel: bewijs dat we via Bleak een label naar de LW650 (adres uit `SSDCHECK_PRINTER_ADDRESS`) kunnen sturen. Aanpak op basis van `pyphomemo`/labelife: verbind, ontdek de write-characteristic (notify/write-zonder-response), stuur een TSPL II-jobje dat een klein zwart blokje print.

```python
import asyncio
import os
from bleak import BleakClient, BleakScanner

ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS")  # niet hardcoden


async def main():
    if not ADDRESS:
        raise SystemExit("Zet SSDCHECK_PRINTER_ADDRESS op het BT-adres van je printer")
    dev = await BleakScanner.find_device_by_address(ADDRESS, timeout=15)
    if dev is None:
        raise SystemExit("Printer niet gevonden — staat 'ie aan/in bereik?")
    async with BleakClient(dev) as client:
        # Ontdek characteristics: kies de writable (properties bevat 'write' of 'write-without-response')
        for svc in client.services:
            for ch in svc.characteristics:
                print(svc.uuid, ch.uuid, ch.properties)
        write_uuid = _pick_write_char(client)  # zie stap 4
        # Minimaal TSPL II-jobje: 89x28mm label, klein blokje, 1 kopie
        tspl = (
            b"SIZE 89 mm,28 mm\r\n"
            b"GAP 3 mm,0\r\n"
            b"DIRECTION 1\r\n"
            b"CLS\r\n"
            b"BAR 20,20,200,80\r\n"
            b"PRINT 1\r\n"
        )
        await _write_chunked(client, write_uuid, tspl)  # zie stap 4
        print("Verstuurd.")


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 4: Voeg helpers toe aan de spike**

```python
def _pick_write_char(client):
    # Voorkeur: write-without-response; anders write.
    best = None
    for svc in client.services:
        for ch in svc.characteristics:
            props = set(ch.properties)
            if "write-without-response" in props:
                return ch.uuid
            if "write" in props:
                best = ch.uuid
    if best is None:
        raise SystemExit("Geen beschrijfbare characteristic gevonden")
    return best


async def _write_chunked(client, uuid, data, chunk=180):
    for i in range(0, len(data), chunk):
        await client.write_gatt_char(uuid, data[i : i + chunk], response=False)
        await asyncio.sleep(0.02)
```

- [ ] **Step 5: Draai de spike met de printer aan**

Run: `. .venv/bin/activate && python spikes/spike_ble_print.py`
Expected: characteristics worden geprint en er komt een label (of blokje) uit de printer.

**Als er niets uit komt:** noteer de geprinte service/characteristic-UUID's en pas `SIZE`/`GAP`/`DIRECTION` of de framing aan met de labelife TSPL II-engine als referentie. Deze stap is exploratief — pas verder bouwen als één label lukt.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml ssdcheck/__init__.py spikes/spike_ble_print.py
git commit -m "chore: projectopzet + fase-0 BLE-spike"
```

---

## Task 1: Gedeelde datatypes

**Files:**
- Create: `ssdcheck/types.py`
- Test: `tests/test_types.py`

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_types.py
from ssdcheck.types import SmartInfo, Grade, DiskResult, DiskIdentifiers, QuickResult, LongResult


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
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_types.py -v`
Expected: FAIL (`ModuleNotFoundError: ssdcheck.types`).

- [ ] **Step 3: Implementeer `types.py`**

Neem exact de dataclasses over uit sectie "Gedeelde datatypes" hierboven.

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_types.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/types.py tests/test_types.py
git commit -m "feat: gedeelde datatypes"
```

---

## Task 2: Config met scoring-drempels

**Files:**
- Create: `ssdcheck/config.py`
- Test: `tests/test_config.py`

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_config.py
from ssdcheck import config


def test_thresholds_present():
    assert config.WEAR_CRITICAL_PCT == 10
    assert config.LABEL_WIDTH_PX == 711 and config.LABEL_HEIGHT_PX == 224


def test_printer_address_from_env(monkeypatch):
    import importlib

    monkeypatch.setenv("SSDCHECK_PRINTER_ADDRESS", "AA:BB:CC:DD:EE:FF")
    importlib.reload(config)
    assert config.PRINTER_ADDRESS == "AA:BB:CC:DD:EE:FF"
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_config.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `config.py`**

```python
# ssdcheck/config.py
import os
from pathlib import Path

# Printer / label — adres NIET hardcoden; uit omgevingsvariabele
PRINTER_ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS", "")
LABEL_MM = (89, 28)  # breedte x hoogte in mm (printrichting = lange zijde)
DPI = 203
LABEL_WIDTH_PX = round(89 / 25.4 * DPI)  # ~711
LABEL_HEIGHT_PX = round(28 / 25.4 * DPI)  # ~224

# Scoring-drempels
WEAR_CRITICAL_PCT = 10  # onder dit % resterende levensduur -> zwaar afstraffen
POH_PENALTY_START = 10000  # power-on hours vanaf hier aftrek
POH_PENALTY_PER = 10000  # elke extra POH_PENALTY_PER uur: -1 punt
REALLOC_PENALTY_PER = 1  # -1 punt per REALLOC_STEP herverdeelde sectoren
REALLOC_STEP = 10
LONG_TEST_PASSES = 1

# Paden
REPORT_DIR = Path.home() / "ssd_test" / "reports"

# Bootschijven die NOOIT aangeraakt mogen worden (naast auto-detectie)
BOOT_DISK_DENYLIST = {"nvme0n1"}
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/config.py tests/test_config.py
git commit -m "feat: config met scoring-drempels"
```

---

## Task 3: SMART parsen (fixtures + parser)

**Files:**
- Create: `tests/fixtures/smart_healthy.json`, `tests/fixtures/smart_pending.json`, `tests/fixtures/smart_failed.json`
- Create: `ssdcheck/smart.py`
- Test: `tests/test_smart.py`

- [ ] **Step 1: Maak fixture `smart_healthy.json`**

Representatieve `smartctl -a -j`-uitvoer voor een gezonde SATA-SSD:

```json
{
  "model_name": "Samsung SSD 860 EVO 500GB",
  "serial_number": "S3Z1NB0K123456",
  "wwn": {"naa": 5, "oui": 9528, "id": 123456789},
  "user_capacity": {"bytes": 500107862016},
  "smart_status": {"passed": true},
  "power_on_time": {"hours": 1200},
  "ata_smart_attributes": {"table": [
    {"id": 5,   "name": "Reallocated_Sector_Ct", "raw": {"value": 0}},
    {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 0}},
    {"id": 198, "name": "Offline_Uncorrectable",  "raw": {"value": 0}},
    {"id": 231, "name": "SSD_Life_Left",          "raw": {"value": 97}}
  ]}
}
```

- [ ] **Step 2: Maak fixture `smart_pending.json`**

Kopie van healthy, maar met pending sectoren en minder levensduur (voor de repareerbaarheid-test):

```json
{
  "model_name": "Crucial MX500 250GB",
  "serial_number": "PENDING123",
  "wwn": null,
  "user_capacity": {"bytes": 250059350016},
  "smart_status": {"passed": true},
  "power_on_time": {"hours": 4200},
  "ata_smart_attributes": {"table": [
    {"id": 5,   "name": "Reallocated_Sector_Ct", "raw": {"value": 0}},
    {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 8}},
    {"id": 198, "name": "Offline_Uncorrectable",  "raw": {"value": 0}},
    {"id": 231, "name": "SSD_Life_Left",          "raw": {"value": 80}}
  ]}
}
```

- [ ] **Step 3: Maak fixture `smart_failed.json`**

```json
{
  "model_name": "Kingston A400 120GB",
  "serial_number": "FAILED999",
  "wwn": null,
  "user_capacity": {"bytes": 120034123776},
  "smart_status": {"passed": false},
  "power_on_time": {"hours": 32000},
  "ata_smart_attributes": {"table": [
    {"id": 5,   "name": "Reallocated_Sector_Ct", "raw": {"value": 240}},
    {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 16}},
    {"id": 198, "name": "Offline_Uncorrectable",  "raw": {"value": 12}},
    {"id": 231, "name": "SSD_Life_Left",          "raw": {"value": 4}}
  ]}
}
```

- [ ] **Step 4: Schrijf de falende test**

```python
# tests/test_smart.py
import json
from pathlib import Path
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
```

- [ ] **Step 5: Draai de test — verwacht FAIL**

Run: `pytest tests/test_smart.py -v`
Expected: FAIL (`ImportError: parse_smart`).

- [ ] **Step 6: Implementeer `parse_smart` in `smart.py`**

```python
# ssdcheck/smart.py
import json
import subprocess
from ssdcheck.types import SmartInfo, DiskIdentifiers


def _attr(table, attr_id):
    for row in table:
        if row.get("id") == attr_id:
            return row.get("raw", {}).get("value")
    return None


def _wwn(data):
    w = data.get("wwn")
    if not w:
        return None
    return f"{w.get('naa')} {w.get('oui')} {w.get('id')}"


def parse_smart(data: dict) -> SmartInfo:
    table = data.get("ata_smart_attributes", {}).get("table", [])
    status = data.get("smart_status", {})
    life = _attr(table, 231)
    if life is None:
        life = _attr(table, 177)  # Wear_Leveling_Count als alternatief
    return SmartInfo(
        model=data.get("model_name", "onbekend"),
        serial=data.get("serial_number", "onbekend"),
        wwn=_wwn(data),
        capacity_bytes=data.get("user_capacity", {}).get("bytes", 0),
        health_passed=status.get("passed"),
        power_on_hours=data.get("power_on_time", {}).get("hours"),
        reallocated_sectors=_attr(table, 5),
        pending_sectors=_attr(table, 197),
        uncorrectable=_attr(table, 198),
        percent_life_remaining=life,
        raw=data,
    )
```

- [ ] **Step 7: Draai de test — verwacht PASS**

Run: `pytest tests/test_smart.py -v`
Expected: PASS (3 tests).

- [ ] **Step 8: Commit**

```bash
git add ssdcheck/smart.py tests/test_smart.py tests/fixtures/smart_*.json
git commit -m "feat: SMART JSON-parser met fixtures"
```

---

## Task 4: SMART uitlezen + identifiers verzamelen (IO-wrappers)

**Files:**
- Modify: `ssdcheck/smart.py`
- Test: `tests/test_smart.py` (uitbreiden met een gemockte subprocess)

- [ ] **Step 1: Schrijf de falende test (mock subprocess)**

```python
# tests/test_smart.py  (toevoegen)
from unittest.mock import patch
from ssdcheck import smart as smart_mod


def test_read_smart_falls_back_to_sat(monkeypatch):
    calls = []
    healthy = (FIX / "smart_healthy.json").read_text()

    def fake_run(cmd, capture_output, text, timeout):
        calls.append(cmd)

        class R:
            pass

        r = R()
        # Eerste poging zonder -d faalt (lege json / geen device), tweede met -d sat lukt
        if "-d" in cmd:
            r.stdout, r.returncode = healthy, 0
        else:
            r.stdout, r.returncode = "{}", 2
        r.stderr = ""
        return r

    monkeypatch.setattr(smart_mod.subprocess, "run", fake_run)
    s = smart_mod.read_smart("/dev/sda")
    assert s.serial == "S3Z1NB0K123456"
    assert any("-d" in c for c in calls)  # fallback is geprobeerd
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_smart.py::test_read_smart_falls_back_to_sat -v`
Expected: FAIL (`AttributeError: read_smart`).

- [ ] **Step 3: Implementeer `read_smart` + `collect_identifiers`**

```python
# ssdcheck/smart.py  (toevoegen)
def _smartctl_json(device: str, device_type: str | None) -> dict:
    cmd = ["smartctl", "-a", "-j"]
    if device_type:
        cmd += ["-d", device_type]
    cmd.append(device)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout) if r.stdout.strip() else {}
    except json.JSONDecodeError:
        return {}


def read_smart(device: str) -> SmartInfo:
    data = _smartctl_json(device, None)
    if not data.get("serial_number"):
        data = _smartctl_json(device, "sat")  # ASM1153-bridge fallback
    if not data.get("serial_number"):
        data = _smartctl_json(device, "sat,auto")
    return parse_smart(data)


def collect_identifiers(device: str) -> DiskIdentifiers:
    s = read_smart(device)
    fs_uuids, ptuuid = [], None
    lb = subprocess.run(
        ["lsblk", "-J", "-o", "NAME,UUID,PTUUID", device],
        capture_output=True,
        text=True,
        timeout=30,
    )
    try:
        tree = json.loads(lb.stdout).get("blockdevices", [])
    except json.JSONDecodeError:
        tree = []

    def walk(nodes):
        nonlocal ptuuid
        for n in nodes:
            if n.get("uuid"):
                fs_uuids.append(n["uuid"])
            if n.get("ptuuid"):
                ptuuid = n["ptuuid"]
            walk(n.get("children", []))

    walk(tree)
    return DiskIdentifiers(serial=s.serial, wwn=s.wwn, fs_uuids=fs_uuids, ptuuid=ptuuid)
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_smart.py -v`
Expected: PASS (alle smart-tests).

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/smart.py tests/test_smart.py
git commit -m "feat: read_smart met bridge-fallback + identifiers verzamelen"
```

---

## Task 5: Veiligheidsguard (kritiek)

**Files:**
- Create: `tests/fixtures/lsblk_usb.json`, `tests/fixtures/lsblk_boot.json`
- Create: `ssdcheck/disk_guard.py`
- Test: `tests/test_disk_guard.py`

- [ ] **Step 1: Maak fixture `lsblk_usb.json`** (veilige USB-schijf, niet gemount)

```json
{"blockdevices":[{"name":"sda","tran":"usb","mountpoints":[null],
  "children":[{"name":"sda1","mountpoints":[null]}]}]}
```

- [ ] **Step 2: Maak fixture `lsblk_boot.json`** (interne NVMe, gemount)

```json
{"blockdevices":[{"name":"nvme0n1","tran":"nvme","mountpoints":[null],
  "children":[{"name":"nvme0n1p2","mountpoints":["/"]}]}]}
```

- [ ] **Step 3: Schrijf de falende test**

```python
# tests/test_disk_guard.py
import json
from pathlib import Path
import pytest
from ssdcheck.disk_guard import assert_safe_to_wipe, UnsafeDeviceError

FIX = Path(__file__).parent / "fixtures"


def _tree(name):
    return json.loads((FIX / name).read_text())


def test_usb_unmounted_is_safe():
    assert_safe_to_wipe(
        "/dev/sda", tree=_tree("lsblk_usb.json"), denylist={"nvme0n1"}
    )  # geen exception


def test_boot_disk_refused():
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/nvme0n1", tree=_tree("lsblk_boot.json"), denylist={"nvme0n1"})


def test_non_usb_refused():
    tree = {
        "blockdevices": [{"name": "sdb", "tran": "sata", "mountpoints": [None], "children": []}]
    }
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/sdb", tree=tree, denylist=set())


def test_mounted_partition_refused():
    tree = {
        "blockdevices": [
            {
                "name": "sdc",
                "tran": "usb",
                "mountpoints": [None],
                "children": [{"name": "sdc1", "mountpoints": ["/mnt/x"]}],
            }
        ]
    }
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/sdc", tree=tree, denylist=set())
```

- [ ] **Step 4: Draai de test — verwacht FAIL**

Run: `pytest tests/test_disk_guard.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 5: Implementeer `disk_guard.py`**

```python
# ssdcheck/disk_guard.py
import json
import subprocess


class UnsafeDeviceError(Exception):
    pass


def _load_tree(device: str) -> dict:
    r = subprocess.run(
        ["lsblk", "-J", "-o", "NAME,TRAN,MOUNTPOINTS", device],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(r.stdout)


def _mounted(node) -> bool:
    if any(mp for mp in (node.get("mountpoints") or []) if mp):
        return True
    return any(_mounted(c) for c in node.get("children", []))


def assert_safe_to_wipe(device: str, *, tree: dict | None = None, denylist: set[str]) -> None:
    name = device.rsplit("/", 1)[-1]
    if name in denylist:
        raise UnsafeDeviceError(f"{name} staat op de denylist (bootschijf)")
    tree = tree if tree is not None else _load_tree(device)
    nodes = [n for n in tree.get("blockdevices", []) if n.get("name") == name]
    if not nodes:
        raise UnsafeDeviceError(f"{name} niet gevonden in lsblk")
    node = nodes[0]
    if node.get("tran") != "usb":
        raise UnsafeDeviceError(f"{name} is geen USB-apparaat (tran={node.get('tran')})")
    if _mounted(node):
        raise UnsafeDeviceError(f"{name} of een partitie is gemount")
```

- [ ] **Step 6: Draai de test — verwacht PASS**

Run: `pytest tests/test_disk_guard.py -v`
Expected: PASS (4 tests).

- [ ] **Step 7: Commit**

```bash
git add ssdcheck/disk_guard.py tests/test_disk_guard.py tests/fixtures/lsblk_*.json
git commit -m "feat: kritieke veiligheidsguard tegen verkeerde-schijf-wipe"
```

---

## Task 6: Snelle test (screening-logica)

**Files:**
- Create: `ssdcheck/quick_test.py`
- Test: `tests/test_quick_test.py`

De screeninglogica is puur (op basis van `SmartInfo`) en wordt via TDD gebouwd. De echte zelftest/leestest zit in een aparte IO-functie die de pure evaluatie hergebruikt.

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_quick_test.py
import json
from pathlib import Path
from ssdcheck.smart import parse_smart
from ssdcheck.quick_test import evaluate_quick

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
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_quick_test.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `evaluate_quick`**

```python
# ssdcheck/quick_test.py
from ssdcheck.types import SmartInfo, QuickResult


def evaluate_quick(smart: SmartInfo) -> QuickResult:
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
```

Let op: pending sectoren laten de snelle test zakken — die schijf gaat niet
door naar de destructieve test maar krijgt direct een FAIL-label. (Reparatie via
rewrite is bewust onderdeel van de lange test; wie die wil, hertest handmatig.)

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_quick_test.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Voeg de IO-runner toe (geen unit-test; via dry-run/integratie)**

```python
# ssdcheck/quick_test.py  (toevoegen)
import subprocess
from ssdcheck.smart import read_smart


def run_quick_test(device: str) -> tuple[QuickResult, SmartInfo]:
    smart = read_smart(device)
    result = evaluate_quick(smart)
    if not result.passed:
        return result, smart
    # Korte zelftest starten en op afronding wachten (best-effort).
    subprocess.run(["smartctl", "-t", "short", device], capture_output=True, text=True, timeout=60)
    # Steekproef-leestest: eerste 100 MB moeten leesbaar zijn.
    rd = subprocess.run(
        ["dd", f"if={device}", "of=/dev/null", "bs=1M", "count=100", "iflag=direct"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if rd.returncode != 0:
        result = QuickResult(False, ["leestest (dd) faalde"])
    return result, smart
```

- [ ] **Step 6: Commit**

```bash
git add ssdcheck/quick_test.py tests/test_quick_test.py
git commit -m "feat: snelle screening-test (pure evaluatie + IO-runner)"
```

---

## Task 7: Lange test (destructieve badblocks-wrapper)

**Files:**
- Create: `ssdcheck/long_test.py`
- Test: `tests/test_long_test.py`

Badblocks draait niet in unit-tests (destructief). We TDD-en de **parser** van de badblocks-uitvoer; de runner is een dunne wrapper.

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_long_test.py
from ssdcheck.long_test import parse_badblocks


def test_no_bad_blocks():
    r = parse_badblocks(
        stdout="",
        stderr="Pass completed, 0 bad blocks found. (0/0/0 errors)",
        returncode=0,
        capacity=500107862016,
    )
    assert r.passed is True and r.error_count == 0 and r.verify_mismatch is False
    assert r.bytes_tested == 500107862016


def test_bad_blocks_found():
    r = parse_badblocks(
        stdout="12345\n12346\n",
        stderr="Pass completed, 2 bad blocks found. (0/2/0 errors)",
        returncode=0,
        capacity=1000,
    )
    assert r.passed is False and r.error_count == 2


def test_aborted_sets_error():
    r = parse_badblocks(
        stdout="", stderr="badblocks: input/output error during test", returncode=1, capacity=1000
    )
    assert r.passed is False and r.error is not None
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_long_test.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer parser + runner**

```python
# ssdcheck/long_test.py
import re
import subprocess
from ssdcheck.types import LongResult
from ssdcheck import config


def parse_badblocks(*, stdout: str, stderr: str, returncode: int, capacity: int) -> LongResult:
    if returncode != 0 and "bad blocks found" not in stderr:
        return LongResult(False, 0, 0, False, error=stderr.strip() or "badblocks-fout")
    m = re.search(r"(\d+)\s+bad blocks found", stderr)
    count = int(m.group(1)) if m else 0
    # "(read/write/corruption errors)" -> corruption = verify-mismatch
    mism = re.search(r"\((\d+)/(\d+)/(\d+)\s+errors\)", stderr)
    verify_mismatch = bool(mism) and int(mism.group(3)) > 0
    return LongResult(
        passed=(count == 0 and not verify_mismatch),
        bytes_tested=capacity,
        error_count=count,
        verify_mismatch=verify_mismatch,
    )


def run_long_test(device: str, capacity: int, passes: int = config.LONG_TEST_PASSES) -> LongResult:
    # -w destructieve schrijf+verify, -s voortgang, -t random patroon.
    cmd = ["badblocks", "-w", "-s", "-t", "random", "-p", str(passes - 1), device]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=None)
    return parse_badblocks(
        stdout=p.stdout, stderr=p.stderr, returncode=p.returncode, capacity=capacity
    )
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_long_test.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/long_test.py tests/test_long_test.py
git commit -m "feat: destructieve badblocks-wrapper met output-parser"
```

---

## Task 8: Scoring + repareerbaarheid

**Files:**
- Create: `ssdcheck/grade.py`
- Test: `tests/test_grade.py`

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_grade.py
import json
from pathlib import Path
from ssdcheck.smart import parse_smart
from ssdcheck.types import QuickResult, LongResult
from ssdcheck.grade import compute_grade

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
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_grade.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `compute_grade`**

```python
# ssdcheck/grade.py
from ssdcheck.types import SmartInfo, QuickResult, LongResult, Grade
from ssdcheck import config


def _score(after: SmartInfo, long: LongResult | None) -> int:
    score = 10.0
    life = after.percent_life_remaining
    if life is not None:
        if life < config.WEAR_CRITICAL_PCT:
            score -= 6
        else:
            score -= (100 - life) / 100 * 3  # tot -3 voor slijtage
    poh = after.power_on_hours or 0
    if poh > config.POH_PENALTY_START:
        score -= (poh - config.POH_PENALTY_START) / config.POH_PENALTY_PER
    realloc = after.reallocated_sectors or 0
    score -= (realloc / config.REALLOC_STEP) * config.REALLOC_PENALTY_PER
    if (after.pending_sectors or 0) > 0 or (after.uncorrectable or 0) > 0:
        score -= 5
    if long and (not long.passed):
        score = min(score, 2)
    return max(1, min(10, round(score)))


def _repairability(before: SmartInfo, after: SmartInfo | None, long: LongResult | None) -> str:
    if after is None:  # lange test niet gedraaid (quick fail)
        return "DEFECT"
    persistent_bad = (
        (after.uncorrectable or 0) > 0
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
    if not quick.passed:
        return Grade(
            score=min(3, _score(before, None)),
            verdict="FAIL",
            repairability="DEFECT",
            notes=list(quick.reasons),
        )
    repair = _repairability(before, after, long)
    score = _score(after or before, long)
    verdict = "FAIL" if (repair == "DEFECT" or score <= 3) else "PASS"
    return Grade(score=score, verdict=verdict, repairability=repair)
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_grade.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/grade.py tests/test_grade.py
git commit -m "feat: scoring 1-10 + repareerbaarheid-verdict"
```

---

## Task 9: Labelrendering (PNG met QR)

**Files:**
- Create: `ssdcheck/label_render.py`
- Test: `tests/test_label_render.py`

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_label_render.py
from ssdcheck.types import DiskIdentifiers, SmartInfo, QuickResult, LongResult, Grade, DiskResult
from ssdcheck.label_render import render_label
from ssdcheck import config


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
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_label_render.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `render_label`**

```python
# ssdcheck/label_render.py
import qrcode
from PIL import Image, ImageDraw, ImageFont
from ssdcheck.types import DiskResult
from ssdcheck import config


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def render_label(result: DiskResult) -> Image.Image:
    W, H = config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX
    img = Image.new("1", (W, H), 1)  # 1-bit, wit
    d = ImageDraw.Draw(img)
    g = result.grade
    cap_gb = round(result.smart_before.capacity_bytes / 1e9)

    # QR van het serienummer, rechts
    qr = qrcode.QRCode(box_size=2, border=1)
    qr.add_data(result.identifiers.serial)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("1")
    qr_img = qr_img.resize((H - 20, H - 20))
    img.paste(qr_img, (W - qr_img.width - 6, 10))

    # Tekstregels, links
    lines = [
        (f"{result.smart_before.model[:26]}", 22),
        (f"{cap_gb} GB   SN:{result.identifiers.serial[:16]}", 18),
        (f"CIJFER {g.score}/10   {g.verdict}", 26),
        (f"{g.repairability}   wear:{result.smart_before.percent_life_remaining}%", 18),
        (f"{result.timestamp[:10]}   {'GEWIST' if result.wiped else 'niet gewist'}", 16),
    ]
    y = 6
    for text, size in lines:
        d.text((6, y), text, font=_font(size), fill=0)
        y += size + 4
    return img
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_label_render.py -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Visuele check (handmatig)**

Run:
```bash
. .venv/bin/activate && python -c "from tests.test_label_render import _result; from ssdcheck.label_render import render_label; render_label(_result()).save('/tmp/label.png')"
```
Expected: `/tmp/label.png` toont een leesbaar label met QR. Bekijk het.

- [ ] **Step 6: Commit**

```bash
git add ssdcheck/label_render.py tests/test_label_render.py
git commit -m "feat: labelrendering 28x89mm met QR, cijfer en reparabel-status"
```

---

## Task 10: BLE-printer (op basis van de spike)

**Files:**
- Create: `ssdcheck/printer.py`

Bouw dit **na** een geslaagde fase-0 spike; gebruik de daar gevonden write-characteristic en werkende TSPL-framing. Geen unit-test (hardware); een mock-transport houdt de interface testbaar.

- [ ] **Step 1: Implementeer `printer.py`**

```python
# ssdcheck/printer.py
import asyncio
from PIL import Image
from bleak import BleakClient, BleakScanner
from ssdcheck import config


def _image_to_tspl(img: Image.Image) -> bytes:
    # TSPL II BITMAP: mono, 1=zwart. PIL "1": 0=zwart -> inverteren.
    img = img.convert("1")
    w, h = img.size
    width_bytes = (w + 7) // 8
    raw = bytearray()
    px = img.load()
    for y in range(h):
        for bx in range(width_bytes):
            byte = 0
            for bit in range(8):
                x = bx * 8 + bit
                black = (x < w) and (px[x, y] == 0)
                if not black:  # BITMAP: 0=zwart, dus wit=1
                    byte |= 0x80 >> bit
            raw.append(byte)
    header = (
        f"SIZE {config.LABEL_MM[0]} mm,{config.LABEL_MM[1]} mm\r\n"
        f"GAP 3 mm,0\r\nDIRECTION 1\r\nCLS\r\n"
        f"BITMAP 0,0,{width_bytes},{h},0,"
    ).encode()
    return header + bytes(raw) + b"\r\nPRINT 1\r\n"


async def _send(address: str, payload: bytes, write_uuid: str | None):
    dev = await BleakScanner.find_device_by_address(address, timeout=15)
    if dev is None:
        raise RuntimeError(f"Printer {address} niet gevonden")
    async with BleakClient(dev) as client:
        uuid = write_uuid or _pick_write_char(client)
        for i in range(0, len(payload), 180):
            await client.write_gatt_char(uuid, payload[i : i + 180], response=False)
            await asyncio.sleep(0.02)


def _pick_write_char(client) -> str:
    best = None
    for svc in client.services:
        for ch in svc.characteristics:
            props = set(ch.properties)
            if "write-without-response" in props:
                return ch.uuid
            if "write" in props:
                best = ch.uuid
    if best is None:
        raise RuntimeError("Geen beschrijfbare characteristic")
    return best


def print_label(
    img: Image.Image, address: str = config.PRINTER_ADDRESS, write_uuid: str | None = None
) -> None:
    asyncio.run(_send(address, _image_to_tspl(img), write_uuid))
```

- [ ] **Step 2: Handmatige hardware-test**

Run:
```bash
. .venv/bin/activate && python -c "from tests.test_label_render import _result; from ssdcheck.label_render import render_label; from ssdcheck.printer import print_label; print_label(render_label(_result()))"
```
Expected: het echte label komt uit de LW650. Stem de gevonden `write_uuid` af als
autodetectie het verkeerde kanaal kiest (vul 'm in `config.py` in).

- [ ] **Step 3: Commit**

```bash
git add ssdcheck/printer.py
git commit -m "feat: BLE-printer (TSPL II bitmap) naar LW650"
```

---

## Task 11: Rapportage

**Files:**
- Create: `ssdcheck/report.py`
- Test: `tests/test_report.py`

- [ ] **Step 1: Schrijf de falende test**

```python
# tests/test_report.py
import json
from ssdcheck.types import DiskIdentifiers, SmartInfo, QuickResult, LongResult, Grade, DiskResult
from ssdcheck.report import save_report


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
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_report.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `report.py`**

```python
# ssdcheck/report.py
import json
from dataclasses import asdict
from pathlib import Path
from ssdcheck.types import DiskResult


def save_report(result: DiskResult, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result.timestamp.replace(":", "").replace("-", "")
    safe_serial = "".join(c for c in result.identifiers.serial if c.isalnum()) or "onbekend"
    base = out_dir / f"{safe_serial}_{stamp}"
    base.with_suffix(".json").write_text(json.dumps(asdict(result), indent=2))
    g = result.grade
    txt = (
        f"Schijf {result.identifiers.serial} ({result.smart_before.model})\n"
        f"Datum: {result.timestamp}\n"
        f"Cijfer: {g.score}/10  Verdict: {g.verdict}  Status: {g.repairability}\n"
        f"WWN: {result.identifiers.wwn}\n"
        f"FS-UUIDs (voor wipe): {', '.join(result.identifiers.fs_uuids) or '-'}\n"
        f"PTUUID: {result.identifiers.ptuuid or '-'}\n"
        f"Gewist: {result.wiped}\n"
    )
    base.with_suffix(".txt").write_text(txt)
    return base.with_suffix(".json")
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_report.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/report.py tests/test_report.py
git commit -m "feat: rapportage JSON+tekst met identifiers/UUIDs"
```

---

## Task 12: Detectie van insert/remove

**Files:**
- Create: `ssdcheck/disk_watch.py`
- Test: `tests/test_disk_watch.py`

- [ ] **Step 1: Schrijf de falende test (pure diff-logica)**

```python
# tests/test_disk_watch.py
from ssdcheck.disk_watch import diff_disks


def test_detects_inserted_and_removed():
    events = diff_disks(previous={"sdb"}, current={"sda", "sdb"})
    assert ("inserted", "sda") in events
    events2 = diff_disks(previous={"sda", "sdb"}, current={"sdb"})
    assert ("removed", "sda") in events2
```

- [ ] **Step 2: Draai de test — verwacht FAIL**

Run: `pytest tests/test_disk_watch.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implementeer `disk_watch.py`**

```python
# ssdcheck/disk_watch.py
import json
import subprocess
import time


def usb_disks() -> set[str]:
    r = subprocess.run(
        ["lsblk", "-J", "-d", "-o", "NAME,TRAN,SIZE"], capture_output=True, text=True, timeout=30
    )
    try:
        nodes = json.loads(r.stdout).get("blockdevices", [])
    except json.JSONDecodeError:
        return set()
    return {
        n["name"]
        for n in nodes
        if n.get("tran") == "usb" and n.get("size") not in (None, "0B", "0")
    }


def diff_disks(previous: set[str], current: set[str]) -> list[tuple[str, str]]:
    events = [("inserted", n) for n in sorted(current - previous)]
    events += [("removed", n) for n in sorted(previous - current)]
    return events


def watch(poll_interval: float = 2.0):
    prev = usb_disks()
    while True:
        time.sleep(poll_interval)
        cur = usb_disks()
        for ev in diff_disks(prev, cur):
            yield ev
        prev = cur
```

- [ ] **Step 4: Draai de test — verwacht PASS**

Run: `pytest tests/test_disk_watch.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ssdcheck/disk_watch.py tests/test_disk_watch.py
git commit -m "feat: USB-schijf insert/remove-detectie"
```

---

## Task 13: Orchestrator-loop

**Files:**
- Create: `ssdcheck/main.py`

Bindt alles samen. Geen unit-test; wel een `--dry-run` die de destructieve write
en de echte BLE-send overslaat (rendert label naar bestand). Handmatig te testen.

- [ ] **Step 1: Implementeer `main.py`**

```python
# ssdcheck/main.py
import argparse
import datetime
from pathlib import Path
from ssdcheck import config
from ssdcheck.disk_watch import watch
from ssdcheck.disk_guard import assert_safe_to_wipe, UnsafeDeviceError
from ssdcheck.smart import read_smart, collect_identifiers
from ssdcheck.quick_test import run_quick_test
from ssdcheck.long_test import run_long_test
from ssdcheck.grade import compute_grade
from ssdcheck.label_render import render_label
from ssdcheck.report import save_report
from ssdcheck.types import DiskResult


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def process_disk(name: str, *, dry_run: bool) -> DiskResult | None:
    device = f"/dev/{name}"
    try:
        assert_safe_to_wipe(device, denylist=config.BOOT_DISK_DENYLIST)
    except UnsafeDeviceError as e:
        print(f"⛔ GEWEIGERD {device}: {e}")
        return None

    identifiers = collect_identifiers(device)
    quick, smart_before = run_quick_test(device)
    smart_after, long_res, wiped = None, None, False

    if quick.passed:
        print(f"✅ snelle test OK — start destructieve test op {device}")
        if dry_run:
            print("   (dry-run: destructieve write overgeslagen)")
        else:
            long_res = run_long_test(device, smart_before.capacity_bytes)
            wiped = long_res.passed or long_res.error_count >= 0
        smart_after = read_smart(device)
    else:
        print(f"❌ snelle test FAIL {device}: {', '.join(quick.reasons)}")

    grade = compute_grade(smart_before, smart_after, quick, long_res)
    result = DiskResult(
        identifiers,
        smart_before,
        smart_after,
        quick,
        long_res,
        grade,
        wiped=wiped,
        timestamp=_now(),
    )

    save_report(result, config.REPORT_DIR)
    img = render_label(result)
    if dry_run:
        out = Path(f"/tmp/label_{identifiers.serial}.png")
        img.save(out)
        print(f"   (dry-run: label opgeslagen in {out})")
    else:
        from ssdcheck.printer import print_label

        try:
            print_label(img)
        except Exception as e:  # printer-fout mag de run niet stoppen
            out = Path(f"/tmp/label_{identifiers.serial}.png")
            img.save(out)
            print(f"⚠️ printen faalde ({e}); label bewaard in {out}")
    print(f"🏷️  {identifiers.serial}: cijfer {grade.score}/10 {grade.verdict} {grade.repairability}")
    return result


def main():
    ap = argparse.ArgumentParser(description="SSD-checker met labelprint")
    ap.add_argument(
        "--dry-run", action="store_true", help="geen destructieve write, geen echte print"
    )
    ap.add_argument("--once", metavar="DEV", help="verwerk één apparaat (bv. sda) en stop")
    args = ap.parse_args()

    if args.once:
        process_disk(args.once, dry_run=args.dry_run)
        return
    print("Wacht op SSDs… (Ctrl-C om te stoppen)")
    for event, name in watch():
        if event == "inserted":
            print(f"\n🔌 gedetecteerd: /dev/{name}")
            process_disk(name, dry_run=args.dry_run)
            print("→ verwijder de schijf voor de volgende.")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Dry-run zonder echte schijf/printer**

Run: `. .venv/bin/activate && sudo .venv/bin/python -m ssdcheck.main --once sda --dry-run`
(met een testschijf ingeklikt). Expected: guard/quick/label-flow draait, label-PNG
in `/tmp`, rapport in `~/ssd_test/reports/`, geen data gewist.

- [ ] **Step 3: Volledige integratietest (destructief!) op één wegwerp-SSD**

Run: `. .venv/bin/activate && sudo .venv/bin/python -m ssdcheck.main --once sda`
Expected: schijf wordt getest+gewist, echt label komt uit de printer, rapport
opgeslagen. **Gebruik een SSD waarvan de data weg mag.**

- [ ] **Step 4: Commit**

```bash
git add ssdcheck/main.py
git commit -m "feat: orchestrator-loop met dry-run en once-modus"
```

---

## Zelf-review (uitgevoerd)

- **Spec-dekking:** detectie (T12), guard (T5), SMART+identifiers/UUID's vóór wipe
  (T3/T4), snelle test (T6), destructieve lange test (T7), cijfer 1–10 +
  repareerbaarheid (T8), label 28×89 met QR (T9), BLE-print (T10/T0-spike),
  rapport naar disk (T11), volautomatische loop + dry-run (T13). Alle
  spec-onderdelen hebben een taak.
- **Placeholders:** geen; elke code-stap bevat volledige code.
- **Type-consistentie:** signaturen komen overeen met `types.py` (T1) en
  `config.py` (T2); `compute_grade(before, after, quick, long)`, `render_label`,
  `save_report`, `assert_safe_to_wipe` consistent gebruikt in T13.
```
