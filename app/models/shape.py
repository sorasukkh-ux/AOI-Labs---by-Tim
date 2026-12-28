"""Update 151: grain shape check against reference samples of known varieties (Tim: evaluate พันธุ์ข้าว after a scan).

What a flatbed scan can tell: grain length, width, length/width and husk / grain colour. Varieties of different shape
(long jasmine type, white, glutinous, short / bold ones) separate; KDML105 and RD15 do not (RD15 is a mutant of KDML105:
same grains - official purity checks cook the rice or test DNA). So AOI does not name the variety: it checks the grains
against the shapes of the declared variety's group and reports an ESTIMATE:

  * SHAPE_MATCH   % of the measured grains that fit a reference of the order's variety group (jasmine / white / glutinous)
  * SHAPE_OFF     grains that fit none (circled red on the picture)
  * SHAPE_CLOSEST the reference whose shape most grains fit, with its %

References are scans of PURE seed of one variety (Rice Quality Grading > Reference samples: name, group, paddy / milled),
made on this branch's own scanner, so they also calibrate the scanner. The grains of every scan (position, length,
width, colour) are kept in AOITS_GRADEGRAIN - also the training data for a variety model later (step 3 of Tim's plan).
"""
import io
import statistics

from .base import NO_ID, ValidationError, clean_text, col
from . import variety as var
from ..timeutil import now_utc

GRAINS = "AOITS_GRADEGRAIN"
MAX_GRAINS = 3000
# grain record from the grader: [cx, cy (0-1 of the picture), length mm, width mm, hue 0-179, saturation, value 0-255]
LIMITS = ((0, 1), (0, 1), (0.5, 20), (0.2, 8), (0, 180), (0, 255), (0, 255))
FEATURES = ("L", "W", "R", "S", "V")
MIN_SIGMA = {"L": 0.15, "W": 0.08, "R": 0.12, "S": 8.0, "V": 8.0}
Z_FIT = 3.0                        # a grain fits a reference when every feature is within 3 sigma of its median
MIN_REF_GRAINS = 100               # a reference is used once it has this many grains
SAMPLES = ("paddy", "brown", "white")


def parse_grains(raw):
    """The grain list of a result (validated, rounded) or None."""
    if raw in (None, "", []):
        return None
    if not isinstance(raw, list) or len(raw) > MAX_GRAINS:
        raise ValidationError("grErrGrains")
    out = []
    for g in raw:                     # update 202: one odd grain (e.g. a long straw piece) no longer refuses the result
        if not isinstance(g, (list, tuple)) or len(g) != 7:
            continue
        try:
            vals = [float(v) for v in g]
        except (TypeError, ValueError):
            continue
        if any(v != v or not (lo <= v <= hi) for v, (lo, hi) in zip(vals, LIMITS)):
            continue
        out.append([round(vals[0], 4), round(vals[1], 4), round(vals[2], 2), round(vals[3], 2)] + [int(round(v)) for v in vals[4:]])
    return out or None


def save_grains(grade_id, branch_id, sample, grains):
    col(GRAINS).delete_many({"GRADE_ID": grade_id})
    col(GRAINS).insert_one({"GRADE_ID": grade_id, "BRANCH_ID": branch_id, "SAMPLE": sample, "N": len(grains),
                            "DATA": grains, "REGIST_DATE": now_utc()})


def grains_of(grade_id):
    doc = col(GRAINS).find_one({"GRADE_ID": grade_id}, NO_ID)
    return doc["DATA"] if doc else []


def clean_ref(raw):
    """{"name", "group"} of a reference scan (from AOI's scan command) or None."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValidationError("grErrRef")
    name, group = clean_text(raw.get("name"), 40), str(raw.get("group") or "").upper()
    if not name or group not in var.VARIETIES:
        raise ValidationError("grErrRef")
    return {"name": name, "group": group}


def _features(g):
    return {"L": g[2], "W": g[3], "R": g[2] / g[3] if g[3] else 0, "S": g[5], "V": g[6]}


def _stats(grains):
    out = {}
    for f in FEATURES:
        vals = [_features(g)[f] for g in grains]
        med = statistics.median(vals)
        mad = statistics.median([abs(v - med) for v in vals])
        out[f] = (med, max(1.4826 * mad, MIN_SIGMA[f]))
    return out


def references(branch_id, sample=None):
    """[{name, group, sample, scans, grains, stats, ids}] of the branch's reference samples (pure seed scans)."""
    from .grade import COL
    q = {"BRANCH_ID": branch_id, "REF_NAME": {"$ne": None}}
    found = {}
    for g in col(COL).find(q, NO_ID).sort([("TEST_DATE", 1)]):
        kind = g.get("SAMPLE_KIND") or "paddy"
        if sample and kind != sample:
            continue
        key = (g["REF_NAME"], kind)
        r = found.setdefault(key, {"name": g["REF_NAME"], "group": g.get("REF_GROUP"), "sample": kind, "scans": 0,
                                   "data": [], "ids": []})
        r["scans"] += 1
        r["ids"].append(g["GRADE_ID"])
        r["data"] += grains_of(g["GRADE_ID"])
    out = []
    for r in found.values():
        r["grains"] = len(r["data"])
        r["stats"] = _stats(r["data"]) if r["data"] else None
        r["ready"] = r["grains"] >= MIN_REF_GRAINS
        r.pop("data")
        out.append(r)
    return sorted(out, key=lambda r: (r["group"] or "", r["name"]))


def fits(g, stats, z=Z_FIT):
    f = _features(g)
    return all(abs(f[k] - stats[k][0]) <= z * stats[k][1] for k in FEATURES)


def check(branch_id, sample, mat_code, grains):
    """{SHAPE_*} of one scan of an order, or {SHAPE_NOTE} when it cannot be checked, plus the off-type indexes."""
    group = var.variety_of(mat_code) if mat_code else None
    if not grains or not group:
        return {}, []
    refs = [r for r in references(branch_id, sample) if r["ready"]]
    mine = [r for r in refs if r["group"] == group]
    if not mine:
        return {"SHAPE_NOTE": "noref", "SHAPE_GROUP": group}, []
    off = [i for i, g in enumerate(grains) if not any(fits(g, r["stats"]) for r in mine)]
    n = len(grains)
    out = {"SHAPE_GROUP": group, "SHAPE_MATCH": round(100.0 * (n - len(off)) / n, 1), "SHAPE_OFF": len(off),
           "SHAPE_REFS": [r["name"] for r in mine], "SHAPE_NOTE": None}
    if len(refs) > 1:                                  # which reference shape most grains fit
        share = sorted(((sum(1 for g in grains if fits(g, r["stats"])) / n, r["name"]) for r in refs), reverse=True)
        out.update(SHAPE_CLOSEST=share[0][1], SHAPE_CLOSEST_PCT=round(100.0 * share[0][0], 1))
    return out, off


def mark_photo(data, grains, off):
    """The result photo with a red ring around every grain that fits no reference (JPEG bytes), or None."""
    if not data or not off:
        return None
    from PIL import Image, ImageDraw
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None
    d = ImageDraw.Draw(im)
    w, h = im.size
    mm = max(w, h) / 297.0                              # about the size of an A4 scan
    for i in off:
        g = grains[i]
        r = max(6, g[2] * mm * 0.6)
        x, y = g[0] * w, g[1] * h
        d.ellipse((x - r, y - r, x + r, y + r), outline=(255, 40, 40), width=max(2, int(mm / 2)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return out.getvalue()
