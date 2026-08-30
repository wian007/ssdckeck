"""Y-kalibratie: fijne liniaal over het staartstuk om de echte labellengte te meten.

Print van y=600 tot y=710 een tick elke 10 dots met het getal erbij, plus een
doorlopende lijn langs de rand. Het hoogste getal dat nog volledig zichtbaar is,
is de bruikbare lengte in dots.
"""

import asyncio
import os
import sys

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont

from ssdcheck import config
from ssdcheck.printer import image_to_tspl

ADDRESS = os.environ.get("SSDCHECK_PRINTER_ADDRESS")
W, H = config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX  # liggend 711x224


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def ycal_image() -> Image.Image:
    """Liggend canvas; na rotatie wordt de x-as van dit beeld de lengte-as."""
    img = Image.new("1", (W, H), 1)
    d = ImageDraw.Draw(img)
    # Ticks elke 10 dots vanaf 600: label toont de afstand vanaf de start.
    for x in range(600, W, 10):
        big = x % 50 == 0
        d.line([x, 0, x, 40 if big else 22], fill=0)
        if big:
            d.text((x + 2, 45), str(x), font=_font(18), fill=0)
    # Doorlopende lijn zodat je ziet waar de print stopt.
    d.line([0, H - 3, W - 1, H - 3], fill=0)
    d.text((20, 90), "Y-KALIBRATIE: hoogste zichtbare getal =", font=_font(20), fill=0)
    d.text((20, 120), "bruikbare lengte in dots", font=_font(20), fill=0)
    return img


async def _write_chunked(client, uuid, data, chunk=180):
    for i in range(0, len(data), chunk):
        await client.write_gatt_char(uuid, data[i : i + chunk], response=False)
        await asyncio.sleep(0.02)


async def main():
    if not ADDRESS:
        raise SystemExit("Zet SSDCHECK_PRINTER_ADDRESS")
    payload = image_to_tspl(ycal_image())
    dev = await BleakScanner.find_device_by_address(ADDRESS, timeout=20)
    if dev is None:
        raise SystemExit("Printer niet gevonden")
    async with BleakClient(dev) as client:
        print(f"Versturen y-kalibratie ({len(payload)} bytes) ...")
        await _write_chunked(client, config.PRINTER_WRITE_CHAR, payload)
        await asyncio.sleep(1.5)
        print("Klaar. Hoogste volledig zichtbare getal?")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit as e:
        print(e, file=sys.stderr)
        sys.exit(1)
