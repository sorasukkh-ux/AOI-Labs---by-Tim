"""Update 176: HR for the mill's daily-wage workers - employees, daily attendance (ticked by the supervisor), cash
advances, and pay every two weeks with OT and social security.

Collections (DB 1.87):
  AOIMS_EMPLOYEE  one per worker: rate during probation and after it, social security yes / no, bank account
  AOITS_ATTEND    one per worker per day: status, OT hours, the day rate on that day
  AOITS_ADVANCE   cash advances (เบิกล่วงหน้า), deducted on the next pay
  AOITS_PAYROLL   one per worker per confirmed pay period (the payslip)

Pay rules (Thai labour law, daily wage):
  P worked 1 day, H half day, W worked on a holiday (2 x day rate), S sick leave (paid, up to 30 days a year),
  K personal leave (unpaid), A absent (unpaid).
  OT: hourly rate = day rate / 8; normal-day OT 1.5 x, holiday OT 3 x.
  Social security (section 33): SYSP_SSO_RATE % (5) of the wage (not OT), at most SYSP_SSO_MAX (875 THB) a month
  in total - the second half of the month takes what the first half left. The employer pays the same amount.
  Pay periods: the 1st-15th ("2026-12-1") and the 16th-end of the month ("2026-12-2").
"""
import calendar
import re
from datetime import date, datetime, timedelta

from .base import col, NO_ID, ValidationError, audit_new, audit_update, clean_text, round_half_up, to_number
from .counter import Counter
from ..timeutil import now_utc, today_local

EMP, ATT, ADV, PAY = "AOIMS_EMPLOYEE", "AOITS_ATTEND", "AOITS_ADVANCE", "AOITS_PAYROLL"
DOC = "AOIMS_EMPDOC"                                 # update 182: photos of the ID card / passport / work permit
DOC_TYPES = ("ID", "PP", "WP")                       # Thai ID card, passport, work permit
DOC_KEYS = {"ID": "hrDocID", "PP": "hrDocPP", "WP": "hrDocWP"}
DOC_MAX_PER_EMP, DOC_MAX_BYTES = 6, 8 * 1024 * 1024
FACE = "FA"                                           # update 188: the worker's own photo (one per worker, required)
CARD_QR_PREFIX = "AOI-EMP-"                          # update 184: the QR on the employee card
ACTIVE, RESIGNED = "A", "R"
STATUSES = ("P", "H", "W", "S", "K", "L", "U", "A")          # update 199: L annual leave, U unpaid leave
STATUS_KEYS = {"P": "hrStP", "H": "hrStH", "W": "hrStW", "S": "hrStS", "K": "hrStK", "L": "hrStL", "U": "hrStU", "A": "hrStA"}
DAY_PART = {"P": 1.0, "H": 0.5, "W": 2.0, "S": 1.0, "K": 1.0, "L": 1.0, "U": 0.0, "A": 0.0}   # day rates paid (S/K/L within quota)
SICK_PAID_DAYS = 30
LEAVE_TYPES = ("S", "K", "L", "U")                   # update 199: sick, personal business, annual, unpaid
PAID_LEAVE = ("S", "K", "L")
LEAVE_DEFAULTS = {"S": 30.0, "K": 3.0, "L": 6.0}      # Thai labour law: sick 30 paid, business 3 paid, annual 6 after 1 year
LEAVE_COL = "AOITS_LEAVE"
OT_X, OT_HOL_X, HOURS_PER_DAY = 1.5, 3.0, 8.0
SSO_RATE, SSO_MAX = 5.0, 875.0                       # 2026: 5 % of the wage, wage ceiling 17,500 -> at most 875 a month
PROBATION_DAYS = 90
CONFIRMED = "C"


