"""Update 176: HR - Employees (HR_EMP), Daily Attendance (HR_ATTEND), Payroll with advances (HR_PAY).
Everything works on the branch the user signed in to."""
from datetime import timedelta

from flask import Blueprint, abort, jsonify, make_response, redirect, render_template, request, url_for

from ..models import hr
from ..models.base import ValidationError
from ..security import can, current_user, operating_branch, require
from ..timeutil import today_local
from .common import flash_error, flash_ok
from ..i18n import t

bp = Blueprint("hr", __name__, url_prefix="/hr")
EMP, ATT, PAY = "HR_EMP", "HR_ATTEND", "HR_PAY"
LEAVE = "HR_LEAVE"                                    # update 199: leave management


def _user():
    return current_user()["USER_ID"]


# ---------- employees ----------
@bp.route("/employees")
@require(EMP)
def employee_list():
    branch = operating_branch()
    show_all = request.args.get("all") == "1"
    rows = hr.employees(branch, include_resigned=show_all, query=request.args.get("q", ""))
    for e in rows:
        e["probation"], e["probation_left"] = hr.probation_state(e)
        e["rate_now"] = hr.rate_on(e, today_local())
    return render_template("hr/employees.html", rows=rows, query=request.args.get("q", ""), show_all=show_all,
                           can_create=can(EMP, "create"))


@bp.route("/employees/new", methods=["GET", "POST"])
@require(EMP, "create")
def employee_new():
    values = {"START_DATE": today_local().isoformat(), "PROBATION_DAYS": hr.PROBATION_DAYS, "SSO_FLG": True}
    if request.method == "POST":
        try:
            emp = hr.add_employee(operating_branch(), request.form, _user(), _face())
        except ValidationError as error:
            flash_error(error)
            values = request.form
        else:
            _save_photo(emp)
            flash_ok("hrEmpSaved", name=emp["EMP_NAME"], id=emp["EMP_ID"])
            return redirect(url_for("hr.employee_view", emp_id=emp["EMP_ID"]))
    return render_template("hr/employee_form.html", emp=None, values=values, editable=True, docs=[],
                           doc_types=hr.DOC_TYPES, doc_keys=hr.DOC_KEYS)


def _face():
    """update 188: the worker's photo sent with the form (bytes, b'' when none)."""
    photo = request.files.get("FACE_PHOTO")
    return photo.read(hr.DOC_MAX_BYTES + 1) if photo and photo.filename else b""


def _save_photo(emp):
    """update 182: the document photo sent with the employee form."""
    photo = request.files.get("DOC_PHOTO")
    data = photo.read(hr.DOC_MAX_BYTES + 1) if photo and photo.filename else b""
    if not data:
        return
    try:
        hr.add_doc(emp["EMP_ID"], operating_branch(), request.form.get("DOC_PHOTO_TYPE") or request.form.get("DOC_TYPE"), data, _user())
    except ValidationError as error:
        flash_error(error)


@bp.route("/employees/<emp_id>", methods=["GET", "POST"])
@require(EMP)
def employee_view(emp_id):
    emp = hr.employee(emp_id)
    if not emp or emp["BRANCH_ID"] != operating_branch():
        abort(404)
    if request.method == "POST":
        if not can(EMP, "edit"):
            abort(403)
        try:
            emp = hr.update_employee(emp_id, operating_branch(), request.form, _user(), _face())
        except ValidationError as error:
            flash_error(error)
            return render_template("hr/employee_form.html", emp=emp, values=request.form, editable=True,
                                   docs=hr.docs(emp["EMP_ID"]), doc_types=hr.DOC_TYPES, doc_keys=hr.DOC_KEYS)
        _save_photo(emp)
        flash_ok("hrEmpSaved", name=emp["EMP_NAME"], id=emp["EMP_ID"])
        return redirect(url_for("hr.employee_view", emp_id=emp["EMP_ID"]))
    return render_template("hr/employee_form.html", emp=emp, values=emp, editable=can(EMP, "edit"),
                           docs=hr.docs(emp["EMP_ID"]), doc_types=hr.DOC_TYPES, doc_keys=hr.DOC_KEYS,
                           line_qr=hr.line_ticket(emp["EMP_ID"]), can_delete=can(EMP, "delete"), usage=hr.employee_usage(emp["EMP_ID"]))


@bp.route("/employees/<emp_id>/line-unlink", methods=["POST"])
@require(EMP, "edit")
def employee_line_unlink(emp_id):
    hr.line_unlink(emp_id, operating_branch())
    flash_ok("hrLineUnlinked")
    return redirect(url_for("hr.employee_view", emp_id=emp_id))


