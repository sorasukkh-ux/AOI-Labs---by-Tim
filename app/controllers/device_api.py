"""Device API: how machines and smart meters talk to the system (JSON over HTTPS).

Every call sends the device key in the header  X-Device-Key: <key>  (issued on Hardware Control or Electricity;
it is shown once). No browser session or CSRF token is used here.

    POST /api/v1/machines/<MACHINE_ID>/status      {"status": "R|I|F|M|O", "note": "..."}   report the status
    GET  /api/v1/machines/<MACHINE_ID>/commands                                           work to do:
         [{"id", "command": START|STOP|RESET|SPEED, "value": Hz (SPEED, START) or null, "requested"}]
    POST /api/v1/machines/<MACHINE_ID>/telemetry   {"running": true, "set_hz": 45, "out_hz": 44.8, "amp": 21.3,
                                                    "volt": 372, "rpm": 1300, "fault": ""}            inverter live values
    POST /api/v1/commands/<CMD_ID>/ack              {"ok": true, "result": "..."}         command carried out
    POST /api/v1/meters/<METER_ID>/readings         {"kwh": 12345.6, "time": "2026-10-12T09:00:00+07:00"}

    POST /api/v1/graders/<GRADER_ID>/results        rice quality result of the camera grader (update 126, models/grade.py)
    GET  /api/v1/graders/<GRADER_ID>/orders         the open buying orders, to pick one on the grader
    GET  /api/v1/graders/<GRADER_ID>/command        update 144: {"scan": true, "order", "sample"} once after สแกน was pressed
    POST /api/v1/graders/<GRADER_ID>/scan-state     {"state": "error", "message": "..."} the scan could not be done
    POST /api/v1/charlines/<LINE_ID>/state          husk furnace + charcoal line: its state in, what may run out (update 131, models/charline.py)

See scripts/grader_sim.py (a pretend grader), scripts/aoi_gateway.py (inverter by Modbus; --simulate starts the virtual inverter scripts/vfd_sim.py) and
scripts/device_sim.py (simple start/stop machine) for working examples.
"""
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from ..i18n import t
from ..models.automation import SOURCE_DEVICE, Machine, MachineCommand, Meter
from ..models.base import ValidationError

bp = Blueprint("device_api", __name__, url_prefix="/api/v1")


def _key():
    return request.headers.get("X-Device-Key", "")


def _error(error, status=422):
    return jsonify({"ok": False, "error": error.key, "message": t(error.key, **error.params)}), status


def _denied():
    return jsonify({"ok": False, "error": "unauthorized"}), 401


@bp.route("/machines/<machine_id>/status", methods=["POST"])
def machine_status(machine_id):
    machine = Machine.by_key(machine_id, _key())
    if not machine:
        return _denied()
    body = request.get_json(silent=True) or {}
    try:
        updated = Machine.set_status(machine, str(body.get("status", "")).upper(), SOURCE_DEVICE, "device:" + machine["MACHINE_ID"],
                                     note=body.get("note"))
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True, "status": updated["MACHINE_STATUS"]})


@bp.route("/machines/<machine_id>/commands", methods=["GET"])
def machine_commands(machine_id):
    machine = Machine.by_key(machine_id, _key())
    if not machine:
        return _denied()
    Machine.seen(machine)
    return jsonify({"ok": True, "commands": [{"id": c["CMD_ID"], "command": c["CMD"], "value": c.get("CMD_VALUE"),
                                              "requested": c["REQ_DATE"].isoformat()} for c in MachineCommand.take_pending(machine)]})


@bp.route("/machines/<machine_id>/telemetry", methods=["POST"])
def machine_telemetry(machine_id):
    machine = Machine.by_key(machine_id, _key())
    if not machine:
        return _denied()
    try:
        updated = Machine.telemetry(machine, request.get_json(silent=True) or {})
    except ValidationError as error:
        return _error(error)
    low, high = Machine.speed_range(updated)
    return jsonify({"ok": True, "status": updated["MACHINE_STATUS"], "min_hz": low, "max_hz": high})


