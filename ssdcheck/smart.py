"""Uitlezen en parsen van SMART-parameters en schijfidentifiers.

Ondersteunt automatische fallback naar -d sat en -d sat,auto voor USB-SATA bridges
(zoals ASMedia ASM1153) en verzamelt partitie-/bestandssysteem-UUID's vóór het wissen.
"""

import json
import subprocess

from ssdcheck.types import DiskIdentifiers, SmartInfo


def _attr(table: list[dict], attr_id: int) -> int | None:
    """Haal de raw-waarde op van een SMART attribuut ID uit de attribuuttabel."""
    for row in table:
        if row.get("id") == attr_id:
            return row.get("raw", {}).get("value")
    return None


def _wwn(data: dict) -> str | None:
    """Formatteer het WWN object uit smartctl JSON naar een leesbare string."""
    w = data.get("wwn")
    if not w:
        return None
    return f"{w.get('naa')} {w.get('oui')} {w.get('id')}"


def parse_smart(data: dict) -> SmartInfo:
    """Zet een smartctl JSON-dict om naar een gestructureerd SmartInfo object."""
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


def _smartctl_json(device: str, device_type: str | None) -> dict:
    """Voer smartctl uit met optioneel apparaattype (-d) en retourneer JSON-uitvoer."""
    cmd = ["smartctl", "-a", "-j"]
    if device_type:
        cmd += ["-d", device_type]
    cmd.append(device)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    try:
        return json.loads(r.stdout) if r.stdout.strip() else {}
    except json.JSONDecodeError:
        return {}


def read_smart(device: str) -> SmartInfo:
    """Lees SMART-gegevens van een schijf met automatische USB-SATA bridge fallback."""
    data = _smartctl_json(device, None)
    if not data.get("serial_number"):
        data = _smartctl_json(device, "sat")  # ASM1153-bridge fallback
    if not data.get("serial_number"):
        data = _smartctl_json(device, "sat,auto")
    return parse_smart(data)


def collect_identifiers(device: str) -> DiskIdentifiers:
    """Verzamel alle identificatiekenmerken (serienummer, WWN, partitie UUID's)."""
    s = read_smart(device)
    fs_uuids, ptuuid = [], None
    lb = subprocess.run(
        ["lsblk", "-J", "-o", "NAME,UUID,PTUUID", device],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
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
