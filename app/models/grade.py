"""Update 126: rice / paddy quality grading from a camera grader on a Raspberry Pi (Tim's DIY grader plan).

The grader photographs a thin layer of grains, counts whole and broken ones and posts the result to the device API:

    POST /api/v1/graders/<GRADER_ID>/results   header X-Device-Key
         {"sample": "S-0012", "order": "BY-20261114-0003" (optional), "material": "PADDY_HM" (optional),
          "moisture": 14.2, "grains": 512, "whole": 82.4, "broken": 17.6, "head_rice": 48.9,
          "chalky": 3.1, "yellow": 0.8, "avg_len": 7.2, "avg_wid": 2.1, "note": "...",
          "variety": "ขาวดอกมะลิ 105" (optional, the variety recognised), "purity": 96.5 (optional, % of grains of it),
          "varieties": [{"name": "หอมสยาม1", "grains": 153, "pct": 48.1}, ...] (optional, update 138: the breakdown;
                       pct worked out from grains when missing; the largest gives variety / purity when not sent),
          "photo": "<base64 JPEG or PNG, at most 400 KB>" (optional), "time": ISO 8601 (optional)}
    GET  /api/v1/graders/<GRADER_ID>/orders    the open buying orders of the branch (to pick one on the Pi) and
                                               "target": the order the staff are waiting a sample for (update 128)

Update 128 - how a result finds its order (Tim: the operator must be able to map them correctly):
  1. the staff press "Grade a sample" on the buying order (set_target): the order is the grader's chosen order for
     TARGET_MINUTES (or until "Done" / another order is chosen) and every result it sends meanwhile is kept with it
     (update 129: an order can be graded several times) - nothing to pick on the grader;
  2. or the grader sends the order's id itself ("order");
  3. or the staff attach a free result by hand (attach) - a sample of another material than the order asks first.

Graders are their own small registry (AOIMS_GRADER: one device key each) - not machines: nothing to start or stop.
A result (AOITS_GRADE, photo in AOITS_GRADEPHOTO) is kept with a buying order: sent with the order's id, or attached
by the staff on the Buying / Selling Order List. Numbers are what the grader measured; AOI does not grade or price by
them yet (grade-linked pricing comes later, after the grader is validated against hand grading).
"""
import base64
import binascii
import secrets
from datetime import datetime, timedelta, timezone

from .base import NO_ID, ValidationError, audit_new, audit_update, clean_text, col, round_half_up, to_number
from .automation import ONLINE_SECONDS, _hash, new_device_key
from .buysell_order import BUY, OPEN, PREPARED, UNPAID, BuySellOrder
from .counter import Counter
from . import variety as var
from ..timeutil import now_utc

DEV, COL, PHOTO = "AOIMS_GRADER", "AOITS_GRADE", "AOITS_GRADEPHOTO"
PHOTO_MAX = 400 * 1024
UNLINKED_HOURS = 72                # a result can be attached to an order for this long
TARGET_MINUTES = 15                # update 128: how long a grader waits for the sample of the order the staff chose
MATERIALS = tuple(c for c in var.ALL if var.kind_of(c) in (var.PADDY, var.RICE))
# field of the request -> (stored field, low, high, places)
NUMBERS = {"moisture": ("MOISTURE_PCT", 0, 50, 1), "whole": ("WHOLE_PCT", 0, 100, 1), "broken": ("BROKEN_PCT", 0, 100, 1),
           "head_rice": ("HEAD_RICE_PCT", 0, 100, 1), "chalky": ("CHALKY_PCT", 0, 100, 1), "yellow": ("YELLOW_PCT", 0, 100, 1),
           "avg_len": ("AVG_LEN_MM", 0, 20, 2), "avg_wid": ("AVG_WID_MM", 0, 10, 2),
           "purity": ("PURITY_PCT", 0, 100, 1),
           # update 200: paddy colour classes from grader 1.3
           "green": ("GREEN_PCT", 0, 100, 1), "red": ("RED_PCT", 0, 100, 1), "dark": ("DARK_PCT", 0, 100, 1),
           "foreign": ("FOREIGN_PCT", 0, 100, 1)}      # update 127: share of grains of the variety found (needs a trained model on the grader)


# ---------- update 138: variety breakdown (miniLyzer report: every variety found, its grains and %) ----------
MAX_VARIETIES = 12
MANUAL_ID = "MANUAL"