@bp.route("/employees/<emp_id>/card")
@require(EMP)
def employee_card_page(emp_id):
    """update 189: the colour employee card to print (colour printer, ID-card size) or save as PDF."""
    emp = hr.employee(emp_id)
    if not emp or emp["BRANCH_ID"] != operating_branch():
        abort(404)
    return render_template("hr/emp_card.html", emp=emp)


@bp.route("/employees/<emp_id>/card.png")
@require(EMP)
def employee_card_png(emp_id):
    from ..models import empcard
    emp = hr.employee(emp_id)
    if not emp or emp["BRANCH_ID"] != operating_branch():
        abort(404)
    resp = make_response(empcard.png(emp_id))
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Cache-Control"] = "private, no-store"
    if request.args.get("download"):
        resp.headers["Content-Disposition"] = 'attachment; filename="card-%s.png"' % emp_id
    return resp


@bp.route("/employees/<emp_id>/card-line", methods=["POST"])
@require(EMP)
def employee_card_line(emp_id):
    """update 185: the employee card picture to the worker's LINE."""
    emp = hr.employee(emp_id)
    if not emp or emp.get("BRANCH_ID") not in (None, operating_branch()):
        abort(404)
    key = hr.send_card_line(emp_id, request.form.get("PUBLIC_BASE"))
    if key == "hrCardLineSent":
        flash_ok(key)
    else:
        flash_error(ValidationError(key))
    return redirect(url_for("hr.employee_view", emp_id=emp_id))


@bp.route("/payslip/<pay_id>/line", methods=["POST"])
@require(PAY)
def payslip_line(pay_id):
    """update 182: the payslip to the worker's LINE (also for every worker of a period: pay_id = ALL, period=...)."""
    branch = operating_branch()
    if pay_id == "ALL":                               # update 183: LINE and e-mail, to whoever has them
        rows = hr.compute(branch, request.form.get("period", "")).get("rows") if request.form.get("period") else []
        line = mail = 0
        for r in rows:
            if not r.get("PAY_ID"):
                continue
            emp = hr.employee(r["EMP_ID"]) or {}
            if emp.get("LINE_USER_ID") and hr.send_payslip_line(r["PAY_ID"], request.form.get("PUBLIC_BASE")) == "hrSlipLineSent":
                line += 1
            if emp.get("EMAIL") and hr.send_payslip_email(r["PAY_ID"]) == "hrSlipEmailSent":
                mail += 1
        flash_ok("hrSlipSendAll", line=line, mail=mail, total=len(rows))
        return redirect(url_for("hr.payroll", period=request.form.get("period")))
    slip = hr.payslip(pay_id)
    if not slip or slip["BRANCH_ID"] != branch:
        abort(404)
    key = hr.send_payslip_line(pay_id, request.form.get("PUBLIC_BASE"))
    if key == "hrSlipLineSent":
        flash_ok(key)
    else:
        flash_error(ValidationError(key))
    return redirect(request.form.get("next") == "payroll" and url_for("hr.payroll", period=slip["PERIOD"]) or url_for("hr.payslip_view", pay_id=pay_id))


# ---------- update 182: identity documents ----------
@bp.route("/doc/read", methods=["POST"])
@require(EMP)
def doc_read():
    """The photo of an ID card / passport / work permit -> the form fields (read online). Saves nothing."""
    if not (can(EMP, "create") or can(EMP, "edit")):
        abort(403)
    photo = request.files.get("photo")
    data = photo.read(hr.DOC_MAX_BYTES + 1) if photo else b""
    try:
        fields, engine = hr.read_doc(data, photo.mimetype if photo else "")
    except ValueError as error:
        return jsonify({"ok": False, "error": t("hrDocReadFail", reason=t(str(error)))}), 422
    return jsonify({"ok": True, "fields": fields, "by": engine})


@bp.route("/doc/<doc_id>.jpg")
@require(EMP)
def doc_img(doc_id):
    data, mime = hr.doc_image(doc_id, operating_branch())
    if not data:
        abort(404)
    resp = make_response(data)
    resp.headers["Content-Type"] = mime
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/doc/<doc_id>/delete", methods=["POST"])
@require(EMP, "edit")
def doc_delete(doc_id):
    hr.delete_doc(doc_id, operating_branch())
    flash_ok("hrDocDeleted")
    emp_id = request.form.get("EMP_ID") or ""
    return redirect(url_for("hr.employee_view", emp_id=emp_id) if hr.employee(emp_id) else url_for("hr.employee_list"))


