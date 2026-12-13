from email.message import EmailMessage

import pytest

import email_service.mailer as mailer
from auth.user_store import AuthError
from email_service.drafter import generate_draft
from email_service.mailer import build_message
from agent.runtime.result_store import ResultStore


def message():
    result = EmailMessage()
    result["From"] = "sender@example.com"
    result["To"] = "recipient@example.com"
    result["Subject"] = "Results"
    result.set_content("Results")
    return result


def credentials():
    return {"smtp_host": "smtp.gmail.com", "smtp_port": 587,
            "email": "sender@example.com", "password": "app-password"}


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout, context=None):
        self.events = [("connect", host, port, timeout)]
        self.__class__.instances.append(self)

    def ehlo(self):
        self.events.append("ehlo")

    def starttls(self, context):
        self.events.append(("starttls", context))

    def login(self, username, password):
        self.events.append(("login", username, password))

    def send_message(self, message):
        self.events.append("send")
        return {}

    def quit(self):
        self.events.append("quit")


def test_gmail_587_uses_explicit_starttls_ehlo_sequence(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    mailer.send_message(message(), credentials(), timeout=12, request_id="req-test")
    assert [event for event in FakeSMTP.instances[0].events if event == "ehlo"] == ["ehlo", "ehlo"]
    assert [event for event in FakeSMTP.instances[0].events if isinstance(event, tuple) and event[0] == "starttls"]
    assert FakeSMTP.instances[0].events[-2:] == ["send", "quit"]


def test_port_465_uses_implicit_tls_without_starttls(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    mailer.send_message(message(), {**credentials(), "smtp_port": 465})
    events = FakeSMTP.instances[0].events
    assert not any(isinstance(event, tuple) and event[0] == "starttls" for event in events)
    assert events.count("ehlo") == 1


def test_authentication_failure_is_actionable_without_secret(monkeypatch):
    class AuthFailure(FakeSMTP):
        def login(self, username, password):
            raise mailer.smtplib.SMTPAuthenticationError(535, b"bad password")

    monkeypatch.setattr(mailer.smtplib, "SMTP", AuthFailure)
    with pytest.raises(AuthError, match="App Password") as caught:
        mailer.send_message(message(), credentials())
    assert "app-password" not in str(caught.value)


def test_disconnect_during_send_reports_uncertain_delivery_and_does_not_retry(monkeypatch):
    class Disconnect(FakeSMTP):
        def send_message(self, message):
            self.events.append("send")
            raise mailer.smtplib.SMTPServerDisconnected("closed")

    Disconnect.instances = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", Disconnect)
    with pytest.raises(AuthError, match="uncertain"):
        mailer.send_message(message(), credentials())
    assert len(Disconnect.instances) == 1


def test_pre_transmission_connection_failure_retries_once(monkeypatch):
    calls = []

    def factory(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("temporary connect failure")
        return FakeSMTP(*args, **kwargs)

    monkeypatch.setattr(mailer.smtplib, "SMTP", factory)
    mailer.send_message(message(), credentials())
    assert len(calls) == 2


def test_email_draft_uses_named_call_kind_and_request_budget(monkeypatch):
    seen = {}

    class Provider:
        def generate(self, system, prompt, *, call_kind):
            from agent.runtime.execution_budget import active_budget
            seen.update(call_kind=call_kind, request_id=active_budget.get().request_id)
            return "SUBJECT: Results\nBODY: Please see the attached results."

    monkeypatch.setattr("email_service.drafter._provider", lambda _: Provider())
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    budget = ExecutionBudget.configured()
    budget.request_id = "email-request"
    token = active_budget.set(budget)
    try:
        assert generate_draft("Show results", {"rows": [{"value": 1}]}, "The value is 1.")["used_llm"] is True
    finally:
        active_budget.reset(token)
    assert seen["call_kind"] == "email_content_generation"
    assert seen["request_id"] == "email-request"


def test_email_reads_all_snapshot_rows_not_the_current_page(tmp_path):
    rows = [{"period": index, "value": -index if index % 2 else index} for index in range(636)]
    snapshot = ResultStore(tmp_path).materialize(
        [{"columns": ["period", "value"], "rows": rows}], owner="user-1"
    )
    first_page = ResultStore(tmp_path).page(snapshot["result_id"], "user-1", page_size=50)
    assert len(first_page["rows"]) == 50

    complete_rows, columns, total = ResultStore(tmp_path).all_rows(snapshot["result_id"], "user-1")
    assert len(complete_rows) == total == 636
    assert columns == ["period", "value"]
    assert complete_rows[0] == rows[0] and complete_rows[-1] == rows[-1]

    email = build_message(sender_email="sender@example.com", sender_name="Sender",
                          recipients=["recipient@example.com"], subject="Results", body="See attached.",
                          result={"rows": complete_rows, "columns": columns}, attach_excel=True)
    attachment = next(part for part in email.iter_attachments())
    assert len(__import__("pandas").read_excel(__import__("io").BytesIO(attachment.get_payload(decode=True)))) == 636
    assert "first 20 of 636" in email.get_body("html").get_content()


def test_large_result_without_attachment_is_not_silently_truncated():
    with pytest.raises(AuthError, match="enable the Excel attachment"):
        build_message(sender_email="sender@example.com", sender_name="Sender",
                      recipients=["recipient@example.com"], subject="Results", body="See attached.",
                      result={"rows": [{"value": index} for index in range(51)]}, attach_excel=False)