def parse_varieties(value):
    """[{NAME, GRAINS, PCT}] sorted by share, from the device API (a list of {"name", "grains", "pct"}) or from text
    typed / pasted on the grading page: one variety per line, "name grains" or "name, grains, pct" (CSV lines work).
    The % is worked out from the grains when it is missing. [] when there is nothing."""
    import re
    rows = []
    if isinstance(value, list):
        items = [(str(v.get("name") or "").strip(), v.get("grains"), v.get("pct")) for v in value if isinstance(v, dict)]
    elif isinstance(value, str):
        items = []
        for line in value.replace("\r", "").split("\n"):
            line = line.strip().strip(",")
            if not line:
                continue
            m = re.match(r"^(.*?)[\s,;\t]+(\d+)(?:\s*(?:\u0e40\u0e21\u0e25\u0e47\u0e14|grains?))?(?:[\s,;\t]+(\d+(?:\.\d+)?)\s*%?)?\s*$", line)
            if not m or not m.group(1).strip(" ,;"):
                raise ValidationError("grErrVarLine", line=line[:40])
            name, grains, pct = m.group(1).strip(" ,;\t"), m.group(2), m.group(3)
            if pct and "%" not in line and "," not in line and ";" not in line and "\t" not in line and "." not in pct:
                name, grains, pct = "%s %s" % (name, grains), pct, None     # "ปทุมธานี 1 13": the 1 is in the name
            items.append((name, grains, pct))
    elif value in (None, ""):
        return []
    else:
        raise ValidationError("grErrBody")
    for name, grains, pct in items:
        try:
            grains = None if grains in (None, "") else int(float(grains))
            pct = to_number(pct)
        except (ValueError, TypeError):
            raise ValidationError("grErrNumber", field="varieties")
        if not name or (grains is None and pct is None) or (grains is not None and not 0 <= grains <= 100000) \
                or (pct is not None and not 0 <= pct <= 100):
            raise ValidationError("grErrNumber", field="varieties")
        rows.append({"NAME": clean_text(name, 40), "GRAINS": grains, "PCT": pct})
    if len(rows) > MAX_VARIETIES:
        raise ValidationError("grErrVarMany", n=MAX_VARIETIES)
    total = sum(r["GRAINS"] or 0 for r in rows)
    for r in rows:
        if r["PCT"] is None:
            if not total:
                raise ValidationError("grErrNumber", field="varieties")
            r["PCT"] = round_half_up(100.0 * r["GRAINS"] / total, 1)
        r["PCT"] = round_half_up(r["PCT"], 1)
    if sum(r["PCT"] for r in rows) > 100.5:
        raise ValidationError("grErrVarSum")
    return sorted(rows, key=lambda r: -r["PCT"])


def _with_varieties(values, varieties, grains):
    """VARIETIES + the main variety / purity / grain count taken from them when not given."""
    values["VARIETIES"] = varieties or None
    if varieties:
        values["VARIETY"] = values.get("VARIETY") or varieties[0]["NAME"]
        if values.get("PURITY_PCT") is None:
            values["PURITY_PCT"] = varieties[0]["PCT"]
        if grains is None and all(v["GRAINS"] is not None for v in varieties):
            grains = sum(v["GRAINS"] for v in varieties)
    return grains


# ---------- the grader devices ----------
def devices(branch_id):
    out = list(col(DEV).find({"BRANCH_ID": branch_id}, NO_ID).sort([("GRADER_ID", 1)]))
    for d in out:
        d["online"] = is_online(d)
    return out


def device(branch_id, grader_id):
    return col(DEV).find_one({"BRANCH_ID": branch_id, "GRADER_ID": (grader_id or "").strip().upper()}, NO_ID)


def is_online(dev):
    seen = dev.get("LAST_SEEN")
    return bool(seen) and (now_utc() - seen).total_seconds() <= max(ONLINE_SECONDS, 300)     # a grader reports per sample


def by_key(grader_id, key):
    dev = col(DEV).find_one({"GRADER_ID": (grader_id or "").strip().upper()}, NO_ID)
    if dev and dev.get("ACTIVE_FLG") is not False and dev.get("DEVICE_KEY_HASH") and key and \
            secrets.compare_digest(dev["DEVICE_KEY_HASH"], _hash(key)):
        return dev
    return None


def seen(dev):
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {"LAST_SEEN": now_utc()}})


def issue_key(branch_id, grader_id, ope_user):
    """A new device key; the old one stops working. Returns the key (shown once)."""
    if not device(branch_id, grader_id):
        raise ValidationError("grErrDevice")
    key, hashed = new_device_key()
    col(DEV).update_one({"BRANCH_ID": branch_id, "GRADER_ID": grader_id.upper()},
                        {"$set": dict({"DEVICE_KEY_HASH": hashed}, **audit_update(ope_user))})
    return key


def seed_devices(db, branches):
    """One grader per branch (F1-GRADER, F2-GRADER ...), without a key until one is issued."""
    for n, branch_id in enumerate(branches):
        digits = "".join(ch for ch in branch_id if ch.isdigit())
        gid = "F%s-GRADER" % (digits or n + 1)
        if not db[DEV].find_one({"GRADER_ID": gid}, NO_ID):
            db[DEV].insert_one(dict({"GRADER_ID": gid, "BRANCH_ID": branch_id, "GRADER_NAME": "เครื่องตรวจคุณภาพข้าว (Raspberry Pi)",
                                     "DEVICE_KEY_HASH": None, "LAST_SEEN": None, "ACTIVE_FLG": True}, **audit_new("SYSTEM")))


