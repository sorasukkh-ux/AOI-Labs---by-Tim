"""Administration > Milling Production (AOIMS_MILLYIELD) and Milling Maintenance (AOIMS_SYSPARAM).

These are maintenance screens, so the branch can be chosen here (within the user's authorized branches).
"""
from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for

from ..i18n import t, texts
from ..models.base import ValidationError
from ..models.branch import Branch
from ..models.customer import Customer
from ..models import tv, line_link, bb_music
from ..models.mill_test import MillTest
from ..models.price import Price
from ..models.mill_yield import MillYield
from ..models import variety as var
from ..models.milling_order import MillingOrder
from ..models.rules import receive_time
from ..security import can, current_user, maintainable_branches, pick_maintenance_branch, require
from ..timeutil import now_local, to_local, today_local
from .common import flash_error, flash_ok

bp = Blueprint("admin_milling", __name__, url_prefix="/admin/milling")


def _branch_or_403():
    requested = request.values.get("branch")
    branch = pick_maintenance_branch(requested)
    if not branch or (requested and requested != branch):
        abort(403)                       # asked for a branch this user is not authorized for
    return branch


@bp.route("/production", methods=["GET", "POST"])
@require("AD_MILLPROD")
def production():
    branch = _branch_or_403()
    variety = var.clean(request.values.get("v"))
    values = None
    if request.method == "POST":
        if not can("AD_MILLPROD", "edit"):
            abort(403)
        action = request.form.get("action")
        user_id = current_user()["USER_ID"]
        try:
            if action == "test":
                MillTest.add(branch, request.form, user_id)
                flash_ok("mtSaved")
            elif action == "test_delete":
                MillTest.delete(branch, request.form.get("TEST_ID"), user_id)
                flash_ok("mtDeleted")
            else:
                MillYield.save(branch, request.form, user_id, variety=variety)
                flash_ok("confirmMillingTimeSaved")
        except ValidationError as error:
            flash_error(error)
            if action not in ("test", "test_delete"):
                values = {k: request.form.get(k, "") for k in ("rice", "bran", "broken", "husk")}
            else:
                return redirect(url_for("admin_milling.production", branch=branch, v=variety, _anchor="mill-tests"))
        else:
            anchor = "mill-tests" if action in ("test", "test_delete") else None
            return redirect(url_for("admin_milling.production", branch=branch, v=variety, _anchor=anchor))
    ratios = MillYield.ratios(branch, variety)
    tests = MillTest.for_branch(branch)
    avg = MillTest.averages(branch, variety, tests)
    minutes, timed = MillTest.minutes_per_kg(tests)
    return render_template(
        "admin/milling_production.html", branch=branch, branches=maintainable_branches(), variety=variety,
        values=values or {k: "%.4f" % v for k, v in ratios.items()}, editable=can("AD_MILLPROD", "edit"),
        tests=tests, avg=avg, minutes=minutes, timed=timed, today=today_local().isoformat(),
        own=MillYield.has_own(branch, variety),
        js_text=texts("mpTotalOk", "mpTotalOver", "mpErrTotal", "mpErrRange"))


