import json
import secrets
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode, urlparse
from urllib.request import Request, urlopen
from datetime import datetime, timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from models.admin import Admin

auth_bp = Blueprint("auth", __name__)

_RESET_PENDING_MINUTES = 15
_RESET_VERIFIED_MINUTES = 10
_RESET_IDENTIFY_MAX_ATTEMPTS = 5
_RESET_IDENTIFY_COOLDOWN_MINUTES = 10
_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


def _now_utc():
    return datetime.utcnow().replace(microsecond=0)


def _parse_session_time(value):
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", ""))
    except ValueError:
        return None


def _minutes_remaining(seconds):
    return max(1, (int(seconds) + 59) // 60)


def _safe_next_url(value):
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.netloc or parsed.scheme:
        return None
    if not value.startswith("/"):
        return None
    return value


def _google_oauth_config():
    client_id = (current_app.config.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    client_secret = (current_app.config.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    redirect_uri = (current_app.config.get("GOOGLE_OAUTH_REDIRECT_URI") or "").strip()
    if not redirect_uri:
        redirect_uri = url_for("auth.admin_google_callback", _external=True)
    if not client_id or not client_secret:
        return None
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }


def _clear_google_oauth_state():
    for key in ("admin_google_oauth_state", "admin_google_oauth_next"):
        session.pop(key, None)


def _exchange_google_code_for_id_token(config, code):
    payload = urlencode(
        {
            "code": code,
            "client_id": config["client_id"],
            "client_secret": config["client_secret"],
            "redirect_uri": config["redirect_uri"],
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    req = Request(
        _GOOGLE_TOKEN_URL,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(req, timeout=12) as resp:  # nosec B310
            body = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None, "Google sign-in failed while exchanging code."
    id_token = (body or {}).get("id_token")
    if not id_token:
        return None, "Google sign-in did not return a valid ID token."
    return id_token, ""


def _verify_google_id_token(id_token, expected_client_id):
    verify_url = f"{_GOOGLE_TOKENINFO_URL}?id_token={quote_plus(id_token)}"
    try:
        with urlopen(verify_url, timeout=12) as resp:  # nosec B310
            token_payload = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None, "Unable to validate Google ID token."
    aud = (token_payload or {}).get("aud")
    if aud != expected_client_id:
        return None, "Google ID token audience mismatch."
    email = ((token_payload or {}).get("email") or "").strip().lower()
    email_verified = str((token_payload or {}).get("email_verified") or "").lower() in {
        "true",
        "1",
    }
    if not email or not email_verified:
        return None, "Google account email is missing or unverified."
    return email, ""


def _otp_verified_for_current_user():
    return bool(
        session.get("admin_otp_verified")
        and str(session.get("admin_otp_verified_admin_id")) == str(getattr(current_user, "id", ""))
    )


def _clear_pending_verification():
    for key in ("pending_admin_id", "pending_admin_next", "pending_admin_dev_otp"):
        session.pop(key, None)


def _clear_pending_password_reset():
    for key in (
        "admin_reset_pending_admin_id",
        "admin_reset_pending_until",
        "admin_reset_allow_mobile",
        "admin_reset_allow_totp",
        "admin_reset_phone_hint",
        "admin_reset_username",
        "admin_reset_dev_otp",
    ):
        session.pop(key, None)


def _clear_verified_password_reset():
    for key in (
        "admin_reset_verified_admin_id",
        "admin_reset_verified_until",
    ):
        session.pop(key, None)


def _clear_password_reset_state():
    _clear_pending_password_reset()
    _clear_verified_password_reset()


def _reset_identify_lock_remaining_seconds():
    lock_until = _parse_session_time(session.get("admin_reset_identify_locked_until"))
    if not lock_until:
        return 0
    remaining = int((lock_until - _now_utc()).total_seconds())
    if remaining <= 0:
        session.pop("admin_reset_identify_locked_until", None)
        session.pop("admin_reset_identify_attempts", None)
        return 0
    return remaining


def _record_reset_identify_failure():
    attempts = int(session.get("admin_reset_identify_attempts", 0)) + 1
    if attempts >= _RESET_IDENTIFY_MAX_ATTEMPTS:
        lock_until = _now_utc() + timedelta(minutes=_RESET_IDENTIFY_COOLDOWN_MINUTES)
        session["admin_reset_identify_locked_until"] = lock_until.isoformat()
        session["admin_reset_identify_attempts"] = 0
        return 0
    session["admin_reset_identify_attempts"] = attempts
    return _RESET_IDENTIFY_MAX_ATTEMPTS - attempts


def _clear_reset_identify_guard():
    session.pop("admin_reset_identify_attempts", None)
    session.pop("admin_reset_identify_locked_until", None)


def _resolve_admin_identifier(identifier):
    value = (identifier or "").strip()
    if not value:
        return None
    admin = Admin.get_by_username(value, include_inactive=True)
    if admin:
        return admin
    return Admin.get_by_email(value, include_inactive=True)


def _load_pending_reset_admin():
    admin_id = session.get("admin_reset_pending_admin_id")
    expires_at = _parse_session_time(session.get("admin_reset_pending_until"))
    if not admin_id or not expires_at:
        _clear_pending_password_reset()
        return None, "Start password reset again."
    if expires_at < _now_utc():
        _clear_pending_password_reset()
        return None, "Reset request expired. Start again."
    admin = Admin.get_by_id(admin_id, include_inactive=True)
    if not admin or not admin.is_active:
        _clear_pending_password_reset()
        return None, "Account is inactive."
    return admin, ""


def _load_verified_reset_admin():
    admin_id = session.get("admin_reset_verified_admin_id")
    expires_at = _parse_session_time(session.get("admin_reset_verified_until"))
    if not admin_id or not expires_at:
        _clear_verified_password_reset()
        return None, "Verify OTP before setting a new password."
    if expires_at < _now_utc():
        _clear_verified_password_reset()
        return None, "Password reset session expired. Start again."
    admin = Admin.get_by_id(admin_id, include_inactive=True)
    if not admin or not admin.is_active:
        _clear_verified_password_reset()
        return None, "Account is inactive."
    return admin, ""


def _finalize_admin_login(admin, otp_completed=False):
    login_user(admin)
    session["admin_otp_verified"] = bool(otp_completed)
    session["admin_otp_verified_admin_id"] = admin.id
    next_url = _safe_next_url(session.pop("pending_admin_next", None))
    _clear_pending_verification()
    return redirect(next_url or url_for("admin.dashboard"))


@auth_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "GET":
        _clear_google_oauth_state()
    if current_user.is_authenticated:
        if current_user.requires_login_otp() and not _otp_verified_for_current_user():
            session["pending_admin_id"] = current_user.id
            session["pending_admin_next"] = _safe_next_url(request.args.get("next")) or url_for("admin.dashboard")
            if current_user.can_use_mobile_otp():
                result = current_user.issue_mobile_otp(force=False)
                if result.get("dev_code"):
                    session["pending_admin_dev_otp"] = result.get("dev_code")
            return redirect(url_for("auth.admin_verify"))
        return redirect(url_for("admin.dashboard"))
    next_url = _safe_next_url(request.args.get("next") or request.form.get("next"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        admin = Admin.get_by_username(username, include_inactive=True)
        if admin and admin.is_active and admin.check_password(password):
            _clear_pending_verification()
            session["pending_admin_id"] = admin.id
            if next_url:
                session["pending_admin_next"] = next_url
            if admin.requires_login_otp():
                if admin.can_use_mobile_otp():
                    result = admin.issue_mobile_otp(force=True)
                    if result.get("ok"):
                        if result.get("dev_code"):
                            session["pending_admin_dev_otp"] = result.get("dev_code")
                        flash(result.get("message") or "OTP sent.", "info")
                    else:
                        flash(result.get("message") or "Unable to send OTP.", "danger")
                        return render_template("admin/login.html")
                flash("Password verified. Complete OTP verification to continue.", "info")
                return redirect(url_for("auth.admin_verify"))
            flash("Welcome back!", "success")
            return _finalize_admin_login(admin, otp_completed=False)
        flash("Invalid credentials.", "danger")
    return render_template("admin/login.html")


@auth_bp.route("/admin/login/google")
def admin_google_login():
    if current_user.is_authenticated:
        if current_user.requires_login_otp() and not _otp_verified_for_current_user():
            session["pending_admin_id"] = current_user.id
            session["pending_admin_next"] = _safe_next_url(request.args.get("next")) or url_for("admin.dashboard")
            if current_user.can_use_mobile_otp():
                result = current_user.issue_mobile_otp(force=False)
                if result.get("dev_code"):
                    session["pending_admin_dev_otp"] = result.get("dev_code")
            return redirect(url_for("auth.admin_verify"))
        return redirect(url_for("admin.dashboard"))

    config = _google_oauth_config()
    if not config:
        flash("Google login is not configured for this environment.", "warning")
        return redirect(url_for("auth.admin_login"))

    next_url = _safe_next_url(request.args.get("next"))
    state = secrets.token_urlsafe(24)
    session["admin_google_oauth_state"] = state
    if next_url:
        session["admin_google_oauth_next"] = next_url
    else:
        session.pop("admin_google_oauth_next", None)

    params = {
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
        "access_type": "online",
    }
    return redirect(f"{_GOOGLE_AUTH_URL}?{urlencode(params)}")


@auth_bp.route("/admin/login/google/callback")
def admin_google_callback():
    config = _google_oauth_config()
    if not config:
        flash("Google login is not configured for this environment.", "warning")
        return redirect(url_for("auth.admin_login"))

    expected_state = session.get("admin_google_oauth_state")
    received_state = request.args.get("state")
    oauth_next = _safe_next_url(session.get("admin_google_oauth_next"))
    _clear_google_oauth_state()
    if not expected_state or not received_state or expected_state != received_state:
        flash("Invalid Google sign-in state. Please try again.", "danger")
        return redirect(url_for("auth.admin_login"))

    if request.args.get("error"):
        flash("Google sign-in was cancelled or denied.", "warning")
        return redirect(url_for("auth.admin_login"))

    code = (request.args.get("code") or "").strip()
    if not code:
        flash("Google sign-in did not return an authorization code.", "danger")
        return redirect(url_for("auth.admin_login"))

    id_token, token_error = _exchange_google_code_for_id_token(config, code)
    if not id_token:
        flash(token_error or "Unable to complete Google sign-in.", "danger")
        return redirect(url_for("auth.admin_login"))

    email, verify_error = _verify_google_id_token(id_token, config["client_id"])
    if not email:
        flash(verify_error or "Unable to verify Google account.", "danger")
        return redirect(url_for("auth.admin_login"))

    admin = Admin.get_by_email(email, include_inactive=True)
    if not admin or not admin.is_active:
        flash("Your Google account is not linked to an active admin account.", "danger")
        return redirect(url_for("auth.admin_login"))

    _clear_pending_verification()
    session["pending_admin_id"] = admin.id
    if oauth_next:
        session["pending_admin_next"] = oauth_next

    if admin.requires_login_otp():
        if admin.can_use_mobile_otp():
            result = admin.issue_mobile_otp(force=True)
            if result.get("ok"):
                if result.get("dev_code"):
                    session["pending_admin_dev_otp"] = result.get("dev_code")
                flash(result.get("message") or "OTP sent.", "info")
            else:
                _clear_pending_verification()
                flash(result.get("message") or "Unable to send OTP.", "danger")
                return redirect(url_for("auth.admin_login"))
        flash("Google account verified. Complete OTP verification to continue.", "info")
        return redirect(url_for("auth.admin_verify"))

    flash("Google sign-in successful. Welcome back!", "success")
    return _finalize_admin_login(admin, otp_completed=False)


@auth_bp.route("/admin/forgot-password", methods=["GET", "POST"])
def admin_forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    lock_remaining = _reset_identify_lock_remaining_seconds()
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        mobile = request.form.get("mobile", "").strip()

        if lock_remaining > 0:
            flash(
                f"Too many reset attempts. Try again in {_minutes_remaining(lock_remaining)} minute(s).",
                "danger",
            )
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        if not identifier:
            flash("Enter your admin username or email.", "danger")
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        admin = _resolve_admin_identifier(identifier)
        if not admin or not admin.is_active:
            remaining = _record_reset_identify_failure()
            if remaining == 0:
                lock_remaining = _reset_identify_lock_remaining_seconds()
                flash(
                    f"Too many reset attempts. Try again in {_minutes_remaining(lock_remaining)} minute(s).",
                    "danger",
                )
            else:
                flash("Unable to verify account details.", "danger")
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        if admin.can_use_mobile_otp() and not admin.matches_phone(mobile):
            remaining = _record_reset_identify_failure()
            if remaining == 0:
                lock_remaining = _reset_identify_lock_remaining_seconds()
                flash(
                    f"Too many reset attempts. Try again in {_minutes_remaining(lock_remaining)} minute(s).",
                    "danger",
                )
            else:
                flash("Unable to verify account details.", "danger")
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        can_reset, message = admin.can_attempt_password_reset()
        if not can_reset:
            flash(message, "danger")
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        show_mobile = admin.can_use_mobile_otp()
        show_totp = admin.can_use_totp()
        if not show_mobile and not show_totp:
            flash("No OTP method is configured for this account. Contact super admin.", "danger")
            return render_template("admin/forgot_password_identify.html", identifier=identifier, mobile=mobile)

        _clear_password_reset_state()
        _clear_reset_identify_guard()
        session["admin_reset_pending_admin_id"] = admin.id
        session["admin_reset_pending_until"] = (_now_utc() + timedelta(minutes=_RESET_PENDING_MINUTES)).isoformat()
        session["admin_reset_allow_mobile"] = 1 if show_mobile else 0
        session["admin_reset_allow_totp"] = 1 if show_totp else 0
        session["admin_reset_phone_hint"] = admin.masked_phone()
        session["admin_reset_username"] = admin.username

        if show_mobile:
            result = admin.issue_mobile_otp(force=True)
            if result.get("ok"):
                if result.get("dev_code"):
                    session["admin_reset_dev_otp"] = result.get("dev_code")
                flash(result.get("message") or "OTP sent.", "info")
            elif show_totp:
                session["admin_reset_allow_mobile"] = 0
                session.pop("admin_reset_phone_hint", None)
                session.pop("admin_reset_dev_otp", None)
                flash(
                    (result.get("message") or "Unable to send mobile OTP.")
                    + " Use authenticator verification instead.",
                    "warning",
                )
            else:
                _clear_pending_password_reset()
                flash(result.get("message") or "Unable to send OTP.", "danger")
                return render_template(
                    "admin/forgot_password_identify.html",
                    identifier=identifier,
                    mobile=mobile,
                )

        flash("Identity verified. Complete OTP verification to continue.", "info")
        return redirect(url_for("auth.admin_forgot_password_verify"))

    return render_template("admin/forgot_password_identify.html")


@auth_bp.route("/admin/forgot-password/verify", methods=["GET", "POST"])
def admin_forgot_password_verify():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    admin, message = _load_pending_reset_admin()
    if not admin:
        flash(message, "warning")
        return redirect(url_for("auth.admin_forgot_password"))

    show_mobile = bool(session.get("admin_reset_allow_mobile")) and admin.can_use_mobile_otp()
    show_totp = bool(session.get("admin_reset_allow_totp")) and admin.can_use_totp()
    if not show_mobile and not show_totp:
        _clear_password_reset_state()
        flash("No OTP method is available for this account.", "danger")
        return redirect(url_for("auth.admin_forgot_password"))

    if request.method == "POST":
        action = (request.form.get("action") or "").strip().lower()
        if action == "verify_mobile":
            if not show_mobile:
                flash("Mobile OTP verification is unavailable.", "danger")
            else:
                ok, feedback = admin.verify_password_reset_otp("mobile", request.form.get("mobile_otp"))
                flash(feedback, "success" if ok else "danger")
                if ok:
                    _clear_pending_password_reset()
                    session["admin_reset_verified_admin_id"] = admin.id
                    session["admin_reset_verified_until"] = (
                        _now_utc() + timedelta(minutes=_RESET_VERIFIED_MINUTES)
                    ).isoformat()
                    return redirect(url_for("auth.admin_forgot_password_reset"))
        elif action == "verify_totp":
            if not show_totp:
                flash("Authenticator verification is unavailable.", "danger")
            else:
                ok, feedback = admin.verify_password_reset_otp("totp", request.form.get("totp_code"))
                flash(feedback, "success" if ok else "danger")
                if ok:
                    _clear_pending_password_reset()
                    session["admin_reset_verified_admin_id"] = admin.id
                    session["admin_reset_verified_until"] = (
                        _now_utc() + timedelta(minutes=_RESET_VERIFIED_MINUTES)
                    ).isoformat()
                    return redirect(url_for("auth.admin_forgot_password_reset"))
        elif action == "resend_mobile":
            if not show_mobile:
                flash("Mobile OTP verification is unavailable.", "danger")
            else:
                can_reset, reset_message = admin.can_attempt_password_reset()
                if not can_reset:
                    flash(reset_message, "danger")
                else:
                    result = admin.issue_mobile_otp(force=True)
                    if result.get("ok"):
                        if result.get("dev_code"):
                            session["admin_reset_dev_otp"] = result.get("dev_code")
                        flash(result.get("message") or "OTP sent.", "info")
                    else:
                        flash(result.get("message") or "Unable to send OTP.", "danger")
        else:
            flash("Invalid verification action.", "danger")

    return render_template(
        "admin/forgot_password_verify.html",
        pending_admin=admin,
        show_totp=show_totp,
        show_mobile=show_mobile,
        phone_hint=session.get("admin_reset_phone_hint"),
        dev_otp=session.get("admin_reset_dev_otp"),
    )


@auth_bp.route("/admin/forgot-password/reset", methods=["GET", "POST"])
def admin_forgot_password_reset():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    admin, message = _load_verified_reset_admin()
    if not admin:
        flash(message, "warning")
        return redirect(url_for("auth.admin_forgot_password"))

    if request.method == "POST":
        new_password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not new_password:
            flash("Enter a new password.", "danger")
        elif new_password != confirm_password:
            flash("Password and confirmation do not match.", "danger")
        else:
            ok, feedback = admin.update_password(new_password)
            if ok:
                _clear_password_reset_state()
                flash("Password reset successful. Login with your new password.", "success")
                return redirect(url_for("auth.admin_login"))
            flash(feedback, "danger")

    return render_template("admin/forgot_password_reset.html", reset_admin=admin)


@auth_bp.route("/admin/verify", methods=["GET", "POST"])
def admin_verify():
    pending_admin_id = session.get("pending_admin_id")
    if not pending_admin_id:
        flash("Please login first.", "warning")
        return redirect(url_for("auth.admin_login"))

    admin = Admin.get_by_id(pending_admin_id, include_inactive=True)
    if not admin or not admin.is_active:
        _clear_pending_verification()
        flash("Your account is inactive.", "danger")
        return redirect(url_for("auth.admin_login"))

    show_totp = admin.can_use_totp()
    show_mobile = admin.can_use_mobile_otp()

    if request.method == "POST":
        action = (request.form.get("action") or "").strip().lower()
        if action == "verify_totp":
            ok, message = admin.verify_totp(request.form.get("totp_code"))
            flash(message, "success" if ok else "danger")
            if ok:
                return _finalize_admin_login(admin, otp_completed=True)
        elif action == "verify_mobile":
            ok, message = admin.verify_mobile_otp(request.form.get("mobile_otp"))
            flash(message, "success" if ok else "danger")
            if ok:
                return _finalize_admin_login(admin, otp_completed=True)
        elif action == "resend_mobile":
            result = admin.issue_mobile_otp(force=True)
            if result.get("ok"):
                if result.get("dev_code"):
                    session["pending_admin_dev_otp"] = result.get("dev_code")
                flash(result.get("message") or "OTP sent.", "info")
            else:
                flash(result.get("message") or "Unable to send OTP.", "danger")
        else:
            flash("Invalid verification action.", "danger")

    return render_template(
        "admin/verify_otp.html",
        pending_admin=admin,
        show_totp=show_totp,
        show_mobile=show_mobile,
        dev_otp=session.get("pending_admin_dev_otp"),
    )


@auth_bp.route("/admin/logout")
@login_required
def admin_logout():
    logout_user()
    _clear_pending_verification()
    _clear_password_reset_state()
    session.pop("admin_otp_verified", None)
    session.pop("admin_otp_verified_admin_id", None)
    flash("Logged out.", "info")
    return redirect(url_for("public.home"))
