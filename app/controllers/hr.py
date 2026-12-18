"""Update 176: HR - Employees (HR_EMP), Daily Attendance (HR_ATTEND), Payroll with advances (HR_PAY).
Everything works on the branch the user signed in to."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for

from ..models import hr
from ..models.base import ValidationError
from ..security import can, current_user, operating_branch, require
from ..timeutil import today_local
from .common import flash_error, flash_ok

bp = Blueprint("hr", __name__, url_prefix="/hr")
EMP, ATT, PAY = "HR_EMP", "HR_ATTEND", "HR_PAY"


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
            emp = hr.add_employee(operating_branch(), request.form, _user())
        except ValidationError as error:
            flash_error(error)
            values = request.form
        else:
            flash_ok("hrEmpSaved", name=emp["EMP_NAME"], id=emp["EMP_ID"])
            return redirect(url_for("hr.employee_list"))
    return render_template("hr/employee_form.html", emp=None, values=values, editable=True)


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
            emp = hr.update_employee(emp_id, operating_branch(), request.form, _user())
        except ValidationError as error:
            flash_error(error)
            return render_template("hr/employee_form.html", emp=emp, values=request.form, editable=True)
        flash_ok("hrEmpSaved", name=emp["EMP_NAME"], id=emp["EMP_ID"])
        return redirect(url_for("hr.employee_list"))
    return render_template("hr/employee_form.html", emp=emp, values=emp, editable=can(EMP, "edit"))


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
                           status_keys=hr.STATUS_KEYS, locked=hr.is_locked(branch, day),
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
                hr.unconfirm(branch, pid)
                flash_ok("hrUnconfirmed")
            elif action == "advance":
                hr.add_advance(branch, request.form, _user())
                flash_ok("hrAdvSaved")
            elif action == "adv_del":
                hr.delete_advance(branch, request.form.get("ADV_ID"))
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
                           cfg=hr.settings(branch), today=today_local().isoformat(),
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
