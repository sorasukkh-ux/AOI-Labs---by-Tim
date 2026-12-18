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
    return {"EMP_NAME": name, "NICK_NAME": clean_text(form.get("NICK_NAME"), 50), "MOBILE_NO": mobile,
            "JOB_TITLE": clean_text(form.get("JOB_TITLE"), 50),
            "START_DATE": start.isoformat(), "PROBATION_DAYS": int(days),
            "PROBATION_END": (start + timedelta(days=int(days))).isoformat(), "DAY_RATE": rate, "RATE_AFTER": after,
            "SSO_FLG": form.get("SSO_FLG") in ("1", "on", "true", True),
            "BANK_NAME": clean_text(form.get("BANK_NAME"), 50), "BANK_ACCT": clean_text(form.get("BANK_ACCT"), 30),
            "NOTE": clean_text(form.get("NOTE"), 300)}


def add_employee(branch_id, form, ope_user):
    values = _employee_values(form)
    values.update({"EMP_ID": "E%04d" % Counter.next("EMP"), "BRANCH_ID": branch_id, "EMP_STATUS": ACTIVE,
                   "RESIGN_DATE": None}, **audit_new(ope_user))
    col(EMP).insert_one(dict(values))
    return employee(values["EMP_ID"])


def update_employee(emp_id, branch_id, form, ope_user):
    current = employee(emp_id)
    if not current or current["BRANCH_ID"] != branch_id:
        raise ValidationError("hrErrEmp")
    values = _employee_values(form)
    status = form.get("EMP_STATUS", current.get("EMP_STATUS"))
    if status not in (ACTIVE, RESIGNED):
        status = ACTIVE
    values["EMP_STATUS"] = status
    values["RESIGN_DATE"] = (_day(form.get("RESIGN_DATE") or today_local().isoformat()).isoformat()
                             if status == RESIGNED else None)
    values.update(audit_update(ope_user))
    col(EMP).update_one({"EMP_ID": current["EMP_ID"]}, {"$set": values})
    return employee(current["EMP_ID"])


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
    return doc


def open_advances(branch_id, until=None):
    find = {"BRANCH_ID": branch_id, "PAY_ID": None}
    rows = list(col(ADV).find(find, NO_ID))
    if until:
        rows = [a for a in rows if a["ADV_DATE"] <= _day(until).isoformat()]
    return sorted(rows, key=lambda a: (a["ADV_DATE"], a["ADV_ID"]))


def delete_advance(branch_id, adv_id):
    adv = col(ADV).find_one({"ADV_ID": adv_id, "BRANCH_ID": branch_id}, NO_ID)
    if not adv or adv.get("PAY_ID"):
        raise ValidationError("hrErrAdvance")
    col(ADV).delete_one({"ADV_ID": adv_id})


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
    return len(result["rows"])


def unconfirm(branch_id, pid):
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


def payslip(pay_id):
    return col(PAY).find_one({"PAY_ID": pay_id}, NO_ID)
