"""Update 193: TMS - delivery trips with truck tracking from the driver's phone.

  AOIMS_VEHICLE  the mill's trucks (plate, type, active)
  AOITS_TRIP     one delivery trip: truck, driver, stops (milling delivery orders or a typed address), status,
                 the driver's secret link, the last position
  AOITS_TRIPPOS  the positions the driver's phone sends while the trip runs (route history)

The driver opens /drv/<trip>?k=<key> (no AOI sign-in): the page sends the phone's GPS position every 30 s while it
is open, has a navigation button per stop (Google Maps directions, free) and "delivered" with an optional photo.
The customer gets LINE messages: on the way (trip started) and delivered. A GPS box can be added later
(same AOITS_TRIPPOS)."""
import base64
import math
import secrets
from datetime import datetime

from .base import col, NO_ID, ValidationError, audit_new, audit_update, clean_text
from .counter import Counter
from ..timeutil import now_utc, today_local, to_local

VEH, TRIP, POS = "AOIMS_VEHICLE", "AOITS_TRIP", "AOITS_TRIPPOS"
VEH_TYPES = ("PICKUP", "6W", "10W", "OTHER")
PLANNED, RUNNING, DONE, CANCELLED = "P", "R", "D", "C"
STOP_WAIT, STOP_DONE = "P", "D"
MIN_SECONDS, MAX_STOPS, PHOTO_MAX = 10, 30, 8 * 1024 * 1024


# ---------- trucks ----------
def vehicles(branch_id, active_only=False):
    find = {"BRANCH_ID": branch_id}
    if active_only:
        find["ACTIVE"] = True
    return sorted(col(VEH).find(find, NO_ID), key=lambda v: v["VEH_ID"])


def vehicle(veh_id):
    return col(VEH).find_one({"VEH_ID": veh_id}, NO_ID)


def save_vehicle(branch_id, form, ope_user):
    plate = clean_text(form.get("PLATE"), 20)
    if not plate:
        raise ValidationError("tmErrPlate")
    values = {"PLATE": plate, "VEH_NAME": clean_text(form.get("VEH_NAME"), 50),
              "VEH_TYPE": form.get("VEH_TYPE") if form.get("VEH_TYPE") in VEH_TYPES else "OTHER",
              "ACTIVE": form.get("ACTIVE", "1") in ("1", "on", "true")}
    veh_id = form.get("VEH_ID")
    if veh_id:
        current = vehicle(veh_id)
        if not current or current["BRANCH_ID"] != branch_id:
            raise ValidationError("tmErrVehicle")
        values.update(audit_update(ope_user))
        col(VEH).update_one({"VEH_ID": veh_id}, {"$set": values})
        return veh_id
    values.update({"VEH_ID": "V%03d" % Counter.next("VEHICLE"), "BRANCH_ID": branch_id}, **audit_new(ope_user))
    col(VEH).insert_one(dict(values))
    return values["VEH_ID"]


# ---------- trips ----------
def candidates(branch_id):
    """Milling orders waiting for delivery (status ready for delivery, delivery type) not on an open trip."""
    from .customer import Customer
    from .milling_order import MillingOrder
    from .rules import status_flow as flow
    busy = set()
    for t in col(TRIP).find({"BRANCH_ID": branch_id, "TRIP_STATUS": {"$in": [PLANNED, RUNNING]}}, NO_ID):
        busy.update(s.get("ORD_ID") for s in t.get("STOPS", []) if s.get("ORD_ID"))
    out = []
    for o in col(MillingOrder.COL).find({"BRANCH_ID": branch_id, "ORDER_TYPE": flow.DELIVER, "MILL_STATUS": flow.DELIVERY}, NO_ID):
        if o["ORD_ID"] in busy:
            continue
        c = Customer.find(o.get("CUST_CODE")) or {}
        out.append({"ORD_ID": o["ORD_ID"], "CUST_CODE": o.get("CUST_CODE"), "CUST_NAME": c.get("CUST_NAME") or o.get("CUST_CODE"),
                    "ADDRESS": o.get("DELIVERY_ADDRESS") or c.get("ADDRESS") or "", "MOBILE_NO": c.get("MOBILE_NO") or "",
                    "KG": o.get("ACT_RICE") or o.get("EXPCT_RICE"), "ARRIVAL": o.get("DELIVERY_ARRIVAL_TIME")})
    return sorted(out, key=lambda x: x["ORD_ID"])


