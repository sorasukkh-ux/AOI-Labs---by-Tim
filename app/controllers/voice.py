"""Update 161: POST /voice/parse - what the operator said -> form fields (models/voice.py). Saves nothing."""
from flask import Blueprint, abort, jsonify, request

from ..i18n import t
from ..models import voice
from ..security import can, current_user

bp = Blueprint("voice", __name__, url_prefix="/voice")
ALLOWED = {"milling": (("SV_SERVICE", "create"),), "customer": (("AD_CUSTOMER", "create"), ("AD_CUSTOMER", "edit"))}


@bp.route("/parse", methods=["POST"])
def parse():
    if not current_user():
        abort(401)
    kind = request.form.get("kind", "milling")
    if kind not in ALLOWED:
        abort(400)
    if not any(can(menu, action) for menu, action in ALLOWED[kind]):
        abort(403)
    text = (request.form.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": t("vcEmpty")}), 422
    result = voice.parse(text, kind)
    result["ok"] = True
    if not result["fields"] and not result.get("customers") and not result.get("name"):
        result["ok"], result["error"] = False, t("vcNothing")
    return jsonify(result)
