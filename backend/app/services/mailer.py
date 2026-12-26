"""OTP e-mail delivery with certificate-verified TLS and no OTP log leak."""
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import current_app


def _smtp_configured():
    return bool(
        current_app.config.get("MAIL_SERVER")
        and current_app.config.get("MAIL_USERNAME")
        and current_app.config.get("MAIL_PASSWORD")
    )


def _print_console_otp(to_email, otp_code):
    """Development-only fallback when SMTP is not configured.

    The fallback is opt-in via ``ALLOW_CONSOLE_OTP``; production
    configurations must never print OTP codes to stdout/logs.
    """
    print("=" * 60)
    print(f"[FOODX OTP SERVICE] Sending OTP to {to_email}")
    print(f"OTP CODE: {otp_code}")
    print("=" * 60)


def _header_safe(value):
    text = "" if value is None else str(value)
    if "\r" in text or "\n" in text:
        raise ValueError("Invalid e-mail header value")
    return text


def send_otp_email(to_email, otp_code):
    """
    Sends an OTP verification email to the user.
    Returns True if the email was sent via SMTP.
    Returns False if SMTP is not configured or sending failed.
    """
    server = current_app.config.get("MAIL_SERVER")
    port = current_app.config.get("MAIL_PORT", 587)
    use_tls = current_app.config.get("MAIL_USE_TLS", True)
    username = current_app.config.get("MAIL_USERNAME")
    password = current_app.config.get("MAIL_PASSWORD")
    sender = current_app.config.get("MAIL_DEFAULT_SENDER", "no-reply@foodx.com")
    timeout = current_app.config.get("MAIL_TIMEOUT", 10)

    if not _smtp_configured():
        if current_app.config.get("ALLOW_CONSOLE_OTP"):
            _print_console_otp(to_email, otp_code)
            current_app.logger.warning(
                "SMTP is not configured; using explicit console OTP fallback."
            )
        else:
            current_app.logger.warning(
                "SMTP is not configured; OTP delivery was skipped."
            )
        return False

    subject = "رمز التحقق الخاص بك في منصة FoodX"
    body = f"""
    مرحباً بك في منصة FoodX،

    رمز التحقق الخاص بك لتأكيد عملية التسجيل هو:

    {otp_code}

    هذا الرمز صالح لمدة 10 دقائق فقط. يرجى عدم مشاركة هذا الرمز مع أي شخص.

    مع تحيات إدارة منصة FoodX
    """

    smtp = None
    try:
        safe_sender = _header_safe(sender)
        safe_recipient = _header_safe(to_email)
        msg = MIMEMultipart()
        msg["From"] = safe_sender
        msg["To"] = safe_recipient
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))

        # Certificate and hostname verification stay enabled for both modes.
        context = ssl.create_default_context()
        if port == 465:
            smtp = smtplib.SMTP_SSL(
                server, port, timeout=timeout, context=context
            )
        else:
            smtp = smtplib.SMTP(server, port, timeout=timeout)
            if use_tls:
                smtp.starttls(context=context)

        smtp.login(username, password)
        smtp.sendmail(sender, [to_email], msg.as_string())
        return True
    except Exception as exc:
        # Never include the OTP code, recipient address or credentials in logs.
        current_app.logger.warning(
            "SMTP delivery failed (%s).", type(exc).__name__
        )
        return False
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                pass
