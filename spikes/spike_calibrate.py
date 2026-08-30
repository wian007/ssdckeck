"""Kalibratie-print: kader + randmarkeringen om de printbare zone te meten.

Tekent op een 224x711 portret-canvas (28x89mm @203dpi) een buitenkader, plus
labels TOP/BOT/L/R en tick-lijnen op 10-dot van elke rand. Zo zie je welke rand
wordt afgesneden en hoeveel.
"""

import asyncio
import os
import sys

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont

ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS")
WRITE_CHAR = "00000000-0000-0000-0000-00000000ff02"
W, H = 224, 711


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def calibration_image() -> Image.Image:
    img = Image.new("1", (W, H), 1)
    d = ImageDraw.Draw(img)
    # Buitenkader op de absolute rand
    d.rectangle([0, 0, W - 1, H - 1], outline=0)
    # Binnenkader op 10 dots (veilige marge-indicatie)
    d.rectangle([10, 10, W - 11, H - 11], outline=0)
    # Randlabels
    d.text((80, 14), "TOP", font=_font(20), fill=0)
    d.text((70, H - 40), "BOT", font=_font(20), fill=0)
    d.text((14, H // 2), "L", font=_font(20), fill=0)
    d.text((W - 30, H // 2), "R", font=_font(20), fill=0)
    # Liniaal: tickjes elke 50 dots langs links
    for y in range(0, H, 50):
        d.line([0, y, 18, y], fill=0)
        d.text((22, y), str(y), font=_font(12), fill=0)
    return img


def image_to_tspl(img: Image.Image) -> bytes:
    img = img.convert("1")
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
                if not black:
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
        raise SystemExit("Zet SSDCHECK_PRINTER_ADDRESS")
    payload = image_to_tspl(calibration_image())
    dev = await BleakScanner.find_device_by_address(ADDRESS, timeout=20)
    if dev is None:
        raise SystemExit("Printer niet gevonden")
    async with BleakClient(dev) as client:
        print(f"Versturen kalibratie ({len(payload)} bytes) ...")
        await _write_chunked(client, WRITE_CHAR, payload)
        await asyncio.sleep(1.5)
        print("Klaar. Welke randen/tick-getallen zie je nog?")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit as e:
        print(e, file=sys.stderr)
        sys.exit(1)
