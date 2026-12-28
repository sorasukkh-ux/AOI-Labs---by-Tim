"""The real rice quality grader for the Raspberry Pi (update 132): a flatbed scanner instead of a camera, and it keeps
working when the internet or AOI is down.

Why a flatbed scanner: even light, no shadows, no lens distortion and a known scale (dots per inch), so a grain's
length in millimetres needs no calibration. Any scanner that Linux "SANE" supports works (e.g. Canon LiDE 300 / 400).

Set up once on the Pi:
    sudo apt install sane-utils python3-opencv python3-numpy
    scanimage -L                                   (the scanner must be listed)
    python3 scripts/aoi_grader.py --init           (asks AOI's address, the grader id and its device key -> grader.json)

Every day:
    python3 scripts/aoi_grader.py                  waits: Enter = scan one sample, q = stop
    python3 scripts/aoi_grader.py --service        update 144: no keyboard - scans when สแกน is pressed on the order in AOI
                                                   (installed as the service aoi-grader by  bash start.sh install-grader)
    python3 scripts/aoi_grader.py --image a.png    grade a picture file instead of scanning (to try it without a scanner)

How to scan: leave the lid OPEN or put a matte black sheet over the grains (the background must be dark), spread about
200 grains so that they do not touch, press Enter. The order is chosen in AOI first ("เลือกออเดอร์นี้เพื่อตรวจ" on the
buying order card); the result is kept with it.

Offline: every result is first written to the queue folder (grader_queue/) and sent from there. With no connection
it simply stays in the queue and is sent, oldest first, when the connection is back (also when the program is started
again). A result made while offline cannot know which order was chosen, so it arrives "not attached" and the staff
attach it by hand (within 72 hours); AOI refuses results older than 7 days.

Exam (update 135): every scan is kept in grader_scans/ (60 days). Samples graded by hand in AOI and marked as exam
samples are graded again by  python3 scripts/aoi_grader.py --exam  - run it after every change of this program (raise
VERSION) and compare the score with the earlier version on AOI > AI > วัดผลเป็นเงิน & ข้อสอบ AI.

What is measured (the same message as scripts/grader_sim.py):
    grains, whole %, broken % (a grain shorter than 3/4 of a whole one; % by area, which follows weight), average
    length / width in mm, and for milled rice chalky % and yellow %. --moisture takes the reading of the moisture meter.
    Head rice % of paddy needs a test mill: mill a weighed paddy sample, scan the milled rice with --sample white and
    give both weights (--paddy-g 100 --milled-g 66): head rice = whole % x milled / paddy.
NOT measured: the rice variety (that needs an AI model trained on labelled grains).
The chalky / yellow limits are starting values: compare with hand grading for 2-4 weeks and adjust them in grader.json.

grader.json and grader_queue/ hold the device key and the results: they are not committed (.gitignore).
"""
import argparse
import base64
import getpass
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VERSION = "1.4"                    # 1.4 (update 201): faster scan (PNM, area_mm, 200 dpi); 1.3: paddy colours  # update 135: sent with every result; the exam in AOI is kept per version - raise it
                                   # whenever the counting changes (code or the limits below)
# update 201: 200 dpi by default (a 7 mm grain is still 55 px) - about half the scanning time of 300 dpi
DEFAULTS = {"url": "http://127.0.0.1:5000", "grader": "", "key": "", "dpi": 200, "device": "", "queue": "grader_queue",
            "scans": "grader_scans", "keep_scans_days": 60,   # update 135: the raw scans, for the exam (--exam)
            "broken_ratio": 0.75,          # shorter than this share of a whole grain = broken
            "min_len_mm": 1.2,             # smaller specks are dust
            "chalk_v": 205, "chalk_s": 45, # a pixel this bright and this colourless is chalky (milled rice)
            "chalk_share": 0.5,            # a grain with this share of chalky pixels is a chalky grain
            "yellow_s": 75,                # a milled grain this saturated (hue yellow) is a yellow grain
            # update 200: paddy colour classes (OpenCV hue 0-179). Starting values - compare with hand counts and adjust
            "paddy_green_h": [30, 90], "paddy_green_s": 40,   # green = immature (unripe) grain
            "paddy_red_h": [8, 165], "paddy_red_s": 60,       # hue below the first / above the second, saturated = red grain
            "paddy_dark_v": 70,                               # this dark = black / damaged grain
            "paddy_foreign_w": 0.55}                          # thinner than this share of a grain = straw / awn (foreign)                               # this dark = black / damaged grain
