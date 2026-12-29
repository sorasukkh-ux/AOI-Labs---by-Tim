"""Update 197: GPS boxes in the trucks through Traccar (free GPS server, runs on the NUC in Docker).

The box (e.g. Teltonika FMC130) sends to Traccar (port 5027); Traccar forwards every position and event to AOI
(POST /api/v1/gps/position, /api/v1/gps/event with the X-AOI-GPS-Key header). AOI keeps
  AOIMS_VEHICLE  + GPS_ID (the box's IMEI), home point and radius, working hours, speed limit, live state
  AOITS_VEHPOS   every position of every truck (route history, kept 180 days)
  AOITS_VEHALERT alerts (engine on outside working hours, left the mill area with no trip, speeding, power cut,
                 tampering, SOS), sent by LINE to the users who linked their LINE for alerts
A truck with a box feeds its running TMS trip too (the driver's phone is then not needed for tracking)."""
import hmac
import math
import os
from datetime import datetime, timedelta, timezone

from .base import col, NO_ID, ValidationError
from ..timeutil import now_utc, to_local

VEH, VPOS, ALERT = "AOIMS_VEHICLE", "AOITS_VEHPOS", "AOITS_VEHALERT"
KEEP_DAYS, REPEAT_MIN, KNOT_KMH = 180, 30, 1.852
ALARM_KINDS = {"powerCut": "power", "powerOff": "power", "tampering": "tamper", "sos": "sos", "jamming": "tamper",
               "lowBattery": "power", "removing": "tamper"}


def key():
    return (os.environ.get("AOI_GPS_KEY") or "").strip()


def key_ok(sent):
    return bool(key()) and hmac.compare_digest(str(sent or ""), key())


def _num(v):
    try:
        x = float(v)
        return None if math.isnan(x) else x
    except (TypeError, ValueError):
        return None


def _time(text):
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return now_utc()


def _aware(t):
    return t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)


def distance_m(a_lat, a_lng, b_lat, b_lng):
    lat1, lng1, lat2, lng2 = map(math.radians, (a_lat, a_lng, b_lat, b_lng))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371000.0 * 2 * math.asin(math.sqrt(h))


def vehicle_by_gps(unique_id):
    unique_id = str(unique_id or "").strip()
    return col(VEH).find_one({"GPS_ID": unique_id}, NO_ID) if unique_id else None


def _working(veh, when):
    """True inside the truck's working hours (local time, e.g. 06:00-19:00); always True when not set."""
    a, b = veh.get("WORK_FROM"), veh.get("WORK_TO")
    if not a or not b:
        return True
    hm = to_local(when).strftime("%H:%M")
    return a <= hm <= b if a <= b else (hm >= a or hm <= b)


def ingest_position(payload):
    """One position forwarded by Traccar ({"position": {...}, "device": {...}}). Returns the vehicle id or None
    (unknown box: kept nowhere)."""
    pos, dev = (payload or {}).get("position") or {}, (payload or {}).get("device") or {}
    veh = vehicle_by_gps(dev.get("uniqueId"))
    if not veh:
        return None
    lat, lng = _num(pos.get("latitude")), _num(pos.get("longitude"))
    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180) or pos.get("valid") is False:
        return veh["VEH_ID"]
    attrs = pos.get("attributes") or {}
    when = _time(pos.get("fixTime") or pos.get("deviceTime"))
    speed = round((_num(pos.get("speed")) or 0) * KNOT_KMH, 1)
    ign = attrs.get("ignition")
    power = _num(attrs.get("power"))
    col(VPOS).insert_one({"VEH_ID": veh["VEH_ID"], "POS_TIME": when, "LAT": lat, "LNG": lng, "SPEED": speed,
                          "COURSE": _num(pos.get("course")), "IGN": ign, "POWER": power})
    was_ign = veh.get("GPS_IGN")
    col(VEH).update_one({"VEH_ID": veh["VEH_ID"]}, {"$set": {"GPS_LAT": lat, "GPS_LNG": lng, "GPS_TIME": when, "GPS_SPEED": speed,
                                                             "GPS_IGN": ign if ign is not None else was_ign, "GPS_POWER": power,
                                                             "GPS_COURSE": _num(pos.get("course")),
                                                             "GPS_BATTERY": _num(attrs.get("battery"))}})
    veh = col(VEH).find_one({"VEH_ID": veh["VEH_ID"]}, NO_ID)
    _feed_trip(veh, lat, lng, speed)
    _checks(veh, was_ign, ign, lat, lng, speed, when)
    if when.minute == 0 and when.second < 30:                   # about once an hour: old positions go
        col(VPOS).delete_many({"POS_TIME": {"$lt": now_utc() - timedelta(days=KEEP_DAYS)}})
    return veh["VEH_ID"]


