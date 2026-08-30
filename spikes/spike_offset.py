"""Offset-test: print hetzelfde blok bij 3 horizontale offsets.

Links viel weg, dus we schuiven het beeld naar rechts. Dit label toont drie
genummerde balken die elk bij een andere x-offset beginnen; de eerste die je
VOLLEDIG ziet (inclusief het cijfer en het linker |-teken) geeft de juiste offset.
"""

import asyncio
import os
import sys

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont

ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS")
WRITE_CHAR = "00000000-0000-0000-0000-00000000ff02"
W, H = 224, 711
OFFSETS = [0, 8, 16, 24, 32]


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def offset_image() -> Image.Image:
    img = Image.new("1", (W, H), 1)
    d = ImageDraw.Draw(img)
    y = 30
    for off in OFFSETS:
        # Een balk die exact op x=off begint, met het offsetgetal ernaast.
        d.rectangle([off, y, off + 40, y + 40], fill=0)
        d.text((off + 50, y + 8), f"|{off}", font=_font(28), fill=0)
        y += 70
    d.text((10, y + 20), "eerste", font=_font(22), fill=0)
    d.text((10, y + 50), "volledig", font=_font(22), fill=0)
    d.text((10, y + 80), "zichtbaar", font=_font(22), fill=0)
    d.text((10, y + 110), "= offset", font=_font(22), fill=0)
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
    payload = image_to_tspl(offset_image())
    dev = await BleakScanner.find_device_by_address(ADDRESS, timeout=20)
    if dev is None:
        raise SystemExit("Printer niet gevonden")
    async with BleakClient(dev) as client:
        print(f"Versturen offset-test ({len(payload)} bytes) ...")
        await _write_chunked(client, WRITE_CHAR, payload)
        await asyncio.sleep(1.5)
        print("Klaar. Welke balk is als eerste volledig zichtbaar?")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit as e:
        print(e, file=sys.stderr)
        sys.exit(1)
