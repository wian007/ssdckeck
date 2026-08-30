"""Fase-0 BLE-spike: print het echte label (28x89mm) naar de LW650.

De printkop is 28 mm breed (224 dots) en voert 89 mm uit (711 dots). Ons label
wordt liggend gerenderd (711x224) voor leesbaarheid, dus we draaien het 90 graden
naar 224x711 (portret) voordat we het als TSPL-bitmap sturen.

Draai met:  SSDCHECK_PRINTER_ADDRESS=xx:xx:... python spikes/spike_ble_print.py
"""

import asyncio
import os
import sys

from bleak import BleakClient, BleakScanner
from PIL import Image

from ssdcheck.label_render import render_label
from ssdcheck.types import (
    DiskIdentifiers,
    DiskResult,
    Grade,
    LongResult,
    QuickResult,
    SmartInfo,
)

ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS")
WRITE_CHAR = "00000000-0000-0000-0000-00000000ff02"


def _sample_result() -> DiskResult:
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


def image_to_tspl(img: Image.Image) -> bytes:
    """Zet een liggend label (711x224) om naar een TSPL-job in portret (224x711)."""
    img = img.rotate(90, expand=True).convert("1")  # -> 224 breed, 711 hoog
    w, h = img.size
    width_bytes = (w + 7) // 8
    px = img.load()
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
    header = b"SIZE 28 mm,89 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1\r\nCLS\r\nBITMAP 0,0,%d,%d,0," % (
        width_bytes,
        h,
    )
    return header + bytes(raw) + b"\r\nPRINT 1,1\r\n"


async def _write_chunked(client, uuid, data, chunk=180):
    for i in range(0, len(data), chunk):
        await client.write_gatt_char(uuid, data[i : i + chunk], response=False)
        await asyncio.sleep(0.02)


async def main():
    if not ADDRESS:
        raise SystemExit("Zet SSDCHECK_PRINTER_ADDRESS op het BT-adres van je printer")
    payload = image_to_tspl(render_label(_sample_result()))
    print(f"Zoeken naar printer {ADDRESS} ...")
    dev = await BleakScanner.find_device_by_address(ADDRESS, timeout=20)
    if dev is None:
        raise SystemExit("Printer niet gevonden — staat 'ie aan/in bereik?")
    print(f"Gevonden: {dev}. Verbinden ...")
    async with BleakClient(dev) as client:
        print(f"Verbonden. Versturen ({len(payload)} bytes) naar {WRITE_CHAR} ...")
        await _write_chunked(client, WRITE_CHAR, payload)
        await asyncio.sleep(1.5)
        print("Verstuurd. Klopt de oriëntatie nu?")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit as e:
        print(e, file=sys.stderr)
        sys.exit(1)