def _build_stops(branch_id, form):
    pick = {c["ORD_ID"]: c for c in candidates(branch_id)}
    stops = []
    for ord_id in form.getlist("ORD_ID") if hasattr(form, "getlist") else form.get("ORD_ID", []):
        c = pick.get(ord_id)
        if c:
            stops.append({"ORD_ID": ord_id, "CUST_CODE": c["CUST_CODE"], "CUST_NAME": c["CUST_NAME"], "ADDRESS": c["ADDRESS"],
                          "MOBILE_NO": c["MOBILE_NO"]})
    for line in (form.get("EXTRA_STOPS") or "").splitlines():     # a typed address, one per line
        line = clean_text(line, 200)
        if line:
            stops.append({"ORD_ID": None, "CUST_CODE": None, "CUST_NAME": None, "ADDRESS": line, "MOBILE_NO": ""})
    if not stops:
        raise ValidationError("tmErrStops")
    stops = stops[:MAX_STOPS]
    for i, s in enumerate(stops):
        s["IDX"] = i
    stops = _apply_order(stops, form.get("STOP_ORDER"))
    for i, s in enumerate(stops, 1):
        s["SEQ"] = i
    return stops


def _apply_order(stops, order):
    """update 218: STOP_ORDER "2,0,1" = the stops (by their place in the form) in the order to drive; a stop left out is
    removed. Anything not matching (the stops were edited) is ignored."""
    try:
        idx = [int(x) for x in str(order or "").split(",") if x.strip() != ""]
    except ValueError:
        return stops
    if not idx or len(set(idx)) != len(idx) or any(i < 0 or i >= len(stops) for i in idx):
        return stops
    return [stops[i] for i in idx]


def preview_trip(branch_id, form):
    """update 217: the route of a trip before it is created (start -> stops), nothing saved."""
    from . import eta
    veh = vehicle(form.get("VEH_ID") or "")
    if not veh or veh["BRANCH_ID"] != branch_id:
        raise ValidationError("tmErrVehicle")
    stops = _build_stops(branch_id, form)
    saved = None
    if form.get("OPTIMIZE") == "1" and len(stops) > 1:     # update 218: the shortest order (Google)
        before = eta.preview(veh, stops)
        order = eta.optimize(veh, stops)
        if order:
            stops = [stops[i] for i in order]
            for i, s in enumerate(stops, 1):
                s["SEQ"] = i
            out = eta.preview(veh, stops)
            if before.get("km") is not None and out.get("km") is not None:
                saved = {"km": round(before["km"] - out["km"], 1), "min": before["min"] - out["min"]}
            out["saved"] = saved
            out["order"] = [s["IDX"] for s in stops]
            out["optimized"] = True
            return out
    out = eta.preview(veh, stops)
    out["order"] = [s["IDX"] for s in stops]
    return out


def create_trip(branch_id, form, ope_user):
    from .hr import employee
    veh = vehicle(form.get("VEH_ID") or "")
    if not veh or veh["BRANCH_ID"] != branch_id:
        raise ValidationError("tmErrVehicle")
    driver_id = form.get("DRIVER_EMP_ID") or None
    emp = employee(driver_id) if driver_id else None
    driver_name = (emp or {}).get("EMP_NAME") or clean_text(form.get("DRIVER_NAME"), 100)
    if not driver_name:
        raise ValidationError("tmErrDriver")
    stops = _build_stops(branch_id, form)
    for s in stops:
        s.pop("IDX", None)
        s.update({ "STOP_STATUS": STOP_WAIT, "DONE_TIME": None, "DONE_LAT": None, "DONE_LNG": None,
                  "PHOTO": None, "NOTE": None, "LINE_ONWAY": None, "LINE_DONE": None})
    day = today_local().strftime("%y%m%d")
    trip = {"TRIP_ID": "TR%s%03d" % (day, Counter.next("TRIP-" + day)), "BRANCH_ID": branch_id, "TRIP_DATE": today_local().isoformat(),
            "VEH_ID": veh["VEH_ID"], "PLATE": veh["PLATE"], "DRIVER_EMP_ID": driver_id if emp else None, "DRIVER_NAME": driver_name,
            "DRIVER_MOBILE": clean_text(form.get("DRIVER_MOBILE"), 20) or (emp or {}).get("MOBILE_NO"),
            "TRIP_STATUS": PLANNED, "STOPS": stops, "DRIVER_KEY": secrets.token_urlsafe(18),
            "START_TIME": None, "END_TIME": None, "LAST_LAT": None, "LAST_LNG": None, "LAST_TIME": None, "LAST_SPEED": None,
            "DIST_KM": 0.0, "NOTE": clean_text(form.get("NOTE"), 200)}
    trip.update(audit_new(ope_user))
    col(TRIP).insert_one(dict(trip))
    return trip


