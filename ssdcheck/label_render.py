"""Generatie en rendering van 28x89 mm labels met QR-code en testscores.

Rendert een 1-bit monochroom bitmap-canvas met model, capaciteit, serienummer,
QR-code, cijfer (1-10), aftrekredenen, slijtage% en wisstatus.
"""

import qrcode
from PIL import Image, ImageDraw, ImageFont

from ssdcheck import config
from ssdcheck.types import DiskResult


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Laad het DejaVuSans-Bold lettertype of val terug op het standaard PIL lettertype."""
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def render_label(result: DiskResult) -> Image.Image:
    """Render een compleet 1-bit label voor de LW650 printer op basis van testresultaten."""
    W, H = config.LABEL_WIDTH_PX, config.LABEL_HEIGHT_PX
    img = Image.new("1", (W, H), 1)  # 1-bit, wit
    d = ImageDraw.Draw(img)
    g = result.grade
    cap_gb = round(result.smart_before.capacity_bytes / 1e9)

    # QR van het serienummer, rechts
    qr = qrcode.QRCode(box_size=2, border=1)
    qr.add_data(result.identifiers.serial)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").get_image().convert("1")
    qr_img = qr_img.resize((H - 20, H - 20))
    img.paste(qr_img, (W - qr_img.width - 6, 10))

    # Tekstregels, links
    wear = result.smart_before.percent_life_remaining
    wear_str = f"{wear}%" if wear is not None else "?"
    poh = result.smart_before.power_on_hours
    poh_str = f"{round(poh / 1000)}k u" if poh is not None else "? u"

    reason_str = f"Reden: {', '.join(g.notes)}"[:50] if g.notes else "Reden: Geen gebreken (10/10)"

    lines = [
        (f"{result.smart_before.model[:24]}", 20),
        (f"{cap_gb} GB   SN:{result.identifiers.serial[:16]}", 16),
        (f"CIJFER {g.score}/10   {g.verdict}", 24),
        (f"{g.repairability}   wear:{wear_str}   POH:{poh_str}", 15),
        (reason_str, 13),
        (f"{result.timestamp[:10]}   {'GEWIST' if result.wiped else 'niet gewist'}", 13),
    ]
    y = 6
    for text, size in lines:
        d.text((6, y), text, font=_font(size), fill=0)
        y += size + 4
    return img
