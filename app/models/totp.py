"""Update 194: two-step sign-in codes (TOTP, RFC 6238) - the 6 digits of Google Authenticator / Microsoft Authenticator."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP, DIGITS, WINDOW = 30, 6, 1          # a code is good for its 30 s and the one before / after (clock drift)


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret):
    s = secret.upper().replace(" ", "")
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret, counter):
    mac = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    num = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(num).zfill(DIGITS)


def verify(secret, code, last_counter=None, now=None):
    """The counter the code belongs to when it is right (and newer than last_counter: no re-use), else None."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS or not secret:
        return None
    now_counter = int((now if now is not None else time.time()) // STEP)
    for c in range(now_counter - WINDOW, now_counter + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, c), code) and (last_counter is None or c > last_counter):
            return c
    return None


def uri(secret, user_id, issuer="AOI"):
    """Short (6 digits / 30 s are the defaults) so it fits the QR on the page (max 106 bytes)."""
    return "otpauth://totp/%s?secret=%s&issuer=%s" % (quote("%s:%s" % (issuer, user_id)), secret, quote(issuer))
