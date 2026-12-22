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
STATUSES = ("P", "H", "W", "S", "K", "A")
STATUS_KEYS = {"P": "hrStP", "H": "hrStH", "W": "hrStW", "S": "hrStS", "K": "hrStK", "A": "hrStA"}
DAY_PART = {"P": 1.0, "H": 0.5, "W": 2.0, "S": 1.0, "K": 0.0, "A": 0.0}       # day rates paid
SICK_PAID_DAYS = 30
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
        if status in ("K", "A", "S"):
            ot = ot_hol = 0
        row = {"STATUS": status, "OT_HRS": ot, "OT_HOL_HRS": ot_hol, "DAY_RATE": rate_on(emp, day),
               "NOTE": clean_text(form.get("NT_" + key), 100), "OPE_USER": ope_user, "LAST_UPDATE": now_utc()}
        if col(ATT).find_one(where, NO_ID):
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
    return {"sso_rate": SSO_RATE if rate is None else float(rate), "sso_max": SSO_MAX if cap is None else float(cap)}


def save_settings(branch_id, form, ope_user):
    rate = _num(form.get("SYSP_SSO_RATE"), 0, 20, "hrErrSso")
    cap = _num(form.get("SYSP_SSO_MAX"), 0, 100000, "hrErrSso")
    col("AOIMS_SYSPARAM").update_one({"BRANCH_ID": branch_id}, {"$set": {
        "SYSP_SSO_RATE": SSO_RATE if rate is None else rate, "SYSP_SSO_MAX": SSO_MAX if cap is None else cap,
        "OPE_USER": ope_user, "LAST_UPDATE": now_utc()}})


def _sick_used_before(emp_id, start):
    """Paid sick days already used this calendar year before `start`."""
    first = date(start.year, 1, 1).isoformat()
    return col(ATT).count_documents({"EMP_ID": emp_id, "STATUS": "S", "WORK_DATE": {"$gte": first, "$lt": start.isoformat()}})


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
        sick_left = max(0, SICK_PAID_DAYS - _sick_used_before(emp_id, start))
        count = {s: 0.0 for s in STATUSES}
        wage = ot_pay = ot_hrs = ot_hol_hrs = 0.0
        unpaid_sick = 0
        for a in days:
            rate, status = float(a.get("DAY_RATE") or 0), a["STATUS"]
            count[status] += 1
            part = DAY_PART[status]
            if status == "S":
                if sick_left > 0:
                    sick_left -= 1
                else:
                    part, unpaid_sick = 0.0, unpaid_sick + 1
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
                     "DAYS_K": count["K"], "DAYS_A": count["A"], "SICK_UNPAID": unpaid_sick,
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
