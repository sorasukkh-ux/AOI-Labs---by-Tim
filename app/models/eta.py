"""Update 213: direction, distance and arrival time of a running trip.

Distance and drive time to every stop not yet delivered come from the Google Routes API (computeRoutes, live
traffic) when AOI has AOI_GOOGLE_ROUTES_KEY (a server key: the map key is locked to the web pages). Without the key,
a stop that has a point (a "lat,lng" or a Google Maps link in its address, or a point Google found before) gets the
straight-line distance and a time at AVG_KMH.

One request covers the whole trip (truck -> stop 1 -> stop 2 ...). AOI asks again only when the stops changed, or after
REFRESH_SECONDS when the truck moved, or after MOVE_SECONDS when it moved more than MOVE_KM, so a truck on the road
for 8 hours uses about 100 requests a day (Google: 10,000 free a month).

The answer is kept on the trip (ETA). The customer of the next stop gets one "almost there" LINE when the truck is
NEAR_MINUTES away.
"""
import json
import math
import os
import re
import urllib.error
import urllib.request
from datetime import timedelta

from .base import col, NO_ID
from ..timeutil import now_utc, to_local

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
FIELDS = "routes.legs.distanceMeters,routes.legs.duration,routes.legs.endLocation,routes.polyline.encodedPolyline"
REFRESH_SECONDS = 300
MOVE_SECONDS = 60
MOVE_KM = 1.0
AVG_KMH = 40.0
NEAR_MINUTES = 10
TIMEOUT = 8
_POINT = re.compile(r"(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})")


class RouteError(Exception):
    pass


def routes_key():
    return (os.environ.get("AOI_GOOGLE_ROUTES_KEY") or "").strip()


def stop_minutes():
    try:
        return max(0, min(120, int(os.environ.get("AOI_TMS_STOP_MIN") or 10)))
    except ValueError:
        return 10


def parse_point(text):
    """A point written in an address: "16.4419, 102.8360" or a Google Maps link (…@16.44,102.83… / ?q=16.44,102.83)."""
    m = _POINT.search(text or "")
    if not m:
        return None
    lat, lng = float(m.group(1)), float(m.group(2))
    return [lat, lng] if -90 <= lat <= 90 and -180 <= lng <= 180 else None


def stop_point(s):
    p = parse_point(s.get("ADDRESS"))
    if p:
        return p
    if s.get("GEO_LAT") is not None:
        return [s["GEO_LAT"], s["GEO_LNG"]]
    return None


def _km(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def bearing(a, b):
    """Degrees from north, a -> b."""
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    x = math.sin(dl) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dl)
    return round((math.degrees(math.atan2(x, y)) + 360) % 360)


