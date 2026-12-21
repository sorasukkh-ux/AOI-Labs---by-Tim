"""Update 173: read a photo of a note on the NUC itself, with no internet.

Typhoon OCR (SCB 10X, Apache-2.0; a small vision-language model trained for Thai and English documents, handwritten
notes included) runs in Ollama on this server. `bash start.sh install-service` installs Ollama and downloads the model
once; after that, photos are read offline. The text then goes through the same rules as voice (models/voice.py).

Settings in .env:
  AOI_PHOTO_LOCAL=0                      do not install / use it (photos then need the AI key and internet)
  AOI_OCR_MODEL=scb10x/typhoon-ocr1.5-3b Ollama model name
  AOI_OLLAMA_URL=http://127.0.0.1:11434  where Ollama answers
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "scb10x/typhoon-ocr1.5-3b"
TIMEOUT = 150                         # seconds: a photo takes from a few seconds to about a minute on the NUC's CPU
PROMPT = ("Extract all text from the image.\n\nInstructions:\n- Only return the clean Markdown.\n"
          "- Keep the text exactly as written, in Thai or English, including numbers and units.\n"
          "- Do not add any explanation.")

_cache = {"at": 0.0, "ok": False}


def enabled():
    from .stt import offline_on                      # update 181: off unless AOI_OFFLINE_READERS=1
    return offline_on() and os.environ.get("AOI_PHOTO_LOCAL", "1").strip().lower() not in ("0", "false", "no", "off")


def model_name():
    return os.environ.get("AOI_OCR_MODEL", "").strip() or DEFAULT_MODEL


def base_url():
    return (os.environ.get("AOI_OLLAMA_URL", "").strip() or "http://127.0.0.1:11434").rstrip("/")


def available():
    """True when Ollama answers here and has the model (checked at most once a minute)."""
    if not enabled():
        return False
    now = time.time()
    if now - _cache["at"] < 60:
        return _cache["ok"]
    ok = False
    try:
        with urllib.request.urlopen(base_url() + "/api/tags", timeout=1.5) as resp:
            tags = json.loads(resp.read().decode("utf-8"))
        want = model_name()
        names = [m.get("name", "") for m in tags.get("models", [])]
        ok = any(n == want or n.split(":")[0] == want.split(":")[0] for n in names)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        ok = False
    _cache.update(at=now, ok=ok)
    return ok


def _plain(markdown):
    """The model answers in Markdown: drop the marks, keep the words and numbers on one line."""
    text = re.sub(r"<[^>]+>", " ", markdown or "")              # html table tags, <figure>, <page_number>
    text = re.sub(r"[#*_`|>]+", " ", text)
    text = re.sub(r"[☐☑]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


MAX_SIDE = int(os.environ.get("AOI_OCR_MAX_SIDE", "960") or 960)
KEEP_ALIVE = "60m"                    # keep the model in memory between photos (loading it takes many seconds)


def shrink(data):
    """update 174: the picture size decides the work: a 1600 px photo is ~2,500 picture tokens and took minutes on the
    NUC's CPU; at 960 px it is ~1,000 and a note is still readable. Returns JPEG bytes."""
    import io
    try:
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        scale = min(1.0, MAX_SIDE / float(max(img.size)))
        if scale < 1.0:
            img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:                                          # not readable here: let Ollama try the original
        return data


def warm_up():
    """Loads the model into memory in the background (AOI start), so the first photo does not wait for loading."""
    import threading

    def work():
        try:
            if available():
                req = urllib.request.Request(base_url() + "/api/generate", method="POST", headers={"content-type": "application/json"},
                                             data=json.dumps({"model": model_name(), "keep_alive": KEEP_ALIVE}).encode("utf-8"))
                urllib.request.urlopen(req, timeout=180).read()
        except Exception:
            pass
    if enabled():
        threading.Thread(target=work, daemon=True).start()


def read(data):
    """Photo bytes (JPEG / PNG) -> the text on it. Raises ValueError("phFail") when Ollama cannot read it."""
    import base64
    import logging
    started = time.time()
    data = shrink(data)
    body = {"model": model_name(), "stream": False, "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0.1, "num_predict": 400, "num_ctx": 4096},
            "messages": [{"role": "user", "content": PROMPT, "images": [base64.b64encode(data).decode("ascii")]}]}
    req = urllib.request.Request(base_url() + "/api/chat", data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            reply = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as error:
        import logging
        logging.getLogger("aoi.ocr").warning("Local photo reading failed: %s", error)
        _cache.update(at=0.0)                                  # look again next time
        raise ValueError("phFail")
    logging.getLogger("aoi.ocr").warning("Local photo reading took %.0f s (%d KB picture)", time.time() - started, len(data) // 1024)
    return _plain((reply.get("message") or {}).get("content", ""))
