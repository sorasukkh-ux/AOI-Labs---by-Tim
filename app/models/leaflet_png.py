"""Update 147: the LINE member leaflet (update 108) as a picture (PNG) - to post on LINE, Facebook or send to a
print shop. The same design as the printed A5 leaflet, drawn on the server with Pillow and the Thai font of the
server (printing.font), the QR from qr_png. A5 landscape at 10 px per mm (2100 x 1480)."""
import io
import os

W, H, MM = 2100, 1480, 10
GREEN, LINE_GREEN, DARK, ORANGE, SOFT, GREY = (22, 101, 52), (6, 199, 85), (15, 42, 23), (234, 88, 12), (63, 93, 71), (75, 85, 99)


def render(qr_text, oa=None, leaf_id=None):
    """PNG bytes of the leaflet. qr_text None -> a note to set AOI_LINE_OA_ID instead of the QR."""
    from PIL import Image, ImageDraw
    from .printing import font, draw_text, text_width
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    # the coloured edge on the left (green -> amber)
    for y in range(H):
        f = y / H
        c = tuple(int(a + (b - a) * min(1, f / 0.6)) for a, b in zip(LINE_GREEN, (22, 163, 74))) if f < 0.6 else \
            tuple(int(a + (b - a) * (f - 0.6) / 0.4) for a, b in zip((22, 163, 74), (245, 158, 11)))
        d.line((0, y, 4 * MM, y), fill=c)
    # rice grains in the corner, faint
    for i, (x, y, r) in enumerate(((1880, 1160, 20), (1980, 1220, -30), (1760, 1250, 40), (2020, 1100, 10), (1900, 1290, -10))):
        g = Image.new("RGBA", (180, 70), (0, 0, 0, 0))
        ImageDraw.Draw(g).ellipse((0, 0, 179, 69), fill=(245, 158, 11, 70))
        img.paste(g.rotate(r, expand=True), (x - 90, y - 35), g.rotate(r, expand=True))
    left, top = 14 * MM, 9 * MM
    # brand
    logo = os.path.join(os.path.dirname(__file__), "..", "views", "static", "img", "logo.png")
    x = left
    if os.path.exists(logo):
        im = Image.open(logo).convert("RGBA")
        h = 12 * MM
        im = im.resize((int(im.width * h / im.height), h))
        img.paste(im, (x, top), im)
        x += im.width + 3 * MM
    draw_text(d, (x, top + 2 * MM), "โรงสี AOI", font=font(64, True), fill=GREEN)
    y = top + 18 * MM
    # headline
    draw_text(d, (left, y), "สมัครสมาชิก", font=font(130, True), fill=DARK)
    y += 150
    big = font(130, True)
    cx = left
    for text, colour in (("ฟรี!", ORANGE), (" ผ่าน ", DARK), ("LINE", LINE_GREEN)):
        draw_text(d, (cx, y), text, font=big, fill=colour)
        cx += int(text_width(d, text, big))
    y += 175
    draw_text(d, (left, y), "สแกนครั้งเดียว ได้บัตรสมาชิกในมือถือ", font=font(46), fill=SOFT)
    y += 85
    for line in ("แจ้งเตือนเมื่อข้าวสีเสร็จ ไม่ต้องรอที่โรงสี", "ราคาข้าวเปลือก ข้าวสาร รำ ปลายข้าว วันนี้",
                 "สะสมแต้ม ลุ้นของขวัญ รับคูปองส่วนลด", "ใบเสร็จและบัตรสมาชิกส่งเข้า LINE"):
        d.ellipse((left, y + 18, left + 26, y + 44), fill=LINE_GREEN)
        draw_text(d, (left + 50, y), line, font=font(42), fill=DARK)
        y += 66
    y += 50
    # the three steps
    steps = ("สแกน QR ด้วยกล้องมือถือ", "กดส่งข้อความ ในแชท LINE", "กดลิงก์ กรอกชื่อ เบอร์ ที่อยู่")
    bw, gap = 370, 20
    for i, text in enumerate(steps):
        bx = left + i * (bw + gap)
        d.rounded_rectangle((bx, y, bx + bw, y + 210), radius=25, fill=(236, 253, 243), outline=(134, 239, 172), width=3)
        d.ellipse((bx + 18, y + 18, bx + 64, y + 64), fill=LINE_GREEN)
        n = str(i + 1)
        draw_text(d, (bx + 41 - text_width(d, n, font(32, True)) / 2, y + 22), n, font=font(32, True), fill=(255, 255, 255))
        ty = y + 20
        for part in _wrap(d, text, font(40), bw - 95):
            draw_text(d, (bx + 80, ty), part, font=font(40), fill=DARK)
            ty += 54
    # right side: the QR
    qx, qy, qs = 1420, 230, 560
    d.rounded_rectangle((qx - 30, qy - 30, qx + qs + 30, qy + qs + 30), radius=40, fill=(255, 255, 255), outline=LINE_GREEN, width=12)
    if qr_text:
        from . import qr_png
        m = qr_png.encode(qr_text)
        n = len(m)
        cell = qs // n
        off = (qs - cell * n) // 2
        for r, row in enumerate(m):
            for c, dark in enumerate(row):
                if dark:
                    d.rectangle((qx + off + c * cell, qy + off + r * cell, qx + off + (c + 1) * cell - 1, qy + off + (r + 1) * cell - 1), fill=(0, 0, 0))
    else:
        draw_text(d, (qx + 40, qy + qs // 2 - 30), "ตั้งค่า AOI_LINE_OA_ID ก่อน", font=font(40, True), fill=(185, 28, 28))
    cx = qx + qs // 2
    ty = qy + qs + 70
    for text, f, colour in (("สแกนเลย แล้วกดเพิ่มเพื่อน", font(58, True), (6, 160, 70)),
                            (("LINE ID: %s" % oa) if oa else "", font(44), DARK),
                            ("หรือพิมพ์ สมัครสมาชิก ในแชท", font(38), GREY)):
        if text:
            draw_text(d, (cx - text_width(d, text, f) / 2, ty), text, font=f, fill=colour)
            ty += int(f.size * 1.5)
    # footer strip
    d.rectangle((4 * MM, H - 110, W, H), fill=(240, 253, 244))
    foot = "ข้อมูลของท่านใช้เพื่อบริการสมาชิกของโรงสีเท่านั้น"
    draw_text(d, (left, H - 88), foot, font=font(34), fill=SOFT)
    if leaf_id:
        draw_text(d, (W - 40 - text_width(d, leaf_id, font(28)), H - 60), leaf_id, font=font(28), fill=(156, 163, 175))
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _wrap(d, text, f, width):
    from .printing import text_width
    words, lines, cur = text.split(" "), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if text_width(d, test, f) <= width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    return lines + [cur]