def decode_polyline(text):
    """Google's encoded polyline -> [[lat, lng], ...]."""
    pts, i, lat, lng = [], 0, 0, 0
    while i < len(text or ""):
        vals = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(text[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(result >> 1) if result & 1 else result >> 1)
        lat += vals[0]
        lng += vals[1]
        pts.append([round(lat / 1e5, 5), round(lng / 1e5, 5)])
    return pts


def _aware(t):
    from datetime import timezone
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def _waypoint(s):
    p = parse_point(s.get("ADDRESS"))
    if p:
        return {"location": {"latLng": {"latitude": p[0], "longitude": p[1]}}}
    address = (s.get("ADDRESS") or "").strip()
    # update 217: a short name ("บ้านม่วงโป้") is looked for in the mill's province first (AOI_TMS_AREA, default ขอนแก่น);
    # write the province in the address for a stop in another province
    area = (os.environ.get("AOI_TMS_AREA") or "ขอนแก่น").strip()
    if area and not any(w in address for w in (area, "จ.", "จังหวัด", "ไทย")) and "thailand" not in address.lower() \
            and not re.search(r"\b\d{5}\b", address):
        address += " " + area
    return {"address": address if "ไทย" in address or "thailand" in address.lower() else address + " ประเทศไทย"}


def _google(origin, stops, key):
    body = {"origin": {"location": {"latLng": {"latitude": origin[0], "longitude": origin[1]}}},
            "destination": _waypoint(stops[-1]), "intermediates": [_waypoint(s) for s in stops[:-1]],
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "languageCode": "th", "regionCode": "TH",
            "units": "METRIC"}
    req = urllib.request.Request(ROUTES_URL, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "X-Goog-Api-Key": key,
                                          "X-Goog-FieldMask": FIELDS})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - fixed https URL
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:                    # update 215: keep Google's reason to show on the trip page
        try:
            msg = (json.loads(e.read().decode("utf-8")).get("error") or {}).get("message") or ""
        except Exception:                                  # noqa: BLE001
            msg = ""
        raise RouteError(("HTTP %s %s" % (e.code, msg[:160])).strip())
    except (urllib.error.URLError, OSError) as e:
        raise RouteError("no connection to Google (%s)" % str(getattr(e, "reason", e))[:80])
    route = (data.get("routes") or [None])[0]
    if not route:
        raise RouteError("NO_ROUTE: Google could not find a road to the stop addresses")
    if len(route.get("legs") or []) != len(stops):
        raise RouteError("NO_ROUTE")
    legs = []
    for s, leg in zip(stops, route["legs"]):
        end = ((leg.get("endLocation") or {}).get("latLng") or {})
        secs = int(str(leg.get("duration") or "0s").rstrip("s") or 0)
        legs.append({"SEQ": s["SEQ"], "KM": round((leg.get("distanceMeters") or 0) / 1000.0, 1), "MIN": max(1, round(secs / 60.0)),
                     "LAT": end.get("latitude"), "LNG": end.get("longitude")})
    return {"BY": "google", "LEGS": legs, "POLY": decode_polyline((route.get("polyline") or {}).get("encodedPolyline"))}


def _straight(origin, stops):
    legs, here = [], origin
    for s in stops:
        p = stop_point(s)
        if not p:
            continue                                    # update 217: no point: skipped, the next stop counts from here
        km = _km(here, p) * 1.3                         # roads are longer than the straight line
        legs.append({"SEQ": s["SEQ"], "KM": round(km, 1), "MIN": max(1, round(km / AVG_KMH * 60)), "LAT": p[0], "LNG": p[1]})
        here = p
    return {"BY": "line", "LEGS": legs, "POLY": []} if legs else None


def pending(t):
    from .tms import STOP_DONE
    return [s for s in sorted(t.get("STOPS") or [], key=lambda x: x["SEQ"]) if s.get("STOP_STATUS") != STOP_DONE]


def update(t, origin, force=False):
    """Recompute the trip's estimate when it is due. Returns the kept ETA (or None)."""
    from .tms import TRIP, RUNNING, PLANNED
    if t.get("TRIP_STATUS") not in (RUNNING, PLANNED) or not origin:
        return t.get("ETA")
    stops = pending(t)
    old = t.get("ETA") or {}
    seqs = [s["SEQ"] for s in stops]
    if not stops:
        if old:
            col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": {"ETA": None}})
        return None
    now = now_utc()
    if not force and old.get("SEQS") == seqs and old.get("AT"):
        age = (now - _aware(old["AT"])).total_seconds()
        moved = _km(origin, [old["LAT"], old["LNG"]])
        # update 216: every 5 min even when the truck stands still (arrival times move on), sooner when it moved
        # far, and after 1 min when the last answer had no road (a key just added, Google refused)
        empty = not old.get("LEGS") or (old.get("BY") != "google" and bool(routes_key()))
        if not (age >= REFRESH_SECONDS or (age >= MOVE_SECONDS and (moved >= MOVE_KM or empty))):
            return old
    res, err = None, None
    key = routes_key()
    if key:
        try:
            res = _google(origin, stops, key)
        except RouteError as e:                            # no internet / key / quota: straight line
            err = str(e)
        except Exception as e:                             # noqa: BLE001
            err = str(e)[:120]
    if res is None:
        res = _straight(origin, stops)
    if res is None:
        eta = {"AT": now, "LAT": origin[0], "LNG": origin[1], "SEQS": seqs, "BY": "none", "LEGS": [], "POLY": []}
    else:
        eta = dict(res, AT=now, LAT=origin[0], LNG=origin[1], SEQS=seqs)
    eta["ERR"] = err
    values = {"ETA": eta}
    _geo(t, eta["LEGS"], values)
    col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": values})
    t.update(values)
    _near(t, eta)
    return eta


