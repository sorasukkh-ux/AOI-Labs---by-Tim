"""Update 177: ChatGPT (OpenAI) online for the voice and photo forms.

Tim found the readers on the NUC not good enough for Thai. With AOI_OPENAI_API_KEY in .env:
  voice -> OpenAI speech to text (AOI_OPENAI_STT_MODEL, default gpt-4o-transcribe), Thai, with the mill's words as a hint
  photo -> OpenAI vision (AOI_OPENAI_VISION_MODEL, default gpt-4o) reads the handwritten note into the form fields
When the internet is down (or the key is wrong), AOI falls back to the readers on the NUC, so the forms still work.
The recording / photo is sent to OpenAI and is not kept on the server.
"""
import base64
import json
import os
import uuid
import urllib.error
import urllib.request

TIMEOUT = 45


def key():
    return os.environ.get("AOI_OPENAI_API_KEY", "").strip()


def configured():
    return bool(key())


def _url(path):
    return (os.environ.get("AOI_OPENAI_URL", "").strip() or "https://api.openai.com/v1").rstrip("/") + path


def _log(message):
    import logging
    logging.getLogger("aoi.openai").warning(message)


def _post(req):
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:              # 401 wrong key, 429 no credit / too many, ...
        detail = ""
        try:
            detail = error.read().decode("utf-8")[:300]
        except Exception:
            pass
        _log("OpenAI call failed: HTTP %s %s" % (error.code, detail))
        raise ValueError("oaKey" if error.code in (401, 403) else ("oaQuota" if error.code == 429 else "oaFail"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        _log("OpenAI call failed: %s" % error)
        raise ValueError("oaFail")


def transcribe(data, filename="voice.webm", lang="th", prompt=None):
    """Recorded audio -> text (OpenAI speech to text). Raises ValueError(text key)."""
    if not configured():
        raise ValueError("oaFail")
    model = os.environ.get("AOI_OPENAI_STT_MODEL", "").strip() or "gpt-4o-transcribe"
    boundary = "aoi" + uuid.uuid4().hex
    parts = []

    def field(name, value):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, name, value)).encode("utf-8"))

    field("model", model)
    field("language", "en" if lang == "en" else "th")
    field("response_format", "json")
    if prompt:
        field("prompt", prompt)
    ext = (filename.rsplit(".", 1)[-1] or "webm").lower()
    mime = {"m4a": "audio/mp4", "mp4": "audio/mp4", "ogg": "audio/ogg", "wav": "audio/wav"}.get(ext, "audio/webm")
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"voice.%s\"\r\nContent-Type: %s\r\n\r\n"
                  % (boundary, ext, mime)).encode("utf-8") + data + b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
    req = urllib.request.Request(_url("/audio/transcriptions"), data=b"".join(parts), method="POST",
                                 headers={"Authorization": "Bearer " + key(),
                                          "Content-Type": "multipart/form-data; boundary=" + boundary})
    reply = _post(req)
    return (reply.get("text") or "").strip()


def read_note(data, mime, system, user_text):
    """A photo of a note -> the JSON object the system prompt asks for (OpenAI vision). Raises ValueError."""
    if not configured():
        raise ValueError("oaFail")
    model = os.environ.get("AOI_OPENAI_VISION_MODEL", "").strip() or "gpt-4o"
    body = {"model": model, "max_completion_tokens": 700, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": [
                             {"type": "text", "text": user_text},
                             {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii")),
                                                                 "detail": "high"}}]}]}
    req = urllib.request.Request(_url("/chat/completions"), data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + key(), "Content-Type": "application/json"})
    reply = _post(req)
    try:
        answer = reply["choices"][0]["message"]["content"] or ""
        found = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
    except (KeyError, IndexError, ValueError):
        raise ValueError("phFail")
    if not isinstance(found, dict):
        raise ValueError("phFail")
    return found