# ---------- results ----------
def _photo(raw):
    """(bytes, mime) of a base64 photo, or (None, None). JPEG and PNG only."""
    if not raw:
        return None, None
    if not isinstance(raw, str):
        raise ValidationError("grErrPhoto")
    text = raw.split(",", 1)[1] if raw.startswith("data:") and "," in raw else raw
    if len(text) > PHOTO_MAX * 4 // 3 + 16:
        raise ValidationError("grErrPhotoSize", kb=PHOTO_MAX // 1024)
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError("grErrPhoto")
    if len(data) > PHOTO_MAX:
        raise ValidationError("grErrPhotoSize", kb=PHOTO_MAX // 1024)
    if data[:3] == b"\xff\xd8\xff":
        return data, "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data, "image/png"
    raise ValidationError("grErrPhoto")


def save_result(dev, body):
    """Stores one result posted by a grader. Returns the record."""
    if not isinstance(body, dict):
        raise ValidationError("grErrBody")
    values = {}
    for name, (field, low, high, places) in NUMBERS.items():
        try:
            v = to_number(body.get(name))
        except (ValueError, TypeError):
            raise ValidationError("grErrNumber", field=name)
        if v is not None and not (low <= v <= high):
            raise ValidationError("grErrNumber", field=name)
        values[field] = None if v is None else round_half_up(v, places)
    varieties = parse_varieties(body.get("varieties"))           # update 138
    if values["WHOLE_PCT"] is None and values["BROKEN_PCT"] is None and values["HEAD_RICE_PCT"] is None and values["MOISTURE_PCT"] is None \
            and values["PURITY_PCT"] is None and not varieties:
        raise ValidationError("grErrEmpty")
    if values["WHOLE_PCT"] is not None and values["BROKEN_PCT"] is not None and values["WHOLE_PCT"] + values["BROKEN_PCT"] > 100.5:
        raise ValidationError("grErrSum")
    try:
        grains = to_number(body.get("grains"))
    except (ValueError, TypeError):
        raise ValidationError("grErrNumber", field="grains")
    if grains is not None and not (1 <= grains <= 100000):
        raise ValidationError("grErrNumber", field="grains")
    material = str(body.get("material") or "").strip().upper() or None
    if material and material not in MATERIALS:
        raise ValidationError("grErrMaterial")
    values["VARIETY"] = clean_text(body.get("variety"), 40) or None
    grains = _with_varieties(values, varieties, grains)
    when = now_utc()
    if body.get("time"):
        try:
            when = datetime.fromisoformat(str(body["time"]).replace("Z", "+00:00"))
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        except ValueError:
            raise ValidationError("grErrTime")
        if when > now_utc() + timedelta(minutes=10) or when < now_utc() - timedelta(days=7):
            raise ValidationError("grErrTime")
    photo, mime = _photo(body.get("photo"))
    from . import shape                                   # update 151: grain shapes, reference samples
    ref = shape.clean_ref(body.get("reference"))
    kind = body.get("kind") if body.get("kind") in shape.SAMPLES else None
    grain_data = shape.parse_grains(body.get("grain_data"))
    if ref and not grain_data:
        raise ValidationError("grErrRefGrains")
    order, by_staff = None, None
    if ref:
        pass                                              # a reference sample (pure seed) is never an order's result
    elif body.get("order"):
        order = _buy_order(dev["BRANCH_ID"], str(body["order"]))
    elif target_of(dev) and when >= dev["TARGET_DATE"] - timedelta(minutes=1):
        # update 128: the order the staff chose. Update 132: only for a sample graded after it was chosen - a result
        # that waited in an offline grader's queue is not put on whatever order is chosen when it finally arrives
        order = BuySellOrder.find(dev["TARGET_ORD"], dev["BRANCH_ID"])
        by_staff = dev.get("TARGET_USER") if order else None
    checked, off = ({}, [])
    if order and grain_data:
        checked, off = shape.check(dev["BRANCH_ID"], kind or "paddy", order.get("MAT_CODE"), grain_data)
        marked = shape.mark_photo(photo, grain_data, off) if photo else None
        if marked:
            photo, mime = marked, "image/jpeg"
    values.update(checked)
    doc = dict(values, GRADE_ID="GR%06d" % Counter.next("GRADE"), BRANCH_ID=dev["BRANCH_ID"], GRADER_ID=dev["GRADER_ID"],
               SAMPLE_KIND=kind, REF_NAME=ref["name"] if ref else None, REF_GROUP=ref["group"] if ref else None,
               SAMPLE_NO=clean_text(body.get("sample"), 30) or None, MAT_CODE=material or (order or {}).get("MAT_CODE"),
               GRAINS=None if grains is None else int(grains), NOTE=clean_text(body.get("note"), 200) or None,
               # update 127: VARIETY (text) in values; update 138: VARIETIES = the whole breakdown
               VERSION=clean_text(body.get("version"), 20) or None,          # update 135: the grader program version (exams)
               PHOTO_FLG=bool(photo), ORD_ID=order["ORD_ID"] if order else None, LINK_USER=(by_staff or "device:" + dev["GRADER_ID"]) if order else None,
               LINK_DATE=now_utc() if order else None, TEST_DATE=when, REGIST_DATE=now_utc())
    col(COL).insert_one(dict(doc))
    if grain_data:
        shape.save_grains(doc["GRADE_ID"], dev["BRANCH_ID"], kind or "paddy", grain_data)
    if photo:
        col(PHOTO).insert_one({"GRADE_ID": doc["GRADE_ID"], "MIME": mime, "DATA": base64.b64encode(photo).decode("ascii"), "REGIST_DATE": now_utc()})
    if order and doc["MOISTURE_PCT"] is not None:          # update 137: a moisture reading deducts the paddy weight
        from . import moisture
        moisture.from_device(BuySellOrder.find(order["ORD_ID"]), doc["MOISTURE_PCT"], dev["GRADER_ID"])
    if dev.get("SCAN_STATE") == SCAN_BUSY:                # update 144: the scan pressed in AOI is done
        col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {"SCAN_STATE": SCAN_DONE, "SCAN_GRADE": doc["GRADE_ID"],
                                                                        "SCAN_MSG": None, "SCAN_END": now_utc()}})
    seen(dev)             # update 129: the chosen order stays chosen - one order can be graded several times
    return doc