def _day(value):
    """'2026-12-18' / date / datetime -> date; ValidationError for anything else."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("hrErrDate")


def _num(value, low, high, key, default=None):
    try:
        number = to_number(value, default)
    except ValueError:
        raise ValidationError(key)
    if number is None:
        return None
    if not low <= number <= high:
        raise ValidationError(key)
    return round_half_up(number, 2)


# ---------- employees ----------
def employees(branch_id, include_resigned=False, query=""):
    find = {"BRANCH_ID": branch_id}
    if not include_resigned:
        find["EMP_STATUS"] = ACTIVE
    out = list(col(EMP).find(find, NO_ID))
    q = (query or "").strip().lower()
    if q:
        out = [e for e in out if q in " ".join([e["EMP_ID"], e.get("EMP_NAME") or "", e.get("NICK_NAME") or "",
                                                 e.get("MOBILE_NO") or ""]).lower()]
    out.sort(key=lambda e: (e.get("EMP_STATUS") != ACTIVE, e.get("EMP_NAME") or ""))
    return out


def employee(emp_id):
    return col(EMP).find_one({"EMP_ID": (emp_id or "").strip().upper()}, NO_ID)


def _employee_values(form):
    name = clean_text(form.get("EMP_NAME"), 100)
    if not name:
        raise ValidationError("hrErrName")
    start = _day(form.get("START_DATE") or today_local().isoformat())
    days = _num(form.get("PROBATION_DAYS"), 0, 365, "hrErrProbation", PROBATION_DAYS)
    rate = _num(form.get("DAY_RATE"), 1, 100000, "hrErrRate")
    if rate is None:
        raise ValidationError("hrErrRate")
    after = _num(form.get("RATE_AFTER"), 1, 100000, "hrErrRate")
    mobile = clean_text(form.get("MOBILE_NO"), 20)
    if mobile and not re.match(r"^[0-9 ()\-+]+$", mobile):
        raise ValidationError("custErrMobile")
    from . import mailer
    email = clean_text(form.get("EMAIL"), 100).lower()          # update 183: optional, for the payslip
    if email and not mailer.valid(email):
        raise ValidationError("hrErrEmail")
    doc_type = (form.get("DOC_TYPE") or "").strip().upper()
    birth = form.get("BIRTH_DATE") or ""
    expiry = form.get("DOC_EXPIRY") or ""
    return {"EMP_NAME": name, "NICK_NAME": clean_text(form.get("NICK_NAME"), 50), "MOBILE_NO": mobile,
            # update 182: identity document, birthday and current address
            "NAME_EN": clean_text(form.get("NAME_EN"), 100), "DOC_TYPE": doc_type if doc_type in DOC_TYPES else None,
            "DOC_NO": clean_text(form.get("DOC_NO"), 30), "DOC_EXPIRY": _day(expiry).isoformat() if expiry else None,
            "NATIONALITY": clean_text(form.get("NATIONALITY"), 30), "BIRTH_DATE": _day(birth).isoformat() if birth else None,
            "ADDRESS": clean_text(form.get("ADDRESS"), 300), "EMAIL": email or None,
            "JOB_TITLE": clean_text(form.get("JOB_TITLE"), 50),
            "START_DATE": start.isoformat(), "PROBATION_DAYS": int(days),
            "PROBATION_END": (start + timedelta(days=int(days))).isoformat(), "DAY_RATE": rate, "RATE_AFTER": after,
            "SSO_FLG": form.get("SSO_FLG") in ("1", "on", "true", True),
            "BANK_NAME": clean_text(form.get("BANK_NAME"), 50), "BANK_ACCT": clean_text(form.get("BANK_ACCT"), 30),
            "NOTE": clean_text(form.get("NOTE"), 300)}


def add_employee(branch_id, form, ope_user, face=None):
    values = _employee_values(form)
    if not face:                                          # update 188: the worker's photo is required
        raise ValidationError("hrErrFace")
    face_jpeg = _jpeg(face) if len(face) <= DOC_MAX_BYTES else None
    if not face_jpeg:
        raise ValidationError("hrErrPhoto")
    values.update({"EMP_ID": "E%04d" % Counter.next("EMP"), "BRANCH_ID": branch_id, "EMP_STATUS": ACTIVE,
                   "RESIGN_DATE": None}, **audit_new(ope_user))
    col(EMP).insert_one(dict(values))
    set_face(values["EMP_ID"], branch_id, face_jpeg, ope_user)
    return employee(values["EMP_ID"])


def update_employee(emp_id, branch_id, form, ope_user, face=None):
    current = employee(emp_id)
    if not current or current["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    values = _employee_values(form)
    face_jpeg = None
    if face:
        face_jpeg = _jpeg(face) if len(face) <= DOC_MAX_BYTES else None
        if not face_jpeg:
            raise ValidationError("hrErrPhoto")
    elif not current.get("FACE_DOC_ID"):
        raise ValidationError("hrErrFace")
    status = form.get("EMP_STATUS", current.get("EMP_STATUS"))
    if status not in (ACTIVE, RESIGNED):
        status = ACTIVE
    values["EMP_STATUS"] = status
    values["RESIGN_DATE"] = (_day(form.get("RESIGN_DATE") or today_local().isoformat()).isoformat()
                             if status == RESIGNED else None)
    values.update(audit_update(ope_user))
    col(EMP).update_one({"EMP_ID": current["EMP_ID"]}, {"$set": values})
    if face_jpeg:
        set_face(current["EMP_ID"], branch_id, face_jpeg, ope_user)
    return employee(current["EMP_ID"])


def set_face(emp_id, branch_id, jpeg, ope_user):
    """update 188: keeps one photo of the worker (AOIMS_EMPDOC, DOC_TYPE FA) and its id on the employee."""
    import base64
    col(DOC).delete_many({"EMP_ID": emp_id, "DOC_TYPE": FACE})
    doc = {"DOC_ID": "ED%05d" % Counter.next("EMPDOC"), "EMP_ID": emp_id, "BRANCH_ID": branch_id, "DOC_TYPE": FACE,
           "MIME": "image/jpeg", "SIZE": len(jpeg), "DATA": base64.b64encode(jpeg).decode("ascii")}
    doc.update(audit_new(ope_user))
    col(DOC).insert_one(dict(doc))
    col(EMP).update_one({"EMP_ID": emp_id}, {"$set": {"FACE_DOC_ID": doc["DOC_ID"]}})
    return doc["DOC_ID"]


def face_image(emp_id):
    import base64
    d = col(DOC).find_one({"EMP_ID": emp_id, "DOC_TYPE": FACE}, NO_ID)
    return base64.b64decode(d["DATA"]) if d else None


def rate_on(emp, day):
    """The day rate on `day`: RATE_AFTER once probation has ended (when set), else DAY_RATE."""
    day = _day(day)
    end = emp.get("PROBATION_END")
    if emp.get("RATE_AFTER") and end and day > _day(end):
        return float(emp["RATE_AFTER"])
    return float(emp.get("DAY_RATE") or 0)


def probation_state(emp, today=None):
    """'on' (in probation, days left), 'due' (ends within 7 days), 'done' or None (no probation)."""
    if not emp.get("PROBATION_END") or not emp.get("PROBATION_DAYS"):
        return None, 0
    left = (_day(emp["PROBATION_END"]) - (today or today_local())).days
    if left < 0:
        return "done", 0
    return ("due" if left <= 7 else "on"), left


# ---------- attendance ----------
def attendance(branch_id, day):
    """{EMP_ID: row} of one day."""
    return {a["EMP_ID"]: a for a in col(ATT).find({"BRANCH_ID": branch_id, "WORK_DATE": _day(day).isoformat()}, NO_ID)}


def is_locked(branch_id, day):
    """A day inside a confirmed pay period cannot be changed (the pay is already worked out)."""
    pid = period_of(_day(day))
    return col(PAY).count_documents({"BRANCH_ID": branch_id, "PERIOD": pid, "STATUS": CONFIRMED}) > 0


def save_day(branch_id, day, form, ope_user):
    """The supervisor's ticks for one day: ST_<EMP_ID> status (blank = not recorded), OT_<EMP_ID>, OTH_<EMP_ID>."""
    day = _day(day)
    if day > today_local() + timedelta(days=1):
        raise ValidationError("hrErrFuture")
    if is_locked(branch_id, day):
        raise ValidationError("hrErrLocked")
    saved = 0
    for emp in employees(branch_id, include_resigned=True):
        key = emp["EMP_ID"]
        if "ST_" + key not in form:
            continue
        status = (form.get("ST_" + key) or "").strip().upper()
        where = {"BRANCH_ID": branch_id, "WORK_DATE": day.isoformat(), "EMP_ID": key}
        if not status:
            col(ATT).delete_many(where)
            continue
        if status not in STATUSES:
            raise ValidationError("hrErrStatus")
        ot = _num(form.get("OT_" + key), 0, 16, "hrErrOt", 0) or 0
        ot_hol = _num(form.get("OTH_" + key), 0, 16, "hrErrOt", 0) or 0
        if status in ("K", "A", "S", "L", "U"):
            ot = ot_hol = 0
        row = {"STATUS": status, "OT_HRS": ot, "OT_HOL_HRS": ot_hol, "DAY_RATE": rate_on(emp, day),
               "NOTE": clean_text(form.get("NT_" + key), 100), "OPE_USER": ope_user, "LAST_UPDATE": now_utc()}
        old = col(ATT).find_one(where, NO_ID)
        if old and old.get("LEAVE_ID") and old.get("STATUS") != status:      # update 199: changed by hand
            row.update({"LEAVE_ID": None, "LEAVE_TYPE": None})
        if old:
            col(ATT).update_one(where, {"$set": row})
        else:
            row.update(where)
            row["REGIST_DATE"] = now_utc()
            col(ATT).insert_one(row)
        saved += 1
    return saved