def trip(trip_id):
    return col(TRIP).find_one({"TRIP_ID": trip_id}, NO_ID)


def trips(branch_id, status=None, limit=60):
    find = {"BRANCH_ID": branch_id}
    if status:
        find["TRIP_STATUS"] = {"$in": list(status)}
    rows = sorted(col(TRIP).find(find, NO_ID), key=lambda t: t["TRIP_ID"], reverse=True)
    return rows[:limit]


def by_key(trip_id, key):
    t = trip(trip_id)
    if not t or not key or not secrets.compare_digest(str(key), t.get("DRIVER_KEY") or ""):
        return None
    return t


def cancel_trip(branch_id, trip_id, ope_user):
    t = trip(trip_id)
    if not t or t["BRANCH_ID"] != branch_id or t["TRIP_STATUS"] in (DONE, CANCELLED):
        raise ValidationError("tmErrTrip")
    col(TRIP).update_one({"TRIP_ID": trip_id}, {"$set": dict({"TRIP_STATUS": CANCELLED, "END_TIME": now_utc()}, **audit_update(ope_user))})


def _haversine(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _coord(value, low, high):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if low <= v <= high and not math.isnan(v) else None


def start_trip(t, browser_origin=None):
    """Driver taps start: trip running, customers get "on the way" by LINE."""
    if t["TRIP_STATUS"] == PLANNED:
        col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"TRIP_STATUS": RUNNING, "START_TIME": now_utc()}})
        t = trip(t["TRIP_ID"])
        last = track(t)["last"]
        if last:                                           # update 213: the arrival time goes into "on the way"
            from . import eta
            eta.update(t, last, force=True)
            t = trip(t["TRIP_ID"])
        _line_all(t, "onway")
    return trip(t["TRIP_ID"])


def add_position(t, data):
    """A position from the driver's phone (or later a GPS box). Ignored unless the trip runs; at most one per
    MIN_SECONDS. Returns True when kept."""
    if t["TRIP_STATUS"] != RUNNING:
        return False
    lat, lng = _coord(data.get("lat"), -90, 90), _coord(data.get("lng"), -180, 180)
    if lat is None or lng is None:
        raise ValidationError("tmErrPos")
    now = now_utc()
    last = t.get("LAST_TIME")
    if last is not None:
        if last.tzinfo is None:
            from datetime import timezone
            last = last.replace(tzinfo=timezone.utc)
        if (now - last).total_seconds() < MIN_SECONDS:
            return False
    acc = _coord(data.get("acc"), 0, 100000)
    speed = _coord(data.get("speed"), 0, 100)                 # m/s
    step = 0.0
    if t.get("LAST_LAT") is not None and (acc is None or acc <= 100):
        step = _haversine((t["LAST_LAT"], t["LAST_LNG"]), (lat, lng))
        if step > 5 and last is not None and step / max((now - last).total_seconds() / 3600.0, 1e-6) > 150:
            step = 0.0                                     # a jump (bad fix): not counted
    col(POS).insert_one({"TRIP_ID": t["TRIP_ID"], "POS_TIME": now, "LAT": lat, "LNG": lng, "ACC": acc, "SPEED": speed})
    col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"LAST_LAT": lat, "LAST_LNG": lng, "LAST_TIME": now,
                                                              "LAST_SPEED": speed, "LAST_ACC": acc,
                                                              "DIST_KM": round((t.get("DIST_KM") or 0) + step, 3)}})
    from . import eta                                      # update 213: distance / arrival to the next stops
    try:
        eta.update(trip(t["TRIP_ID"]), [lat, lng])
    except Exception:                                      # noqa: BLE001 - an estimate never stops the tracking
        pass
    return True


def route(trip_id):
    return [[p["LAT"], p["LNG"]] for p in sorted(col(POS).find({"TRIP_ID": trip_id}, NO_ID), key=lambda p: p["POS_TIME"])]