# ---------- daily attendance ----------
@bp.route("/attendance", methods=["GET", "POST"])
@require(ATT)
def attendance():
    branch = operating_branch()
    try:
        day = hr._day(request.values.get("date") or today_local().isoformat())
    except ValidationError:
        day = today_local()
    if request.method == "POST":
        if not can(ATT, "create") and not can(ATT, "edit"):
            abort(403)
        try:
            n = hr.save_day(branch, day, request.form, _user())
        except ValidationError as error:
            flash_error(error)
        else:
            flash_ok("hrDaySaved", n=n, date=day.strftime("%d/%m/%Y"))
        return redirect(url_for("hr.attendance", date=day.isoformat()))
    rows = hr.employees(branch)
    marks = hr.attendance(branch, day)
    for e in rows:
        e["probation"], e["probation_left"] = hr.probation_state(e, day)
    # workers who have left but have a mark that day are still shown
    for emp_id in marks:
        if not any(e["EMP_ID"] == emp_id for e in rows):
            e = hr.employee(emp_id)
            if e:
                e["probation"], e["probation_left"] = None, 0
                rows.append(e)
    return render_template("hr/attendance.html", day=day, prev=(day - timedelta(days=1)).isoformat(),
                           next=(day + timedelta(days=1)).isoformat(), rows=rows, marks=marks, statuses=hr.STATUSES,
                           status_keys=hr.STATUS_KEYS, locked=hr.is_locked(branch, day), period=hr.period_of(day),
                           editable=can(ATT, "create") or can(ATT, "edit"), today=today_local().isoformat())


# ---------- payroll + advances ----------
@bp.route("/payroll", methods=["GET", "POST"])
@require(PAY)
def payroll():
    branch = operating_branch()
    pid = request.values.get("period") or hr.period_of(today_local())
    try:
        hr.period_bounds(pid)
    except ValidationError:
        pid = hr.period_of(today_local())
    if request.method == "POST":
        action = request.form.get("action")
        need = {"confirm": "approve", "unconfirm": "delete", "advance": "create", "adv_del": "delete", "settings": "edit"}.get(action)
        if not need or not can(PAY, need):
            abort(403)
        try:
            if action == "confirm":
                flash_ok("hrConfirmed", n=hr.confirm(branch, pid, _user()))
            elif action == "unconfirm":
                hr.unconfirm(branch, pid, _user())
                flash_ok("hrUnconfirmed")
            elif action == "advance":
                hr.add_advance(branch, request.form, _user())
                flash_ok("hrAdvSaved")
            elif action == "adv_del":
                hr.delete_advance(branch, request.form.get("ADV_ID"), _user())
                flash_ok("hrAdvDeleted")
            elif action == "settings":
                hr.save_settings(branch, request.form, _user())
                flash_ok("hrSettingsSaved")
        except ValidationError as error:
            flash_error(error)
        return redirect(url_for("hr.payroll", period=pid))
    result = hr.compute(branch, pid)
    names = {e["EMP_ID"]: e["EMP_NAME"] for e in hr.employees(branch, include_resigned=True)}
    from ..models.printing import default_for
    return render_template("hr/payroll.html", r=result, pid=pid, prev=hr.period_step(pid, -1), next=hr.period_step(pid, 1),
                           advances=hr.open_advances(branch), names=names, workers=hr.employees(branch),
                           cfg=hr.settings(branch), today=today_local().isoformat(), ended=today_local() >= result["to"],
                           has_printer=bool(default_for(branch, "receipt")),
                           can_confirm=can(PAY, "approve"), can_unconfirm=can(PAY, "delete"),
                           can_advance=can(PAY, "create"), can_settings=can(PAY, "edit"))


@bp.route("/payslip/<pay_id>")
@require(PAY)
def payslip_view(pay_id):
    slip = hr.payslip(pay_id)
    if not slip or slip["BRANCH_ID"] != operating_branch():
        abort(404)
    return render_template("hr/payslip.html", s=slip)


@bp.route("/payslip/draft/<emp_id>")
@require(PAY)
def payslip_draft(emp_id):
    """update 190: review a payslip before the period is confirmed."""
    slip = hr.draft_slip(emp_id, request.args.get("period", ""), operating_branch())
    if not slip:
        abort(404)
    return render_template("hr/payslip.html", s=slip)


@bp.route("/payslip/draft/<emp_id>/line", methods=["POST"])
@require(PAY)
def payslip_draft_line(emp_id):
    """update 190: the draft payslip to the worker's LINE (marked draft; nothing saved)."""
    pid = request.form.get("period", "")
    slip = hr.draft_slip(emp_id, pid, operating_branch())
    if not slip:
        abort(404)
    key = hr.send_payslip_line(None, request.form.get("PUBLIC_BASE"), slip=slip)
    if key == "hrSlipLineSent":
        flash_ok(key)
    else:
        flash_error(ValidationError(key))
    return redirect(url_for("hr.payroll", period=pid) if request.form.get("next") == "payroll"
                    else url_for("hr.payslip_draft", emp_id=emp_id, period=pid))


