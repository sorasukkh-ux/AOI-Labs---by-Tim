"""Update 161: fill Customer Registration and Milling Registration by voice.

The phone turns speech into text (the browser's speech recognition, or the keyboard's mic). This module turns the
text into form fields. By default it runs here, on the server, with simple rules for Thai and English
(numbers spoken as words, sums, phone numbers, variety and service words), so no customer data leaves the mill.
With AOI_VOICE_AI=1 in .env (and the AI key set) the text goes to the AI service first; the rules fill in
anything it leaves out, and the rules alone are used if the AI service fails.

Nothing is saved here: the page fills the fields and the operator checks them and saves as usual.
"""
import json
import os
import re
import unicodedata
import urllib.error
import urllib.request

from flask import current_app

from .base import calc, clean_text, round_half_up
from .customer import Customer, DELETED
from .base import col, NO_ID
from . import variety as var

MAX_TEXT = 600
KINDS = ("milling", "customer")

# ---------- Thai numbers spoken as words ----------
DIGITS = {"ศูนย์": 0, "หนึ่ง": 1, "เอ็ด": 1, "สอง": 2, "ยี่": 2, "สาม": 3, "สี่": 4, "ห้า": 5, "หก": 6, "เจ็ด": 7,
          "แปด": 8, "เก้า": 9}
MULT = {"สิบ": 10, "ร้อย": 100, "พัน": 1000, "หมื่น": 10000, "แสน": 100000}
OPS = {"บวก": "+", "ลบ": "-", "คูณ": "*", "หาร": "/", "เปิดวงเล็บ": "(", "ปิดวงเล็บ": ")"}
_WORD_RE = re.compile("|".join(sorted(list(DIGITS) + list(MULT) + ["จุด"], key=len, reverse=True)))
_RUN_RE = re.compile("(?:(?:%s)\\s*)+" % _WORD_RE.pattern)
THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")


def _words_value(run):
    """'ยี่สิบแปด' -> '28', 'สองพันห้าร้อย' -> '2500', 'ศูนย์แปดหนึ่ง' -> '081' (digit by digit), 'ยี่สิบจุดห้า' -> '20.5'."""
    words = _WORD_RE.findall(run)
    if "จุด" in words:
        cut = words.index("จุด")
        whole, frac = words[:cut], words[cut + 1:]
        left = _words_value("".join(whole)) if whole else "0"
        right = "".join(str(DIGITS[w]) for w in frac if w in DIGITS)
        return left + ("." + right if right else "")
    if not any(w in MULT for w in words):
        return "".join(str(DIGITS[w]) for w in words)          # phone numbers and codes: digit by digit
    total, current = 0, None
    for w in words:
        if w in DIGITS:
            current = DIGITS[w]
        else:
            total += (1 if current is None else current) * MULT[w]
            current = None
    return str(total + (current or 0))


KEEP_WORDS = sorted(("สามารถ", "สามี", "สามเณร", "สามแยก", "พันธุ์", "พันธ์", "พันธ", "พันตรี", "พันเอก", "พันโท", "ร้อยเอ็ด",
                     "ร้อยตรี", "ร้อยเอก", "ร้อยโท", "ห้าม", "ห้าง", "เก้าอี้", "ยี่ห้อ", "ยี่สุ่น", "หกล้ม", "แสนดี", "แสนสุข",
                     "หนึ่งฤทัย", "สองแคว", "จุดรับ", "จุดหมาย"), key=len, reverse=True)


def _number_run(m):
    run = m.group(0)
    words = _WORD_RE.findall(run)
    if not any(w in DIGITS for w in words) and words not in (["สิบ"], ["ร้อย"], ["พัน"]):
        return run                                         # a lone แสน / หมื่น / จุด is a word (a name), not a number
    if words[0] == "ยี่" and (len(words) == 1 or words[1] != "สิบ"):
        return run
    trail = " " if run.endswith(" ") else ""
    return " " + _words_value(run) + " " + trail


ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")


def normalize(text):
    """Thai digits and number words to digits, spoken sums to + - * /, and tidy spaces."""
    # update 224: the phone's speech-to-text puts invisible word breaks (zero-width space) between Thai words, so
    # "กระสอบ​ใหญ่" / "ปลายข้าว​5" / "แม่อ๋อย​" did not match; they become normal spaces
    text = unicodedata.normalize("NFC", text or "")
    text = ZERO_WIDTH.sub(" ", text).replace("\u00a0", " ").replace("\u3000", " ")
    text = text.translate(THAI_DIGITS).replace(",", "")
    keep = {}
    for i, word in enumerate(KEEP_WORDS):                # words that only look like numbers (สามารถ, พันธุ์, ร้อยเอ็ด …)
        if word in text:
            mark = chr(0xE000 + i)
            keep[mark] = word
            text = text.replace(word, mark)
    text = _RUN_RE.sub(_number_run, text)
    for mark, word in keep.items():
        text = text.replace(mark, word)
    for word, op in OPS.items():
        text = text.replace(word, " %s " % op)
    for pattern, op in ((r"\bdivided\s+by\b", "/"), (r"\btimes\b", "*"), (r"\bplus\b", "+"), (r"\bminus\b", "-")):
        text = re.sub(pattern, " %s " % op, text, flags=re.I)
    text = re.sub(r"(?<=\d)\s*[x×]\s*(?=\d)", " * ", text)
    # update 170: hesitation sounds the speech model writes down ("อ่า", "เอ่อ")
    text = re.sub(r"(?:^|(?<=\s))(?:อ่า+|เอ่อ+|อืม+|เอ้อ|อ้า+|อะ+|um+|uh+)(?=\s|$)", " ", text)
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text


