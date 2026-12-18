"""Update 179: Google Gemini online for the voice and photo forms - with a free tier to try it.

Tim wanted to try an online reader before paying (OpenAI needs credit first). A Gemini API key from
aistudio.google.com (free tier, rate limited) in .env as AOI_GEMINI_API_KEY:
  voice -> Gemini listens to the recording and writes it down (Thai)
  photo -> Gemini reads the handwritten note into the form fields
AOI_GEMINI_MODEL (default gemini-flash-latest, falls back to gemini-2.5-flash). On the free tier Google may use what is
sent to improve its products: the recording / photo includes customer names and phones. Not kept on the server.
"""
import base64
import json
import os
import urllib.error
import urllib.request

TIMEOUT = 45
FALLBACK_MODEL = "gemini-2.5-flash"


def key():
    return os.environ.get("AOI_GEMINI_API_KEY", "").strip()


def configured():
    return bool(key())


def _model():
    return os.environ.get("AOI_GEMINI_MODEL", "").strip() or "gemini-flash-latest"


def _log(message):
    import logging
    logging.getLogger("aoi.gemini").warning(message)


def _call(parts, system=None, json_out=False, model=None):
    model = model or _model()
    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1024}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_out:
        body["generationConfig"]["responseMimeType"] = "application/json"
    base = (os.environ.get("AOI_GEMINI_URL", "").strip() or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    req = urllib.request.Request("%s/models/%s:generateContent" % (base, model), data=json.dumps(body).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json", "x-goog-api-key": key()})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            reply = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8")[:300]
        except Exception:
            pass
        if error.code == 404 and model != FALLBACK_MODEL:          # the model name is not served: the stable one
            _log("Gemini model %s not found, using %s" % (model, FALLBACK_MODEL))
            return _call(parts, system, json_out, FALLBACK_MODEL)
        _log("Gemini call failed: HTTP %s %s" % (error.code, detail))
        raise ValueError("gmKey" if error.code in (400, 401, 403) and "key" in detail.lower() else
                         ("gmQuota" if error.code == 429 else "gmFail"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        _log("Gemini call failed: %s" % error)
        raise ValueError("gmFail")
    try:
        return "".join(p.get("text", "") for p in reply["candidates"][0]["content"]["parts"]).strip()
    except (KeyError, IndexError, TypeError):
        _log("Gemini gave no text: %s" % str(reply)[:300])
        raise ValueError("gmFail")


def transcribe(data, filename="voice.webm", lang="th", prompt=None):
    """Recorded audio -> text."""
    if not configured():
        raise ValueError("gmFail")
    ext = (filename.rsplit(".", 1)[-1] or "webm").lower()
    mime = {"m4a": "audio/mp4", "mp4": "audio/mp4", "ogg": "audio/ogg", "wav": "audio/wav"}.get(ext, "audio/webm")
    words = (" Words often said: " + prompt) if prompt else ""
    instruction = ("Write down exactly what is said in this recording from a Thai rice mill, in %s, as one line. "
                   "Write numbers as digits. Do not translate, explain or add anything.%s" % ("English" if lang == "en" else "Thai", words))
    return _call([{"text": instruction}, {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}}])


def read_note(data, mime, system, user_text):
    """A photo of a note -> the JSON object the system prompt asks for."""
    if not configured():
        raise ValueError("gmFail")
    answer = _call([{"text": user_text}, {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}}],
                   system=system, json_out=True)
    try:
        found = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
    except ValueError:
        raise ValueError("phFail")
    if not isinstance(found, dict):
        raise ValueError("phFail")
    return found