PHOTO_MAX = 380 * 1024
SAMPLES = ("paddy", "brown", "white")


# ---------- settings ----------
def load_config(path):
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def init_config(path):
    cfg = load_config(path)
    for name, label in (("url", "AOI address (e.g. https://aoi.example.com)"), ("grader", "Grader id (e.g. F2-GRADER)"),
                        ("key", "Device key (Rice quality grading > New key)")):
        prompt = "%s [%s]: " % (label, "kept" if name == "key" and cfg[name] else cfg[name])
        if name == "key":                         # update 149: the hidden prompt looked dead
            print("  (the key is hidden while you type or paste - paste with Ctrl+Shift+V, then press Enter)")
        answer = (getpass.getpass(prompt) if name == "key" else input(prompt)).strip()     # update 146: the key is not shown
        if answer:
            cfg[name] = answer
    cfg["url"], cfg["grader"] = cfg["url"].rstrip("/"), cfg["grader"].upper()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    os.chmod(path, 0o600)
    print("Saved %s (it holds the device key: do not share it)." % path)
    print(link_text(call(cfg, "/command", None, 6), cfg))
    return cfg


def link_text(info, cfg):
    """Update 149: one line about the link to AOI (shown by --init and logged by the service when it changes)."""
    if info.get("http") == 401:
        return ("AOI REFUSED the key of %s (401): in AOI press New key on this grader, then run --init again "
                "and paste the new key." % cfg["grader"])
    if info.get("http"):
        return "AOI answered HTTP %s: %s" % (info["http"], (info.get("body") or "")[:120])
    if info.get("offline"):
        return "AOI NOT REACHABLE at %s (%s) - is AOI running?" % (cfg["url"], info.get("error") or "")
    return "AOI accepted the key: %s is online." % cfg["grader"]