def track(t):
    """update 211: what the trip map shows. A truck with a GPS box sends no phone positions, so its trip is drawn from
    the box's positions between the trip start and end, and the truck dot is the box's last position."""
    out = {"route": route(t["TRIP_ID"]), "last": [t["LAST_LAT"], t["LAST_LNG"]] if t.get("LAST_LAT") is not None else None,
           "km": t.get("DIST_KM") or 0, "time": t.get("LAST_TIME"), "box": False}
    veh = col(VEH).find_one({"VEH_ID": t.get("VEH_ID")}, NO_ID) if t.get("VEH_ID") else None
    if not veh or not veh.get("GPS_ID"):
        return out
    from .gps import VPOS, _aware
    out["box"] = True
    if t.get("START_TIME"):
        start, end = _aware(t["START_TIME"]), _aware(t["END_TIME"]) if t.get("END_TIME") else None
        rows = [p for p in col(VPOS).find({"VEH_ID": veh["VEH_ID"]}, NO_ID)
                if _aware(p["POS_TIME"]) >= start and (end is None or _aware(p["POS_TIME"]) <= end)]
        pts = [[p["LAT"], p["LNG"]] for p in sorted(rows, key=lambda p: _aware(p["POS_TIME"]))]
        if pts:
            out["route"] = pts
            out["km"] = round(sum(_haversine(pts[i - 1], pts[i]) for i in range(1, len(pts))), 1)
    if t.get("TRIP_STATUS") in (PLANNED, RUNNING) and veh.get("GPS_LAT") is not None:
        out["last"], out["time"] = [veh["GPS_LAT"], veh["GPS_LNG"]], veh.get("GPS_TIME")
    elif out["route"]:
        out["last"] = out["route"][-1]
    return out


def trip_info(t):
    """update 213: the trip map's data: track + direction + next stops (distance, drive time, arrival)."""
    from . import eta
    k = track(t)
    veh = col(VEH).find_one({"VEH_ID": t.get("VEH_ID")}, NO_ID) if t.get("VEH_ID") else None
    if t.get("TRIP_STATUS") in (PLANNED, RUNNING) and k["last"]:
        try:
            eta.update(t, k["last"])
        except Exception:                                  # noqa: BLE001
            pass
    try:
        eta.plan(t, veh)                                   # update 214: start -> stops, like Google Maps directions
    except Exception:                                      # noqa: BLE001
        pass
    k["plan"] = eta.plan_view(t)
    k["course"] = eta.heading(t, veh) if t.get("TRIP_STATUS") in (PLANNED, RUNNING) else None
    k["eta"] = eta.view(t) if t.get("TRIP_STATUS") in (PLANNED, RUNNING) else {"by": "none", "rows": [], "poly": [], "pins": eta.view(t)["pins"]}
    return k


def _jpeg(data):
    import io
    from PIL import Image, ImageOps
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        raise ValidationError("hrErrPhoto")
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def stop_done(t, seq, form, photo=None, browser_origin=None):
    """The driver marks one stop delivered (photo optional). The customer gets "delivered" by LINE. When every stop
    is done the trip ends."""
    if t["TRIP_STATUS"] not in (PLANNED, RUNNING):
        raise ValidationError("tmErrTrip")
    if t["TRIP_STATUS"] == PLANNED:
        t = start_trip(t, browser_origin)
    stops = t["STOPS"]
    s = next((x for x in stops if x["SEQ"] == seq), None)
    if not s or s["STOP_STATUS"] == STOP_DONE:
        raise ValidationError("tmErrStop")
    s.update({"STOP_STATUS": STOP_DONE, "DONE_TIME": now_utc(), "NOTE": clean_text(form.get("NOTE"), 200),
              "DONE_LAT": _coord(form.get("lat"), -90, 90), "DONE_LNG": _coord(form.get("lng"), -180, 180)})
    if photo:
        if len(photo) > PHOTO_MAX:
            raise ValidationError("hrErrPhoto")
        s["PHOTO"] = base64.b64encode(_jpeg(photo)).decode("ascii")
    values = {"STOPS": stops}
    if all(x["STOP_STATUS"] == STOP_DONE for x in stops):
        values.update({"TRIP_STATUS": DONE, "END_TIME": now_utc()})
    col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": values})
    t = trip(t["TRIP_ID"])
    _line_stop(t, seq, "done")
    return t


def end_trip(t):
    if t["TRIP_STATUS"] in (PLANNED, RUNNING):
        col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"TRIP_STATUS": DONE, "END_TIME": now_utc()}})
    return trip(t["TRIP_ID"])


def stop_photo(trip_id, seq):
    t = trip(trip_id)
    s = next((x for x in (t or {}).get("STOPS", []) if x["SEQ"] == seq), None)
    return base64.b64decode(s["PHOTO"]) if s and s.get("PHOTO") else None


# ---------- LINE to the customer ----------
def _line_all(t, kind):
    for s in t["STOPS"]:
        _line_stop(t, s["SEQ"], kind)