def ingest_event(payload):
    """One event forwarded by Traccar ({"event": {...}, "position": {...}, "device": {...}})."""
    ev, dev = (payload or {}).get("event") or {}, (payload or {}).get("device") or {}
    veh = vehicle_by_gps(dev.get("uniqueId"))
    if not veh:
        return None
    kind = None
    if ev.get("type") == "alarm":
        kind = ALARM_KINDS.get((ev.get("attributes") or {}).get("alarm"), "alarm")
    elif ev.get("type") == "deviceOffline":
        kind = "offline"
    if kind:
        pos = (payload or {}).get("position") or {}
        alert(veh, kind, _num(pos.get("latitude")), _num(pos.get("longitude")),
              detail=(ev.get("attributes") or {}).get("alarm") or ev.get("type"))
    return veh["VEH_ID"]


def _feed_trip(veh, lat, lng, speed):
    from . import tms
    for t in tms.trips(veh["BRANCH_ID"], (tms.RUNNING,)):
        if t.get("VEH_ID") == veh["VEH_ID"]:
            tms.add_position(t, {"lat": lat, "lng": lng, "speed": speed / 3.6, "acc": 5})


def _checks(veh, was_ign, ign, lat, lng, speed, when):
    from . import tms
    if ign is True and was_ign is not True and not _working(veh, when):
        alert(veh, "ign_night", lat, lng)
    home = (veh.get("HOME_LAT"), veh.get("HOME_LNG"))
    if home[0] is not None and veh.get("HOME_RADIUS"):
        outside = distance_m(lat, lng, home[0], home[1]) > float(veh["HOME_RADIUS"])
        on_trip = any(t.get("VEH_ID") == veh["VEH_ID"] for t in tms.trips(veh["BRANCH_ID"], (tms.RUNNING,)))
        if outside and not on_trip and not veh.get("GPS_OUT"):
            alert(veh, "left_home", lat, lng)
        if bool(outside) != bool(veh.get("GPS_OUT")):
            col(VEH).update_one({"VEH_ID": veh["VEH_ID"]}, {"$set": {"GPS_OUT": bool(outside)}})
    if veh.get("SPEED_LIMIT") and speed > float(veh["SPEED_LIMIT"]):
        alert(veh, "speed", lat, lng, detail="%d km/h" % speed)