# ---------- small helpers ----------
EXPR = r"\(?\s*\d+(?:\.\d+)?(?:\s*[-+*/]\s*\(?\s*\d+(?:\.\d+)?\s*\)?)*\s*\)?"
KG = r"(?:กิโลกรัม|กิโล|กก\.?|kg|kilo(?:gram)?s?)"
KM = r"(?:กิโลเมตร|กม\.?|km)"


def _value(expr):
    """The number of a spoken amount or sum, as text without trailing zeros; None if it is not a sum."""
    try:
        value = calc(expr.strip())
    except (ValueError, ZeroDivisionError):
        return None
    if value < 0:
        return None
    value = round_half_up(value, 2)
    return ("%.2f" % value).rstrip("0").rstrip(".")


def _take(pattern, text, flags=re.I):
    """Finds the pattern, returns (match, text with the match blanked out)."""
    m = re.search(pattern, text, flags)
    if not m:
        return None, text
    return m, text[:m.start()] + " " + text[m.end():]


def _phone(text):
    """A Thai mobile number anywhere in the text (081 234 5678, 081-234-5678, +66 81 234 5678)."""
    m = re.search(r"(?:\+?\s*66[\s-]*|0)(?:\d[\s-]*){8,9}", text)
    if not m:
        return None, text
    digits = re.sub(r"\D", "", m.group(0))
    if digits.startswith("66"):
        digits = "0" + digits[2:]
    if not (len(digits) in (9, 10) and digits.startswith("0")):
        return None, text
    pretty = "%s-%s-%s" % (digits[:3], digits[3:6], digits[6:]) if len(digits) == 10 else digits
    return pretty, text[:m.start()] + " " + text[m.end():]


VARIETY_WORDS = ((var.JASMINE, r"หอมมะลิ|มะลิ|ข้าวหอม|jasmine|hom ?mali"),
                 (var.GLUTINOUS, r"ข้าวเหนียว|เหนียว|glutinous|sticky"),
                 (var.WHITE, r"ข้าวขาว|ข้าวเจ้า|white rice|\bwhite\b"))
NAME_STOP = (r"เบอร์|โทร|ข้าว|หอมมะลิ|มะลิ|เหนียว|ที่อยู่|บ้านเลขที่|หมู่|ตำบล|อำเภอ|จังหวัด|ไลน์|line|ระยะ|ส่ง\s*(?:ถึง|ที่)?\s*บ้าน|"
             r"จัดส่ง|รับเอง|มารับ|น้ำหนัก|ด่วน|ไม่รีบ|วิธี\s*รับ|พันธุ์|ระดับ|ความ\s*สำคัญ|รับ\s*รำ|รับ\s*ปลาย|รับ\s*สินค้า|phone|tel|mobile|address|jasmine|glutinous|sticky|white|deliver|\d")
NAME_PREFIX = r"^\s*(?:ลูกค้า\s*ชื่อ|ลูกค้า|ชื่อ|customer(?:\s+name)?|name)\s*[:]?\s*"
TITLES = r"^(?:นางสาว|น\.ส\.|นาย|นาง|คุณ|ลุง|ป้า|พี่|แม่|พ่อ|mr\.?|mrs\.?|ms\.?)\s*"


NAME_LABEL = r"(?:ชื่อ\s*ลูกค้า|ลูกค้า\s*ชื่อ|ชื่อ\s*-?\s*นามสกุล|ชื่อ|customer\s+name|name)\s*[:]?\s*"


def _name(text):
    """The name: after "ชื่อลูกค้า / ชื่อ" wherever it is said (update 168), else what is said first, before the phone
    number, address or order words."""
    m = re.search(NAME_LABEL, text, re.I)
    if m:
        text = text[m.end():]
    text = re.sub(NAME_PREFIX, "", text, flags=re.I)
    m = re.search(NAME_STOP, text, re.I)
    name = (text[:m.start()] if m else text).strip(" ,.-:")
    return clean_text(name, 200) if len(name) >= 2 else ""