# ---------- advances ----------
def add_advance(branch_id, form, ope_user):
    emp = employee(form.get("EMP_ID"))
    if not emp or emp["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    amount = _num(form.get("AMOUNT"), 1, 1000000, "hrErrAmount")
    if amount is None:
        raise ValidationError("hrErrAmount")
    day = _day(form.get("ADV_DATE") or today_local().isoformat())
    doc = {"ADV_ID": "AV%05d" % Counter.next("ADVANCE"), "BRANCH_ID": branch_id, "EMP_ID": emp["EMP_ID"],
           "ADV_DATE": day.isoformat(), "AMOUNT": amount, "NOTE": clean_text(form.get("NOTE"), 100), "PAY_ID": None}
    doc.update(audit_new(ope_user))
    col(ADV).insert_one(dict(doc))
    from .account import Account                        # update 192: the cash paid out goes to Account
    from ..i18n import t_in
    Account.post_hr(branch_id, amount, "%s %s (%s)" % (t_in("th", "hrAcctAdvance"), emp.get("EMP_NAME") or emp["EMP_ID"], emp["EMP_ID"]),
                    doc["ADV_ID"], ope_user, day)
    return doc


def open_advances(branch_id, until=None):
    find = {"BRANCH_ID": branch_id, "PAY_ID": None}
    rows = list(col(ADV).find(find, NO_ID))
    if until:
        rows = [a for a in rows if a["ADV_DATE"] <= _day(until).isoformat()]
    return sorted(rows, key=lambda a: (a["ADV_DATE"], a["ADV_ID"]))


def delete_advance(branch_id, adv_id, ope_user=None):
    adv = col(ADV).find_one({"ADV_ID": adv_id, "BRANCH_ID": branch_id}, NO_ID)
    if not adv or adv.get("PAY_ID"):
        raise ValidationError("hrErrAdvance")
    col(ADV).delete_one({"ADV_ID": adv_id})
    from .account import Account                        # update 192
    Account.remove_hr(branch_id, [adv_id], ope_user or "system")


# ---------- pay periods ----------
def period_of(day):
    day = _day(day)
    return "%04d-%02d-%d" % (day.year, day.month, 1 if day.day <= 15 else 2)


def period_bounds(pid):
    m = re.match(r"^(\d{4})-(\d{2})-([12])$", pid or "")
    if not m:
        raise ValidationError("hrErrPeriod")
    year, month, half = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not 1 <= month <= 12:
        raise ValidationError("hrErrPeriod")
    last = calendar.monthrange(year, month)[1]
    return (date(year, month, 1), date(year, month, 15)) if half == 1 else (date(year, month, 16), date(year, month, last))


def period_step(pid, step):
    start, end = period_bounds(pid)
    return period_of(end + timedelta(days=1)) if step > 0 else period_of(start - timedelta(days=1))


def settings(branch_id):
    b = col("AOIMS_SYSPARAM").find_one({"BRANCH_ID": branch_id}, NO_ID) or {}
    rate = b.get("SYSP_SSO_RATE")
    cap = b.get("SYSP_SSO_MAX")
    out = {"sso_rate": SSO_RATE if rate is None else float(rate), "sso_max": SSO_MAX if cap is None else float(cap)}
    for t, d in LEAVE_DEFAULTS.items():                 # update 199: paid leave days a year
        v = b.get("SYSP_LEAVE_" + t)
        out["leave_" + t] = d if v is None else float(v)
    return out


def save_settings(branch_id, form, ope_user):
    rate = _num(form.get("SYSP_SSO_RATE"), 0, 20, "hrErrSso")
    cap = _num(form.get("SYSP_SSO_MAX"), 0, 100000, "hrErrSso")
    values = {"SYSP_SSO_RATE": SSO_RATE if rate is None else rate, "SYSP_SSO_MAX": SSO_MAX if cap is None else cap,
              "OPE_USER": ope_user, "LAST_UPDATE": now_utc()}
    for t, d in LEAVE_DEFAULTS.items():                 # update 199
        if "SYSP_LEAVE_" + t in form:
            v = _num(form.get("SYSP_LEAVE_" + t), 0, 365, "hrErrLeaveQuota")
            values["SYSP_LEAVE_" + t] = d if v is None else v
    col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": branch_id}, {"$set": values})


def _sick_used_before(emp_id, start):
    """Paid sick days already used this calendar year before `start`."""
    return leave_used(emp_id, start.year, "S", before=start)


def _leave_of(a):
    """(leave type, leave days) of one attendance row: a full leave day (S/K/L/U) or a half day (H + LEAVE_TYPE)."""
    if a["STATUS"] in LEAVE_TYPES:
        return a["STATUS"], 1.0
    if a["STATUS"] == "H" and a.get("LEAVE_TYPE") in LEAVE_TYPES:
        return a["LEAVE_TYPE"], 0.5
    return None, 0.0


def leave_used(emp_id, year, ltype, before=None):
    """Leave days of one type taken in a calendar year (from the attendance, so ticks and approved leave count)."""
    first, last = date(year, 1, 1).isoformat(), (before.isoformat() if before else date(year + 1, 1, 1).isoformat())
    total = 0.0
    for a in col(ATT).find({"EMP_ID": emp_id, "WORK_DATE": {"$gte": first, "$lt": last}}, NO_ID):
        t, d = _leave_of(a)
        if t == ltype:
            total += d
    return total


def leave_quota(emp, year, branch_id=None, cfg=None):
    """Paid days a year per type; annual leave only once the worker has worked a year (at the end of `year`)."""
    cfg = cfg or settings(branch_id or emp.get("BRANCH_ID"))
    out = {t: cfg["leave_" + t] for t in PAID_LEAVE}
    start = emp.get("START_DATE")
    try:
        one_year = _day(start).replace(year=_day(start).year + 1) if start else None
    except ValueError:                                  # 29 Feb
        one_year = _day(start) + timedelta(days=365)
    if not one_year or one_year > date(year, 12, 31):
        out["L"] = 0.0
    return out


def _sso_used_in_month(emp_id, pid):
    """Social security already deducted for the first half when working out the second half of the month."""
    if not pid.endswith("-2"):
        return 0.0
    first = col(PAY).find_one({"EMP_ID": emp_id, "PERIOD": pid[:-1] + "1", "STATUS": CONFIRMED}, NO_ID)
    return float((first or {}).get("SSO") or 0)


def compute(branch_id, pid):
    """The pay of every worker with attendance (or an open advance) in the period. Confirmed periods come from
    AOITS_PAYROLL as saved; others are worked out now. Returns {"period", "from", "to", "confirmed", "rows", "total"}."""
    start, end = period_bounds(pid)
    saved = list(col(PAY).find({"BRANCH_ID": branch_id, "PERIOD": pid, "STATUS": CONFIRMED}, NO_ID))
    if saved:
        rows = sorted(saved, key=lambda r: r.get("EMP_NAME") or "")
        return {"period": pid, "from": start, "to": end, "confirmed": True, "rows": rows, "total": _total(rows)}
    cfg = settings(branch_id)
    att = {}
    for a in col(ATT).find({"BRANCH_ID": branch_id, "WORK_DATE": {"$gte": start.isoformat(), "$lte": end.isoformat()}}, NO_ID):
        att.setdefault(a["EMP_ID"], []).append(a)
    advances = {}
    for a in open_advances(branch_id, end):
        advances.setdefault(a["EMP_ID"], []).append(a)
    rows = []
    for emp_id in sorted(set(att) | set(advances)):
        emp = employee(emp_id) or {"EMP_ID": emp_id, "EMP_NAME": emp_id}
        days = sorted(att.get(emp_id, []), key=lambda a: a["WORK_DATE"])
        quota = leave_quota(emp, start.year, branch_id, cfg)       # update 199: sick / business / annual paid days
        left = {t: max(0.0, quota[t] - leave_used(emp_id, start.year, t, before=start)) for t in PAID_LEAVE}
        count = {s: 0.0 for s in STATUSES}
        wage = ot_pay = ot_hrs = ot_hol_hrs = 0.0
        unpaid_sick = unpaid_leave = 0.0
        for a in days:
            rate, status = float(a.get("DAY_RATE") or 0), a["STATUS"]
            count[status] = count.get(status, 0) + 1
            part = DAY_PART.get(status, 0.0)
            ltype, ldays = _leave_of(a)
            if ltype in PAID_LEAVE:
                paid = min(ldays, left[ltype])
                left[ltype] -= paid
                unpaid = ldays - paid
                part = (0.5 if status == "H" else 0.0) + paid
                if unpaid:
                    unpaid_leave += unpaid
                    if ltype == "S":
                        unpaid_sick += unpaid
            wage += rate * part
            hourly = rate / HOURS_PER_DAY
            ot_hrs += a.get("OT_HRS") or 0
            ot_hol_hrs += a.get("OT_HOL_HRS") or 0
            ot_pay += hourly * OT_X * (a.get("OT_HRS") or 0) + hourly * OT_HOL_X * (a.get("OT_HOL_HRS") or 0)
        wage, ot_pay = round_half_up(wage, 2), round_half_up(ot_pay, 2)
        gross = round_half_up(wage + ot_pay, 2)
        sso = 0.0
        if emp.get("SSO_FLG", True) and wage > 0:
            room = max(0.0, cfg["sso_max"] - _sso_used_in_month(emp_id, pid))
            sso = min(round_half_up(wage * cfg["sso_rate"] / 100.0, 0), room)
        available, adv_total, adv_ids = gross - sso, 0.0, []
        for a in advances.get(emp_id, []):                 # whole advances, oldest first, while the pay covers them
            if adv_total + a["AMOUNT"] <= available + 0.001:
                adv_total += a["AMOUNT"]
                adv_ids.append(a["ADV_ID"])
        adv_left = round_half_up(sum(a["AMOUNT"] for a in advances.get(emp_id, [])) - adv_total, 2)
        rows.append({"EMP_ID": emp_id, "EMP_NAME": emp.get("EMP_NAME"), "NICK_NAME": emp.get("NICK_NAME"),
                     "DAYS_P": count["P"], "DAYS_H": count["H"], "DAYS_W": count["W"], "DAYS_S": count["S"],
                     "DAYS_K": count["K"], "DAYS_L": count["L"], "DAYS_U": count["U"], "DAYS_A": count["A"],
                     "SICK_UNPAID": unpaid_sick, "LEAVE_UNPAID": unpaid_leave,
                     "WORK_DAYS": count["P"] + count["H"] * 0.5 + count["W"],
                     "WAGE": wage, "OT_HRS": round_half_up(ot_hrs, 2), "OT_HOL_HRS": round_half_up(ot_hol_hrs, 2), "OT_PAY": ot_pay,
                     "GROSS": gross, "SSO": sso, "SSO_EMPLOYER": sso, "ADVANCE": round_half_up(adv_total, 2), "ADV_IDS": adv_ids,
                     "ADV_LEFT": adv_left, "NET": round_half_up(gross - sso - adv_total, 2),
                     "BANK_NAME": emp.get("BANK_NAME"), "BANK_ACCT": emp.get("BANK_ACCT")})
    rows.sort(key=lambda r: r.get("EMP_NAME") or "")
    return {"period": pid, "from": start, "to": end, "confirmed": False, "rows": rows, "total": _total(rows)}


def _total(rows):
    keys = ("WAGE", "OT_PAY", "GROSS", "SSO", "SSO_EMPLOYER", "ADVANCE", "NET")
    return {k: round_half_up(sum(r.get(k) or 0 for r in rows), 2) for k in keys}


def confirm(branch_id, pid, ope_user):
    """Saves the period's pay (the payslips) and marks the advances it deducts. Attendance in it is then locked."""
    result = compute(branch_id, pid)
    if result["confirmed"]:
        raise ValidationError("hrErrConfirmed")
    if today_local() < result["to"]:                  # update 184: a period is paid after its last day, not before
        raise ValidationError("hrErrNotEnded", date=result["to"].strftime("%d/%m/%Y"))
    if not result["rows"]:
        raise ValidationError("hrErrNothing")
    stamp = now_utc()
    for r in result["rows"]:
        doc = dict(r)
        doc.update({"PAY_ID": "PY%s-%s" % (pid.replace("-", ""), r["EMP_ID"]), "BRANCH_ID": branch_id, "PERIOD": pid,
                    "FROM_DATE": result["from"].isoformat(), "TO_DATE": result["to"].isoformat(), "STATUS": CONFIRMED,
                    "OPE_USER": ope_user, "REGIST_DATE": stamp, "LAST_UPDATE": stamp})
        col(PAY).delete_many({"PAY_ID": doc["PAY_ID"]})
        col(PAY).insert_one(doc)
        if r["ADV_IDS"]:
            col(ADV).update_many({"ADV_ID": {"$in": r["ADV_IDS"]}}, {"$set": {"PAY_ID": doc["PAY_ID"]}})
    _post_period(branch_id, pid, result, ope_user)
    return len(result["rows"])


def _period_refs(pid):
    return ("PAY-" + pid, "SSO-" + pid)


def _post_period(branch_id, pid, result, ope_user):
    """update 192: payday in Account - the net pay of everyone, and social security (worker 5% + mill 5%) for the
    office. Advances were posted when they were paid. Dated the period's last day."""
    from .account import Account
    from ..i18n import t_in
    span = "%s - %s" % (result["from"].strftime("%d/%m"), result["to"].strftime("%d/%m/%Y"))
    net = round_half_up(sum(r.get("NET") or 0 for r in result["rows"]), 2)
    sso = round_half_up(sum((r.get("SSO") or 0) + (r.get("SSO_EMPLOYER") or 0) for r in result["rows"]), 2)
    pay_ref, sso_ref = _period_refs(pid)
    n = len(result["rows"])
    Account.post_hr(branch_id, net, t_in("th", "hrAcctWages").replace("{span}", span).replace("{n}", str(n)), pay_ref, ope_user, result["to"])
    Account.post_hr(branch_id, sso, t_in("th", "hrAcctSso").replace("{span}", span), sso_ref, ope_user, result["to"])


def unconfirm(branch_id, pid, ope_user=None):
    """Opens a confirmed period again (a mistake found): payslips removed, its advances open again."""
    rows = list(col(PAY).find({"BRANCH_ID": branch_id, "PERIOD": pid, "STATUS": CONFIRMED}, NO_ID))
    if not rows:
        raise ValidationError("hrErrNotConfirmed")
    second = period_step(pid, 1) if pid.endswith("-1") else None
    if second and col(PAY).count_documents({"BRANCH_ID": branch_id, "PERIOD": second, "STATUS": CONFIRMED}):
        raise ValidationError("hrErrLaterConfirmed")          # the second half's social security used this one
    ids = [r["PAY_ID"] for r in rows]
    col(ADV).update_many({"PAY_ID": {"$in": ids}}, {"$set": {"PAY_ID": None}})
    col(PAY).delete_many({"PAY_ID": {"$in": ids}})
    from .account import Account                        # update 192: payday entries taken back
    Account.remove_hr(branch_id, _period_refs(pid), ope_user or "system")


def payslip(pay_id):
    return col(PAY).find_one({"PAY_ID": pay_id}, NO_ID)


def draft_slip(emp_id, pid, branch_id=None):
    """update 186/190: the payslip of a period not confirmed yet, worked out from today's attendance (nothing saved).
    None when the worker has nothing in that period, or the period is already confirmed."""
    emp = employee(emp_id)
    if not emp or (branch_id and emp["BRANCH_ID"] != branch_id):
        return None
    try:
        r = compute(emp["BRANCH_ID"], pid)
    except Exception:                                     # noqa: BLE001 - a bad period id
        return None
    if r["confirmed"]:
        return None
    p = next((dict(x) for x in r["rows"] if x["EMP_ID"] == emp_id), None)
    if p:
        p.update({"FROM_DATE": r["from"].isoformat(), "TO_DATE": r["to"].isoformat(), "PERIOD": pid, "DRAFT": True,
                  "BRANCH_ID": emp["BRANCH_ID"], "PAY_ID": None,
                  "BANK_NAME": p.get("BANK_NAME") or emp.get("BANK_NAME"), "BANK_ACCT": p.get("BANK_ACCT") or emp.get("BANK_ACCT")})
    return p


# ---------- update 182: identity documents ----------
def _jpeg(data):
    """Any phone photo -> JPEG at most 1600 px (readable, a few hundred KB). ValidationError if it is no picture."""
    import io
    try:
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        raise ValidationError("hrErrPhoto")
    scale = min(1.0, 1600.0 / max(img.size))
    if scale < 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def add_doc(emp_id, branch_id, doc_type, data, ope_user):
    import base64
    emp = employee(emp_id)
    if not emp or emp["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    if not data or len(data) > DOC_MAX_BYTES:
        raise ValidationError("hrErrPhoto")
    if col(DOC).count_documents({"EMP_ID": emp["EMP_ID"], "DOC_TYPE": {"$ne": FACE}}) >= DOC_MAX_PER_EMP:
        raise ValidationError("hrErrDocMax", n=DOC_MAX_PER_EMP)
    jpeg = _jpeg(data)
    doc = {"DOC_ID": "ED%05d" % Counter.next("EMPDOC"), "EMP_ID": emp["EMP_ID"], "BRANCH_ID": branch_id,
           "DOC_TYPE": doc_type if doc_type in DOC_TYPES else "ID", "MIME": "image/jpeg", "SIZE": len(jpeg),
           "DATA": base64.b64encode(jpeg).decode("ascii")}
    doc.update(audit_new(ope_user))
    col(DOC).insert_one(dict(doc))
    return doc["DOC_ID"]


def docs(emp_id):
    """The documents of a worker, without the picture."""
    rows = [d for d in col(DOC).find({"EMP_ID": emp_id}, {"_id": 0, "DATA": 0}) if d.get("DOC_TYPE") != FACE]
    return sorted(rows, key=lambda d: d["DOC_ID"])


def doc_image(doc_id, branch_id):
    import base64
    d = col(DOC).find_one({"DOC_ID": doc_id, "BRANCH_ID": branch_id}, NO_ID)
    return (base64.b64decode(d["DATA"]), d["MIME"]) if d else (None, None)


def delete_doc(doc_id, branch_id):
    col(DOC).delete_one({"DOC_ID": doc_id, "BRANCH_ID": branch_id})


DOC_SYSTEM = ("You read a photo of an identity document of a worker in Thailand: a Thai ID card (บัตรประจำตัวประชาชน), "
              "a passport, or a work permit / pink card (ใบอนุญาตทำงาน, บัตรชมพู) of a worker from Myanmar, Laos or "
              "Cambodia. Reply with one JSON object only, no other text. Keys (leave out what is not on the document): "
              "DOC_TYPE: ID (Thai ID card), PP (passport) or WP (work permit / pink card). FULL_NAME: the name in Thai as "
              "printed, with the title (นาย / นาง / นางสาว). NAME_EN: the name in English as printed. DOC_NO: the document "
              "number as printed (13 digits for a Thai ID, keep the dashes / spaces out). BIRTH_DATE and EXPIRY_DATE: "
              "YYYY-MM-DD in the Gregorian calendar (Thai documents use the Buddhist year: subtract 543, e.g. 2528 -> "
              "1985; Thai month names: ม.ค. 01 ... ธ.ค. 12). ADDRESS: the address printed on the document, in Thai, as one "
              "line. NATIONALITY: in Thai (ไทย / เมียนมา / ลาว / กัมพูชา). Never invent a value that you cannot read.")


def read_doc(data, mime):
    """A photo of an ID card / passport / work permit -> form fields, read online (never on the NUC)."""
    from . import voice
    if not data or len(data) > DOC_MAX_BYTES:
        raise ValueError("hrErrPhoto")
    try:
        jpeg = _jpeg(data)
    except ValidationError:
        raise ValueError("hrErrPhoto")
    found, engine = voice.read_image_online(jpeg, "image/jpeg", DOC_SYSTEM, "Read this identity document.")
    out = {}
    if found.get("FULL_NAME"):
        out["EMP_NAME"] = clean_text(str(found["FULL_NAME"]), 100)
    for src, key, size in (("NAME_EN", "NAME_EN", 100), ("DOC_NO", "DOC_NO", 30), ("ADDRESS", "ADDRESS", 300),
                           ("NATIONALITY", "NATIONALITY", 30)):
        if found.get(src):
            out[key] = clean_text(str(found[src]), size)
    if out.get("DOC_NO"):
        out["DOC_NO"] = re.sub(r"[\s-]", "", out["DOC_NO"]) if (found.get("DOC_TYPE") or "").upper() == "ID" else out["DOC_NO"]
    if str(found.get("DOC_TYPE") or "").upper() in DOC_TYPES:
        out["DOC_TYPE"] = str(found["DOC_TYPE"]).upper()
    for src, key in (("BIRTH_DATE", "BIRTH_DATE"), ("EXPIRY_DATE", "DOC_EXPIRY")):
        value = str(found.get(src) or "")[:10]
        try:
            d = datetime.strptime(value, "%Y-%m-%d").date()
            if d.year > 2400:                                # still in the Buddhist year
                d = d.replace(year=d.year - 543)
            out[key] = d.isoformat()
        except ValueError:
            pass
    if not out:
        raise ValueError("phNothing")
    return out, engine


# ---------- update 182: payslip to the worker's LINE ----------
def line_ticket(emp_id):
    from . import line_link
    return line_link.ticket_url(emp_id)


def line_unlink(emp_id, branch_id):
    col(EMP).update_one({"EMP_ID": emp_id, "BRANCH_ID": branch_id},
                        {"$set": {"LINE_USER_ID": None, "LINE_LINK_DATE": None, "LINE_DISPLAY_NAME": None}})


def send_payslip_line(pay_id, browser_origin=None, slip=None):
    """The payslip as a LINE card (same look as the receipt) to the worker's LINE. Returns a text key."""
    from . import line_flex, notify
    from ..i18n import t_in
    p = slip or payslip(pay_id)                       # update 190: slip = a draft (not confirmed, not saved)
    if not p:
        return "hrErrPayslip"
    draft = bool(p.get("DRAFT"))
    emp = employee(p["EMP_ID"]) or {}
    user_id = (emp.get("LINE_USER_ID") or "").strip()
    if not notify.configured():
        return "lnNotConfigured"
    if not notify.USER_ID.match(user_id):
        return "hrLineNotLinked"
    money = lambda v: "{:,.2f}".format(v or 0)
    th = lambda k: t_in("th", k)
    period = "%s/%s - %s/%s/%s" % (p["FROM_DATE"][8:10], p["FROM_DATE"][5:7], p["TO_DATE"][8:10], p["TO_DATE"][5:7], p["TO_DATE"][:4])
    lines = [(th("hrSlipDays").replace("{n}", "%g" % (p.get("WORK_DAYS") or 0)), "", None, money(p.get("WAGE")))]
    if p.get("OT_PAY"):
        lines.append(("OT %g h" % ((p.get("OT_HRS") or 0) + (p.get("OT_HOL_HRS") or 0)), "", None, money(p.get("OT_PAY"))))
    if p.get("SSO"):
        lines.append((th("hrSso"), "", None, "-" + money(p.get("SSO"))))
    if p.get("ADVANCE"):
        lines.append((th("hrAdvance"), "", None, "-" + money(p.get("ADVANCE"))))
    title = th("hrSlipTitle") + (" (%s)" % th("hrDraft") if draft else "")
    if draft:
        lines.append((th("hrDraftNote"), "", None, ""))
    flex = line_flex.receipt(title, p["EMP_ID"], p.get("EMP_NAME") or p["EMP_ID"], period, lines, money(p.get("NET")),
                             notify.public_base(browser_origin),
                             {"no": th("fieldCode"), "customer": th("hrName"), "date": th("hrSlipPaidFor"), "total": th("hrNet")})
    text = th("hrSlipLineText").replace("{name}", p.get("EMP_NAME") or "").replace("{period}", period).replace("{net}", money(p.get("NET")))
    if draft:
        text = "(%s) " % th("hrDraft") + text
    problem = notify._push(user_id, text, flex=flex)
    if draft:
        return "hrSlipLineSent" if problem is None else notify.reason_key(problem)
    col(PAY).update_one({"PAY_ID": pay_id}, {"$set": {"LINE_SENT": now_utc() if problem is None else None,
                                                      "LINE_ERROR": None if problem is None else problem[:200]}})
    return "hrSlipLineSent" if problem is None else notify.reason_key(problem)


# ---------- update 185: the employee card to the worker's LINE ----------
def card_token(emp_id):
    import hashlib
    import hmac
    from flask import current_app
    key = (current_app.config.get("SECRET_KEY") or "aoi").encode("utf-8")
    return hmac.new(key, ("empcard:" + emp_id).encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def send_card_line(emp_id, browser_origin=None):
    """The employee card picture (same as the 80 mm print) to the worker's LINE. LINE fetches the picture from the
    public https address (AOI_PUBLIC_URL, e.g. the ngrok address). Returns a text key."""
    from flask import url_for
    from . import notify
    from ..i18n import t_in
    emp = employee(emp_id)
    if not emp:
        return "hrErrEmp"
    user_id = (emp.get("LINE_USER_ID") or "").strip()
    if not notify.configured():
        return "lnNotConfigured"
    if not notify.USER_ID.match(user_id):
        return "hrLineNotLinked"
    base = notify.public_base(browser_origin)
    if not base:
        return "hrCardNoPublic"
    url = base + url_for("line_api.employee_card", emp_id=emp_id, t=card_token(emp_id), v=emp.get("FACE_DOC_ID") or "0")
    text = t_in("th", "hrCardLineText").replace("{name}", emp.get("EMP_NAME") or emp_id).replace("{id}", emp_id)
    problem = notify._push(user_id, text, image_url=url)
    return "hrCardLineSent" if problem is None else notify.reason_key(problem)


# ---------- update 183: payslip by e-mail ----------
def send_payslip_email(pay_id):
    """The payslip to the worker's e-mail: the slip picture (like the 80 mm print) attached and a short table. Text key."""
    import io
    from . import mailer, printing
    from ..i18n import t_in
    p = payslip(pay_id)
    if not p:
        return "hrErrPayslip"
    emp = employee(p["EMP_ID"]) or {}
    to = (emp.get("EMAIL") or "").strip()
    if not mailer.configured():
        return "mlOff"
    if not to:
        return "hrNoEmail"
    th = lambda k: t_in("th", k)
    money = lambda v: "{:,.2f}".format(v or 0)
    period = "%s/%s - %s/%s/%s" % (p["FROM_DATE"][8:10], p["FROM_DATE"][5:7], p["TO_DATE"][8:10], p["TO_DATE"][5:7], p["TO_DATE"][:4])
    rows = [(th("hrSlipDays").replace("{n}", "%g" % (p.get("WORK_DAYS") or 0)), money(p.get("WAGE")))]
    if p.get("OT_PAY"):
        rows.append(("OT %g h" % ((p.get("OT_HRS") or 0) + (p.get("OT_HOL_HRS") or 0)), money(p.get("OT_PAY"))))
    rows.append((th("hrGross"), money(p.get("GROSS"))))
    if p.get("SSO"):
        rows.append((th("hrSso"), "-" + money(p.get("SSO"))))
    if p.get("ADVANCE"):
        rows.append((th("hrAdvance"), "-" + money(p.get("ADVANCE"))))
    rows.append((th("hrNet"), money(p.get("NET")) + " THB"))
    from html import escape
    name = p.get("EMP_NAME") or p["EMP_ID"]
    text = "%s\n%s %s (%s)\n%s %s\n\n%s\n\nAOI Labs" % (th("hrSlipTitle"), th("hrName"), name, p["EMP_ID"], th("hrSlipPaidFor"), period,
                                                       "\n".join("%s: %s" % r for r in rows))
    html = ("<div style=\"font-family:sans-serif\"><h2>%s</h2><p>%s<br>%s %s</p><table cellpadding=\"6\" style=\"border-collapse:collapse\">%s</table>"
            "<p style=\"color:#666\">AOI Labs</p></div>") % (
        escape(th("hrSlipTitle")), escape("%s (%s)" % (name, p["EMP_ID"])), escape(th("hrSlipPaidFor")), escape(period),
        "".join("<tr><td style=\"border-bottom:1px solid #ddd\">%s</td><td style=\"border-bottom:1px solid #ddd;text-align:right\"><b>%s</b></td></tr>"
                % (escape(a), escape(b)) for a, b in rows))
    attachments = []
    try:
        img, _label = printing.render("payslip", pay_id)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        attachments.append(("payslip-%s-%s.png" % (p["EMP_ID"], p["PERIOD"]), "image/png", buf.getvalue()))
    except Exception:                                       # the e-mail goes without the picture
        pass
    problem = mailer.send(to, "%s %s %s" % (th("hrSlipTitle"), name, period), text, html, attachments)
    col(PAY).update_one({"PAY_ID": pay_id}, {"$set": {"EMAIL_SENT": now_utc() if problem is None else None, "EMAIL_ERROR": problem}})
    return "hrSlipEmailSent" if problem is None else problem


# ---------- update 199: leave requests (entered by the supervisor / HR, approved by a manager) ----------
def _leave_days(frm, to, part):
    return 0.5 if part in ("AM", "PM") else float((to - frm).days + 1)


def add_leave(branch_id, form, ope_user, photo=None, approve_now=False):
    emp = employee(form.get("EMP_ID"))
    if not emp or emp["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    ltype = form.get("LEAVE_TYPE")
    if ltype not in LEAVE_TYPES:
        raise ValidationError("lvErrType")
    frm = _day(form.get("FROM_DATE"))
    to = _day(form.get("TO_DATE") or form.get("FROM_DATE"))
    if to < frm or (to - frm).days > 60:
        raise ValidationError("lvErrDates")
    part = form.get("PART") if form.get("PART") in ("FULL", "AM", "PM") else "FULL"
    if part != "FULL" and to != frm:
        raise ValidationError("lvErrHalf")
    for d in range((to - frm).days + 1):
        if is_locked(branch_id, frm + timedelta(days=d)):
            raise ValidationError("hrErrLocked")
    clash = [x for x in col(LEAVE_COL).find({"EMP_ID": emp["EMP_ID"], "STATUS": {"$in": ["P", "A"]}}, NO_ID)
             if not (x["TO_DATE"] < frm.isoformat() or x["FROM_DATE"] > to.isoformat())]
    if clash:
        raise ValidationError("lvErrOverlap", id=clash[0]["LEAVE_ID"])
    doc = {"LEAVE_ID": "LV%06d" % Counter.next("LEAVE"), "BRANCH_ID": branch_id, "EMP_ID": emp["EMP_ID"],
           "EMP_NAME": emp.get("EMP_NAME"), "LEAVE_TYPE": ltype, "FROM_DATE": frm.isoformat(), "TO_DATE": to.isoformat(),
           "PART": part, "DAYS": _leave_days(frm, to, part), "REASON": clean_text(form.get("REASON"), 255),
           "ATTACH": None, "STATUS": "P", "APPROVER": None, "APPROVE_DATE": None, "REJECT_REASON": None, "LINE_SENT": None}
    if photo:
        import base64
        if len(photo) > 5 * 1024 * 1024:
            raise ValidationError("lvErrFile")
        doc["ATTACH"] = base64.b64encode(_jpeg(photo)).decode("ascii")
    doc.update(audit_new(ope_user))
    col(LEAVE_COL).insert_one(dict(doc))
    if approve_now:
        approve_leave(branch_id, doc["LEAVE_ID"], ope_user)
    return leave(doc["LEAVE_ID"])


def leave(leave_id):
    return col(LEAVE_COL).find_one({"LEAVE_ID": leave_id}, NO_ID)


def leaves(branch_id, emp_id=None, year=None, status=None, limit=200):
    find = {"BRANCH_ID": branch_id}
    if emp_id:
        find["EMP_ID"] = emp_id
    rows = []
    for r in col(LEAVE_COL).find(find, NO_ID):
        if (not year or r["FROM_DATE"][:4] == str(year)) and (not status or r["STATUS"] in status):
            r["HAS_ATTACH"] = bool(r.pop("ATTACH", None))
            rows.append(r)
    return sorted(rows, key=lambda r: (r["STATUS"] != "P", r["FROM_DATE"]), reverse=False)[:limit]


def approve_leave(branch_id, leave_id, ope_user):
    """Fills the attendance of every day of the leave (full day: S/K/L/U; half day: H + LEAVE_TYPE)."""
    lv = leave(leave_id)
    if not lv or lv["BRANCH_ID"] != branch_id or lv["STATUS"] != "P":
        raise ValidationError("lvErrState")
    frm, to = _day(lv["FROM_DATE"]), _day(lv["TO_DATE"])
    days = [frm + timedelta(days=d) for d in range((to - frm).days + 1)]
    if any(is_locked(branch_id, d) for d in days):
        raise ValidationError("hrErrLocked")
    emp = employee(lv["EMP_ID"]) or {}
    for d in days:
        where = {"BRANCH_ID": branch_id, "WORK_DATE": d.isoformat(), "EMP_ID": lv["EMP_ID"]}
        half = lv["PART"] in ("AM", "PM")
        row = {"STATUS": "H" if half else lv["LEAVE_TYPE"], "LEAVE_TYPE": lv["LEAVE_TYPE"], "LEAVE_ID": leave_id,
               "OT_HRS": 0, "OT_HOL_HRS": 0, "DAY_RATE": rate_on(emp, d) if emp else 0,
               "NOTE": ("%s %s" % (leave_id, lv.get("REASON") or ""))[:100], "OPE_USER": ope_user, "LAST_UPDATE": now_utc()}
        if col(ATT).find_one(where, NO_ID):
            col(ATT).update_one(where, {"$set": row})
        else:
            row.update(where, REGIST_DATE=now_utc())
            col(ATT).insert_one(row)
    col(LEAVE_COL).update_one({"LEAVE_ID": leave_id}, {"$set": {"STATUS": "A", "APPROVER": ope_user, "APPROVE_DATE": now_utc()}})
    _leave_line(leave(leave_id))
    return leave(leave_id)


def reject_leave(branch_id, leave_id, ope_user, reason):
    lv = leave(leave_id)
    if not lv or lv["BRANCH_ID"] != branch_id or lv["STATUS"] != "P":
        raise ValidationError("lvErrState")
    col(LEAVE_COL).update_one({"LEAVE_ID": leave_id}, {"$set": {"STATUS": "R", "APPROVER": ope_user, "APPROVE_DATE": now_utc(),
                                                                 "REJECT_REASON": clean_text(reason, 200)}})
    _leave_line(leave(leave_id))


def cancel_leave(branch_id, leave_id, ope_user):
    """A pending or approved leave is cancelled; the attendance it filled is removed (not in a confirmed period)."""
    lv = leave(leave_id)
    if not lv or lv["BRANCH_ID"] != branch_id or lv["STATUS"] not in ("P", "A"):
        raise ValidationError("lvErrState")
    if lv["STATUS"] == "A":
        rows = list(col(ATT).find({"LEAVE_ID": leave_id}, NO_ID))
        if any(is_locked(branch_id, r["WORK_DATE"]) for r in rows):
            raise ValidationError("hrErrLocked")
        col(ATT).delete_many({"LEAVE_ID": leave_id})
    col(LEAVE_COL).update_one({"LEAVE_ID": leave_id}, {"$set": {"STATUS": "C", "LAST_UPDATE": now_utc(), "OPE_USER": ope_user}})


def leave_attach(leave_id, branch_id):
    import base64
    lv = col(LEAVE_COL).find_one({"LEAVE_ID": leave_id, "BRANCH_ID": branch_id}, NO_ID)
    return base64.b64decode(lv["ATTACH"]) if lv and lv.get("ATTACH") else None


def leave_summary(emp, year):
    """Per type: quota (paid days), used (attendance), pending (requests not approved yet), remaining."""
    quota = leave_quota(emp, year)
    pending = {t: 0.0 for t in LEAVE_TYPES}
    for r in col(LEAVE_COL).find({"EMP_ID": emp["EMP_ID"], "STATUS": "P"}, {"_id": 0, "ATTACH": 0}):
        if r["FROM_DATE"][:4] == str(year):
            pending[r["LEAVE_TYPE"]] += float(r.get("DAYS") or 0)
    out = []
    for t in LEAVE_TYPES:
        used = leave_used(emp["EMP_ID"], year, t)
        q = quota.get(t)
        out.append({"type": t, "quota": q, "used": used, "pending": pending[t],
                    "left": None if q is None else max(0.0, q - used),
                    "used_pct": 0 if not q else min(100, round(used * 100 / q)),
                    "pending_pct": 0 if not q else max(0, min(100 - min(100, round(used * 100 / q)), round(pending[t] * 100 / q)))})
    return out


def _leave_line(lv):
    """The answer to the worker's LINE (when linked)."""
    from . import notify
    from ..i18n import t_in
    emp = employee(lv["EMP_ID"]) or {}
    uid = (emp.get("LINE_USER_ID") or "").strip()
    if not notify.configured() or not notify.USER_ID.match(uid):
        return None
    span = lv["FROM_DATE"][8:10] + "/" + lv["FROM_DATE"][5:7] + ("" if lv["TO_DATE"] == lv["FROM_DATE"] else " - " + lv["TO_DATE"][8:10] + "/" + lv["TO_DATE"][5:7])
    key = "lvLineApproved" if lv["STATUS"] == "A" else "lvLineRejected"
    text = t_in("th", key).format(name=emp.get("EMP_NAME") or "", type=t_in("th", "lvType_" + lv["LEAVE_TYPE"]), span=span,
                                  days=("%g" % lv["DAYS"]), reason=lv.get("REJECT_REASON") or "-")
    ok = notify._push(uid, text) is None
    col(LEAVE_COL).update_one({"LEAVE_ID": lv["LEAVE_ID"]}, {"$set": {"LINE_SENT": now_utc() if ok else None}})
    return ok


# ---------- update 203: attendance & leave calendar (dashboard) ----------
def team_calendar(branch_id, first, days):
    """{days: [date], rows: [{emp, cells: [{status, leave, pending, note}], totals}], kpi, by_type} for `days` days from
    `first`. Cells come from the attendance (approved leave is in it) plus leave requests still waiting."""
    from collections import Counter as _C
    last = first + timedelta(days=days - 1)
    span = [first + timedelta(days=i) for i in range(days)]
    emps = employees(branch_id)
    att = {}
    for a in col(ATT).find({"BRANCH_ID": branch_id, "WORK_DATE": {"$gte": first.isoformat(), "$lte": last.isoformat()}}, NO_ID):
        att[(a["EMP_ID"], a["WORK_DATE"])] = a
    pend = {}
    for lv in col(LEAVE_COL).find({"BRANCH_ID": branch_id, "STATUS": "P"}, {"_id": 0, "ATTACH": 0}):
        d, end = _day(lv["FROM_DATE"]), _day(lv["TO_DATE"])
        while d <= end:
            pend[(lv["EMP_ID"], d.isoformat())] = lv
            d += timedelta(days=1)
    today = today_local().isoformat()
    kpi = {"present": 0, "leave": 0, "absent": 0, "none": 0, "pending": col(LEAVE_COL).count_documents({"BRANCH_ID": branch_id, "STATUS": "P"})}
    by_type = _C()
    worked = recorded = 0.0                              # update 203: attendance rate of the range
    rows = []
    for e in emps:
        cells, tot = [], _C()
        for d in span:
            key = (e["EMP_ID"], d.isoformat())
            a, p = att.get(key), pend.get(key)
            st = a["STATUS"] if a else None
            lt, ld = _leave_of(a) if a else (None, 0.0)
            if lt:
                tot[lt] += ld
                by_type[lt] += ld
            if st == "A":
                tot["A"] += 1
            if st:
                recorded += 1
                worked += 1.0 if st in ("P", "W") else (0.5 if st == "H" and lt else (1.0 if st == "H" else 0.0))
            cells.append({"status": st, "leave": lt, "half": st == "H" and bool(lt), "pending": p["LEAVE_TYPE"] if p and not a else None,
                          "note": (a or {}).get("NOTE") or (p or {}).get("REASON") or "", "today": d.isoformat() == today,
                          "ot": ((a or {}).get("OT_HRS") or 0) + ((a or {}).get("OT_HOL_HRS") or 0)})
            if d.isoformat() == today:
                if st in ("P", "W") or (st == "H" and not lt):
                    kpi["present"] += 1
                elif lt:
                    kpi["leave"] += 1
                elif st == "A":
                    kpi["absent"] += 1
                else:
                    kpi["none"] += 1
        rows.append({"emp": e, "cells": cells, "leave_days": sum(v for k, v in tot.items() if k in LEAVE_TYPES), "absent": tot["A"]})
    weeks = []
    for i, d in enumerate(span):
        if i == 0 or d.weekday() == 0:
            weeks.append({"start": d, "n": 0})
        weeks[-1]["n"] += 1
    months = []
    for d in span:
        if not months or months[-1]["key"] != d.strftime("%Y-%m"):
            months.append({"key": d.strftime("%Y-%m"), "month": d.month, "year": d.year, "n": 0})
        months[-1]["n"] += 1
    import math
    total_leave = sum(by_type.get(t, 0.0) for t in LEAVE_TYPES)
    donut, start, circ = [], 0.0, 2 * math.pi * 40           # SVG circle r=40: dash lengths per type
    for t in LEAVE_TYPES:
        v = by_type.get(t, 0.0)
        if v and total_leave:
            share = v / total_leave
            donut.append({"type": t, "days": v, "pct": round(100 * share, 1), "dash": round(share * circ, 2),
                          "gap": round(circ - share * circ, 2), "offset": round(-start * circ, 2)})
            start += share
    top = sorted(rows, key=lambda r: -r["leave_days"])[:3]
    kpi.update(rate=round(100.0 * worked / recorded, 1) if recorded else None, leave_total=total_leave,
               absent_total=sum(r["absent"] for r in rows))
    return {"days": span, "weeks": weeks, "months": months, "rows": rows, "kpi": kpi, "donut": donut,
            "top": [r for r in top if r["leave_days"]],
            "by_type": {t: by_type.get(t, 0.0) for t in LEAVE_TYPES}, "today": today, "staff": len(emps)}


# ---------- update 207: delete a worker ----------
def employee_usage(emp_id):
    """What the worker already has: days of attendance, payslips, advances, leave requests."""
    return {"att": col(ATT).count_documents({"EMP_ID": emp_id}), "pay": col(PAY).count_documents({"EMP_ID": emp_id}),
            "adv": col(ADV).count_documents({"EMP_ID": emp_id}), "leave": col(LEAVE_COL).count_documents({"EMP_ID": emp_id})}


def delete_employee(branch_id, emp_id, ope_user, everything=False):
    """A worker entered by mistake (or a test) is deleted with the photos. With records (attendance, payslips,
    advances, leave) only when `everything` (they go too); a confirmed payslip is never deleted: the law asks to keep
    wage records - set the worker to resigned instead."""
    emp = employee(emp_id)
    if not emp or emp["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    use = employee_usage(emp_id)
    if use["pay"]:
        raise ValidationError("hrErrDelPaid", n=use["pay"])
    if any(use.values()) and not everything:
        raise ValidationError("hrErrDelUsed", att=use["att"], adv=use["adv"], leave=use["leave"])
    if everything:
        from .account import Account
        adv_ids = [a["ADV_ID"] for a in col(ADV).find({"EMP_ID": emp_id}, NO_ID)]
        if adv_ids:
            Account.remove_hr(branch_id, adv_ids, ope_user)
        for name in (ATT, ADV, LEAVE_COL):
            col(name).delete_many({"EMP_ID": emp_id})
    col(DOC).delete_many({"EMP_ID": emp_id})
    col(EMP).delete_one({"EMP_ID": emp_id})
    return emp