@bp.route("/payslip/<pay_id>/email", methods=["POST"])
@require(PAY)
def payslip_email(pay_id):
    """update 183: the payslip to the worker's e-mail."""
    slip = hr.payslip(pay_id)
    if not slip or slip["BRANCH_ID"] != operating_branch():
        abort(404)
    key = hr.send_payslip_email(pay_id)
    if key == "hrSlipEmailSent":
        flash_ok(key)
    else:
        flash_error(ValidationError(key))
    return redirect(request.form.get("next") == "payroll" and url_for("hr.payroll", period=slip["PERIOD"]) or url_for("hr.payslip_view", pay_id=pay_id))


# ---------- update 199: leave management ----------
@bp.route("/leave", methods=["GET", "POST"])
@require(LEAVE)
def leave_page():
    branch = operating_branch()
    emps = hr.employees(branch)
    emp_id = request.values.get("emp") or (emps[0]["EMP_ID"] if emps else None)
    try:
        year = int(request.args.get("year") or today_local().year)
    except ValueError:
        year = today_local().year
    if request.method == "POST":
        action = request.form.get("action")
        need = {"add": "create", "approve": "approve", "reject": "approve", "cancel": "delete"}.get(action)
        if not need or not can(LEAVE, need):
            abort(403)
        try:
            if action == "add":
                photo = request.files.get("ATTACH")
                data = photo.read(5 * 1024 * 1024 + 1) if photo and photo.filename else None
                lv = hr.add_leave(branch, request.form, _user(), data,
                                  approve_now=request.form.get("APPROVE_NOW") == "1" and can(LEAVE, "approve"))
                flash_ok("lvSaved" if lv["STATUS"] == "P" else "lvSavedApproved", id=lv["LEAVE_ID"])
                emp_id = lv["EMP_ID"]
            elif action == "approve":
                hr.approve_leave(branch, request.form.get("LEAVE_ID"), _user())
                flash_ok("lvApproved")
            elif action == "reject":
                hr.reject_leave(branch, request.form.get("LEAVE_ID"), _user(), request.form.get("REJECT_REASON"))
                flash_ok("lvRejected")
            elif action == "cancel":
                hr.cancel_leave(branch, request.form.get("LEAVE_ID"), _user())
                flash_ok("lvCancelled")
        except ValidationError as error:
            flash_error(error)
        return redirect(url_for("hr.leave_page", emp=emp_id, year=year))
    emp = hr.employee(emp_id) if emp_id else None
    if emp and emp["BRANCH_ID"] != branch:
        emp = None
    return render_template("hr/leave.html", emps=emps, emp=emp, year=year, years=[year - 1, year, year + 1],
                           summary=hr.leave_summary(emp, year) if emp else [], mine=hr.leaves(branch, emp["EMP_ID"], year) if emp else [],
                           pending=hr.leaves(branch, status=("P",)), types=hr.LEAVE_TYPES, today=today_local().isoformat(),
                           can_create=can(LEAVE, "create"), can_approve=can(LEAVE, "approve"), can_cancel=can(LEAVE, "delete"))


@bp.route("/leave/<leave_id>.jpg")
@require(LEAVE)
def leave_attach(leave_id):
    data = hr.leave_attach(leave_id, operating_branch())
    if not data:
        abort(404)
    resp = make_response(data)
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/leave/calendar")
@require(LEAVE)
def leave_calendar():
    """update 203: who worked / was on leave each day - a colour calendar for the whole team, with today's numbers."""
    from datetime import date
    today = today_local()
    try:
        y, m = (int(x) for x in (request.args.get("month") or today.strftime("%Y-%m")).split("-"))
        first = date(y, m, 1)
    except ValueError:
        first = today.replace(day=1)
    span = 3 if request.args.get("span") == "3" else 1
    end_m = first.month - 1 + span
    end = date(first.year + end_m // 12, end_m % 12 + 1, 1)
    cal = hr.team_calendar(operating_branch(), first, (end - first).days)
    prev_m = date(first.year - (first.month == 1), (first.month - 2) % 12 + 1, 1)
    next_m = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return render_template("hr/leave_calendar.html", cal=cal, first=first, span=span, status_keys=hr.STATUS_KEYS,
                           prev=prev_m.strftime("%Y-%m"), next=next_m.strftime("%Y-%m"), this=today.strftime("%Y-%m"))


@bp.route("/employees/<emp_id>/delete", methods=["POST"])
@require(EMP, "delete")
def employee_delete(emp_id):
    """update 207: delete a worker entered by mistake; with records only when ticked; never one with payslips."""
    try:
        emp = hr.delete_employee(operating_branch(), emp_id, _user(), everything=request.form.get("EVERYTHING") == "1")
    except ValidationError as error:
        flash_error(error)
        return redirect(url_for("hr.employee_view", emp_id=emp_id))
    flash_ok("hrDeleted", name=emp.get("EMP_NAME") or emp_id, id=emp_id)
    return redirect(url_for("hr.employee_list"))