def save_manual(branch_id, form, ope_user):
    """Update 138: a result typed on the grading page from another analyser's report (miniLyzer: the variety
    breakdown, its scan code, optionally moisture / head rice), kept with a buying order when one is chosen."""
    varieties = parse_varieties(form.get("VARIETIES") or "")
    values = {}
    for name, (field, low, high, places) in NUMBERS.items():
        try:
            v = to_number(form.get(name))
        except (ValueError, TypeError):
            raise ValidationError("grErrNumber", field=name)
        if v is not None and not (low <= v <= high):
            raise ValidationError("grErrNumber", field=name)
        values[field] = None if v is None else round_half_up(v, places)
    if not varieties and all(v is None for v in values.values()):
        raise ValidationError("grErrEmpty")
    values["VARIETY"] = None
    grains = _with_varieties(values, varieties, None)
    order = _buy_order(branch_id, form["ORD_ID"]) if (form.get("ORD_ID") or "").strip() else None
    source = clean_text(form.get("SOURCE"), 30) or "miniLyzer"
    doc = dict(values, GRADE_ID="GR%06d" % Counter.next("GRADE"), BRANCH_ID=branch_id, GRADER_ID=MANUAL_ID, SOURCE=source,
               SAMPLE_NO=clean_text(form.get("SAMPLE_NO"), 30) or None, MAT_CODE=(order or {}).get("MAT_CODE"),
               GRAINS=grains, NOTE=clean_text(form.get("NOTE"), 200) or None, VERSION=None, PHOTO_FLG=False,
               ORD_ID=order["ORD_ID"] if order else None, LINK_USER=ope_user if order else None,
               LINK_DATE=now_utc() if order else None, TEST_DATE=now_utc(), REGIST_DATE=now_utc(), OPE_USER=ope_user)
    col(COL).insert_one(dict(doc))
    if order and doc["MOISTURE_PCT"] is not None:          # update 137: the paddy weight follows the moisture
        from . import moisture
        if moisture.applies(order) and moisture.LOW <= doc["MOISTURE_PCT"] <= moisture.HIGH:
            moisture.apply(order, doc["MOISTURE_PCT"], "typed", ope_user)
    return doc


# ---------- update 128: "Grade a sample" - the grader waits for the sample of one order ----------
def target_of(dev):
    """The order this grader is waiting a sample for (None when nobody asked, or it was too long ago)."""
    when = dev.get("TARGET_DATE")
    if dev.get("TARGET_ORD") and when and now_utc() - when <= timedelta(minutes=TARGET_MINUTES):
        return dev["TARGET_ORD"]
    return None


def set_target(branch_id, ord_id, ope_user, grader_id=None):
    """The staff are about to grade the sample of this buying order. Returns (grader, order)."""
    order = _buy_order(branch_id, ord_id or "")
    if order["ORD_STATUS"] not in (OPEN, PREPARED, UNPAID):
        raise ValidationError("grErrOrderClosed")
    found = [d for d in devices(branch_id) if d.get("ACTIVE_FLG") is not False and d.get("DEVICE_KEY_HASH")
             and (not grader_id or d["GRADER_ID"] == grader_id.strip().upper())]
    if not found:
        raise ValidationError("grErrNoGrader")
    # update 130: no grader named (a branch with one grader): one that is online and free first
    dev = next((d for d in found if d["online"] and not target_of(d)), next((d for d in found if d["online"]), found[0]))
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]},
                        {"$set": {"TARGET_ORD": order["ORD_ID"], "TARGET_USER": ope_user, "TARGET_DATE": now_utc()}})
    return dev, order


