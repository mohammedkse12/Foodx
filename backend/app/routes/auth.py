"""Authentication, registration and OTP routes (JSON API)."""
import hmac
import re
import secrets
import time
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request, session
from flask_jwt_extended import (
    create_access_token,
    decode_token,
    get_jwt_identity,
    jwt_required,
    set_access_cookies,
    unset_jwt_cookies,
)
from jwt.exceptions import InvalidTokenError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import generate_password_hash

from ..extensions import db
from ..security import client_ip, log_security_event
from ..services.authentication_service import authentication_service
from ..services.mailer import send_otp_email
from .api_common import ensure_wallet

bp = Blueprint("auth", __name__)

MAX_LOGIN_INPUT = 255
MAX_OTP_RESENDS = 5
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
FACTORY_PASSWORD_RE = re.compile(r"^[A-Za-z\d@$!%*?&]+$")


def _get_client_ip():
    return client_ip()


def _error(message, status=400, code=None):
    payload = {"ok": False, "message": message}
    if code:
        payload["code"] = code
    return jsonify(payload), status


def _json_body():
    if request.is_json:
        data = request.get_json(silent=True)
    else:
        data = dict(request.form)
    return data if isinstance(data, dict) else {}


def _mask_email(email):
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    return local[:1] + "***@" + domain


def _new_otp():
    return str(secrets.randbelow(900000) + 100000)


def _otp_not_sent_message(prefix="لم يتم تجهيز إعدادات إرسال البريد بعد."):
    config = current_app.config
    if config.get("MAIL_SERVER") and config.get("MAIL_USERNAME") and config.get("MAIL_PASSWORD"):
        return "تعذر إرسال رمز التحقق عبر البريد الإلكتروني. يرجى المحاولة مرة أخرى لاحقاً."
    if config.get("ALLOW_CONSOLE_OTP"):
        return prefix + " رمز التحقق متوفر في سجل الخادم للتجربة."
    return (
        "خدمة إرسال رمز التحقق عبر البريد الإلكتروني غير مهيأة حالياً. "
        "يرجى التواصل مع إدارة المنصة."
    )


def _fake_otp_mode():
    return bool(current_app.config.get("OTP_FAKE_MODE"))


def _deliver_otp(email, otp_code, fallback_prefix):
    """Return (sent, message, demo_code) without leaking codes when real SMTP is on."""
    if _fake_otp_mode():
        return (
            False,
            "وضع التجربة مفعّل: استخدم رمز التحقق الظاهر في الشاشة.",
            otp_code,
        )
    sent = send_otp_email(email, otp_code)
    if sent:
        return True, "تم إرسال رمز التحقق (OTP) إلى بريدك الإلكتروني.", None
    return False, _otp_not_sent_message(fallback_prefix), None


def _send_otp_response(mode, email, otp_code):
    sent, message, demo_code = _deliver_otp(
        email, otp_code, "لم يتم تجهيز إعدادات إرسال البريد بعد."
    )
    payload = {
        "ok": True,
        "step": "otp",
        "mode": mode,
        "masked_email": _mask_email(email),
        "message": message,
    }
    if demo_code is not None:
        payload["demo_code"] = demo_code
    return jsonify(payload)


