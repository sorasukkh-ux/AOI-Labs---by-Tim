"""Update 189: the employee card in colour (ID-card size 85.6 x 54 mm at 300 dpi) with the worker's photo.

Used for the LINE picture and the colour print page (a colour printer / save as PDF). The 80 mm receipt printer
prints black and white only (printing.render "empcard")."""
import io
import os

W, H = 1012, 638                                   # CR80 at 300 dpi
BLUE, DARK, GREY, WHITE, GOLD = (37, 99, 235), (17, 24, 39), (100, 116, 139), (255, 255, 255), (234, 179, 8)


def _logo():
    from PIL import Image
    path = os.path.join(os.path.dirname(__file__), "..", "views", "static", "img", "logo.png")
    return Image.open(path).convert("RGBA") if os.path.exists(path) else None


def _fit(draw, text, size, bold, width):
    from .printing import font, text_width
    while size > 18 and text_width(draw, text, font(size, bold)) > width:
        size -= 2
    return font(size, bold)


def render(emp, face=None, title="บัตรพนักงาน", since_label="เริ่มงาน", mill="AOI Labs"):
    """PNG bytes of the colour card."""
    from PIL import Image, ImageDraw, ImageOps
    from . import qr_png
    from .hr import CARD_QR_PREFIX
    from .printing import draw_text, font
    im = Image.new("RGB", (W, H), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 150), fill=BLUE)                     # header band
    d.rectangle((0, 150, W, 160), fill=GOLD)
    logo = _logo()
    x = 36
    if logo:
        logo.thumbnail((200, 110))
        plate = Image.new("RGB", (logo.width + 20, logo.height + 16), WHITE)
        plate.paste(logo, (10, 8), logo)
        im.paste(plate, (x, (150 - plate.height) // 2))
        x += plate.width + 26
    draw_text(d, (x, 28), mill, font(46, True), WHITE)
    draw_text(d, (x, 86), title, font(34), WHITE)
    # photo
    px, py, pw, ph = 40, 196, 300, 380
    if face:
        photo = ImageOps.fit(ImageOps.exif_transpose(Image.open(io.BytesIO(face))).convert("RGB"), (pw, ph))
        mask = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), 22, fill=255)
        im.paste(photo, (px, py), mask)
    else:
        d.rounded_rectangle((px, py, px + pw, py + ph), 22, fill=(238, 242, 247))
    d.rounded_rectangle((px - 3, py - 3, px + pw + 3, py + ph + 3), 24, outline=BLUE, width=4)
    # text
    tx, tw = px + pw + 34, 380
    y = 200
    name = emp.get("EMP_NAME") or emp["EMP_ID"]
    f = _fit(d, name, 46, True, tw)
    draw_text(d, (tx, y), name, f, DARK)
    y += f.size + 18
    if emp.get("NICK_NAME"):
        draw_text(d, (tx, y), "(%s)" % emp["NICK_NAME"], font(34), GREY)
        y += 50
    if emp.get("JOB_TITLE"):
        f = _fit(d, emp["JOB_TITLE"], 32, False, tw)
        draw_text(d, (tx, y), emp["JOB_TITLE"], f, DARK)
        y += 48
    draw_text(d, (tx, 470), emp["EMP_ID"], font(64, True), BLUE)
    if emp.get("START_DATE"):
        s = emp["START_DATE"]
        draw_text(d, (tx, 556), "%s %s/%s/%s" % (since_label, s[8:10], s[5:7], s[:4]), font(28), GREY)
    # QR
    m = qr_png.encode(CARD_QR_PREFIX + emp["EMP_ID"])
    n = len(m) + 4
    scale = 230 // n
    qx, qy = W - 36 - n * scale, 230
    d.rectangle((qx, qy, qx + n * scale, qy + n * scale), fill=WHITE)
    for r, line in enumerate(m):
        for c, dark in enumerate(line):
            if dark:
                d.rectangle((qx + (c + 2) * scale, qy + (r + 2) * scale, qx + (c + 3) * scale - 1, qy + (r + 3) * scale - 1), fill=DARK)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def png(emp_id):
    from . import hr
    from ..i18n import t
    emp = hr.employee(emp_id)
    if not emp:
        return None
    return render(emp, hr.face_image(emp_id), t("hrCardTitle"), t("hrCardSinceLbl"))