@bp.route("/commands/<cmd_id>/ack", methods=["POST"])
def command_ack(cmd_id):
    body = request.get_json(silent=True) or {}
    cmd = MachineCommand.get(cmd_id)
    machine = Machine.by_key(cmd["MACHINE_ID"], _key()) if cmd else None
    if not machine:
        return _denied()
    try:
        cmd = MachineCommand.acknowledge(machine, cmd_id.upper(), bool(body.get("ok")), body.get("result"))
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True, "status": cmd["CMD_STATUS"]})


@bp.route("/meters/<meter_id>/readings", methods=["POST"])
def meter_reading(meter_id):
    meter = Meter.by_key(meter_id, _key())
    if not meter:
        return _denied()
    body = request.get_json(silent=True) or {}
    when = None
    if body.get("time"):
        try:
            when = datetime.fromisoformat(str(body["time"]))
        except ValueError:
            return jsonify({"ok": False, "error": "time"}), 422
        when = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    try:
        reading = Meter.add_reading(meter, body.get("kwh"), when, SOURCE_DEVICE, "device:" + meter["METER_ID"])
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True, "id": reading["READ_ID"], "used_kwh": reading["USED_KWH"]})


# ---------- update 126: rice quality grader (Raspberry Pi + camera) ----------
@bp.route("/graders/<grader_id>/results", methods=["POST"])
def grader_result(grader_id):
    from ..models import grade
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    try:
        doc = grade.save_result(dev, request.get_json(silent=True))
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True, "id": doc["GRADE_ID"], "order": doc["ORD_ID"]})


@bp.route("/graders/<grader_id>/golden", methods=["GET"])
def grader_golden(grader_id):
    """Update 135: the grader's exam set (samples graded by hand, marked golden) - re-graded by aoi_grader.py --exam."""
    from ..models import grade, evaluate
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    return jsonify({"ok": True, "golden": evaluate.golden(dev["GRADER_ID"])})


@bp.route("/graders/<grader_id>/exam", methods=["POST"])
def grader_exam(grader_id):
    from ..models import grade, evaluate
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    try:
        doc = evaluate.save_grader_exam(dev, request.get_json(silent=True))
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True, "exam": doc["EXAM_ID"], "n": doc["N"], "scores": doc["SCORES"]})


@bp.route("/graders/<grader_id>/command", methods=["GET"])
def grader_command(grader_id):
    """Update 144: the grader service asks every 1-2 s whether สแกน was pressed in AOI."""
    from ..models import grade
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    grade.seen(dev)
    return jsonify(dict({"ok": True}, **grade.take_scan(dev)))


@bp.route("/graders/<grader_id>/scan-state", methods=["POST"])
def grader_scan_state(grader_id):
    from ..models import grade
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    try:
        grade.report_scan(dev, request.get_json(silent=True))
    except ValidationError as error:
        return _error(error)
    return jsonify({"ok": True})


@bp.route("/graders/<grader_id>/orders", methods=["GET"])
def grader_orders(grader_id):
    from ..models import grade
    dev = grade.by_key(grader_id, _key())
    if not dev:
        return _denied()
    grade.seen(dev)
    return jsonify({"ok": True, "orders": grade.open_orders(dev["BRANCH_ID"]), "target": grade.target_of(dev),
                    "target_since": dev["TARGET_DATE"].isoformat() if grade.target_of(dev) else None})


# ---------- update 131: husk furnace and charcoal briquette line (one controller per line) ----------
@bp.route("/charlines/<line_id>/state", methods=["POST"])
def charline_state(line_id):
    from ..models import charline
    line = charline.by_key(line_id, _key())
    if not line:
        return _denied()
    try:
        return jsonify(charline.report(line, request.get_json(silent=True)))
    except ValidationError as error:
        return _error(error)