def _revoke_current_access_token():
    """Revoke the current access token; enforce CSRF for cookie auth.

    Cookie-delivered tokens use Flask-JWT-Extended's CSRF claim. A Bearer
    token in the Authorization header is not ambiently attached by browsers,
    so it can be revoked without a CSRF header.
    """
    header = request.headers.get("Authorization", "")
    raw_token = None
    from_header = False
    if header.lower().startswith("bearer "):
        raw_token = header[7:].strip()
        from_header = bool(raw_token)
    if not raw_token:
        cookie_name = current_app.config.get(
            "JWT_ACCESS_COOKIE_NAME", "access_token_cookie"
        )
        raw_token = request.cookies.get(cookie_name)
    if not raw_token:
        return None, None
    try:
        payload = decode_token(raw_token)
    except (InvalidTokenError, TypeError, ValueError):
        return None, None
    if payload.get("type") != "access":
        return None, None

    csrf_claim = payload.get("csrf")
    if not from_header and csrf_claim:
        supplied = request.headers.get("X-CSRF-TOKEN", "")
        if not supplied or not hmac.compare_digest(str(csrf_claim), supplied):
            return None, _error("رمز حماية الطلب غير صالح.", 401, "CSRF_ERROR")

    jti = payload.get("jti")
    exp = payload.get("exp")
    try:
        expires_at = datetime.fromtimestamp(float(exp), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None, None
    if not jti or expires_at <= datetime.now(timezone.utc):
        return None, None
    now = datetime.now(timezone.utc)
    try:
        db.session.execute(
            text(
                "INSERT INTO revoked_tokens (jti, expires_at) "
                "VALUES (:jti, :expires_at) "
                "ON CONFLICT (jti) DO NOTHING"
            ),
            {"jti": str(jti), "expires_at": expires_at},
        )
        db.session.execute(
            text("DELETE FROM revoked_tokens WHERE expires_at <= :now"),
            {"now": now},
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Unable to persist token revocation")
        return None, _error(
            "تعذر إتمام تسجيل الخروج بأمان. حاول مرة أخرى.", 500, "LOGOUT_FAILED"
        )
    return payload.get("sub"), None


def _get_pending_flow():
    """Pick the active OTP flow (signup|login). If both exist, the most recent wins."""
    pending_signup = session.get("pending_signup")
    pending_login = session.get("pending_login")
    if pending_signup and pending_login:
        if pending_signup.get("expires_at", 0) >= pending_login.get("expires_at", 0):
            return pending_signup, "signup"
        return pending_login, "login"
    if pending_signup:
        return pending_signup, "signup"
    if pending_login:
        return pending_login, "login"
    return None, None


def _save_pending(mode, pending):
    if mode == "signup":
        session["pending_signup"] = pending
    else:
        session["pending_login"] = pending
    session.modified = True


# ---------------------------------------------------------------------------
# Authentication API (JSON, session-based OTP before issuing JWT cookies)
# ---------------------------------------------------------------------------

@bp.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    ip = _get_client_ip()
    data = _json_body()
    raw_identifier = data.get("user_id") or data.get("username") or ""
    raw_password = data.get("password") or ""
    if not isinstance(raw_identifier, str) or not isinstance(raw_password, str):
        return _error("يرجى إدخال اسم المستخدم وكلمة المرور", 400, "INVALID_INPUT")
    identifier = raw_identifier.strip()
    password = raw_password

    if (
        not identifier
        or not password
        or len(identifier) > MAX_LOGIN_INPUT
        or len(password) > MAX_LOGIN_INPUT
    ):
        return _error("يرجى إدخال اسم المستخدم وكلمة المرور", 400, "INVALID_INPUT")

    try:
        login_result = authentication_service.authenticate(
            identifier, password, ip
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Unable to access login lockout state")
        return _error(
            "تعذر التحقق من حالة تسجيل الدخول. حاول مرة أخرى.",
            503,
            "AUTH_UNAVAILABLE",
        )

    if login_result.status == "locked":
        log_security_event(
            "login_locked", failures=login_result.lockout.failed_attempts
        )
        return _error(
            "لقد تجاوزت عدد محاولات تسجيل الدخول المسموحة (5 محاولات). يمكنك المحاولة مرة أخرى بعد ساعتين.",
            429,
            "LOCKED_OUT",
        )

    if login_result.status == "success":
        account = login_result.account
        db_user_id = account["id"]
        username = account["username"]
        email = account["email"]
        role = account["role"]
        otp_code = _new_otp()
        session["pending_login"] = {
            "user_id": db_user_id,
            "username": username,
            "email": email,
            "role": role,
            "otp_code": otp_code,
            "attempts": 0,
            "resend_count": 0,
            "expires_at": time.time() + 600,
        }
        session.pop("pending_signup", None)
        session.modified = True
        log_security_event("login_otp_issued", level="info", user_id=db_user_id)
        return _send_otp_response("login", email, otp_code)

    failures = login_result.lockout.failed_attempts
    remaining = login_result.lockout.remaining_attempts
    log_security_event("login_failed", level="info", failures=failures)
    if remaining <= 0:
        log_security_event("login_lockout_triggered", failures=failures)
        message = "لقد تجاوزت عدد محاولات تسجيل الدخول المسموحة (5 محاولات). يمكنك المحاولة مرة أخرى بعد ساعتين."
    else:
        message = f"اسم المستخدم أو كلمة المرور غير صحيحة. متبقي {remaining} محاولات."
    return _error(message, 401, "INVALID_CREDENTIALS")


@bp.route("/api/auth/signup/merchant", methods=["POST"])
def api_auth_signup_merchant():
    data = _json_body()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    email = str(data.get("email") or "").strip()
    phone = str(data.get("phone") or "").strip()
    location = str(data.get("detailed_location") or data.get("other_location") or "").strip()
    national_id = str(data.get("national_id") or "").strip()

    if len(username) < 4 or len(username) > 30:
        return _error("اسم المستخدم يجب أن يكون بين 4 و30 حرفاً.", 400, "INVALID_USERNAME")
    if len(password) < 8 or len(password) > 32:
        return _error("كلمة المرور يجب أن تكون بين 8 و32 حرفاً.", 400, "INVALID_PASSWORD")
    if len(email) > 255 or not EMAIL_RE.match(email):
        return _error("يرجى إدخال بريد إلكتروني صحيح.", 400, "INVALID_EMAIL")
    if not re.fullmatch(r"\d{9,12}", phone):
        return _error("رقم الهاتف يجب أن يتكون من 9 إلى 12 رقماً.", 400, "INVALID_PHONE")
    if not location:
        return _error("يرجى إدخال الموقع بالتفصيل.", 400, "INVALID_LOCATION")
    if len(location) > 255:
        return _error("الموقع طويل جداً.", 400, "INVALID_LOCATION")
    if not national_id or not national_id.isdigit():
        return _error("الرقم الوطني يجب أن يتكون من أرقام فقط.", 400, "INVALID_NATIONAL_ID")
    if len(national_id) < 11:
        return _error("الرقم الوطني يجب أن يتكون من 11 رقماً على الأقل.", 400, "INVALID_NATIONAL_ID")
    if len(national_id) > 32:
        return _error("الرقم الوطني طويل جداً.", 400, "INVALID_NATIONAL_ID")

    existing_account = db.session.execute(
        text("SELECT id FROM users WHERE username = :u OR email = :e;"),
        {"u": username, "e": email},
    ).fetchone()
    if existing_account:
        return _error(
            "يوجد حساب مسجل مسبقاً بنفس اسم المستخدم أو البريد الإلكتروني. إذا كان لك حساب بالفعل فبإمكانك تسجيل الدخول مباشرة.",
            409,
            "ACCOUNT_EXISTS",
        )

    nationa_num = int(national_id[-9:])
    existing_national = db.session.execute(
        text("SELECT id FROM merchants WHERE nationa_num = :n;"),
        {"n": nationa_num},
    ).fetchone()
    if existing_national:
        return _error(
            "هذا الرقم الوطني مسجل مسبقاً. إذا كان حسابك مسجلاً بالفعل يمكنك تسجيل الدخول مباشرة.",
            409,
            "NATIONAL_ID_EXISTS",
        )

    otp_code = _new_otp()
    session["pending_signup"] = {
        "role": "merchant",
        "form_data": {
            "username": username,
            "email": email,
            "phone": phone,
            "detailed_location": location,
            "national_id": national_id,
        },
        "hashed_password": generate_password_hash(password),
        "email": email,
        "otp_code": otp_code,
        "attempts": 0,
        "resend_count": 0,
        "expires_at": time.time() + 600,
    }
    session.pop("pending_login", None)
    session.modified = True
    log_security_event("signup_otp_issued", level="info", role="merchant")
    return _send_otp_response("signup", email, otp_code)


@bp.route("/api/auth/signup/factory", methods=["POST"])
def api_auth_signup_factory():
    data = _json_body()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    factory_name = str(data.get("factory_name") or "").strip()
    email = str(data.get("email") or "").strip()
    phone = str(data.get("phone") or "").strip()
    location = str(data.get("location") or "").strip()
    shipping_available = str(data.get("shipping_available") or "").strip()
    commercial_register = str(data.get("commercial_register") or "").strip()

    if len(username) < 10 or len(username) > 30:
        return _error("اسم المستخدم يجب أن يكون بين 10 و30 حرفاً.", 400, "INVALID_USERNAME")
    if len(password) < 8 or len(password) > 25:
        return _error("كلمة المرور يجب أن تكون بين 8 و25 حرفاً.", 400, "INVALID_PASSWORD")
    if not FACTORY_PASSWORD_RE.match(password):
        return _error("كلمة المرور تحتوي على رموز غير مسموحة.", 400, "INVALID_PASSWORD")
    if len(factory_name) < 2 or len(factory_name) > 50:
        return _error("اسم المصنع يجب أن يكون بين 2 و50 حرفاً.", 400, "INVALID_FACTORY_NAME")
    if len(email) > 255 or not EMAIL_RE.match(email):
        return _error("يرجى إدخال بريد إلكتروني صحيح.", 400, "INVALID_EMAIL")
    if not re.fullmatch(r"\d{9,12}", phone):
        return _error("رقم الهاتف يجب أن يتكون من 9 إلى 12 رقماً.", 400, "INVALID_PHONE")
    if not location:
        return _error("يرجى إدخال الموقع بالتفصيل.", 400, "INVALID_LOCATION")
    if len(location) > 255:
        return _error("الموقع طويل جداً.", 400, "INVALID_LOCATION")
    if shipping_available not in ("yes", "no"):
        return _error("يرجى تحديد مدى توفر وسيلة شحن للطلبات.", 400, "INVALID_SHIPPING")
    if len(commercial_register) > 100 or not commercial_register.isdigit():
        return _error("رقم السجل التجاري يجب أن يتكون من أرقام فقط.", 400, "INVALID_COMMERCIAL_REGISTER")

    existing_account = db.session.execute(
        text("SELECT id FROM users WHERE username = :u OR email = :e;"),
        {"u": username, "e": email},
    ).fetchone()
    if existing_account:
        return _error(
            "يوجد حساب مسجل مسبقاً بنفس اسم المستخدم أو البريد الإلكتروني. إذا كان لك حساب بالفعل فبإمكانك تسجيل الدخول مباشرة.",
            409,
            "ACCOUNT_EXISTS",
        )

    otp_code = _new_otp()
    session["pending_signup"] = {
        "role": "Manufacturer",
        "form_data": {
            "username": username,
            "email": email,
            "phone": phone,
            "factory_name": factory_name,
            "location": location,
            "shipping_available": shipping_available,
            "commercial_register": commercial_register,
        },
        "hashed_password": generate_password_hash(password),
        "email": email,
        "otp_code": otp_code,
        "attempts": 0,
        "resend_count": 0,
        "expires_at": time.time() + 600,
    }
    session.pop("pending_login", None)
    session.modified = True
    log_security_event("signup_otp_issued", level="info", role="Manufacturer")
    return _send_otp_response("signup", email, otp_code)


@bp.route("/api/auth/pending", methods=["GET"])
def api_auth_pending():
    pending, mode = _get_pending_flow()
    if not pending:
        return jsonify(None)
    if time.time() > pending.get("expires_at", 0):
        state = "expired"
    elif pending.get("attempts", 0) >= 5:
        state = "blocked"
    else:
        state = "ok"
    payload = {
        "mode": mode,
        "masked_email": _mask_email(pending.get("email")),
        "state": state,
    }
    if _fake_otp_mode() and pending.get("otp_code"):
        payload["demo_code"] = str(pending["otp_code"])
    return jsonify(payload)


@bp.route("/api/auth/verify-otp", methods=["POST"])
def api_auth_verify_otp():
    pending, mode = _get_pending_flow()
    if not pending:
        return _error("لا يوجد طلب تحقق معلق. يرجى البدء من جديد.", 400, "NO_PENDING")

    if time.time() > pending.get("expires_at", 0):
        return _error("انتهت صلاحية رمز التحقق. يرجى طلب رمز جديد.", 400, "OTP_EXPIRED")
    if pending.get("attempts", 0) >= 5:
        return _error("تم بلوغ الحد الأقصى للمحاولات (5). يرجى طلب رمز جديد للمتابعة.", 429, "OTP_BLOCKED")

    data = _json_body()
    submitted_raw = data.get("otp")
    submitted_otp = str(submitted_raw).strip() if isinstance(submitted_raw, (str, int)) else ""
    if len(submitted_otp) > 16:
        submitted_otp = "invalid-otp"
    expected_otp = str(pending.get("otp_code") or "")
    valid_otp = bool(submitted_otp) and hmac.compare_digest(
        submitted_otp.encode("utf-8"), expected_otp.encode("utf-8")
    )
    if not valid_otp:
        pending["attempts"] = pending.get("attempts", 0) + 1
        _save_pending(mode, pending)
        log_security_event(
            "otp_failed", level="info", mode=mode, attempts=pending["attempts"]
        )
        if pending["attempts"] >= 5:
            log_security_event("otp_blocked", mode=mode)
            return _error("تم بلوغ الحد الأقصى للمحاولات (5). يرجى طلب رمز جديد للمتابعة.", 429, "OTP_BLOCKED")
        return _error(
            f"رمز التحقق غير صحيح. المحاولات المتبقية: {5 - pending['attempts']}",
            400,
            "INVALID_OTP",
        )

    if mode == "login":
        # Re-read the account so deleted accounts or role changes are honoured.
        account = db.session.execute(
            text(
                "SELECT id, username, email, role FROM users WHERE id = :id"
            ),
            {"id": pending["user_id"]},
        ).mappings().first()
        if not account:
            session.clear()
            session.modified = True
            return _error(
                "انتهت صلاحية الحساب. يرجى تسجيل الدخول من جديد.",
                401,
                "ACCOUNT_UNAVAILABLE",
            )
        access_token = create_access_token(
            identity=str(account["id"]),
            additional_claims={
                "username": account["username"],
                "role": account["role"],
            },
        )
        session.clear()
        session.sid_reset = True
        session.modified = True
        log_security_event(
            "login_success", level="info", user_id=account["id"]
        )
        response = jsonify({
            "ok": True,
            "mode": "login",
            "message": "تم تسجيل الدخول بنجاح",
            "user": {
                "id": account["id"],
                "username": account["username"],
                "email": account["email"],
                "role": account["role"],
            },
        })
        set_access_cookies(response, access_token)
        return response

    # mode == 'signup': create the account now that OTP is confirmed
    try:
        role = pending["role"]
        form_data = pending["form_data"]
        hashed_password = pending["hashed_password"]
        email = pending["email"]

        sql_user = text("""
            INSERT INTO users (username, email, password, role, phone)
            VALUES (:username, :email, :password, :role, :phone)
            RETURNING id;
        """)
        result = db.session.execute(sql_user, {
            "username": form_data["username"],
            "email": email,
            "password": hashed_password,
            "role": role,
            "phone": form_data["phone"],
        })
        user_id = result.fetchone()[0]
        # Every non-Admin account gets exactly one wallet immediately.
        ensure_wallet(user_id)

        if role == "Manufacturer":
            sql_manufacturer = text("""
                INSERT INTO manufacturers (id, commercial_register, address, have_cars, factory_name)
                VALUES (:user_id, :commercial_register, :address, :have_cars, :factory_name);
            """)
            db.session.execute(sql_manufacturer, {
                "user_id": user_id,
                "commercial_register": form_data["commercial_register"],
                "address": form_data["location"],
                "have_cars": form_data["shipping_available"] == "yes",
                "factory_name": form_data["factory_name"],
            })
        else:  # merchant
            nationa_num = int(str(form_data["national_id"])[-9:]) if form_data.get("national_id") else None
            sql_merchant = text("""
                INSERT INTO merchants (id, commercial_register, shipping_address, nationa_num)
                VALUES (:user_id, :commercial_register, :shipping_address, :nationa_num);
            """)
            db.session.execute(sql_merchant, {
                "user_id": user_id,
                "commercial_register": None,
                "shipping_address": form_data["detailed_location"],
                "nationa_num": nationa_num,
            })

        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        session.clear()
        session.modified = True
        log_security_event(
            "signup_duplicate_conflict", role=pending.get("role")
        )
        return _error(
            "استُخدم اسم المستخدم أو البريد الإلكتروني أو الرقم الوطني أثناء تأكيد الحساب. يرجى بدء التسجيل من جديد.",
            409,
            "DUPLICATE_ACCOUNT",
        )
    except (SQLAlchemyError, KeyError, TypeError, ValueError):
        db.session.rollback()
        current_app.logger.exception("Account confirmation failed")
        return _error(
            "حدث خطأ أثناء تأكيد الحساب. يرجى المحاولة مرة أخرى.",
            500,
            "SIGNUP_FAILED",
        )

    session.clear()
    session.sid_reset = True
    session.modified = True
    log_security_event(
        "signup_confirmed", level="info", role=role, user_id=user_id
    )
    return jsonify({
        "ok": True,
        "mode": "signup",
        "message": "تم تأكيد البريد الإلكتروني وإنشاء الحساب بنجاح! يمكنك الآن تسجيل الدخول.",
    }), 201


@bp.route("/api/auth/resend-otp", methods=["POST"])
def api_auth_resend_otp():
    pending, mode = _get_pending_flow()
    if not pending:
        return _error("لا يوجد طلب تحقق معلق.", 400, "NO_PENDING")

    resend_count = int(pending.get("resend_count", 0) or 0)
    if resend_count >= MAX_OTP_RESENDS:
        log_security_event("otp_resend_limit", mode=mode)
        return _error(
            "تم بلوغ الحد الأقصى لإعادة إرسال رمز التحقق. يرجى بدء العملية من جديد.",
            429,
            "OTP_RESEND_LIMIT",
        )

    new_otp = _new_otp()
    pending["otp_code"] = new_otp
    pending["attempts"] = 0
    pending["resend_count"] = resend_count + 1
    pending["expires_at"] = time.time() + 600
    _save_pending(mode, pending)

    _sent, message, demo_code = _deliver_otp(
        pending["email"], new_otp, "لم يتم تجهيز إعدادات إرسال البريد بعد."
    )
    payload = {"ok": True, "message": message}
    if demo_code is not None:
        payload["demo_code"] = demo_code
    return jsonify(payload)


@bp.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    subject, csrf_error = _revoke_current_access_token()
    if csrf_error:
        log_security_event("logout_csrf_rejected")
        return csrf_error
    session.clear()
    session.sid_reset = True
    session.modified = True
    response = jsonify({"ok": True, "message": "تم تسجيل الخروج بنجاح"})
    unset_jwt_cookies(response)
    log_security_event("logout", level="info", user_id=subject)
    return response


@bp.route("/api/auth/me", methods=["GET"])
@jwt_required()
def api_auth_me():
    identity = get_jwt_identity()
    try:
        user_id = int(identity)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "invalid token identity"}), 401

    result = db.session.execute(
        text("SELECT id, username, email, role, phone FROM users WHERE id = :id"),
        {"id": user_id},
    ).fetchone()
    if not result:
        return jsonify({"ok": False, "message": "user not found"}), 404

    return jsonify({
        "ok": True,
        "user": {
            "id": result[0],
            "username": result[1],
            "email": result[2],
            "role": result[3],
            "phone": result[4],
        },
    }), 200
