"""Unit tests for the OTP email service and console fallback."""
from email import message_from_string

from app.services import mailer


class FakeSMTP:
    instances = []

    def __init__(self, server, port, timeout=10, context=None):
        self.server = server
        self.port = port
        self.timeout = timeout
        self.context = context
        self.started_tls = False
        self.tls_context = None
        self.logged_in = None
        self.sent = []
        self.quit_called = False
        FakeSMTP.instances.append(self)

    def starttls(self, *, context=None):
        self.started_tls = True
        self.tls_context = context

    def login(self, username, password):
        self.logged_in = (username, password)

    def sendmail(self, sender, recipients, message):
        self.sent.append((sender, recipients, message))

    def quit(self):
        self.quit_called = True


class FailingSMTP(FakeSMTP):
    def login(self, username, password):
        raise RuntimeError("smtp down")


def _configure(app, **overrides):
    app.config.update({
        "MAIL_SERVER": "smtp.test.local",
        "MAIL_PORT": 587,
        "MAIL_USE_TLS": True,
        "MAIL_USERNAME": "user",
        "MAIL_PASSWORD": "pass",
        "MAIL_DEFAULT_SENDER": "sender@test.local",
    })
    app.config.update(overrides)


def test_console_fallback_when_not_configured(app, capsys):
    # Test config has empty SMTP settings and console fallback is disabled.
    with app.app_context():
        assert mailer.send_otp_email("user@example.com", "123456") is False
    captured = capsys.readouterr()
    assert "123456" not in captured.out
    assert "123456" not in captured.err


def test_console_fallback_requires_explicit_opt_in(app, capsys):
    app.config["ALLOW_CONSOLE_OTP"] = True
    with app.app_context():
        assert mailer.send_otp_email("user@example.com", "123456") is False
    captured = capsys.readouterr()
    assert "123456" in captured.out


def test_console_fallback_when_each_setting_missing(app):
    for missing in ("MAIL_SERVER", "MAIL_USERNAME", "MAIL_PASSWORD"):
        _configure(app)
        app.config[missing] = ""
        with app.app_context():
            assert mailer.send_otp_email("user@example.com", "123456") is False


def test_sends_via_smtp_with_starttls(app, monkeypatch):
    FakeSMTP.instances.clear()
    _configure(app)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)

    with app.app_context():
        assert mailer.send_otp_email("recipient@example.com", "654321") is True

    assert len(FakeSMTP.instances) == 1
    smtp = FakeSMTP.instances[0]
    assert smtp.server == "smtp.test.local"
    assert smtp.port == 587
    assert smtp.started_tls is True
    assert smtp.tls_context is not None
    assert smtp.logged_in == ("user", "pass")
    assert smtp.quit_called is True
    sender, recipients, raw_message = smtp.sent[0]
    assert sender == "sender@test.local"
    assert recipients == ["recipient@example.com"]
    parsed = message_from_string(raw_message)
    assert parsed["To"] == "recipient@example.com"
    assert parsed["From"] == "sender@test.local"
    body = parsed.get_payload()[0].get_payload(decode=True).decode("utf-8")
    assert "654321" in body


def test_no_starttls_when_disabled(app, monkeypatch):
    FakeSMTP.instances.clear()
    _configure(app, MAIL_USE_TLS=False)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)

    with app.app_context():
        assert mailer.send_otp_email("recipient@example.com", "111111") is True

    assert FakeSMTP.instances[0].started_tls is False


def test_uses_smtp_ssl_for_port_465(app, monkeypatch):
    FakeSMTP.instances.clear()
    _configure(app, MAIL_PORT=465)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)

    with app.app_context():
        assert mailer.send_otp_email("recipient@example.com", "222222") is True

    assert FakeSMTP.instances[0].port == 465
    assert FakeSMTP.instances[0].started_tls is False
    assert FakeSMTP.instances[0].context is not None


def test_smtp_failure_returns_false(app, monkeypatch, capsys, caplog):
    FakeSMTP.instances.clear()
    _configure(app)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FailingSMTP)

    with app.app_context():
        assert mailer.send_otp_email("recipient@example.com", "333333") is False
    captured = capsys.readouterr()
    assert "333333" not in captured.out
    assert "333333" not in caplog.text
    assert "recipient@example.com" not in caplog.text


def test_default_sender_used_when_missing(app, monkeypatch):
    FakeSMTP.instances.clear()
    _configure(app)
    app.config.pop("MAIL_DEFAULT_SENDER", None)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)

    with app.app_context():
        assert mailer.send_otp_email("recipient@example.com", "444444") is True
    assert FakeSMTP.instances[0].sent[0][0] == "no-reply@foodx.com"
