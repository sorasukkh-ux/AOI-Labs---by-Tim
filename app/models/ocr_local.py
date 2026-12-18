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
TIMEOUT = 240                         # seconds: a photo takes from a few seconds to about a minute on the NUC's CPU
PROMPT = ("Extract all text from the image.\n\nInstructions:\n- Only return the clean Markdown.\n"
          "- Keep the text exactly as written, in Thai or English, including numbers and units.\n"
          "- Do not add any explanation.")

_cache = {"at": 0.0, "ok": False}


def enabled():
    return os.environ.get("AOI_PHOTO_LOCAL", "1").strip().lower() not in ("0", "false", "no", "off")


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


def read(data):
    """Photo bytes (JPEG / PNG) -> the text on it. Raises ValueError("phFail") when Ollama cannot read it."""
    import base64
    body = {"model": model_name(), "stream": False, "options": {"temperature": 0.1, "num_predict": 600},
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
    return _plain((reply.get("message") or {}).get("content", ""))