# ---------- update 144: "สแกน" in AOI - the grader runs as a service on the server and scans when asked ----------
SCAN_ASKED, SCAN_BUSY, SCAN_DONE, SCAN_ERROR = "R", "S", "D", "E"
SCAN_WAIT_SECONDS = 120            # a request nobody takes in this time is dropped (grader service not running)
SCAN_SHOW_MINUTES = 10             # how long the last scan state stays on the order card


def request_scan(branch_id, ord_id, ope_user, grader_id=None):
    """Staff press สแกน on a buying order: the order is chosen on the grader and a scan is asked. Returns (grader, order)."""
    dev, order = set_target(branch_id, ord_id, ope_user, grader_id)
    dev = device(branch_id, dev["GRADER_ID"])
    if dev.get("SCAN_STATE") == SCAN_BUSY and dev.get("SCAN_START") and now_utc() - dev["SCAN_START"] < timedelta(seconds=SCAN_WAIT_SECONDS):
        raise ValidationError("grScanBusy", grader=dev["GRADER_ID"])
    if not is_online(dev):
        raise ValidationError("grScanOffline", grader=dev["GRADER_ID"])
    sample = "paddy" if var.kind_of(order.get("MAT_CODE") or "") == var.PADDY else "white"
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {
        "SCAN_STATE": SCAN_ASKED, "SCAN_ORD": order["ORD_ID"], "SCAN_REF": None, "SCAN_SAMPLE": sample, "SCAN_USER": ope_user,
        "SCAN_ASKED": now_utc(), "SCAN_START": None, "SCAN_END": None, "SCAN_MSG": None, "SCAN_GRADE": None, "SCAN_PHOTO": False}})
    return dev, order


def take_scan(dev):
    """The grader service asks every 1-2 s: {"scan": True, "order", "sample"} once per press, else {"scan": False}."""
    if dev.get("SCAN_STATE") != SCAN_ASKED:
        return {"scan": False}
    if not dev.get("SCAN_ASKED") or now_utc() - dev["SCAN_ASKED"] > timedelta(seconds=SCAN_WAIT_SECONDS):
        col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {"SCAN_STATE": SCAN_ERROR, "SCAN_MSG": "timeout", "SCAN_END": now_utc()}})
        return {"scan": False}
    taken = col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"], "SCAN_STATE": SCAN_ASKED},
                                {"$set": {"SCAN_STATE": SCAN_BUSY, "SCAN_START": now_utc()}})
    if not taken.modified_count:
        return {"scan": False}
    out = {"scan": True, "order": dev.get("SCAN_ORD"), "sample": dev.get("SCAN_SAMPLE") or "paddy"}
    if dev.get("SCAN_REF"):                                # update 151: a reference sample of a known variety
        out["reference"] = dev["SCAN_REF"]
    return out


def request_ref_scan(branch_id, grader_id, name, group, sample, ope_user):
    """Update 151: scan a PURE seed sample of one variety as a shape reference (no order). Returns the grader."""
    from . import shape
    ref = shape.clean_ref({"name": name, "group": group})
    if sample not in shape.SAMPLES:
        raise ValidationError("grErrRef")
    found = [d for d in devices(branch_id) if d.get("ACTIVE_FLG") is not False and d.get("DEVICE_KEY_HASH")
             and (not grader_id or d["GRADER_ID"] == grader_id.strip().upper())]
    if not found:
        raise ValidationError("grErrNoGrader")
    dev = next((d for d in found if d["online"]), found[0])
    if dev.get("SCAN_STATE") == SCAN_BUSY and dev.get("SCAN_START") and now_utc() - dev["SCAN_START"] < timedelta(seconds=SCAN_WAIT_SECONDS):
        raise ValidationError("grScanBusy", grader=dev["GRADER_ID"])
    if not is_online(dev):
        raise ValidationError("grScanOffline", grader=dev["GRADER_ID"])
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {
        "SCAN_STATE": SCAN_ASKED, "SCAN_ORD": None, "SCAN_REF": ref, "SCAN_SAMPLE": sample, "SCAN_USER": ope_user,
        "SCAN_ASKED": now_utc(), "SCAN_START": None, "SCAN_END": None, "SCAN_MSG": None, "SCAN_GRADE": None, "SCAN_PHOTO": False}})
    return dev


def ref_scan_states(branch_id):
    """[{grader, state, msg, grade, name, photo, ts}] of the reference scans asked in the last few minutes."""
    out = []
    since = now_utc() - timedelta(minutes=SCAN_SHOW_MINUTES)
    for d in devices(branch_id):
        if d.get("SCAN_REF") and not d.get("SCAN_ORD") and d.get("SCAN_ASKED") and d["SCAN_ASKED"] >= since:
            state = d.get("SCAN_STATE")
            if state == SCAN_ASKED and now_utc() - d["SCAN_ASKED"] > timedelta(seconds=SCAN_WAIT_SECONDS):
                state, d["SCAN_MSG"] = SCAN_ERROR, "timeout"
            out.append({"grader": d["GRADER_ID"], "state": state, "msg": d.get("SCAN_MSG"), "grade": d.get("SCAN_GRADE"),
                        "name": d["SCAN_REF"]["name"], "photo": bool(d.get("SCAN_PHOTO")) and state == SCAN_ERROR,
                        "ts": int(d["SCAN_END"].timestamp()) if d.get("SCAN_END") else 0})
    return out