def _geo(t, legs, values):
    """The points Google found are kept on the stops (map pins), unless the address carries its own point."""
    changed, all_stops = False, t["STOPS"]
    for leg in legs:
        for s in all_stops:
            if s["SEQ"] == leg["SEQ"] and leg.get("LAT") is not None and not parse_point(s.get("ADDRESS")) \
                    and (s.get("GEO_LAT"), s.get("GEO_LNG")) != (leg["LAT"], leg["LNG"]):
                s["GEO_LAT"], s["GEO_LNG"], changed = leg["LAT"], leg["LNG"], True
    if changed:
        values["STOPS"] = all_stops


# ---------- update 214: the whole trip like Google Maps directions: start -> stop 1 -> ... -> last stop ----------
def origin(t, veh=None):
    """Where the trip starts: the mill point of the truck (GPS settings), else where the trip started, else the truck now."""
    from .tms import POS, VEH
    if veh is None and t.get("VEH_ID"):
        veh = col(VEH).find_one({"VEH_ID": t["VEH_ID"]}, NO_ID)
    if veh and veh.get("HOME_LAT") is not None:
        return [veh["HOME_LAT"], veh["HOME_LNG"]], "home"
    rows = sorted(col(POS).find({"TRIP_ID": t["TRIP_ID"]}, NO_ID), key=lambda p: _aware(p["POS_TIME"]))
    if rows:
        return [rows[0]["LAT"], rows[0]["LNG"]], "start"
    if veh and veh.get("GPS_ID") and veh.get("GPS_LAT") is not None:
        return [veh["GPS_LAT"], veh["GPS_LNG"]], "truck"
    if t.get("LAST_LAT") is not None:
        return [t["LAST_LAT"], t["LAST_LNG"]], "truck"
    return None, None


def plan(t, veh=None):
    """The planned road of the whole trip, asked once (again only when the stops or the start point change)."""
    from .tms import TRIP
    start, kind = origin(t, veh)
    stops = sorted(t.get("STOPS") or [], key=lambda x: x["SEQ"])
    if not start or not stops:
        return t.get("PLAN")
    seqs = [s["SEQ"] for s in stops]
    old = t.get("PLAN") or {}
    if old.get("SEQS") == seqs and old.get("LAT") is not None and _km(start, [old["LAT"], old["LNG"]]) < 0.3 \
            and (old.get("BY") == "google" or not routes_key()):
        return old
    if old.get("SEQS") == seqs and old.get("ERR") and old.get("AT") and (now_utc() - _aware(old["AT"])).total_seconds() < 120:
        return old                                         # Google refused just now: not asked again at every refresh
    if old.get("SEQS") == seqs and kind == "truck" and old.get("KIND") == "truck" and old.get("AT") \
            and (now_utc() - _aware(old["AT"])).total_seconds() < 600:
        return old                                         # a truck not started yet moves: asked at most every 10 min
    res, err = None, None
    if routes_key():
        try:
            res = _google(start, stops, routes_key())
        except Exception as e:                             # noqa: BLE001
            err = str(e)[:200]
    if res is None:
        res = _straight(start, stops)
        if res:
            res["POLY"] = [start] + [[l["LAT"], l["LNG"]] for l in res["LEGS"]]
    p = dict(res or {"BY": "none", "LEGS": [], "POLY": []}, AT=now_utc(), LAT=start[0], LNG=start[1], KIND=kind, SEQS=seqs, ERR=err)
    values = {"PLAN": p}
    _geo(t, p["LEGS"], values)
    col(TRIP).update_one({"TRIP_ID": t["TRIP_ID"]}, {"$set": values})
    t.update(values)
    return p