# ---------- AOI ----------
def call(cfg, path, body=None, timeout=20):
    """One request to AOI's device API. {"ok": False, "offline": True} when AOI cannot be reached."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request("%s/api/v1/graders/%s%s" % (cfg["url"], cfg["grader"], path), data=data,
                                 method="POST" if body is not None else "GET",
                                 headers={"X-Device-Key": cfg["key"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return {"ok": False, "http": error.code, "body": error.read().decode("utf-8", "replace")[:300]}
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"ok": False, "offline": True, "error": str(error)}


# ---------- the queue (results wait here until AOI has them) ----------
def enqueue(cfg, body):
    os.makedirs(cfg["queue"], exist_ok=True)
    name = "%s_%03d.json" % (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"), len(os.listdir(cfg["queue"])) % 1000)
    path = os.path.join(cfg["queue"], name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(body, f)
    os.replace(path + ".tmp", path)             # a power cut never leaves half a file
    return path


def waiting(cfg):
    if not os.path.isdir(cfg["queue"]):
        return []
    return sorted(os.path.join(cfg["queue"], n) for n in os.listdir(cfg["queue"]) if n.endswith(".json"))


def flush(cfg, send=call, say=print):
    """Sends the waiting results, oldest first. Returns (sent, still waiting). Stops at the first one AOI cannot be
    reached for; a result AOI refuses (wrong numbers, too old) is moved to rejected/ so it does not block the rest."""
    sent = 0
    for path in waiting(cfg):
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
        reply = send(cfg, "/results", body)
        if reply.get("ok"):
            os.remove(path)
            sent += 1
            say("  sent %s -> %s%s" % (body.get("sample") or os.path.basename(path), reply.get("id"),
                                       ", kept with order %s" % reply["order"] if reply.get("order") else ", not attached to an order"))
        elif reply.get("http") == 422:
            os.makedirs(os.path.join(cfg["queue"], "rejected"), exist_ok=True)
            os.replace(path, os.path.join(cfg["queue"], "rejected", os.path.basename(path)))
            say("  AOI refused %s: %s (moved to rejected/)" % (os.path.basename(path), reply.get("body")))
        else:
            say("  AOI cannot be reached now (%s): %d result(s) wait in %s" %
                ("wrong device key" if reply.get("http") in (401, 403) else reply.get("error") or reply.get("http"),
                 len(waiting(cfg)), cfg["queue"]))
            break
    return sent, len(waiting(cfg))


# ---------- the scanner ----------
def scan(cfg):
    """One colour scan as image bytes (SANE's scanimage). Update 201 (speed): PNM (no compression to wait for) and,
    with "area_mm": [width, height] in grader.json, only that part of the glass from its corner - a sample of
    100-200 grains needs about 150 x 200 mm, not the whole A4."""
    cmd = ["scanimage", "--format=pnm", "--mode", "Color", "--resolution", str(int(cfg["dpi"]))]
    if cfg.get("device"):
        cmd += ["-d", cfg["device"]]
    area = cfg.get("area_mm")
    if isinstance(area, (list, tuple)) and len(area) == 2 and all(isinstance(v, (int, float)) and v > 20 for v in area):
        cmd += ["-l", "0", "-t", "0", "-x", str(area[0]), "-y", str(area[1])]
    done = subprocess.run(cmd, capture_output=True, timeout=180)
    if done.returncode != 0 or not done.stdout:
        raise RuntimeError("scanner: " + (done.stderr.decode("utf-8", "replace").strip() or "no picture") +
                           "  (check: scanimage -L)")
    # update 202: a scanner without the asked resolution rounds it (Canon LiDE 300: 200 -> 150 dpi) and says so;
    # the grains must then be measured with the resolution really used, else every length is wrong
    import re
    found = re.search(r"rounded value of resolution from \d+ to (\d+)", done.stderr.decode("utf-8", "replace"))
    if found and int(found.group(1)) > 0:
        cfg["dpi"] = int(found.group(1))
    return done.stdout


# ---------- counting the grains ----------
class ScanRefused(ValueError):
    """Update 146: a scan that cannot be graded - with the picture of what the scanner saw (marked when possible),
    so the staff see the problem in AOI, not only the message."""

    def __init__(self, message, picture):
        ValueError.__init__(self, message)
        self.picture = picture


PADDY_COLOURS = {"green": (255, 255, 0), "red": (255, 0, 255), "dark": (255, 90, 0), "normal": (80, 200, 80),
                 "foreign": (200, 200, 200)}   # BGR outlines


def _marked(image, found, px):
    """green = whole, red = broken, yellow = touching (not measured); paddy (update 200): cyan = green grain,
    magenta = red grain, blue = dark grain, green = normal."""
    import cv2
    marked = image.copy()
    for g in found:
        if g.get("pclass") and not g.get("touch"):
            colour = PADDY_COLOURS[g["pclass"]]
        else:
            colour = (0, 215, 255) if g.get("touch") else ((60, 60, 235) if g.get("broken") else (80, 200, 80))
        cv2.drawContours(marked, [g["c"]], -1, colour, max(1, int(px / 5)))
    return marked


def _paddy_class(cfg, h, s, v):
    if v <= cfg["paddy_dark_v"]:
        return "dark"
    if s >= cfg["paddy_red_s"] and (h < cfg["paddy_red_h"][0] or h > cfg["paddy_red_h"][1]):
        return "red"
    if cfg["paddy_green_h"][0] <= h <= cfg["paddy_green_h"][1] and s >= cfg["paddy_green_s"]:
        return "green"
    return "normal"


def _paddy_classes(image, hsv, found, single, cfg, px):
    """update 200: green (immature) / red / dark (damaged) shares of paddy by the colour of every grain pixel - touching
    grains included, so clumps of one colour do not bias the result (% by area follows weight). Thin pieces (straw,
    awns, red bits) are foreign matter. Separate grains are also counted per class and outlined by class."""
    import cv2
    import numpy as np
    widths = sorted(g["wid"] for g in single)
    typical_w = widths[len(widths) // 2] if widths else 2.0
    mask = np.zeros(hsv.shape[:2], np.uint8)
    foreign = np.zeros(hsv.shape[:2], np.uint8)
    for g in found:
        thin = not g.get("touch") and g["wid"] < cfg.get("paddy_foreign_w", 0.55) * typical_w
        g["pclass"] = "foreign" if thin else None
        cv2.drawContours(foreign if thin else mask, [g["c"]], -1, 255, -1)
    h, s, v = hsv[..., 0].astype(np.int16), hsv[..., 1].astype(np.int16), hsv[..., 2].astype(np.int16)
    inside = mask > 0
    dark = inside & (v <= cfg["paddy_dark_v"])
    red = inside & ~dark & (s >= cfg["paddy_red_s"]) & ((h < cfg["paddy_red_h"][0]) | (h > cfg["paddy_red_h"][1]))
    green = inside & ~dark & ~red & (h >= cfg["paddy_green_h"][0]) & (h <= cfg["paddy_green_h"][1]) & (s >= cfg["paddy_green_s"])
    total = float(inside.sum() + (foreign > 0).sum()) or 1.0
    n = {"green": 0, "red": 0, "dark": 0, "normal": 0, "foreign": 0}
    for g in single:
        if g.get("pclass") == "foreign":
            n["foreign"] += 1
            continue
        g["pclass"] = _paddy_class(cfg, *(float(np.median(g["hsv"][:, k])) for k in range(3))) if len(g["hsv"]) else "normal"
        n[g["pclass"]] += 1
    pct = lambda x: round(100.0 * float(x) / total, 1)
    return {"green": pct(green.sum()), "red": pct(red.sum()), "dark": pct(dark.sum()), "foreign": pct((foreign > 0).sum()),
            "class_grains": n}


def analyse(image, cfg, sample="white"):
    """(values for AOI, marked picture) of a scan: BGR image, dark background, grains not touching."""
    import cv2
    import numpy as np
    px = cfg["dpi"] / 25.4                                   # pixels per millimetre
    gray = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edge = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    if float(np.median(edge)) > 120:
        raise ScanRefused("the background is bright: leave the scanner lid open or cover the grains with a matte black sheet", image)
    _t, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _h = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for c in contours:
        (cx, cy), (w, h), _a = cv2.minAreaRect(c)
        length, width, area = max(w, h) / px, min(w, h) / px, cv2.contourArea(c) / (px * px)
        if length >= cfg["min_len_mm"] and width >= cfg["min_len_mm"] / 3:
            found.append({"c": c, "len": length, "wid": width, "area": area, "cx": cx, "cy": cy})
    if len(found) < 20:
        raise ScanRefused("only %d grains found: spread 100-200 grains on the glass" % len(found), _marked(image, found, px))
    typical = float(np.median([g["area"] for g in found]))
    whole_len = float(np.percentile([g["len"] for g in found if g["area"] <= 1.8 * typical], 90))
    for g in found:                                          # grains that touch show as one big shape
        g["touch"] = g["area"] > 1.8 * typical or g["len"] > 1.6 * whole_len
        g["broken"] = not g["touch"] and g["len"] < cfg["broken_ratio"] * whole_len
    single = [g for g in found if not g["touch"]]
    touching = sum(max(2, int(round(g["area"] / typical))) for g in found if g["touch"])
    # update 146: touching grains are left out (yellow on the picture); refused only when too few separate ones are left
    if len(single) < cfg.get("min_single", 40):
        raise ScanRefused("only %d separate grains (%d touch each other): spread them apart and scan again" % (len(single), touching),
                          _marked(image, found, px))
    area_all = sum(g["area"] for g in single)
    whole = 100.0 * sum(g["area"] for g in single if not g["broken"]) / area_all
    out = {"grains": len(single) + touching, "whole": round(whole, 1), "broken": round(100 - whole, 1),
           "avg_len": round(float(np.mean([g["len"] for g in single if not g["broken"]])), 2),
           "avg_wid": round(float(np.mean([g["wid"] for g in single])), 2)}
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    img_h, img_w = gray.shape
    for g in single:                                         # update 151: colour of every grain (its own pixels only)
        x, y, w, h = cv2.boundingRect(g["c"])
        one = np.zeros((h, w), np.uint8)
        cv2.drawContours(one, [g["c"] - np.array([x, y])], -1, 255, -1)
        g["hsv"] = hsv[y:y + h, x:x + w][one > 0]
    # update 151: every separate grain for AOI's shape check against variety references (and later a variety model)
    out_grains = [[round(g["cx"] / img_w, 4), round(g["cy"] / img_h, 4), round(g["len"], 2), round(g["wid"], 2)] +
                  [int(np.median(g["hsv"][:, k])) if len(g["hsv"]) else 0 for k in range(3)] for g in single][:3000]
    if sample == "white":                                    # chalky and yellow grains show on milled rice only
        chalky = yellow = 0.0
        for g in single:
            h, s, v = (g["hsv"][:, k] for k in range(3))
            g["chalky"] = float(np.mean((v >= cfg["chalk_v"]) & (s <= cfg["chalk_s"]))) >= cfg["chalk_share"]
            g["yellow"] = not g["chalky"] and float(np.median(s)) >= cfg["yellow_s"] and 12 <= float(np.median(h)) <= 38
            chalky += g["area"] if g["chalky"] else 0
            yellow += g["area"] if g["yellow"] else 0
        out.update(chalky=round(100.0 * chalky / area_all, 1), yellow=round(100.0 * yellow / area_all, 1))
    if sample == "paddy":                                    # update 200: colour classes of paddy
        out.update(_paddy_classes(image, hsv, found, single, cfg, px))
    marked = _marked(image, found, px)
                      # green = whole, red = broken, yellow = touching (not measured)
    out["_touching"] = touching
    out["grain_data"] = out_grains
    return out, marked


def photo_b64(marked):
    """The marked picture as a JPEG small enough for AOI."""
    import cv2
    h, w = marked.shape[:2]
    scale = min(1.0, 1400.0 / max(h, w))
    small = cv2.resize(marked, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else marked
    for quality in (80, 65, 50, 35):
        ok, data = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and len(data) <= PHOTO_MAX:
            return base64.b64encode(data.tobytes()).decode("ascii")
    return None


def grade(cfg, image, sample, number, moisture=None, paddy_g=None, milled_g=None, material=None, send=call, say=print, order=None,
          reference=None):
    """Grades one picture, puts the result in the queue and tries to send it. Returns the values."""
    values, marked = analyse(image, cfg, sample)
    touching = values.pop("_touching")
    body = dict(values, sample="S-%s-%02d" % (datetime.now().strftime("%y%m%d-%H%M%S"), number % 100), version=VERSION,
                time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                note={"paddy": "paddy in the husk", "brown": "brown rice", "white": "milled rice"}[sample] +
                     (", %d touching grains not measured" % touching if touching else ""))
    body["kind"] = sample
    if moisture is not None:
        body["moisture"] = moisture
    if paddy_g and milled_g and sample != "paddy":           # test-milled sample: head rice of the paddy
        body["head_rice"] = round(values["whole"] * milled_g / paddy_g, 1)
    photo = photo_b64(marked)
    if photo:
        body["photo"] = photo
    keep_scan(cfg, image, body["sample"], {"sample": sample, "paddy_g": paddy_g, "milled_g": milled_g})
    if reference:                                            # update 151: pure seed of a known variety, no order
        body["reference"] = reference
        info = {}
    else:
        info = {"ok": True, "target": order} if order else send(cfg, "/orders", None, 6)   # the order chosen in AOI
    if info.get("ok") and info.get("target"):
        body["order"] = info["target"]
    elif material:
        body["material"] = material
    say("  %d grains, whole %.1f%%, broken %.1f%%, length %.2f mm%s%s" % (
        body["grains"], body["whole"], body["broken"], body["avg_len"],
        ", head rice %.1f%%" % body["head_rice"] if "head_rice" in body else "",
        "  -> order %s" % body["order"] if body.get("order") else
        "  -> reference %s" % reference["name"] if reference else "  -> no order chosen in AOI (or offline): not attached"))
    enqueue(cfg, body)
    flush(cfg, send, say)
    return body


# ---------- update 144: run as a service - scan when สแกน is pressed in AOI (no keyboard on the NUC) ----------
def serve(cfg, scan_fn=None, say=print, once=False, poll=1.5):
    """Asks AOI every `poll` s for a scan request; scans, grades and sends it to the chosen order. Errors (no grains,
    scanner missing ...) are reported back so the staff see them on the order card. `once`: one round (tests)."""
    import numpy as np
    import cv2
    scan_fn = scan_fn or (lambda: scan(cfg))
    number, last_flush = 0, 0.0
    say("AOI grader service %s (program %s) -> %s: waiting for สแกน in AOI" % (cfg["grader"], VERSION, cfg["url"]))
    last_link = None
    while True:
        info = call(cfg, "/command", None, 6)
        link = link_text(info, cfg)
        if link != last_link:                                  # update 149: a refused key is no longer silent
            say(link)
            last_link = link
        if info.get("scan"):
            number += 1
            say("Scan for %s (%s)" % ("reference " + info["reference"]["name"] if info.get("reference") else
                                      "order %s" % info.get("order"), info.get("sample")))
            try:
                t0 = time.time()
                image = cv2.imdecode(np.frombuffer(scan_fn(), np.uint8), cv2.IMREAD_COLOR)
                if image is None:
                    raise ValueError("the scanner sent no picture")
                t1 = time.time()
                grade(cfg, image, info.get("sample") or "paddy", number, order=info.get("order"), say=say,
                      send=lambda *a, **k: call(*a, **k), reference=info.get("reference"))
                say("  time: scan %.0f s, grading + sending %.0f s (%dx%d px at %s dpi)" % (
                    t1 - t0, time.time() - t1, image.shape[1], image.shape[0], cfg["dpi"]))   # update 201
            except (ValueError, RuntimeError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as error:
                say("  Not graded: %s" % error)
                report = {"state": "error", "message": str(error)[:200]}
                picture = getattr(error, "picture", None)       # update 146: what the scanner saw, shown in AOI
                if picture is not None:
                    report["photo"] = photo_b64(picture)
                call(cfg, "/scan-state", report, 20)
        elif time.time() - last_flush > 60 and waiting(cfg):
            flush(cfg, send=lambda *a, **k: call(*a, **k), say=say)
            last_flush = time.time()
        if once:
            return number
        time.sleep(poll if not info.get("offline") else 5)


# ---------- update 135: the raw scans and the exam ----------
def keep_scan(cfg, image, sample, meta):
    """The raw scan (JPEG 92) and how it was graded, so the exam can grade it again with a newer program."""
    import cv2
    folder = cfg.get("scans") or "grader_scans"
    os.makedirs(folder, exist_ok=True)
    cv2.imwrite(os.path.join(folder, sample + ".jpg"), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    with open(os.path.join(folder, sample + ".json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    limit = time.time() - float(cfg.get("keep_scans_days") or 60) * 86400
    keep = set(cfg.get("_golden_samples") or [])
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.rsplit(".", 1)[0] not in keep and os.path.getmtime(path) < limit:
            os.remove(path)


def exam(cfg, send=call, say=print):
    """Grades the kept scans of the exam samples (AOI: graded by hand, marked golden) with this program and sends the
    answers. Returns AOI's reply."""
    import cv2
    info = send(cfg, "/golden", None, 20)
    if not info.get("ok"):
        say("AOI cannot be reached or refused the key: %s" % (info.get("error") or info.get("http")))
        return info
    folder = cfg.get("scans") or "grader_scans"
    cfg["_golden_samples"] = [g.get("sample") for g in info.get("golden") or []]
    results, missing = [], 0
    for g in info.get("golden") or []:
        path = os.path.join(folder, "%s.jpg" % g.get("sample"))
        if not g.get("sample") or not os.path.exists(path):
            missing += 1
            continue
        meta = {}
        if os.path.exists(path[:-4] + ".json"):
            with open(path[:-4] + ".json", encoding="utf-8") as f:
                meta = json.load(f)
        try:
            values, _marked = analyse(cv2.imread(path), cfg, meta.get("sample") or "paddy")
        except ValueError as error:
            say("  %s: not graded (%s)" % (g["sample"], error))
            continue
        row = {"grade_id": g["grade_id"], "whole": values["whole"], "broken": values["broken"]}
        for k in ("chalky", "yellow"):
            if k in values:
                row[k] = values[k]
        if meta.get("paddy_g") and meta.get("milled_g"):
            row["head_rice"] = round(values["whole"] * meta["milled_g"] / meta["paddy_g"], 1)
        results.append(row)
    say("Exam set: %d sample(s), %d graded again, %d without a kept scan on this Pi" % (len(info.get("golden") or []), len(results), missing))
    if not results:
        return {"ok": False}
    reply = send(cfg, "/exam", {"version": VERSION, "results": results}, 30)
    if reply.get("ok"):
        for name, s in (reply.get("scores") or {}).items():
            if s.get("n"):
                say("  %-14s n=%-3d average difference %.2f, within 2 points %s%%" % (name, s["n"], s["mae"], s["within"]))
    else:
        say("AOI refused the exam: %s" % reply)
    return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default="grader.json")
    parser.add_argument("--init", action="store_true", help="ask the address, grader id and key and save them")
    parser.add_argument("--image", help="grade this picture file instead of scanning")
    parser.add_argument("--sample", choices=SAMPLES, default="paddy", help="what is on the glass (default paddy)")
    parser.add_argument("--moisture", type=float, help="reading of the moisture meter, %%")
    parser.add_argument("--paddy-g", type=float, help="test mill: weight of the paddy sample, g")
    parser.add_argument("--milled-g", type=float, help="test mill: weight of the milled rice from it, g")
    parser.add_argument("--material", help="AOI material code when no order is chosen (e.g. PADDY_HM)")
    parser.add_argument("--flush", action="store_true", help="only send the results that wait in the queue")
    parser.add_argument("--exam", action="store_true", help="grade the exam samples again with this version and send the score")
    parser.add_argument("--service", action="store_true", help="update 144: no keyboard - scan when สแกน is pressed in AOI")
    args = parser.parse_args()
    if args.init:
        init_config(args.config)
        return 0
    cfg = load_config(args.config)
    if not cfg["grader"] or not cfg["key"]:
        print("No grader id / device key yet: run  python3 scripts/aoi_grader.py --init")
        return 1
    if args.flush:
        flush(cfg)
        return 0
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("OpenCV is missing:  sudo apt install python3-opencv python3-numpy")
        return 1
    if args.exam:
        return 0 if exam(cfg).get("ok") else 1
    if args.service:
        golden = call(cfg, "/golden", None, 6)
        cfg["_golden_samples"] = [g.get("sample") for g in golden.get("golden") or []]
        serve(cfg)
        return 0
    extra = dict(moisture=args.moisture, paddy_g=args.paddy_g, milled_g=args.milled_g, material=args.material)
    if args.image:
        image = cv2.imread(args.image)
        if image is None:
            print("Cannot read the picture %s" % args.image)
            return 1
        try:
            grade(cfg, image, args.sample, 1, **extra)
        except ValueError as error:
            print("Not graded: %s" % error)
            return 1
        return 0
    number = 0
    print("AOI grader %s (program %s) -> %s. Sample on the glass: %s." % (cfg["grader"], VERSION, cfg["url"], args.sample))
    golden = call(cfg, "/golden", None, 6)                     # exam samples: their scans are never deleted
    cfg["_golden_samples"] = [g.get("sample") for g in golden.get("golden") or []]
    flush(cfg)
    while True:
        info = call(cfg, "/orders", None, 6)
        chosen = next((o for o in info.get("orders") or [] if o["order"] == info.get("target")), None)
        print("\n%s" % ("Order chosen in AOI: #%s (%s, %s kg)" % (chosen.get("qr"), chosen.get("material"), chosen.get("kg")) if chosen
                        else "OFFLINE - results are kept and sent later" if info.get("offline")
                        else "No order chosen in AOI - the result will not be attached"))
        try:
            answer = input("Enter = scan, a number = moisture %% of this sample, q = stop: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if answer == "q":
            break
        try:
            extra["moisture"] = float(answer) if answer else args.moisture
        except ValueError:
            continue
        try:
            print("  scanning ...")
            image = cv2.imdecode(np.frombuffer(scan(cfg), np.uint8), cv2.IMREAD_COLOR)
            number += 1
            grade(cfg, image, args.sample, number, **extra)
        except (ValueError, RuntimeError, subprocess.TimeoutExpired, FileNotFoundError) as error:
            print("  Not graded: %s" % error)
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