def unref(branch_id, grade_id, ope_user):
    """Update 151: a reference scan is no longer used (a wrong or mixed sample)."""
    g = get(grade_id, branch_id)
    if not g or not g.get("REF_NAME"):
        raise ValidationError("grErrUnknown")
    col(COL).update_one({"GRADE_ID": g["GRADE_ID"]}, {"$set": dict(REF_NAME=None, REF_GROUP=None, REF_OFF_NAME=g["REF_NAME"],
                                                                    **audit_update(ope_user))})


def report_scan(dev, body):
    """The grader could not scan / grade (no grains, scanner busy ...): the reason shows on the order card."""
    if not isinstance(body, dict) or body.get("state") != "error":
        raise ValidationError("grErrBody")
    photo, mime = _photo(body.get("photo"))            # update 146: the picture of the scan that could not be graded
    if photo:
        col(PHOTO).delete_many({"GRADE_ID": scan_photo_id(dev["GRADER_ID"])})
        col(PHOTO).insert_one({"GRADE_ID": scan_photo_id(dev["GRADER_ID"]), "MIME": mime,
                               "DATA": base64.b64encode(photo).decode("ascii"), "REGIST_DATE": now_utc()})
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": {"SCAN_STATE": SCAN_ERROR, "SCAN_END": now_utc(), "SCAN_PHOTO": bool(photo),
                                                                    "SCAN_MSG": clean_text(body.get("message"), 200) or "error"}})


def scan_photo_id(grader_id):
    return "SCAN-" + grader_id


def scan_photo(branch_id, grader_id):
    """(bytes, mime) of the last failed scan's picture of a grader of this branch, or None."""
    dev = device(branch_id, grader_id)
    if not dev:
        return None
    doc = col(PHOTO).find_one({"GRADE_ID": scan_photo_id(dev["GRADER_ID"])}, NO_ID)
    return (base64.b64decode(doc["DATA"]), doc["MIME"]) if doc else None


def scan_states(branch_id):
    """{ORD_ID: {grader, state, msg, grade}} of the scans asked in the last few minutes (for the order cards)."""
    out = {}
    since = now_utc() - timedelta(minutes=SCAN_SHOW_MINUTES)
    for d in devices(branch_id):
        if d.get("SCAN_ORD") and d.get("SCAN_ASKED") and d["SCAN_ASKED"] >= since:
            state = d.get("SCAN_STATE")
            if state == SCAN_ASKED and now_utc() - d["SCAN_ASKED"] > timedelta(seconds=SCAN_WAIT_SECONDS):
                state, d["SCAN_MSG"] = SCAN_ERROR, "timeout"
            out[d["SCAN_ORD"]] = {"grader": d["GRADER_ID"], "state": state, "msg": d.get("SCAN_MSG"), "grade": d.get("SCAN_GRADE"),
                                  "photo": bool(d.get("SCAN_PHOTO")) and state == SCAN_ERROR,
                                  "ts": int(d["SCAN_END"].timestamp()) if d.get("SCAN_END") else 0}
    return out


def clear_target(branch_id, ord_id, grader_id=None):
    """Done: the order is no longer chosen - on one grader, or on every grader that has it."""
    q = {"BRANCH_ID": branch_id, "TARGET_ORD": ord_id}
    if grader_id:
        q["GRADER_ID"] = grader_id.strip().upper()
    col(DEV).update_many(q, {"$set": {"TARGET_ORD": None}})


def waiting(branch_id):
    """{ORD_ID: [{"grader", "name", "until"}]} - the orders chosen on a grader now (update 130: a branch can have
    several graders, each with its own order)."""
    out = {}
    for d in devices(branch_id):
        if target_of(d):
            out.setdefault(d["TARGET_ORD"], []).append({"grader": d["GRADER_ID"], "name": d.get("GRADER_NAME"),
                                                        "until": d["TARGET_DATE"] + timedelta(minutes=TARGET_MINUTES)})
    return out


# ---------- update 130: several graders in a branch ----------
MAX_GRADERS = 20


def choosable(branch_id):
    """The graders an order can be chosen on (in use, with a key), each with "busy": the order chosen on it now."""
    out = [d for d in devices(branch_id) if d.get("ACTIVE_FLG") is not False and d.get("DEVICE_KEY_HASH")]
    for d in out:
        d["busy"] = target_of(d)
        order = BuySellOrder.find(d["busy"], branch_id) if d["busy"] else None
        d["busy_qr"] = (order or {}).get("QR_ID") or d["busy"]
    return out


