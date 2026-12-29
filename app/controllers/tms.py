"""Update 193: TMS - delivery trips (office, menu SV_TMS) and the driver's page (secret link, no sign-in)."""
from flask import Blueprint, abort, jsonify, make_response, redirect, render_template, request, url_for

from ..models import tms
from ..models.base import ValidationError
from ..security import can, current_user, operating_branch, require
from .common import flash_error, flash_ok

bp = Blueprint("tms", __name__, url_prefix="/tms")
drv = Blueprint("tms_drv", __name__, url_prefix="/drv")          # the driver: key in the link, no CSRF (like line_api)
gps_api = Blueprint("gps_api", __name__, url_prefix="/api/v1/gps")  # update 197: Traccar forwards here (key header, no CSRF)
MENU = "SV_TMS"
# Leaflet (map) from unpkg, OpenStreetMap tiles: only the map pages allow them
MAP_CSP = ("default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; frame-ancestors 'self'; form-action 'self'; "
           "script-src 'self' https://unpkg.com; style-src 'self' https://unpkg.com https://fonts.googleapis.com; "
           "font-src 'self' https://fonts.gstatic.com; connect-src 'self'")


def _user():
    return current_user()["USER_ID"]


# update 208: Google's recommended policy for the Maps JavaScript API (map pages only)
GMAPS_CSP = ("default-src 'self'; script-src 'self' https://maps.googleapis.com https://*.gstatic.com 'unsafe-eval' blob:; "
             "img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com https://*.google.com https://*.googleusercontent.com; "
             "connect-src 'self' https://*.googleapis.com https://*.google.com https://*.gstatic.com data: blob:; "
             "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
             "frame-src https://*.google.com; worker-src blob:; frame-ancestors 'self'; form-action 'self'")


def _map_page(html):
    import os
    resp = make_response(html)
    resp.headers["Content-Security-Policy"] = GMAPS_CSP if (os.environ.get("AOI_GOOGLE_MAPS_KEY") or "").strip() else MAP_CSP
    # update 196: OpenStreetMap refuses tiles without a Referer (403 "Access blocked"); the map pages send the
    # site address only (not the page path)
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def _own(trip_id):
    t = tms.trip(trip_id)
    if not t or t["BRANCH_ID"] != operating_branch():
        abort(404)
    return t


def driver_url(t):
    return url_for("tms_drv.page", trip_id=t["TRIP_ID"], k=t["DRIVER_KEY"], _external=True)


# ---------- office ----------
@bp.route("", methods=["GET", "POST"])
@require(MENU)
def trips():
    branch = operating_branch()
    if request.method == "POST":                                # trucks
        if not can(MENU, "edit"):
            abort(403)
        try:
            tms.save_vehicle(branch, request.form, _user())
            flash_ok("tmVehSaved")
        except ValidationError as error:
            flash_error(error)
        return redirect(url_for("tms.trips") + "#tm-vehicles")
    return render_template("tms/trips.html", open_trips=tms.trips(branch, (tms.PLANNED, tms.RUNNING)),
                           done_trips=tms.trips(branch, (tms.DONE, tms.CANCELLED), 20), vehicles=tms.vehicles(branch),
                           veh_types=tms.VEH_TYPES, waiting=len(tms.candidates(branch)),
                           can_create=can(MENU, "create"), can_edit=can(MENU, "edit"))


@bp.route("/new", methods=["GET", "POST"])
@require(MENU, "create")
def trip_new():
    from ..models import hr
    branch = operating_branch()
    if request.method == "POST":
        try:
            t = tms.create_trip(branch, request.form, _user())
        except ValidationError as error:
            flash_error(error)
        else:
            flash_ok("tmTripSaved", id=t["TRIP_ID"])
            return redirect(url_for("tms.trip_view", trip_id=t["TRIP_ID"]))
    drivers = hr.employees(branch)
    return _map_page(render_template("tms/trip_new.html", vehicles=tms.vehicles(branch, True), drivers=drivers,
                                     candidates=tms.candidates(branch), values=request.form))