def plan_view(t):
    """Start, stops (number, name, done, last) and the planned road with its total distance and drive time."""
    p = t.get("PLAN") or {}
    stops = sorted(t.get("STOPS") or [], key=lambda x: x["SEQ"])
    places = []
    for i, s in enumerate(stops):
        pt = stop_point(s)
        if pt:
            places.append({"lat": pt[0], "lng": pt[1], "seq": s["SEQ"], "name": s.get("CUST_NAME") or s.get("ADDRESS") or "",
                           "done": s.get("STOP_STATUS") == "D", "last": i == len(stops) - 1})
    legs = p.get("LEGS") or []
    return {"by": p.get("BY") or "none", "poly": p.get("POLY") or [], "places": places,
            "start": [p["LAT"], p["LNG"]] if p.get("LAT") is not None else None, "start_kind": p.get("KIND"),
            "km": round(sum(l["KM"] for l in legs), 1) if legs else None, "min": sum(l["MIN"] for l in legs) if legs else None,
            "complete": len(legs) == len(stops), "err": p.get("ERR"), "has_key": bool(routes_key())}


def _near(t, eta):
    """One "almost there" LINE to the next stop's customer."""
    from .tms import RUNNING, _line_stop
    if t.get("TRIP_STATUS") != RUNNING or not eta.get("LEGS"):
        return
    leg = eta["LEGS"][0]
    s = next((x for x in t["STOPS"] if x["SEQ"] == leg["SEQ"]), None)
    if s and s.get("CUST_CODE") and not s.get("LINE_NEAR") and leg["MIN"] <= NEAR_MINUTES:
        _line_stop(t, s["SEQ"], "near", minutes=leg["MIN"], arrive=arrivals(eta)[0]["arrive"])


def arrivals(eta):
    """[{seq, km, min, arrive "HH:MM"}] counted from when the estimate was made, with AOI_TMS_STOP_MIN at each stop."""
    out, at, wait = [], _aware((eta or {}).get("AT")), timedelta(minutes=stop_minutes())
    if not at:
        return out
    for i, leg in enumerate(eta.get("LEGS") or []):
        at = at + timedelta(minutes=leg["MIN"]) + (wait if i else timedelta(0))
        out.append({"seq": leg["SEQ"], "km": leg["KM"], "min": leg["MIN"], "arrive": to_local(at).strftime("%H:%M")})
    return out


def view(t):
    """What the pages show: next stops with distance / time / arrival, the planned road line and stop pins."""
    eta = t.get("ETA") or {}
    names = {s["SEQ"]: s.get("CUST_NAME") or s.get("ADDRESS") or "" for s in t.get("STOPS") or []}
    rows = arrivals(eta)
    total_min = 0
    for i, r in enumerate(rows):
        total_min += r["min"] + (stop_minutes() if i else 0)
        r["name"] = names.get(r["seq"], "")
        r["total"] = total_min
    pins = []
    for s in t.get("STOPS") or []:
        p = stop_point(s)
        if p:
            pins.append([p[0], p[1], s["SEQ"], s.get("STOP_STATUS") == "D"])
    return {"by": eta.get("BY") or "none", "rows": rows, "poly": eta.get("POLY") or [], "pins": pins,
            "made": to_local(_aware(eta["AT"])).strftime("%H:%M") if eta.get("AT") else None, "err": eta.get("ERR")}


def heading(t, veh=None):
    """Direction of travel: the GPS box's course, else from the last two phone positions."""
    from .tms import POS
    if veh and veh.get("GPS_ID") and veh.get("GPS_COURSE") is not None:
        return round(veh["GPS_COURSE"]) % 360
    rows = sorted(col(POS).find({"TRIP_ID": t["TRIP_ID"]}, NO_ID), key=lambda p: _aware(p["POS_TIME"]))[-6:]
    for i in range(len(rows) - 1, 0, -1):                  # the last step of at least 15 m
        for j in range(i - 1, -1, -1):
            a, b = [rows[j]["LAT"], rows[j]["LNG"]], [rows[i]["LAT"], rows[i]["LNG"]]
            if _km(a, b) >= 0.015:
                return bearing(a, b)
    return None