def add_device(branch_id, name, ope_user):
    """One more grader of the branch: F2-GRADER2, F2-GRADER3 ... (the id is unique over all branches)."""
    name = clean_text(name, 60)
    if not name:
        raise ValidationError("grErrName")
    if col(DEV).count_documents({"BRANCH_ID": branch_id}) >= MAX_GRADERS:
        raise ValidationError("grErrMany", n=MAX_GRADERS)
    digits = "".join(ch for ch in branch_id if ch.isdigit()) or "1"
    n = 1
    while col(DEV).find_one({"GRADER_ID": "F%s-GRADER%s" % (digits, "" if n == 1 else n)}, NO_ID):
        n += 1
    doc = dict({"GRADER_ID": "F%s-GRADER%s" % (digits, "" if n == 1 else n), "BRANCH_ID": branch_id, "GRADER_NAME": name,
                "DEVICE_KEY_HASH": None, "LAST_SEEN": None, "ACTIVE_FLG": True}, **audit_new(ope_user))
    col(DEV).insert_one(dict(doc))
    return doc


def update_device(branch_id, grader_id, name, active, ope_user):
    """Rename a grader / take it out of use (its key stops working and its chosen order is dropped) / back in use."""
    dev = device(branch_id, grader_id)
    if not dev:
        raise ValidationError("grErrDevice")
    values = dict({"ACTIVE_FLG": bool(active)}, **audit_update(ope_user))
    if clean_text(name, 60):
        values["GRADER_NAME"] = clean_text(name, 60)
    if not active:
        values["TARGET_ORD"] = None
    col(DEV).update_one({"GRADER_ID": dev["GRADER_ID"]}, {"$set": values})
    return device(branch_id, grader_id)


def average(results):
    """Update 129: the mean of an order's results (several samples of one delivery), None with fewer than two."""
    if len(results) < 2:
        return None
    out = {"n": len(results)}
    for field in ("HEAD_RICE_PCT", "BROKEN_PCT", "MOISTURE_PCT"):
        have = [r[field] for r in results if r.get(field) is not None]
        out[field] = round_half_up(sum(have) / len(have), 1) if have else None
    return out


def differs(g, order):
    """The sample is of another material than the order (a likely wrong match)."""
    return bool(g and order and g.get("MAT_CODE") and order.get("MAT_CODE") and g["MAT_CODE"] != order["MAT_CODE"])


def _buy_order(branch_id, ord_id):
    """The buying order a result belongs to: by ORD_ID or by its QR text (AOI-<ORD_ID>)."""
    text = ord_id.strip().upper()
    text = text[4:] if text.startswith("AOI-") else text
    order = BuySellOrder.find(text, branch_id)
    if not order or order["ORD_TYPE"] != BUY:
        raise ValidationError("grErrOrder", id=ord_id[:40])
    return order


def get(grade_id, branch_id=None):
    q = {"GRADE_ID": (grade_id or "").strip().upper()}
    if branch_id:
        q["BRANCH_ID"] = branch_id
    return col(COL).find_one(q, NO_ID)


def photo(grade_id, branch_id):
    """(bytes, mime) of a result's photo, or None."""
    if not get(grade_id, branch_id):
        return None
    doc = col(PHOTO).find_one({"GRADE_ID": grade_id.upper()}, NO_ID)
    return (base64.b64decode(doc["DATA"]), doc["MIME"]) if doc else None


def recent(branch_id, limit=40):
    return list(col(COL).find({"BRANCH_ID": branch_id}, NO_ID).sort([("TEST_DATE", -1)]).limit(limit))


def unlinked(branch_id):
    """Results not yet kept with an order, newest first (only the last UNLINKED_HOURS)."""
    since = now_utc() - timedelta(hours=UNLINKED_HOURS)
    return list(col(COL).find({"BRANCH_ID": branch_id, "ORD_ID": None, "TEST_DATE": {"$gte": since}}, NO_ID).sort([("TEST_DATE", -1)]).limit(30))


def for_orders(ord_ids):
    """{ORD_ID: [results, newest first]}"""
    out = {}
    if ord_ids:
        for g in col(COL).find({"ORD_ID": {"$in": list(ord_ids)}}, NO_ID).sort([("TEST_DATE", -1)]):
            out.setdefault(g["ORD_ID"], []).append(g)
    return out


def attach(branch_id, grade_id, ord_id, ope_user):
    g = get(grade_id, branch_id)
    if not g:
        raise ValidationError("grErrUnknown")
    if g.get("ORD_ID"):
        raise ValidationError("grErrLinked", id=g["ORD_ID"])
    if g.get("REF_NAME"):
        raise ValidationError("grErrIsRef")
    order = _buy_order(branch_id, ord_id)
    values = {"ORD_ID": order["ORD_ID"], "LINK_USER": ope_user, "LINK_DATE": now_utc()}
    from . import shape                                    # update 151: the shape check against the order's variety
    grains = shape.grains_of(g["GRADE_ID"])
    if grains:
        values.update(shape.check(branch_id, g.get("SAMPLE_KIND") or "paddy", order.get("MAT_CODE"), grains)[0])
    if not g.get("MAT_CODE"):
        values["MAT_CODE"] = order.get("MAT_CODE")
    col(COL).update_one({"GRADE_ID": g["GRADE_ID"]}, {"$set": values})
    if g.get("MOISTURE_PCT") is not None:                  # update 137
        from . import moisture
        if moisture.applies(order) and moisture.LOW <= g["MOISTURE_PCT"] <= moisture.HIGH:
            moisture.apply(order, g["MOISTURE_PCT"], "device:" + g["GRADER_ID"], ope_user)
    return get(g["GRADE_ID"])


