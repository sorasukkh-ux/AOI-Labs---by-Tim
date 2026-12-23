"""Sign in, sign out and language switch."""
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for

from ..i18n import t
from ..models.branch import Branch
from ..models.role import Role
from ..models.user import User
from ..security import current_user, ip_blocked, ip_failed, ip_reset, login_user, logout_user, safe_next, require_login
from .common import branch_label

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("home.index"))
    branches = Branch.ids()
    default_branch = current_app.config["DEFAULT_LOGIN_BRANCH"]
    chosen = request.form.get("branch") or (default_branch if default_branch in branches else (branches[0] if branches else ""))
    error = None
    if request.method == "POST":
        user_id, password = (request.form.get("user_id") or "").strip(), request.form.get("password") or ""
        if not user_id or not password:
            error = t("loginErrRequired")
        elif ip_blocked():                                   # update 194: too many wrong sign-ins from this address
            error = t("loginErrTooMany", m=current_app.config.get("IP_BLOCK_MINUTES", 15))
        else:
            user, error_key, params = User.authenticate(user_id, password)
            if error_key:
                if error_key in ("loginErrInvalid", "loginErrLockedNow"):
                    ip_failed()
                error = t(error_key, **params)
            else:
                role = Role.find(user["ROLE_CODE"])
                allowed = User.allowed_branches(user)
                if not role or role.get("ROLE_STATUS") != "A" or not allowed:
                    error = t("loginErrNoAccess")
                else:
                    # A user fixed to one branch always works there; a user authorized for all picks one.
                    branch = chosen if user["BRANCH_ID"] == Branch.ALL else allowed[0]
                    if branch not in allowed:
                        error = t("loginErrBranch")
                    else:
                        nxt = safe_next(request.args.get("next"), url_for("home.index"))
                        if user.get("TOTP_ON"):                  # update 194: the code from the phone first
                            lang = session.get("lang")
                            session.clear()
                            if lang:
                                session["lang"] = lang
                            import time as _t
                            session["tf_user"], session["tf_branch"], session["tf_next"], session["tf_time"] = user["USER_ID"], branch, nxt, _t.time()
                            session["tf_tries"] = 0
                            return redirect(url_for("auth.login_code"))
                        return _finish_login(user, branch, chosen, nxt)
    return render_template("login.html", branches=branches, chosen=chosen, error=error,
                           entered_user=request.form.get("user_id", ""), no_users=User.count() == 0)


def _finish_login(user, branch, chosen, nxt):
    login_user(user, branch)
    ip_reset()
    if user["BRANCH_ID"] != Branch.ALL and chosen != branch:
        flash(t("loginBranchFixed", branch=branch_label(branch)), "ok")
    if user["ROLE_CODE"] == "ADMIN":                       # update 194: security reminders for administrators
        from ..models.user import default_password_users
        weak = default_password_users(current_app.config.get("SEED_PASSWORD", "aoi12345"))
        if weak:
            flash(t("secWeakUsers", users=", ".join(weak)), "error")
        if not user.get("TOTP_ON"):
            if current_app.config.get("REQUIRE_2FA_ADMIN"):
                flash(t("tfRequired"), "error")
                return redirect(url_for("auth.two_step"))
            flash(t("tfSuggest"), "ok")
    return redirect(nxt)


@bp.route("/login/code", methods=["GET", "POST"])
def login_code():
    """update 194: second step - the 6-digit code from the authenticator app."""
    import time as _t
    from ..models.user import totp_check
    user_id = session.get("tf_user")
    if not user_id or _t.time() - (session.get("tf_time") or 0) > 300:
        for k in ("tf_user", "tf_branch", "tf_next", "tf_time", "tf_tries"):
            session.pop(k, None)
        return redirect(url_for("auth.login"))
    error = None
    if request.method == "POST":
        if ip_blocked():
            error = t("loginErrTooMany", m=current_app.config.get("IP_BLOCK_MINUTES", 15))
        elif totp_check(user_id, request.form.get("code")):
            user, branch, nxt = User.find(user_id), session.get("tf_branch"), session.get("tf_next")
            return _finish_login(user, branch, branch, nxt or url_for("home.index"))
        else:
            ip_failed()
            session["tf_tries"] = (session.get("tf_tries") or 0) + 1
            if session["tf_tries"] >= 5:
                session.pop("tf_user", None)
                flash(t("tfTooMany"), "error")
                return redirect(url_for("auth.login"))
            error = t("tfErrCode")
    return render_template("login_code.html", error=error, user_id=user_id)


@bp.route("/account/2fa", methods=["GET", "POST"])
@require_login
def two_step():
    """update 194: turn the two-step sign-in on (scan the QR, type a code) or off (password + code)."""
    from ..models import totp
    from ..models.base import ValidationError
    from ..models.user import totp_disable, totp_enable
    user = current_user()
    error = None
    if request.method == "POST":
        try:
            if request.form.get("action") == "newkey":           # update 195: the key was seen by someone else
                session.pop("tf_new", None)
                return redirect(url_for("auth.two_step"))
            if request.form.get("action") == "off":
                totp_disable(user["USER_ID"], request.form.get("password"), request.form.get("code"))
                flash(t("tfOffDone"), "ok")
            else:
                totp_enable(user["USER_ID"], session.get("tf_new") or "", request.form.get("code"))
                session.pop("tf_new", None)
                flash(t("tfOnDone"), "ok")
            return redirect(url_for("auth.two_step"))
        except ValidationError as e:
            error = t(e.key)
        user = User.find(user["USER_ID"])
    secret = None
    if not user.get("TOTP_ON"):
        secret = session.get("tf_new") or totp.new_secret()
        session["tf_new"] = secret
    return render_template("account_2fa.html", on=bool(user.get("TOTP_ON")), secret=secret,
                           uri=totp.uri(secret, user["USER_ID"]) if secret else None, error=error)


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@bp.route("/lang/<code>")
def set_language(code):
    if code in current_app.config["LANGUAGES"]:
        session["lang"] = code
    return redirect(safe_next(request.args.get("next"), url_for("home.index")))