def alert(veh, kind, lat=None, lng=None, detail=None, force=False):
    """Saves an alert and sends it by LINE (not again for the same truck and kind within REPEAT_MIN minutes)."""
    from . import notify
    from ..i18n import t_in
    now = now_utc()
    stored = col(VEH).find_one({"VEH_ID": veh["VEH_ID"]}, NO_ID) or veh
    last = _aware((stored.get("ALERT_LAST") or {}).get(kind))
    if last is not None and not force and (now - last).total_seconds() < REPEAT_MIN * 60:
        return None
    text = t_in("th", "gpsAlert_" + kind).format(plate=veh.get("PLATE") or veh["VEH_ID"], detail=detail or "",
                                                 time=to_local(now).strftime("%H:%M"))
    if lat is not None and lng is not None:
        text += "\nhttps://maps.google.com/?q=%.6f,%.6f" % (lat, lng)
    sent = 0
    if notify.configured():
        for user_id in recipients():
            if notify._push(user_id, text) is None:
                sent += 1
    doc = {"VEH_ID": veh["VEH_ID"], "BRANCH_ID": veh["BRANCH_ID"], "ALERT_TIME": now, "KIND": kind, "TEXT": text,
           "LAT": lat, "LNG": lng, "SENT": sent}
    col(ALERT).insert_one(dict(doc))
    fresh = col(VEH).find_one({"VEH_ID": veh["VEH_ID"]}, NO_ID) or {}
    last_all = dict(fresh.get("ALERT_LAST") or {})
    last_all[kind] = now
    col(VEH).update_one({"VEH_ID": veh["VEH_ID"]}, {"$set": {"ALERT_LAST": last_all}})
    veh["ALERT_LAST"] = last_all
    return doc


def recipients():
    """LINE of the active users who linked it for alerts and may see TMS."""
    from .role import RoleAuth
    out = []
    for u in col("AOIMS_USER").find({"USER_STATUS": "A", "LINE_USER_ID": {"$nin": [None, ""]}}, NO_ID):
        if u["ROLE_CODE"] == "ADMIN" or RoleAuth.can(u["ROLE_CODE"], "SV_TMS", "view"):
            out.append(u["LINE_USER_ID"])
    return out


def alerts(branch_id, veh_id=None, limit=30):
    find = {"BRANCH_ID": branch_id}
    if veh_id:
        find["VEH_ID"] = veh_id
    return sorted(col(ALERT).find(find, NO_ID), key=lambda a: a["ALERT_TIME"], reverse=True)[:limit]


def day_route(veh_id, day):
    """[[lat, lng], ...] of one local day."""
    from ..timeutil import local_tz
    start = datetime(day.year, day.month, day.day, tzinfo=local_tz()).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    rows = [p for p in col(VPOS).find({"VEH_ID": veh_id}, NO_ID) if start <= _aware(p["POS_TIME"]) < end]
    return [[p["LAT"], p["LNG"]] for p in sorted(rows, key=lambda p: _aware(p["POS_TIME"]))]


def save_settings(branch_id, veh_id, form):
    veh = col(VEH).find_one({"VEH_ID": veh_id}, NO_ID)
    if not veh or veh["BRANCH_ID"] != branch_id:
        raise ValidationError("tmErrVehicle")
    gps_id = "".join(ch for ch in (form.get("GPS_ID") or "") if ch.isalnum())[:20] or None
    if gps_id and col(VEH).find_one({"GPS_ID": gps_id, "VEH_ID": {"$ne": veh_id}}):
        raise ValidationError("gpsErrUsed")

    def hm(v):
        v = (v or "").strip()
        return v if len(v) == 5 and v[2] == ":" and v[:2].isdigit() and v[3:].isdigit() else None
    values = {"GPS_ID": gps_id, "WORK_FROM": hm(form.get("WORK_FROM")), "WORK_TO": hm(form.get("WORK_TO")),
              "SPEED_LIMIT": _num(form.get("SPEED_LIMIT")) or None, "HOME_RADIUS": _num(form.get("HOME_RADIUS")) or None}
    lat, lng = _num(form.get("HOME_LAT")), _num(form.get("HOME_LNG"))
    if form.get("HOME_FROM_TRUCK") == "1" and veh.get("GPS_LAT") is not None:
        lat, lng = veh["GPS_LAT"], veh["GPS_LNG"]
    values.update({"HOME_LAT": lat if lat is not None and -90 <= lat <= 90 else None,
                   "HOME_LNG": lng if lng is not None and -180 <= lng <= 180 else None})
    col(VEH).update_one({"VEH_ID": veh_id}, {"$set": values})


def link_user_line(user_id):
    """The QR address that links the signed-in user's LINE for alerts (LINK USR-<id>-<check>)."""
    from . import line_link
    return line_link.ticket_url("USR-" + user_id.lower())
