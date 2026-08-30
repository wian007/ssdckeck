"""Veiligheidsguards om te voorkomen dat niet-USB schijven of bootschijven gewist worden.

Controleert via lsblk of het doelapparaat daadwerkelijk een losgekoppelde USB-schijf is,
geen actieve mountpoints bevat en niet op de denylist (interne NVMe/bootschijf) staat.
"""

import json
import subprocess


class UnsafeDeviceError(Exception):
    """Wordt geworpen wanneer een apparaat niet veilig bevonden is voor destructieve acties."""


def _load_tree(device: str) -> dict:
    """Laad de apparaatboomstructuur in JSON-formaat via lsblk."""
    r = subprocess.run(
        ["lsblk", "-J", "-o", "NAME,TRAN,MOUNTPOINTS", device],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return json.loads(r.stdout)


def _mounted(node: dict) -> bool:
    """Controleer recursief of een apparaatknooppunt of onderliggende partitie gemount is."""
    if any(mp for mp in (node.get("mountpoints") or []) if mp):
        return True
    return any(_mounted(c) for c in node.get("children", []))


def assert_safe_to_wipe(device: str, *, tree: dict | None = None, denylist: set[str]) -> None:
    """Valideer dat een schijf 100% veilig is om destructief te overschrijven.

    Args:
        device: Pad naar het blokapparaat (bv. "/dev/sda" of "sda").
        tree: Optionele voorgeladen lsblk boomstructuur (handig voor tests).
        denylist: Set van apparaatnamen die nooit aangeraakt mogen worden (bv. bootschijf).

    Raises:
        UnsafeDeviceError: Als de schijf op de denylist staat, geen USB-transport heeft,
                           gemount is, of niet in lsblk gevonden kan worden.
    """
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