def preview(veh, stops):
    """update 217: the route before the trip exists: start (mill point or truck) -> stops; distance / time per stop."""
    fake = {"TRIP_ID": "", "VEH_ID": veh["VEH_ID"], "STOPS": stops}
    start, kind = None, None
    if veh.get("HOME_LAT") is not None:
        start, kind = [veh["HOME_LAT"], veh["HOME_LNG"]], "home"
    elif veh.get("GPS_LAT") is not None:
        start, kind = [veh["GPS_LAT"], veh["GPS_LNG"]], "truck"
    res, err = None, None
    if start and routes_key():
        try:
            res = _google(start, stops, routes_key())
        except Exception as e:                             # noqa: BLE001
            err = str(e)[:200]
    if start and res is None:
        res = _straight(start, stops)
        if res:
            res["POLY"] = [start] + [[l["LAT"], l["LNG"]] for l in res["LEGS"]]
    res = res or {"BY": "none", "LEGS": [], "POLY": []}
    legs = {l["SEQ"]: l for l in res["LEGS"]}
    rows, places, total, wait = [], [], 0, stop_minutes()
    for i, s in enumerate(stops):
        leg = legs.get(s["SEQ"])
        pt = parse_point(s.get("ADDRESS")) or ([leg["LAT"], leg["LNG"]] if leg and leg.get("LAT") is not None else None)
        if leg:
            total += leg["MIN"] + (wait if i else 0)
        rows.append({"seq": s["SEQ"], "name": s.get("CUST_NAME") or s.get("ADDRESS") or "", "address": s.get("ADDRESS") or "",
                     "km": leg["KM"] if leg else None, "min": leg["MIN"] if leg else None, "after": total if leg else None,
                     "found": bool(pt)})
        if pt:
            places.append({"lat": pt[0], "lng": pt[1], "seq": s["SEQ"], "name": s.get("CUST_NAME") or s.get("ADDRESS") or "",
                           "done": False, "last": i == len(stops) - 1})
    return {"by": res["BY"], "poly": res.get("POLY") or [], "places": places, "start": start, "start_kind": kind,
            "rows": rows, "km": round(sum(l["KM"] for l in res["LEGS"]), 1) if res["LEGS"] else None,
            "min": sum(l["MIN"] for l in res["LEGS"]) if res["LEGS"] else None, "err": err,
            "has_key": bool(routes_key()), "wait": wait, "complete": len(res["LEGS"]) == len(stops)}


def optimize(veh, stops):
    """update 218: Google's shortest order of the stops, for a truck that comes back to the mill (start -> stops -> start).
    Returns the stops' positions in the new order, or None."""
    start = [veh["HOME_LAT"], veh["HOME_LNG"]] if veh.get("HOME_LAT") is not None else (
        [veh["GPS_LAT"], veh["GPS_LNG"]] if veh.get("GPS_LAT") is not None else None)
    key = routes_key()
    if not start or not key or len(stops) < 2:
        return None
    here = {"location": {"latLng": {"latitude": start[0], "longitude": start[1]}}}
    body = {"origin": here, "destination": here, "intermediates": [_waypoint(s) for s in stops], "optimizeWaypointOrder": True,
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "languageCode": "th", "regionCode": "TH"}
    req = urllib.request.Request(ROUTES_URL, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "X-Goog-Api-Key": key,
                                          "X-Goog-FieldMask": "routes.optimizedIntermediateWaypointIndex"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310
            data = json.loads(r.read().decode("utf-8"))
    except Exception:                                      # noqa: BLE001
        return None
    order = ((data.get("routes") or [{}])[0]).get("optimizedIntermediateWaypointIndex")
    if not order or sorted(order) != list(range(len(stops))):
        return None
    return order