def _line_stop(t, seq, kind, minutes=None, arrive=None):
    """kind onway / done: a text to the stop's customer (AOITS_NOTIFY); the result is kept on the stop."""
    from . import notify
    from ..i18n import t_in
    s = next((x for x in t["STOPS"] if x["SEQ"] == seq), None)
    if not s or not s.get("CUST_CODE"):
        return None
    field = {"onway": "LINE_ONWAY", "near": "LINE_NEAR"}.get(kind, "LINE_DONE")
    if s.get(field) == "S" or (kind == "near" and s.get(field)):
        return None
    when = to_local(now_utc()).strftime("%H:%M")
    key = {"onway": "tmLineOnway", "near": "tmLineNear"}.get(kind, "tmLineDone")
    text = t_in("th", key).format(name=s.get("CUST_NAME") or "", no=s.get("ORD_ID") or "", plate=t.get("PLATE") or "",
                                  driver=t.get("DRIVER_NAME") or "", mobile=t.get("DRIVER_MOBILE") or "-", time=when,
                                  min=minutes or "", arrive=arrive or "")
    if kind == "onway":                                    # update 213: the estimated arrival, when AOI has one
        from . import eta
        row = next((r for r in eta.arrivals(t.get("ETA")) if r["seq"] == seq), None)
        if row:
            text += "\n" + t_in("th", "tmLineOnwayEta").format(arrive=row["arrive"], km=row["km"])
    try:
        result = notify.send_text(s["CUST_CODE"], "trip_" + kind, text)
        ok = (result or {}).get("NOTIFY_FLG") == notify.SENT if isinstance(result, dict) else False
    except Exception:                                     # noqa: BLE001 - LINE problems never stop the delivery
        ok = False
    stops = trip(t["TRIP_ID"])["STOPS"]
    for x in stops:
        if x["SEQ"] == seq:
            x[field] = "S" if ok else "E"
    col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"STOPS": stops}})
    return ok


def _next(t):
    """The next stop of a running trip for the live map: name, km, minutes, arrival (from the kept estimate)."""
    from . import eta
    if not t:
        return None
    rows = eta.view(t)["rows"]
    return rows[0] if rows else None


def live(branch_id):
    """Running trips with their last position, and (update 197) every truck with a GPS box (for the live map)."""
    out, boxed = [], set()
    running = {t["VEH_ID"]: t for t in trips(branch_id, (RUNNING,))}
    for v in vehicles(branch_id):
        if not v.get("GPS_ID"):
            continue
        boxed.add(v["VEH_ID"])
        t = running.get(v["VEH_ID"])
        done = sum(1 for s in t["STOPS"] if s["STOP_STATUS"] == STOP_DONE) if t else 0
        out.append({"id": t["TRIP_ID"] if t else None, "veh": v["VEH_ID"], "plate": v.get("PLATE"),
                    "driver": (t or {}).get("DRIVER_NAME") or "", "lat": v.get("GPS_LAT"), "lng": v.get("GPS_LNG"),
                    "time": to_local(v["GPS_TIME"]).strftime("%d/%m %H:%M") if v.get("GPS_TIME") else None,
                    "speed": round(v.get("GPS_SPEED") or 0) if v.get("GPS_SPEED") is not None else None,
                    "ign": v.get("GPS_IGN"), "gps": True, "course": v.get("GPS_COURSE"), "next": _next(t),
                    "stops": "%d/%d" % (done, len(t["STOPS"])) if t else "-", "km": round((t or {}).get("DIST_KM") or 0, 1)})
    for t in trips(branch_id, (RUNNING,)):
        if t.get("VEH_ID") in boxed:
            continue
        done = sum(1 for s in t["STOPS"] if s["STOP_STATUS"] == STOP_DONE)
        from . import eta
        out.append({"id": t["TRIP_ID"], "veh": t.get("VEH_ID"), "gps": False, "ign": None, "course": eta.heading(t), "next": _next(t), "plate": t.get("PLATE"), "driver": t.get("DRIVER_NAME"), "lat": t.get("LAST_LAT"),
                    "lng": t.get("LAST_LNG"), "time": to_local(t["LAST_TIME"]).strftime("%H:%M") if t.get("LAST_TIME") else None,
                    "speed": round((t.get("LAST_SPEED") or 0) * 3.6) if t.get("LAST_SPEED") is not None else None,
                    "stops": "%d/%d" % (done, len(t["STOPS"])), "km": round(t.get("DIST_KM") or 0, 1)})
    return out