@bp.route("/maintenance", methods=["GET", "POST"])
@require("AD_MILLTIME")
def maintenance():
    branch = _branch_or_403()
    values = None
    if request.method == "POST":
        if not can("AD_MILLTIME", "edit"):
            abort(403)
        if request.form.get("action") == "tvkey":
            try:
                tv.issue_key(branch, current_user()["USER_ID"])
            except ValidationError as error:
                flash_error(error)
            else:
                flash_ok("msgTvKey")
            return redirect(url_for("admin_milling.maintenance", branch=branch, _anchor="tv-display"))
        if (request.form.get("action") or "").startswith("poster"):          # update 160: TV posters
            from ..models import tv_poster
            act, user = request.form.get("action"), current_user()["USER_ID"]
            try:
                if act == "poster_add":
                    upload = request.files.get("POSTER_FILE")
                    tv_poster.add(branch, request.form.get("POSTER_NAME") or (upload.filename if upload else ""),
                                  upload.read() if upload else b"", request.form.get("POSTER_SECONDS"), user)
                    flash_ok("tpAdded")
                elif act == "poster_save":
                    tv_poster.update(branch, request.form.get("POSTER_ID"), request.form.get("POSTER_NAME"),
                                     request.form.get("ACTIVE_FLG") == "1", request.form.get("POSTER_SECONDS"), user)
                    flash_ok("tpSaved")
                elif act == "poster_del":
                    tv_poster.delete(branch, request.form.get("POSTER_ID"))
                    flash_ok("tpDeleted")
                elif act == "poster_every":
                    tv_poster.set_every(branch, request.form.get("POSTER_EVERY"), user)
                    flash_ok("tpSaved")
                else:
                    abort(400)
            except ValidationError as error:
                flash_error(error)
            return redirect(url_for("admin_milling.maintenance", branch=branch, _anchor="tv-posters"))
        if request.form.get("action") in ("bb_music", "bb_music_del"):     # update 106: the shop's own music file
            theme = request.form.get("BB_MUSIC_THEME")
            try:
                if request.form.get("action") == "bb_music":
                    upload = request.files.get("BB_MUSIC_FILE")
                    bb_music.save(branch, theme, upload.filename if upload else "", upload.read() if upload else b"", current_user()["USER_ID"])
                else:
                    bb_music.delete(branch, theme, current_user()["USER_ID"])
            except ValidationError as error:
                flash_error(error)
            else:
                flash_ok("bbMusicSaved" if request.form.get("action") == "bb_music" else "bbMusicDeleted")
            return redirect(url_for("admin_milling.maintenance", branch=branch, _anchor="bb-music"))
        if request.form.get("action") == "billboard":            # update 84: what the price billboard shows
            ajax = request.headers.get("X-AOI-Fetch") == "1"      # update 118: saved by itself from the page (JSON)
            try:
                tv.save_bb_settings(branch, request.form, current_user()["USER_ID"])
            except ValidationError as error:
                if ajax:
                    return jsonify({"ok": False, "message": t(error.key, **error.params)}), 422
                flash_error(error)
            else:
                if ajax:
                    return jsonify({"ok": True, "message": t("bbSaved")})
                flash_ok("bbSaved")
            return redirect(url_for("admin_milling.maintenance", branch=branch, _anchor="bb-settings"))
        try:
            Branch.save_milling_settings(branch, request.form, current_user()["USER_ID"])
        except ValidationError as error:
            flash_error(error)
            values = request.form
        else:
            flash_ok("confirmMillingTimeSaved")
            return redirect(url_for("admin_milling.maintenance", branch=branch))
    saved = Branch.get(branch)
    key = tv.key_of(branch)
    tv_path = url_for("tv.board", branch=branch, key=key) if key else None
    tv_link = (request.url_root.rstrip("/") + tv_path) if key else None
    bb_path = url_for("tv.prices", branch=branch, key=key) if key else None          # update 83: price billboard
    combo_path = url_for("tv.combo", branch=branch, key=key) if key else None         # update 155: both on one TV
    music_files = bb_music.files(branch)                                            # update 106
    music_urls = {t: url_for("tv.music", branch=branch, theme=t, ext=f["ext"], key=key, v=f["ver"]) for t, f in music_files.items()} if key else {}
    from ..models import tv_poster
    return render_template("admin/milling_maintenance.html", branch=branch, tv_posters=tv_poster.posters(branch),
                           poster_every=tv_poster.every(branch), poster_max_mb=tv_poster.MAX_BYTES // (1024 * 1024), branches=maintainable_branches(), tv_link=tv_link,
                           tv_path=tv_path, bb_path=bb_path, combo_path=combo_path, bb=tv.bb_settings(branch), music_files=music_files, music_urls=music_urls, music_themes=bb_music.THEMES,
                           music_max_mb=bb_music.MAX_BYTES // (1024 * 1024), fmt_dt=lambda d: to_local(d).strftime("%d/%m/%Y %H:%M") if d else "", bb_prices={c: (Price.get(branch, c) or {}) for c in tv.PRICE_SKUS}, line=line_link.status(), line_events=line_link.recent(8),
                           webhook_path=url_for("line_api.webhook"),
                           values=values or saved, editable=can("AD_MILLTIME", "edit"), preview=_queue_preview(saved),
                           sacks=Branch.sacks(branch), sack_rows=Branch.SACK_ROWS)


def _queue_preview(branch):
    """Current queue of the branch with the calculated finish time and the period told to the customer."""
    orders = receive_time.queue_sequence(MillingOrder.for_branch(branch["BRANCH_ID"], ("Q", "I")))
    plan = receive_time.schedule(orders, now_local(), branch.get("SYSP_MILLTIMEKG"), branch.get("SYSP_MILLORDGAP"),
                                 branch.get("SYSP_OPETIMESTART"), branch.get("SYSP_OPETIMEEND"), Branch.periods(branch))
    rows = []
    for order in orders:
        slot = plan[order["ORD_ID"]]
        rows.append({"order": order, "customer": (Customer.find(order["CUST_CODE"]) or {}).get("CUST_NAME", order["CUST_CODE"]),
                     "minutes": slot["minutes"], "finish": slot["finish"], "receive": slot["receive"]})
    return rows


@bp.route("/tv-poster/<poster_id>.img")
@require("AD_MILLTIME")
def tv_poster_img(poster_id):
    """Update 160: the poster picture for the thumbnail on Milling Maintenance (signed in)."""
    from flask import Response
    from ..models import tv_poster
    pic = tv_poster.picture(_branch_or_403(), poster_id)
    if not pic:
        abort(404)
    return Response(pic[0], mimetype=pic[1], headers={"Cache-Control": "private, max-age=3600"})


@bp.route("/line-poster")
@require("AD_MILLTIME")
def line_poster():
    """A4 poster for the counter: add the mill's LINE account, then send the mobile number."""
    return render_template("admin/line_poster.html", friend_url=line_link.friend_url(), oa=line_link.oa_id())


ANALYSIS_TABS = ("period", "today", "trade")


@bp.route("/analysis")
@require("AD_MILLANALYSIS")
def analysis():
    """Update 58: Milling Analysis is part of the AI feature now (Automation > AI > Milling Analysis); old links go there."""
    return redirect(url_for("automation.ai_milling", **request.args.to_dict()))
