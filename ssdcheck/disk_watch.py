"""Monitoring en insert/remove-detectie van aangesloten USB-schijven.

Bewaakt het systeem via periodieke lsblk polls en detecteert wanneer een schijf
wordt ingeplugd of losgekoppeld.
"""

import json
import subprocess
import time


def usb_disks() -> set[str]:
    """Haal de set van actieve USB-schijven op die data/capaciteit bevatten (grootte > 0B)."""
    r = subprocess.run(
        ["lsblk", "-J", "-d", "-o", "NAME,TRAN,SIZE"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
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


def all_usb_devices() -> dict[str, str]:
    """Geeft een dict van {naam: grootte} voor alle USB block-apparaten (inclusief 0B leeg)."""
    r = subprocess.run(
        ["lsblk", "-J", "-d", "-o", "NAME,TRAN,SIZE"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    try:
        nodes = json.loads(r.stdout).get("blockdevices", [])
    except json.JSONDecodeError:
        return {}
    return {n["name"]: (n.get("size") or "0B") for n in nodes if n.get("tran") == "usb"}


def diff_disks(previous: set[str], current: set[str]) -> list[tuple[str, str]]:
    """Bereken insert- en remove-events op basis van twee schijf-sets.

    Returns:
        Lijst met tuples van ("inserted"|"removed", apparaatnaam).
    """
    events = [("inserted", n) for n in sorted(current - previous)]
    events += [("removed", n) for n in sorted(previous - current)]
    return events


def watch(poll_interval: float = 2.0):
    """Generator die continu het systeem monitort en insert/remove events yieldt."""
    prev = usb_disks()
    while True:
        time.sleep(poll_interval)
        cur = usb_disks()
        yield from diff_disks(prev, cur)
        prev = cur