def _squash(text):
    return re.sub(r"\s+", "", ZERO_WIDTH.sub("", unicodedata.normalize("NFC", text or ""))).lower()


def match_customers(name, mobile, limit=5):
    """Customers matching the spoken phone number (best) or name. Name match ignores spaces and titles
    ('นายสมชายใจดี' finds 'สมชาย ใจดี')."""
    digits = re.sub(r"\D", "", mobile or "")
    plain = _squash(re.sub(TITLES, "", (name or "").strip(), flags=re.I))
    if not digits and len(plain) < 2:
        return []
    from difflib import SequenceMatcher
    by_phone, by_name, close = [], [], []
    for c in col(Customer.COL).find({"CUST_STATUS": {"$ne": DELETED}}, NO_ID).sort([("CUST_NAME", 1)]):
        if digits and re.sub(r"\D", "", c.get("MOBILE_NO") or "") == digits:
            by_phone.append(c)
            continue
        cname = _squash(re.sub(TITLES, "", (c.get("CUST_NAME") or "").strip(), flags=re.I))
        if len(plain) >= 2 and cname and (plain in cname or (len(cname) >= 3 and cname in plain)):
            by_name.append(c)
        elif len(plain) >= 5 and cname:
            ratio = SequenceMatcher(None, plain, cname).ratio()
            if ratio >= 0.7:
                close.append((ratio, c))           # update 168: a name the speech model got slightly wrong
    close = [c for _r, c in sorted(close, key=lambda x: -x[0])]
    return (by_phone or by_name or close)[:limit]


# ---------- update 168: correct place names the speech model misheard ----------
BASE_PLACES = ("สาวะถี", "ขอนแก่น", "บ้านเป็ด", "ท่าพระ", "ศิลา", "ในเมือง", "บ้านทุ่ม", "แดงใหญ่", "โนนท่อน", "พระลับ",
               "เมืองเก่า", "สำราญ", "โคกสี", "ดอนหัน", "บึงเนียม", "หนองตูม")
_COMBINING = re.compile("[\u0e30-\u0e3a\u0e45\u0e47-\u0e4e]")
_ADDR_SKIP = re.compile(r"^(?:หมู่|ม\.|ต\.|อ\.|จ\.|ตำบล|อำเภอ|จังหวัด|ถ\.|ถนน|บ้านเลขที่)")


def places():
    """Place words to correct against: a starting list around the mill plus words found in at least two customers'
    addresses (update 170: a word typed once may be a typo - "สางะถี" once turned a correct "สาวะถี" into the typo)."""
    count = {}
    try:
        rows = list(col(Customer.COL).find({"CUST_STATUS": {"$ne": DELETED}}, {"ADDRESS": 1, "_id": 0}))
    except RuntimeError:                                  # no app / database (the rules on their own)
        rows = []
    for c in rows:
        for word in set(re.split(r"\s+", c.get("ADDRESS") or "")):
            word = re.sub(r"^(?:ต\.|อ\.|จ\.|ตำบล|อำเภอ|จังหวัด|บ้าน)", "", word).strip(" ,.")
            if len(word) >= 4 and not re.search(r"[\d/]", word) and not _ADDR_SKIP.match(word):
                count[word] = count.get(word, 0) + 1
    return set(BASE_PLACES) | {w for w, n in count.items() if n >= 2}


def fix_address(text):
    """'บ้านสาวะหิวเมืองที่ 8' -> 'บ้านสาวะถี หมู่ที่ 8': a heard word close to a known place becomes that place;
    'เมืองที่ <n>' and '(ศูนย์) โมง <n>' (misheard หมู่) become 'หมู่ <n>'. A known place heard right is never touched."""
    from difflib import SequenceMatcher
    text = re.sub(r"เมือง\s*ที่\s*(\d+)", r" หมู่ที่ \1", text)
    text = re.sub(r"(?<![\d.])0\s*โมง\s*(\d+)", r" หมู่ \1", text)
    known = sorted(places(), key=len, reverse=True)

    def protected():
        spans = set()
        for w in known:
            if len(w) >= 4:
                for m in re.finditer(re.escape(w), text):
                    spans.update(range(m.start(), m.end()))
        return spans

    # update 175: word by word first - a heard word (spaces around it, a prefix like ต. / บ้าน kept) close to a known
    # place becomes that place; close means the first 3 letters agree and the length is within 1 (0.6), else 0.75
    tokens = text.split(" ")
    for n, token in enumerate(tokens):
        m = re.match(r"^(ต\.|อ\.|จ\.|ตำบล|อำเภอ|จังหวัด|บ้าน)?(.*)$", token)
        prefix, core = m.group(1) or "", m.group(2)
        if len(core) < 4 or "เมือง" in core or re.search(r"\d", core) or any(w in core for w in known if len(w) >= 4):
            continue
        best = None
        for word in known:
            if len(word) < 5 or "เมือง" in word:
                continue
            ratio = SequenceMatcher(None, core, word).ratio()
            close = core[:3] == word[:3] and abs(len(core) - len(word)) <= 1
            if ratio >= (0.6 if close else 0.75) and (best is None or ratio > best[0]):
                best = (ratio, word)
        if best:
            tokens[n] = prefix + best[1]
    text = " ".join(tokens)
    for word in known:                                # glued text (no spaces): only a close match inside a long run
        if len(word) < 5 or word in text or "เมือง" in word:
            continue
        keep = protected()
        best = None
        for size in (len(word) + 1, len(word), len(word) - 1):
            for i in range(0, max(0, len(text) - size) + 1):
                part = text[i:i + size]
                if " " in part or "เมือง" in part or not ("\u0e01" <= part[0] <= "\u0e2e" or "\u0e40" <= part[0] <= "\u0e44") or \
                        (i + size < len(text) and _COMBINING.match(text[i + size])) or keep.intersection(range(i, i + size)):
                    continue
                ratio = SequenceMatcher(None, part, word).ratio()
                if ratio >= 0.75 and (best is None or ratio > best[0] + 0.07):
                    best = (ratio, i, size)
        if best:
            _r, i, size = best
            text = text[:i] + word + " " + text[i + size:]
    return re.sub(r"\s+", " ", text).strip()


