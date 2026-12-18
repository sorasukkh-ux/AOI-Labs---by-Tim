"""Update 161: POST /voice/parse - what the operator said -> form fields (models/voice.py). Saves nothing."""
from flask import Blueprint, abort, jsonify, request

from ..i18n import t
from ..models import stt, voice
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


@bp.route("/stt", methods=["POST"])
def speech_to_text():
    """Update 163: the recorded voice -> text (Whisper on this server). The page then sends the text to /voice/parse."""
    if not current_user():
        abort(401)
    kind = request.form.get("kind", "milling")
    if kind not in ALLOWED:
        abort(400)
    if not any(can(menu, action) for menu, action in ALLOWED[kind]):
        abort(403)
    audio = request.files.get("audio")
    data = audio.read(stt.MAX_BYTES + 1) if audio else b""
    try:
        text = stt.transcribe(data, request.form.get("lang", "th"))
    except ValueError as error:
        key = str(error)
        return jsonify({"ok": False, "error": t(key), "fallback": key == "vcSttOff"}), 503 if key == "vcSttOff" else 422
    if not text:
        return jsonify({"ok": False, "error": t("vcNoSpeech")}), 422
    return jsonify({"ok": True, "text": text})


@bp.route("/photo", methods=["POST"])
def photo():
    """Update 172: a photo of a handwritten note -> the form fields (AI vision). Nothing is saved, the photo is not kept."""
    if not current_user():
        abort(401)
    kind = request.form.get("kind", "milling")
    if kind not in ALLOWED:
        abort(400)
    if not any(can(menu, action) for menu, action in ALLOWED[kind]):
        abort(403)
    image = request.files.get("photo")
    data = image.read(voice.PHOTO_MAX + 1) if image else b""
    mime = (image.mimetype if image else "") or "image/jpeg"
    try:
        result = voice.parse_photo(data, mime, kind, current_user()["USER_ID"])
    except ValueError as error:
        key = str(error)
        return jsonify({"ok": False, "error": t(key)}), 503 if key == "phOff" else 422
    result["ok"] = True
    return jsonify(result)
