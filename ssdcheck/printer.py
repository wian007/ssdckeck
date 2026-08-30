"""BLE-printen naar de 123inkt LW650 (Labelife/Aimo-Quyin, TSPL II over GATT).

Gekalibreerd met de spikes in spikes/: het label wordt liggend gerenderd
(711x224) en hier 90 graden gedraaid naar portret (224x711), omdat de printkop
28 mm breed is en 89 mm uitvoert. De eerste PRINT_X_OFFSET_DOTS dots links
vallen buiten de printbare zone, dus het beeld schuift naar rechts.
"""

import asyncio

from PIL import Image

from ssdcheck import config


def rotate_for_printer(img: Image.Image) -> Image.Image:
    """Liggend label -> portret canvas met horizontale offset."""
    rotated = img.rotate(90, expand=True).convert("1")
    canvas = Image.new("1", rotated.size, 1)  # wit
    offset = config.PRINT_X_OFFSET_DOTS
    # Beeld naar rechts schuiven; wat er rechts afvalt is de onbedrukte marge.
    cropped = rotated.crop((0, 0, rotated.width - offset, rotated.height))
    canvas.paste(cropped, (offset, 0))
    return canvas


def image_to_tspl(img: Image.Image) -> bytes:
    """Zet een monochroom label om naar een TSPL II BITMAP-printjob."""
    img = rotate_for_printer(img)
    w, h = img.size
    # De printer verwacht hele bytes per rij. Zolang de breedte een 8-voud is,
    # zijn afronden naar boven en beneden gelijk; is dat niet zo, dan zou een
    # deel van de rij wegvallen of verschuiven (scheef beeld).
    if w % 8:
        raise ValueError(
            f"labelbreedte {w} dots is geen veelvoud van 8; pas LABEL_HEIGHT_PX in config.py aan"
        )
    width_bytes = w // 8
    px = img.load()
    if px is None:
        raise RuntimeError("Kan pixeldata niet laden uit afbeelding")
    raw = bytearray()
    for y in range(h):
        for bx in range(width_bytes):
            byte = 0
            for bit in range(8):
                x = bx * 8 + bit
                black = (x < w) and (px[x, y] == 0)
                if not black:  # TSPL BITMAP: bit 0 = zwart, 1 = wit
                    byte |= 0x80 >> bit
            raw.append(byte)
    mm_w, mm_h = config.LABEL_MM[1], config.LABEL_MM[0]  # portret: 28 x 89
    header = b"SIZE %d mm,%d mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1\r\nCLS\r\nBITMAP 0,0,%d,%d,0," % (
        mm_w,
        mm_h,
        width_bytes,
        h,
    )
    return header + bytes(raw) + b"\r\nPRINT 1,1\r\n"


PRINT_SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
# Namen waarmee deze labelprinters zich melden (LW650 adverteert simpelweg "650").
NAME_HINTS = ("650", "lw650", "printer", "label", "phomemo", "munbyn", "quyin")


def score_candidate(name: str | None, service_uuids: list[str]) -> int:
    """Hoe waarschijnlijk is dit een labelprinter? Hoger = beter, 0 = niet."""
    score = 0
    if any(u.lower() == PRINT_SERVICE_UUID for u in service_uuids):
        score += 10  # adverteert de print-service: sterk signaal
    low = (name or "").lower()
    if any(hint in low for hint in NAME_HINTS):
        score += 5
    return score


async def _discover(timeout: float) -> list[tuple[int, str, str]]:
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    hits = []
    for dev, adv in found.values():
        score = score_candidate(adv.local_name or dev.name, list(adv.service_uuids or []))
        if score:
            hits.append((score, dev.address, adv.local_name or dev.name or "?"))
    return sorted(hits, reverse=True)


def find_printers(timeout: float = 10.0) -> list[tuple[int, str, str]]:
    """Scan naar labelprinters; geeft (score, adres, naam), beste eerst."""
    return asyncio.run(_discover(timeout))


def discover_address(timeout: float = 10.0) -> str:
    """Zoek het adres van de meest waarschijnlijke labelprinter."""
    hits = find_printers(timeout)
    if not hits:
        raise RuntimeError(
            "Geen labelprinter gevonden. Staat 'ie aan en in bereik? "
            "Anders: zet SSDCHECK_PRINTER_ADDRESS in .env"
        )
    return hits[0][1]


async def _send(address: str, payload: bytes, write_uuid: str) -> None:
    from bleak import BleakClient, BleakScanner

    dev = await BleakScanner.find_device_by_address(address, timeout=20)
    if dev is None:
        raise RuntimeError(f"Printer {address} niet gevonden (aan? in bereik?)")
    async with BleakClient(dev) as client:
        chunk = config.PRINT_CHUNK_BYTES
        for i in range(0, len(payload), chunk):
            await client.write_gatt_char(write_uuid, payload[i : i + chunk], response=False)
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.0)  # printer laten afronden voor disconnect


def print_label(
    img: Image.Image, address: str | None = None, write_uuid: str | None = None
) -> None:
    """Print een gerenderd label. Raiset RuntimeError als het niet lukt."""
    address = address or config.PRINTER_ADDRESS
    if not address:
        # Geen adres geconfigureerd: zelf zoeken in plaats van opgeven.
        address = discover_address()
        print(f"   printer automatisch gevonden: {address}")
    asyncio.run(_send(address, image_to_tspl(img), write_uuid or config.PRINTER_WRITE_CHAR))