# ---------- the rules ----------
def rules_customer(text):
    fields = {}
    mobile, text = _phone(text)
    if mobile:
        fields["MOBILE_NO"] = mobile
    m, text = _take(r"(?:ไลน์\s*ไอดี|ไอดี\s*ไลน์|ไลน์|line\s*id|line)\s*[:]?\s*(@?[A-Za-z0-9._-]{2,50})", text)
    if m:
        fields["LINE_ID"] = m.group(1)
    m, text = _take(r"(?:ระยะทาง|ระยะ|ห่าง(?:\s*จาก\s*โรงสี)?|distance)\s*(\d+(?:\.\d+)?)\s*%s?" % r"(?:กิโลเมตร|กิโล|กม\.?|km)", text)
    if not m:                                         # update 175: "ทาง 3 กม." (ระยะ misread) also counts
        m, text = _take(r"(?:\S{0,4}\s*)?ทาง\s*(\d+(?:\.\d+)?)\s*(?:กิโลเมตร|กิโล|กม\.?|km)", text)
    if not m:
        m, text = _take(r"(\d+(?:\.\d+)?)\s*%s" % KM, text)
    if m:
        fields["DISTANCE_KM"] = m.group(1)
    m = re.search(r"(?:ที่อยู่|address)\s*[:]?\s*|(?=บ้านเลขที่|บ้าน|หมู่|ม\.\s*\d|ตำบล|ต\.|อำเภอ|อ\.|จังหวัด|จ\.)", text, re.I)
    if m:
        # update 168: the address ends where the next thing is said (a name said after the address)
        end = re.search(r"%s|เบอร์|โทร|ไลน์|ระยะ" % NAME_LABEL, text[m.end():], re.I)
        stop = m.end() + end.start() if end else len(text)
        address = fix_address(text[m.end():stop].strip(" ,.-:"))
        if len(address) >= 2:
            fields["ADDRESS"] = clean_text(address, 200)
        text = text[:m.start()] + " " + text[stop:]
    name = _name(text)
    if name:
        fields["CUST_NAME"] = name
    return fields


SACK_WORD = r"(?:กระสอบ|กส\.?|ลูก(?!ค้า)|sacks?|bags?)"
SACK_SIZES = (("small", r"เล็ก|small"), ("large", r"ใหญ่|large|big"), ("normal", r"ปกติ|ธรรมดา|กลาง|normal|regular"))


def _branch_sacks():
    try:
        from ..security import operating_branch
        from .branch import Branch
        return Branch.sacks(operating_branch())
    except Exception:                                      # noqa: BLE001 - outside a request: the default sizes
        from .branch import Branch
        return [dict(r) for r in Branch.SACK_DEFAULTS]


def _size_of(word):
    for size, pattern in SACK_SIZES:
        if word and re.search(pattern, word, re.I):
            return size
    return None


