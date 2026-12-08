"""Update 160: pictures (hiring notice, promotion ...) shown full screen on the factory TV now and then.

Tim: "put the hiring poster on the AOI feature". A poster is a PNG / JPEG / WebP picture uploaded on Milling
Maintenance > TV display (AOITS_TVPOSTER, one branch each, at most 3 MB, 16:9 like 1920 x 1080 fills the TV).
The TV pages (queue board, price billboard, prices + queue) show the posters that are on one after another, each for
its seconds, every SYSP_TVPOSTER_EVERY seconds (default 60) - then the board comes back."""
import base64
import hashlib

from .base import NO_ID, ValidationError, audit_new, audit_update, clean_text, col, to_number
from .branch import Branch
from .counter import Counter
from ..timeutil import now_utc

COL = "AOITS_TVPOSTER"
MAX_BYTES = 3 * 1024 * 1024
MAX_POSTERS = 10
MIMES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
SECONDS = (5, 120)
EVERY = (20, 3600)
DEFAULT_SECONDS, DEFAULT_EVERY = 15, 60


def kind_of(data):
    head = data[:12]
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def _seconds(value, low, high, default, key):
    try:
        v = to_number(value, default)
    except ValueError:
        raise ValidationError(key, low=low, high=high)
    if v is None or not (low <= v <= high):
        raise ValidationError(key, low=low, high=high)
    return int(v)


def posters(branch_id, active_only=False):
    q = {"BRANCH_ID": branch_id}
    if active_only:
        q["ACTIVE_FLG"] = True
    return list(col(COL).find(q, {"_id": 0, "DATA": 0}).sort([("SEQ", 1), ("POSTER_ID", 1)]))


def get(branch_id, poster_id):
    return col(COL).find_one({"BRANCH_ID": branch_id, "POSTER_ID": (poster_id or "").upper()}, NO_ID)


def add(branch_id, name, data, seconds, ope_user):
    if not data:
        raise ValidationError("tpErrFile")
    if len(data) > MAX_BYTES:
        raise ValidationError("tpErrSize", mb=MAX_BYTES // (1024 * 1024))
    kind = kind_of(data)
    if not kind:
        raise ValidationError("tpErrFile")
    if col(COL).count_documents({"BRANCH_ID": branch_id}) >= MAX_POSTERS:
        raise ValidationError("tpErrMany", n=MAX_POSTERS)
    doc = dict(POSTER_ID="TP%04d" % Counter.next("TVPOSTER"), BRANCH_ID=branch_id, NAME=clean_text(name, 60) or "Poster",
               MIME=MIMES[kind], SIZE=len(data), VER=hashlib.sha1(data).hexdigest()[:10],
               DATA=base64.b64encode(data).decode("ascii"), ACTIVE_FLG=True,
               SECONDS=_seconds(seconds, *SECONDS, DEFAULT_SECONDS, "tpErrSeconds"),
               SEQ=col(COL).count_documents({"BRANCH_ID": branch_id}) + 1, **audit_new(ope_user))
    col(COL).insert_one(dict(doc))
    doc.pop("DATA")
    return doc


def update(branch_id, poster_id, name, active, seconds, ope_user):
    p = get(branch_id, poster_id)
    if not p:
        raise ValidationError("tpErrUnknown")
    col(COL).update_one({"POSTER_ID": p["POSTER_ID"]}, {"$set": dict(
        NAME=clean_text(name, 60) or p["NAME"], ACTIVE_FLG=bool(active),
        SECONDS=_seconds(seconds, *SECONDS, p.get("SECONDS") or DEFAULT_SECONDS, "tpErrSeconds"), **audit_update(ope_user))})


def delete(branch_id, poster_id):
    if not col(COL).delete_one({"BRANCH_ID": branch_id, "POSTER_ID": (poster_id or "").upper()}).deleted_count:
        raise ValidationError("tpErrUnknown")


def every(branch_id):
    return int((Branch.get(branch_id) or {}).get("SYSP_TVPOSTER_EVERY") or DEFAULT_EVERY)


def set_every(branch_id, value, ope_user):
    v = _seconds(value, *EVERY, DEFAULT_EVERY, "tpErrEvery")
    col(Branch.COL).update_one({"BRANCH_ID": branch_id}, {"$set": dict(SYSP_TVPOSTER_EVERY=v, **audit_update(ope_user))})
    return v


def picture(branch_id, poster_id):
    p = get(branch_id, poster_id)
    return (base64.b64decode(p["DATA"]), p["MIME"], p["VER"]) if p else None


def seed_hiring(db, branch_id="factory1"):
    """Update 160: Tim's hiring poster (Dec 2026) on Factory 1's TV, once. Returns True when added."""
    import os
    if db["AOISYS_COUNTER"].find_one({"COUNTER_KEY": "MIG-TVPOSTER-HIRING"}, NO_ID):
        return False
    db["AOISYS_COUNTER"].insert_one({"COUNTER_KEY": "MIG-TVPOSTER-HIRING", "SEQ": 1})
    path = os.path.join(os.path.dirname(__file__), "..", "views", "static", "img", "posters", "hiring-th.png")
    if not os.path.exists(path) or not db[Branch.COL].find_one({"BRANCH_ID": branch_id}, NO_ID):
        return False
    with open(path, "rb") as f:
        add(branch_id, "รับสมัครพนักงาน", f.read(), 20, "SYSTEM")
    return True
