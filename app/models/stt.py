"""Update 163: speech to text on the AOI server (Whisper, run by the faster-whisper package).

The phone records the operator's voice and uploads it; this turns it into text here, so the voice never leaves the mill
and every phone works the same (browser speech recognition on iPhone gave nothing back for Thai).

Installed by `bash start.sh install-service` (requirements-voice.txt and the model, about 1.5 GB, once). Settings in .env:
  AOI_STT=0            turn it off (the page then uses the browser's own speech recognition)
  AOI_STT_MODEL=medium Whisper model: small (faster, weaker Thai), medium, large-v3-turbo, large-v3
  AOI_STT_THREADS=4    CPU threads
One recording at a time; the model is loaded once (in the background when the server starts).
"""
import os
import tempfile
import threading
import time

MAX_BYTES = 3 * 1024 * 1024            # about a minute of compressed speech
MAX_SECONDS = 60
# words the operators say: helps Whisper spell them right
PROMPT = ("ลูกค้า เบอร์โทร ข้าวหอมมะลิ ข้าวเหนียว ข้าวเจ้า ข้าวเปลือก รำ ปลายข้าว กิโล กระสอบ ส่งถึงบ้าน รับเอง ด่วน "
          "ระยะ กิโลเมตร หมู่ ตำบล อำเภอ บวก ลบ คูณ หาร")

_lock = threading.Lock()                # one recording at a time (the CPU is busy for a few seconds)
_load_lock = threading.Lock()
_model = None
_error = None


def enabled():
    return os.environ.get("AOI_STT", "1").strip().lower() not in ("0", "false", "no", "off")


def installed():
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def available():
    """The page records and uploads only when this is True; otherwise it uses the browser's speech recognition."""
    return enabled() and installed() and _error is None


def model_name():
    return os.environ.get("AOI_STT_MODEL", "medium").strip() or "medium"


def _load():
    global _model, _error
    with _load_lock:
        if _model is None and _error is None:
            try:
                from faster_whisper import WhisperModel
                started = time.time()
                _model = WhisperModel(model_name(), device="cpu", compute_type="int8",
                                      cpu_threads=int(os.environ.get("AOI_STT_THREADS", "4") or 4))
                _log("info", "Speech to text ready (%s, %.0f s)" % (model_name(), time.time() - started))
            except Exception as error:          # model missing and no internet, out of memory, ...
                _error = str(error)
                _log("warning", "Speech to text could not start: %s" % error)
    return _model


def _log(level, message):
    import logging
    getattr(logging.getLogger("aoi.stt"), level)(message)


def preload():
    """Loads the model in the background so the first recording does not wait for it."""
    if enabled() and installed():
        threading.Thread(target=_load, daemon=True).start()


def _decode(path):
    """Update 165: the recording -> 16 kHz mono float samples, read here with PyAV. faster-whisper's own reader passes
    metadata_errors= to av.open, which newer PyAV (15+) no longer accepts ("unexpected keyword argument"). None when this
    cannot read it (faster-whisper then tries the file itself)."""
    try:
        import av
        import numpy as np
        parts = []
        with av.open(path) as container:
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    parts.append(out.to_ndarray().reshape(-1))
            for out in resampler.resample(None):            # what the resampler still holds
                parts.append(out.to_ndarray().reshape(-1))
        if not parts:
            return None
        return np.concatenate(parts).astype(np.float32) / 32768.0
    except Exception as error:
        _log("warning", "Speech to text: could not read the recording here (%s); trying faster-whisper's reader" % error)
        return None


def transcribe(data, lang="th"):
    """Recorded audio (webm / mp4 / ogg / wav bytes) -> text. Raises ValueError with a text key when it cannot."""
    if not available():
        raise ValueError("vcSttOff")
    if not data or len(data) > MAX_BYTES:
        raise ValueError("vcSttSize")
    model = _load()
    if model is None:
        raise ValueError("vcSttOff")
    path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="aoi-voice-", delete=False) as f:
            f.write(data)
            path = f.name
        audio = _decode(path)
        with _lock:
            segments, _info = model.transcribe(audio if audio is not None else path, language="th" if lang != "en" else "en", beam_size=5, vad_filter=True,
                                               initial_prompt=PROMPT if lang != "en" else None,
                                               condition_on_previous_text=False)
            parts = []
            for seg in segments:                 # a generator: decoding happens here
                if seg.start > MAX_SECONDS:
                    break
                parts.append(seg.text.strip())
    except ValueError:
        raise
    except Exception as error:
        _log("warning", "Speech to text failed: %s" % error)
        raise ValueError("vcSttFail")
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    return " ".join(p for p in parts if p).strip()