def _sacks(text):
    """update 222: "5 กระสอบ", "กระสอบใหญ่ 2", "3 กระสอบเล็ก" -> {"SACK_QTY_<n>": count} for the branch's sizes
    (Milling Maintenance). A count without a size is the normal sack (the size named ปกติ, else the middle one)."""
    sacks = _branch_sacks()
    if not sacks:
        _m, text = _take(r"(\d+)\s*%s" % SACK_WORD, text)
        return {}, text
    by_size = {}
    for i, s in enumerate(sacks, 1):
        size = _size_of(s["NAME"])
        if size and size not in by_size:
            by_size[size] = i
    normal = by_size.get("normal") or (len(sacks) + 1) // 2
    sizes = r"เล็ก|ใหญ่|ปกติ|ธรรมดา|กลาง|small|large|big|normal|regular"
    counts = {}
    patterns = (r"(\d+)\s*%s\s*(%s)?" % (SACK_WORD, sizes),          # 5 กระสอบ / 3 กระสอบเล็ก
                r"%s\s*(%s)\s*(?:จำนวน)?\s*(\d+)" % (SACK_WORD, sizes),   # กระสอบใหญ่ 2
                r"(%s)\s*(\d+)\s*%s" % (sizes, SACK_WORD))                 # เล็ก 3 กระสอบ
    # "กระสอบใหญ่ 2 กระสอบเล็ก 3" vs "3 กระสอบเล็ก 4 กระสอบ": the way the first count is said decides the reading
    first = [re.search(p_, text, re.I) for p_ in patterns]
    order = sorted(range(3), key=lambda k: (first[k].start() if first[k] else 10 ** 6, k))
    for n in order:
        pattern = patterns[n]
        while True:
            m = re.search(pattern, text, re.I)
            if not m:
                break
            qty, word = (m.group(1), m.group(2)) if n == 0 else (m.group(2), m.group(1))
            i = by_size.get(_size_of(word)) if word else normal
            if not i:                                          # a size this branch does not have
                i = normal
            if 0 < int(qty) <= 10000:
                counts[i] = counts.get(i, 0) + int(qty)
            text = (text[:m.start()] + " " + text[m.end():]).strip()
    return {"SACK_QTY_%d" % i: q for i, q in counts.items()}, text


def rules_milling(text):
    fields, info = {}, {}
    mobile, text = _phone(text)
    if mobile:
        info["mobile"] = mobile
    # distance before kilos: "ระยะ 5 กิโล" is km, "500 กิโล" is kg
    m, text = _take(r"(?:ระยะทาง|ระยะ|ห่าง|distance)\s*(\d+(?:\.\d+)?)\s*(?:กิโลเมตร|กิโล|กม\.?|km)?", text)
    if not m:
        m, text = _take(r"(\d+(?:\.\d+)?)\s*%s" % KM, text)
    if m:
        fields["DELIVERY_DISTANCE"] = m.group(1)
    m, text = _take(r"(?:ที่อยู่|address)\s*[:]?\s*(.+?)(?=ระยะ|เบอร์|โทร|ข้าว|รำ|ปลาย|ด่วน|ชื่อ|$)", text)
    if m and len(m.group(1).strip()) >= 2:
        fields["DELIVERY_ADDRESS"] = clean_text(fix_address(m.group(1).strip(" ,.-:")), 200)
    for name, pattern in (("BRAN_ORDER", r"รำ(?:ข้าว)?|bran"), ("BROKE_ORDER", r"ปลาย(?:ข้าว)?|broken(?: rice)?")):
        # update 171: the form's own words too - "รับรำกลับ 5 กิโลกรัม", "รับปลายข้าวกลับ 2"
        m, text = _take(r"(?:รับ|เอา|ซื้อ)?\s*(?:%s)\s*(?:กลับ(?:บ้าน)?|เอา|ซื้อ|รับ|ด้วย|take)?\s*(?:ได้)?\s*(%s)\s*%s?"
                        % (pattern, EXPR, KG), text)
        if m and _value(m.group(1)) is not None:
            fields[name] = _value(m.group(1))
    # the sack count is not the paddy weight: take it out so it is not read as kilos
    # update 222: it fills the sack count boxes (no size said = the normal sack)
    sacks, text = _sacks(text)
    fields.update(sacks)
    m, text = _take(r"(?:ข้าวเปลือก|เปลือก|น้ำหนัก|ชั่ง(?:ได้)?|paddy|weight)\s*(?:ได้)?\s*(%s)\s*%s?" % (EXPR, KG), text)
    if not m:
        m, text = _take(r"(%s)\s*%s" % (EXPR, KG), text)
    if m and _value(m.group(1)) is not None:
        fields["REGIST_PADDY"] = _value(m.group(1))
    for code, pattern in VARIETY_WORDS:
        if re.search(pattern, text, re.I):
            fields["RICE_VARIETY"] = code
            break
    if re.search(r"รับ\s*สินค้า\s*เอง|รับเอง|มารับ|เอากลับเอง|รอรับ|take ?away|pick ?up", text, re.I):
        fields["ORDER_TYPE"] = "T"
    elif re.search(r"ส่ง\s*(?:ถึง|ที่)?\s*บ้าน|จัดส่ง|ไปส่ง|ส่งให้|เดลิเวอรี่|deliver", text, re.I):
        fields["ORDER_TYPE"] = "D"
    # update 171: "ระดับความสำคัญ สูง" - the words of the form's own choices (ด่วนมาก / สูง / ปานกลาง / ต่ำ)
    level = re.search(r"(?:ระดับ)?\s*ความ\s*สำคัญ\s*(?:คือ|เป็น|ระดับ)?\s*(ด่วนมาก|ด่วนที่สุด|เร่งด่วน|ด่วน|สูง|ปานกลาง|กลาง|ต่ำ|น้อย)", text)
    if level:
        fields["MILL_PRIORITY"] = {"ด่วนมาก": "U", "ด่วนที่สุด": "U", "เร่งด่วน": "U", "ด่วน": "U", "สูง": "H", "ปานกลาง": "M",
                                   "กลาง": "M", "ต่ำ": "L", "น้อย": "L"}[level.group(1)]
    elif re.search(r"ไม่ด่วน|ไม่รีบ|not urgent", text, re.I):
        fields["MILL_PRIORITY"] = "L"
    elif re.search(r"ด่วนมาก|ด่วนที่สุด|ด่วนสุด|very urgent", text, re.I):
        fields["MILL_PRIORITY"] = "U"
    elif re.search(r"ด่วน|urgent", text, re.I):
        fields["MILL_PRIORITY"] = "H"
    if "REGIST_PADDY" not in fields:                     # "หอมมะลิ 500": a lone number left is the paddy
        rest = [x for x in re.findall(EXPR, text) if _value(x) is not None]
        if len(rest) == 1:
            fields["REGIST_PADDY"] = _value(rest[0])
    info["name"] = _name(text)
    return fields, info