@bp.route("/new/preview", methods=["POST"])
@require(MENU, "create")
def trip_preview():
    """update 217: check the route before creating the trip."""
    try:
        return jsonify(dict(tms.preview_trip(operating_branch(), request.form), ok=True))
    except ValidationError as error:
        from ..i18n import t as tr_
        return jsonify({"ok": False, "error": tr_(error.key, **error.params)})


@bp.route("/<trip_id>")
@require(MENU)
def trip_view(trip_id):
    t = _own(trip_id)
    return _map_page(render_template("tms/trip.html", tr=t, driver_link=driver_url(t), track=tms.trip_info(t),
                                     can_edit=can(MENU, "edit")))


@bp.route("/<trip_id>/cancel", methods=["POST"])
@require(MENU, "delete")
def trip_cancel(trip_id):
    _own(trip_id)
    try:
        tms.cancel_trip(operating_branch(), trip_id, _user())
        flash_ok("tmTripCancelled")
    except ValidationError as error:
        flash_error(error)
    return redirect(url_for("tms.trip_view", trip_id=trip_id))


@bp.route("/<trip_id>/driver-line", methods=["POST"])
@require(MENU)
def trip_driver_line(trip_id):
    """The driver's link to the driver's LINE (when the driver is an employee who linked LINE)."""
    from ..i18n import t_in
    from ..models import hr, notify
    t = _own(trip_id)
    emp = hr.employee(t.get("DRIVER_EMP_ID") or "") or {}
    user_id = (emp.get("LINE_USER_ID") or "").strip()
    if not notify.configured():
        flash_error(ValidationError("lnNotConfigured"))
    elif not notify.USER_ID.match(user_id):
        flash_error(ValidationError("tmDriverNoLine"))
    else:
        base = notify.public_base(request.form.get("PUBLIC_BASE"))
        link = (base + url_for("tms_drv.page", trip_id=trip_id, k=t["DRIVER_KEY"])) if base else driver_url(t)
        text = t_in("th", "tmDriverLineText").format(id=trip_id, plate=t.get("PLATE") or "", n=len(t["STOPS"]), url=link)
        problem = notify._push(user_id, text)
        if problem is None:
            flash_ok("tmDriverLineSent")
        else:
            flash_error(ValidationError(notify.reason_key(problem)))
    return redirect(url_for("tms.trip_view", trip_id=trip_id))


@bp.route("/<trip_id>/route.json")
@require(MENU)
def trip_route(trip_id):
    t = _own(trip_id)
    k = tms.trip_info(t)
    return jsonify({"route": k["route"], "last": k["last"], "km": k["km"], "course": k["course"], "eta": k["eta"], "plan": k["plan"],
                    "status": t["TRIP_STATUS"]})


@bp.route("/<trip_id>/stop/<int:seq>.jpg")
@require(MENU)
def trip_stop_photo(trip_id, seq):
    _own(trip_id)
    data = tms.stop_photo(trip_id, seq)
    if not data:
        abort(404)
    resp = make_response(data)
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/live")
@require(MENU)
def live():
    return _map_page(render_template("tms/live.html", trucks=tms.live(operating_branch())))


@bp.route("/live.json")
@require(MENU)
def live_json():
    return jsonify({"trucks": tms.live(operating_branch())})


# ---------- the driver ----------
def _trip_or_404(trip_id):
    t = tms.by_key(trip_id, request.args.get("k") or request.form.get("k"))
    if not t:
        abort(404)
    return t


@drv.route("/<trip_id>")
def page(trip_id):
    t = _trip_or_404(trip_id)
    veh = tms.vehicle(t.get("VEH_ID") or "") or {}
    from ..models import eta
    eta_rows = {r["seq"]: r for r in eta.view(t)["rows"]} if t["TRIP_STATUS"] in (tms.PLANNED, tms.RUNNING) else {}
    resp = make_response(render_template("tms/driver.html", tr=t, key=t["DRIVER_KEY"], truck_gps=bool(veh.get("GPS_ID")), eta_rows=eta_rows))
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@drv.route("/<trip_id>/start", methods=["POST"])
def start(trip_id):
    t = _trip_or_404(trip_id)
    tms.start_trip(t, request.form.get("PUBLIC_BASE"))
    return redirect(url_for("tms_drv.page", trip_id=trip_id, k=t["DRIVER_KEY"]))