def detach(branch_id, grade_id, ope_user):
    g = get(grade_id, branch_id)
    if not g or not g.get("ORD_ID"):
        raise ValidationError("grErrUnknown")
    col(COL).update_one({"GRADE_ID": g["GRADE_ID"]}, {"$set": {"ORD_ID": None, "LINK_USER": ope_user, "LINK_DATE": now_utc()}})
    return get(g["GRADE_ID"])


def open_orders(branch_id):
    """For the grader's screen: the buying orders still in work (no customer data)."""
    orders = BuySellOrder.for_branch(branch_id, (OPEN, PREPARED, UNPAID), BUY)[:30]
    have = for_orders([o["ORD_ID"] for o in orders])
    return [{"order": o["ORD_ID"], "qr": o.get("QR_ID"), "material": o.get("MAT_CODE"), "kg": o.get("ORD_QTY"),
             "registered": o["REGIST_DATE"].isoformat(), "results": len(have.get(o["ORD_ID"], []))} for o in orders]


def summary(branch_id, days=30):
    since = now_utc() - timedelta(days=days)
    rows = list(col(COL).find({"BRANCH_ID": branch_id, "TEST_DATE": {"$gte": since}}, NO_ID))
    avg = lambda f: round_half_up(sum(r[f] for r in rows if r.get(f) is not None) / max(1, sum(1 for r in rows if r.get(f) is not None)), 1) \
        if any(r.get(f) is not None for r in rows) else None
    return {"n": len(rows), "linked": sum(1 for r in rows if r.get("ORD_ID")), "head_rice": avg("HEAD_RICE_PCT"),
            "broken": avg("BROKEN_PCT"), "moisture": avg("MOISTURE_PCT"), "days": days}


# ---------- update 127: the result as a printed slip (receipt format) and to the customer's LINE ----------
REPORT_FIELDS = (("VARIETY", "grVariety", ""), ("PURITY_PCT", "grPurity", "%"), ("HEAD_RICE_PCT", "grHead", "%"), ("WHOLE_PCT", "grWhole", "%"), ("BROKEN_PCT", "grBroken", "%"),
                 ("GREEN_PCT", "grGreen", "%"), ("RED_PCT", "grRed", "%"), ("DARK_PCT", "grDark", "%"), ("FOREIGN_PCT", "grForeign", "%"), ("CHALKY_PCT", "grChalky", "%"),
                 ("YELLOW_PCT", "grYellow", "%"), ("MOISTURE_PCT", "grMoisture", "%"), ("GRAINS", "grGrains", ""),
                 ("AVG_LEN_MM", "grAvgLen", " mm"), ("AVG_WID_MM", "grAvgWid", " mm"))


def report_rows(g, lang=None):
    """[(label, value text)] of the values the grader measured (missing ones left out)."""
    from ..i18n import t, t_in
    tr = (lambda k: t_in(lang, k)) if lang else t
    rows = []
    for field, key, unit in REPORT_FIELDS:
        if field == "VARIETY" and g.get("VARIETIES"):       # update 138: every variety found, main one first
            if g.get("PURITY_PCT") is not None:
                rows.append((tr("grPurity"), "%s%%" % g["PURITY_PCT"]))
            rows += [("%s (%s)" % (v["NAME"], v["GRAINS"]) if v.get("GRAINS") is not None else v["NAME"], "%s%%" % v["PCT"])
                     for v in g["VARIETIES"]]
            continue
        if field == "PURITY_PCT" and g.get("VARIETIES"):
            continue
        if g.get(field) is not None:
            rows.append((tr(key), "%s%s" % (g[field], unit)))
        if field == "PURITY_PCT" and g.get("SHAPE_MATCH") is not None:   # update 151: an estimate from grain shape
            rows.append((tr("grShapeMatch"), "~%s%%" % g["SHAPE_MATCH"]))
            rows.append((tr("grShapeOff"), str(g.get("SHAPE_OFF") or 0)))
            if g.get("SHAPE_CLOSEST"):
                rows.append((tr("grShapeClosest"), "%s ~%s%%" % (g["SHAPE_CLOSEST"], g.get("SHAPE_CLOSEST_PCT"))))
    return rows


def report_context(g):
    """The order and customer of a result (None, {} when it is not kept with an order yet)."""
    from .customer import Customer
    order = BuySellOrder.find(g["ORD_ID"], g["BRANCH_ID"]) if g.get("ORD_ID") else None
    return order, (Customer.find(order["CUST_CODE"]) or {}) if order else {}


def mark_line(grade_id, ope_user):
    col(COL).update_one({"GRADE_ID": grade_id}, {"$set": {"LINE_DATE": now_utc(), "LINE_USER": ope_user}})