# ---------- optional AI ----------
AI_FIELDS = {"customer": ("CUST_NAME", "MOBILE_NO", "ADDRESS", "DISTANCE_KM", "LINE_ID"),
             "milling": ("CUST_NAME", "MOBILE_NO", "RICE_VARIETY", "REGIST_PADDY", "BRAN_ORDER", "BROKE_ORDER",
                         "ORDER_TYPE", "DELIVERY_ADDRESS", "DELIVERY_DISTANCE", "MILL_PRIORITY")}


def ai_enabled():
    config = current_app.config
    return bool(config.get("AI_API_KEY")) and bool(config.get("VOICE_AI"))


def _ai(text, kind):
    """Asks the AI service to sort the text into the fields. Returns a dict, or None when it is off or fails."""
    if not ai_enabled():
        return None
    config = current_app.config
    system = ("You turn what a rice-mill operator said (Thai or English, from speech recognition, may have errors) into form "
              "fields. Reply with one JSON object only, no other text. Keys (leave out what was not said): %s. "
              "CUST_NAME: the customer's name as said. MOBILE_NO: Thai mobile as 0XX-XXX-XXXX. RICE_VARIETY: HM jasmine "
              "(หอมมะลิ), WH white (ข้าวขาว/ข้าวเจ้า), GL glutinous (ข้าวเหนียว). REGIST_PADDY, BRAN_ORDER (รำ), BROKE_ORDER "
              "(ปลายข้าว): kilograms as a number; work out spoken sums. Sacks (กระสอบ) are not kilograms: leave REGIST_PADDY "
              "out if only sacks were said. ORDER_TYPE: D delivery (ส่งบ้าน), T customer takes it (รับเอง). DISTANCE_KM / "
              "DELIVERY_DISTANCE: km. MILL_PRIORITY: U very urgent, H urgent, L not urgent. Never invent values."
              % ", ".join(AI_FIELDS[kind]))
    body = {"model": config["AI_MODEL"], "max_tokens": 300, "system": system, "messages": [{"role": "user", "content": text}]}
    req = urllib.request.Request(config["AI_API_URL"], data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"content-type": "application/json", "x-api-key": config["AI_API_KEY"],
                                          "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            reply = json.loads(resp.read().decode("utf-8"))
        answer = "".join(p.get("text", "") for p in reply.get("content", []) if p.get("type") == "text")
        data = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as error:
        current_app.logger.warning("Voice AI call failed: %s", error)
        return None
    return data if isinstance(data, dict) else None


def _clean_ai(data, kind):
    """Only known keys, with values checked like the rules' own."""
    out = {}
    for key in AI_FIELDS[kind]:
        value = data.get(key)
        if value in (None, ""):
            continue
        value = str(value).strip()
        if key in ("REGIST_PADDY", "BRAN_ORDER", "BROKE_ORDER", "DISTANCE_KM", "DELIVERY_DISTANCE"):
            value = _value(value)
        elif key == "MOBILE_NO":
            value, _rest = _phone(value)
        elif key == "RICE_VARIETY":
            value = value.upper() if value.upper() in var.VARIETIES else None
        elif key == "ORDER_TYPE":
            value = value.upper() if value.upper() in ("D", "T") else None
        elif key == "MILL_PRIORITY":
            value = value.upper() if value.upper() in ("U", "H", "M", "L") else None
        else:
            value = clean_text(value, 200) or None
        if value:
            out[key] = value
    return out


# ---------- entry point ----------
def _customer_json(c):
    from . import phone
    return {"code": c["CUST_CODE"], "name": c["CUST_NAME"], "mobile": phone.of(c), "line": c.get("LINE_ID") or "",
            "address": c.get("ADDRESS") or "", "distance": c.get("DISTANCE_KM")}


def parse(text, kind):
    """What was said -> {"text", "fields", "customers", "by"}. For milling, `customers` are the matches of the
    spoken name / phone (one match: the page picks it)."""
    kind = kind if kind in KINDS else "milling"
    said = clean_text(text, MAX_TEXT)
    norm = normalize(said)
    by = "rules"
    if kind == "customer":
        fields = rules_customer(norm)
        info = {}
    else:
        fields, info = rules_milling(norm)
    ai = _ai(said, kind)
    if ai is not None:
        by = "ai"
        cleaned = _clean_ai(ai, kind)
        if kind == "milling":
            info["name"] = cleaned.pop("CUST_NAME", None) or info.get("name")
            info["mobile"] = cleaned.pop("MOBILE_NO", None) or info.get("mobile")
        fields.update(cleaned)
    result = {"text": norm, "fields": fields, "by": by, "customers": [],
              "check": ["MOBILE_NO"] if "MOBILE_NO" in fields and len(re.sub(r"\D", "", fields["MOBILE_NO"])) != 10 else []}
    if kind == "milling":
        result["customers"] = [_customer_json(c) for c in match_customers(info.get("name"), info.get("mobile"))]
        result["name"], result["mobile"] = info.get("name") or "", info.get("mobile") or ""
    return result


# ---------- update 172: read a photo of a handwritten note (AI vision) ----------
PHOTO_MAX = 6 * 1024 * 1024
PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
PHOTO_PER_HOUR = 60
_photo_log = {}                                     # user -> times of recent photos (a simple per-process limit)


def photo_engines():
    """update 175: the readers to try, best first. The AI service reads messy Thai handwriting far better than the
    small model on the NUC (Tim's note: the NUC read 085 936 691 for 085 988 6991), so it goes first while the internet
    is up, and the NUC's own reader takes over when it is not. AOI_PHOTO_ENGINE=local: only the NUC (never the
    internet); =ai: only the AI service."""
    from . import ocr_local, openai_api, gemini_api
    mode = os.environ.get("AOI_PHOTO_ENGINE", "").strip().lower()
    has_ai = bool(current_app.config.get("AI_API_KEY"))
    out = []
    if openai_api.configured() and mode in ("", "auto", "openai"):     # update 177: ChatGPT first when its key is set
        out.append("openai")
    if gemini_api.configured() and mode in ("", "auto", "gemini"):     # update 179: Google Gemini (free tier)
        out.append("gemini")
    if has_ai and mode in ("", "auto", "ai"):
        out.append("ai")
    if mode in ("", "auto", "local") and ocr_local.available():
        out.append("local")
    return out


def photo_engine():
    engines = photo_engines()
    return engines[0] if engines else None


def photo_ready():
    return photo_engine() is not None


def _photo_system(kind):
    return ("You read a photo of a note from a Thai rice mill (usually handwritten Thai, sometimes printed or English) "
              "and fill a form. Reply with one JSON object only, no other text. Key TEXT: everything written on the note, "
              "as one line, in the note's own words and numbers. Other keys (leave out what the note does not say): %s. "
              "CUST_NAME: the customer's name as written (with a title like พ่อ / แม่ / นาย if written). MOBILE_NO: Thai mobile "
              "as 0XX-XXX-XXXX. RICE_VARIETY: HM jasmine (หอมมะลิ / มะลิ), WH white (ข้าวขาว / ข้าวเจ้า), GL glutinous "
              "(ข้าวเหนียว). REGIST_PADDY (ข้าวเปลือก), BRAN_ORDER (รำ to take home), BROKE_ORDER (ปลายข้าว to take home): "
              "kilograms as a number; if a sum is written (28x2+5) give the result. Sacks (กระสอบ) are not kilograms. "
              "ORDER_TYPE: D delivery (ส่ง / จัดส่ง), T customer takes it (รับเอง). ADDRESS / DELIVERY_ADDRESS: as written. "
              "DISTANCE_KM / DELIVERY_DISTANCE: km. MILL_PRIORITY: U ด่วนมาก, H สูง / ด่วน, M ปานกลาง, L ต่ำ. "
              "Read unclear handwriting as best you can, but never invent a value that is not on the note."
              % ", ".join(AI_FIELDS[kind]))


def _photo_user_text(kind):
    return "Read this note for the %s form." % ("customer registration" if kind == "customer" else "milling order")


def _photo_openai(data, mime, kind):
    """update 177: ChatGPT (OpenAI vision) reads the note."""
    from . import openai_api
    return openai_api.read_note(data, mime, _photo_system(kind), _photo_user_text(kind))


def _photo_ai(data, mime, kind, system=None, user_text=None):
    """The note in the photo -> {"text": what is written, plus the form fields}. Raises ValueError(text key)."""
    import base64
    config = current_app.config
    system = system or _photo_system(kind)
    body = {"model": config["AI_MODEL"], "max_tokens": 700, "system": system,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode("ascii")}},
                {"type": "text", "text": user_text or _photo_user_text(kind)}]}]}
    req = urllib.request.Request(config["AI_API_URL"], data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"content-type": "application/json", "x-api-key": config["AI_API_KEY"],
                                          "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            reply = json.loads(resp.read().decode("utf-8"))
        answer = "".join(p.get("text", "") for p in reply.get("content", []) if p.get("type") == "text")
        found = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as error:
        current_app.logger.warning("Photo AI call failed: %s", error)
        raise ValueError("phFail")
    if not isinstance(found, dict):
        raise ValueError("phFail")
    return found


def parse_photo(data, mime, kind, user_id=""):
    """A photo of a handwritten note -> the same answer as parse(): {"text", "fields", "customers", "by": "photo"}.
    The photo is sent to the AI service (AOI_AI_API_KEY) and not kept here."""
    import time
    kind = kind if kind in KINDS else "milling"
    engine = photo_engine()
    if engine is None:
        raise ValueError("phOff")
    if not data or len(data) > PHOTO_MAX or mime not in PHOTO_TYPES:
        raise ValueError("phBad")
    now = time.time()
    recent = [t for t in _photo_log.get(user_id, []) if now - t < 3600]
    if len(recent) >= PHOTO_PER_HOUR:
        raise ValueError("phLimit")
    _photo_log[user_id] = recent + [now]
    engines = photo_engines()
    found = None
    for engine in engines:                            # update 175: AI first, the NUC when the internet is down
        try:
            if engine == "local":                     # update 173: offline - the text, then the same rules as voice
                from . import ocr_local
                found = {"TEXT": ocr_local.read(data)}
            elif engine == "openai":
                found = _photo_openai(data, mime, kind)
            elif engine == "gemini":
                from . import gemini_api
                found = gemini_api.read_note(data, mime, _photo_system(kind), _photo_user_text(kind))
            else:
                found = _photo_ai(data, mime, kind)
            break
        except ValueError:
            if engine == engines[-1]:
                raise
    written = clean_text(str(found.get("TEXT") or ""), MAX_TEXT)
    norm = normalize(written)
    if kind == "customer":                            # the rules fill what the AI left out
        fields, info = rules_customer(norm), {}
    else:
        fields, info = rules_milling(norm)
    cleaned = _clean_ai(found, kind)
    if kind == "milling":
        info["name"] = cleaned.pop("CUST_NAME", None) or info.get("name")
        info["mobile"] = cleaned.pop("MOBILE_NO", None) or info.get("mobile")
    elif "ADDRESS" in cleaned:
        cleaned["ADDRESS"] = clean_text(fix_address(cleaned["ADDRESS"]), 200)
    fields.update(cleaned)
    fields.pop("LINE_ID", None)                       # update 169: not on the form any more
    result = {"text": written, "fields": fields, "by": "photo-" + engine, "customers": []}
    # update 175: fields to check (orange on the page): everything the NUC's small model read, and a phone number
    # without 10 digits
    check = set(fields) if engine == "local" else set()
    for key in ("MOBILE_NO",):
        if key in fields and len(re.sub(r"\D", "", fields[key])) != 10:
            check.add(key)
    result["check"] = sorted(check)
    if kind == "milling":
        result["customers"] = [_customer_json(c) for c in match_customers(info.get("name"), info.get("mobile"))]
        result["name"], result["mobile"] = info.get("name") or "", info.get("mobile") or ""
    if not fields and not result["customers"] and not result.get("name"):
        raise ValueError("phNothing")
    return result


def read_image_online(data, mime, system, user_text):
    """update 182: any picture -> the JSON the system prompt asks for, read by the online readers in turn
    (ChatGPT, Gemini, Claude - never the NUC). Returns (dict, engine). Raises ValueError(reason key)."""
    from . import openai_api, gemini_api
    engines = [e for e in photo_engines() if e != "local"]
    if not engines:
        raise ValueError("gmNoKey")
    last = "gmFail"
    for engine in engines:
        try:
            if engine == "openai":
                return openai_api.read_note(data, mime, system, user_text), engine
            if engine == "gemini":
                return gemini_api.read_note(data, mime, system, user_text), engine
            return _photo_ai(data, mime, "customer", system, user_text), engine
        except ValueError as error:
            last = str(error)
    raise ValueError(last)