@drv.route("/<trip_id>/pos", methods=["POST"])
def position(trip_id):
    t = tms.by_key(trip_id, request.args.get("k") or (request.get_json(silent=True) or {}).get("k"))
    if not t:
        abort(404)
    try:
        kept = tms.add_position(t, request.get_json(silent=True) or request.form)
    except ValidationError:
        return jsonify({"ok": False}), 422
    return jsonify({"ok": True, "kept": kept, "status": t["TRIP_STATUS"]})


@drv.route("/<trip_id>/stop/<int:seq>", methods=["POST"])
def stop(trip_id, seq):
    t = _trip_or_404(trip_id)
    photo = request.files.get("PHOTO")
    data = photo.read(tms.PHOTO_MAX + 1) if photo and photo.filename else None
    try:
        tms.stop_done(t, seq, request.form, data, request.form.get("PUBLIC_BASE"))
    except ValidationError:
        pass
    return redirect(url_for("tms_drv.page", trip_id=trip_id, k=t["DRIVER_KEY"]))


@drv.route("/<trip_id>/end", methods=["POST"])
def end(trip_id):
    t = _trip_or_404(trip_id)
    tms.end_trip(t)
    return redirect(url_for("tms_drv.page", trip_id=trip_id, k=t["DRIVER_KEY"]))


# ---------- update 197: GPS boxes (Traccar) ----------
@gps_api.route("/position", methods=["POST"])
def gps_position():
    from ..models import gps
    if not gps.key_ok(request.headers.get("X-AOI-GPS-Key")):
        abort(403)
    gps.ingest_position(request.get_json(silent=True) or {})
    return jsonify({"ok": True})


@gps_api.route("/event", methods=["POST"])
def gps_event():
    from ..models import gps
    if not gps.key_ok(request.headers.get("X-AOI-GPS-Key")):
        abort(403)
    gps.ingest_event(request.get_json(silent=True) or {})
    return jsonify({"ok": True})


@bp.route("/vehicle/<veh_id>", methods=["GET", "POST"])
@require(MENU)
def vehicle_view(veh_id):
    from ..models import gps
    from ..timeutil import today_local
    from datetime import date
    v = tms.vehicle(veh_id)
    if not v or v["BRANCH_ID"] != operating_branch():
        abort(404)
    if request.method == "POST":
        if not can(MENU, "edit"):
            abort(403)
        try:
            gps.save_settings(operating_branch(), veh_id, request.form)
            flash_ok("tmVehSaved")
        except ValidationError as error:
            flash_error(error)
        return redirect(url_for("tms.vehicle_view", veh_id=veh_id))
    try:
        day = date.fromisoformat(request.args.get("day") or "")
    except ValueError:
        day = today_local()
    me = current_user()
    return _map_page(render_template("tms/vehicle.html", v=v, day=day.isoformat(), route=gps.day_route(veh_id, day),
                                     alerts=gps.alerts(operating_branch(), veh_id), can_edit=can(MENU, "edit"),
                                     gps_ready=bool(gps.key()), my_line=bool(me.get("LINE_USER_ID")),
                                     my_line_qr=gps.link_user_line(me["USER_ID"]) if not me.get("LINE_USER_ID") else None))


@bp.route("/vehicle/<veh_id>/route.json")
@require(MENU)
def vehicle_route(veh_id):
    from ..models import gps
    from ..timeutil import today_local
    v = tms.vehicle(veh_id)
    if not v or v["BRANCH_ID"] != operating_branch():
        abort(404)
    return jsonify({"route": gps.day_route(veh_id, today_local()),
                    "last": [v.get("GPS_LAT"), v.get("GPS_LNG")] if v.get("GPS_LAT") is not None else None, "status": "R"})
