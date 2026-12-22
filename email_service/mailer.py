"""Build and send result emails (HTML table inline + Excel attachment)."""
from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr
import html
import io
import logging
import re
import smtplib
import ssl
import time
from uuid import uuid4

import pandas as pd

from auth.user_store import AuthError, is_valid_email
from config import EMAIL_MAX_ATTACHMENT_BYTES

INLINE_ROW_LIMIT = 20
MAX_RECIPIENTS = 20
_NO_COMMA_COLUMNS = ("year", "id", "code", "zip", "month", "day", "date", "phone")
_LOG = logging.getLogger("atlas.email")


def parse_recipients(raw: str) -> tuple[list[str], list[str]]:
    """Split on commas/semicolons/whitespace. Returns (valid, invalid)."""
    parts = [p.strip().lower() for p in re.split(r"[,\s;]+", raw or "") if p.strip()]
    seen, valid, invalid = set(), [], []
    for part in parts:
        if part in seen:
            continue
        seen.add(part)
        (valid if is_valid_email(part) else invalid).append(part)
    return valid, invalid


def _format_cell(column: str, value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, bool):
        return str(value)
    keep_raw = any(token in str(column).lower() for token in _NO_COMMA_COLUMNS)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if keep_raw:
        return str(int(number)) if number.is_integer() else str(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.2f}"


def build_dataframe(result: dict) -> pd.DataFrame:
    return pd.DataFrame(result.get("rows", []))


def build_html(body: str, dataframe: pd.DataFrame, sender_name: str, attached: bool) -> str:
    paragraphs = "".join(
        f"<p style='margin:0 0 12px'>{html.escape(p).replace(chr(10), '<br>')}</p>"
        for p in re.split(r"\n\s*\n", body.strip())
        if p.strip()
    )

    shown = dataframe.head(INLINE_ROW_LIMIT)
    th = (
        "style='background:#f1f3f5;border:1px solid #d0d5da;padding:6px 10px;"
        "text-align:left;font-weight:600'"
    )
    td = "style='border:1px solid #d0d5da;padding:6px 10px'"

    header = "".join(
        f"<th {th}>{html.escape(str(c).replace('_', ' '))}</th>" for c in shown.columns
    )
    rows = "".join(
        "<tr>"
        + "".join(
            f"<td {td}>{html.escape(_format_cell(c, v))}</td>"
            for c, v in zip(shown.columns, record)
        )
        + "</tr>"
        for record in shown.itertuples(index=False, name=None)
    )

    note = ""
    if len(dataframe) > INLINE_ROW_LIMIT:
        note = (
            f"<p style='color:#6b7280;font-size:12px'>Showing the first "
            f"{INLINE_ROW_LIMIT} of {len(dataframe)} rows"
            + (" - the full table is attached." if attached else ".")
            + "</p>"
        )

    return (
        "<div style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111\">"
        f"{paragraphs}"
        "<table style='border-collapse:collapse;font-size:13px;margin:8px 0'>"
        f"<thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table>"
        f"{note}"
        f"<p style='margin-top:16px'>Regards,<br>{html.escape(sender_name)}</p>"
        "<p style='color:#9ca3af;font-size:11px'>Sent via Private AI Data Analyst</p>"
        "</div>"
    )


def build_xlsx(dataframe: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        dataframe.to_excel(writer, index=False, sheet_name="Result")
    return buffer.getvalue()


def build_message(
    *,
    sender_email: str,
    sender_name: str,
    recipients: list[str],
    subject: str,
    body: str,
    result: dict,
    attach_excel: bool = True,
) -> EmailMessage:
    if not recipients:
        raise AuthError("Please enter at least one receiver email.")
    if len(recipients) > MAX_RECIPIENTS:
        raise AuthError(f"You can send to at most {MAX_RECIPIENTS} people at once.")

    dataframe = build_dataframe(result)
    if dataframe.empty:
        raise AuthError("There is no table data to send for this result.")
    if len(dataframe) > INLINE_ROW_LIMIT and not attach_excel:
        raise AuthError("The complete result is larger than the email preview; enable the Excel attachment to send all rows.")

    subject = re.sub(r"[\r\n]+", " ", subject).strip()
    sender_name = re.sub(r"[\r\n]+", " ", sender_name or "").strip() or sender_email
    if not subject:
        raise AuthError("Please enter a subject.")

    message = EmailMessage()
    message["From"] = formataddr((sender_name, sender_email))
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject

    plain_table = dataframe.head(INLINE_ROW_LIMIT).to_string(index=False)
    message.set_content(f"{body.strip()}\n\n{plain_table}\n\nRegards,\n{sender_name}")
    message.add_alternative(
        build_html(body, dataframe, sender_name, attach_excel), subtype="html"
    )

    if attach_excel:
        attachment = build_xlsx(dataframe)
        if len(attachment) > EMAIL_MAX_ATTACHMENT_BYTES:
            raise AuthError("The complete result exceeds the configured email attachment limit; export it instead.")
        message.add_attachment(
            attachment,
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="query_result.xlsx",
        )
    return message


def build_dashboard_email_message(
    *,
    sender_email: str,
    sender_name: str,
    recipients: list[str],
    subject: str,
    body: str,
    dashboard_title: str,
    pdf_bytes: bytes,
    pdf_filename: str,
    display_currency: str | None = None,
    active_filters: list[str] | None = None,
    widget_count: int = 0,
) -> EmailMessage:
    """Build a professionally formatted dashboard email with a complete PDF report attachment."""
    if not recipients:
        raise AuthError("Please enter at least one recipient email address.")
    if len(recipients) > MAX_RECIPIENTS:
        raise AuthError(f"You can send to at most {MAX_RECIPIENTS} people at once.")
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise AuthError("Unable to generate a valid dashboard PDF attachment.")
    if len(pdf_bytes) > EMAIL_MAX_ATTACHMENT_BYTES:
        raise AuthError("The generated dashboard PDF exceeds the configured email attachment size limit.")

    clean_subject = re.sub(r"[\r\n]+", " ", subject or "").strip()
    if not clean_subject:
        raise AuthError("Please enter a subject.")
    clean_sender = re.sub(r"[\r\n]+", " ", sender_name or "").strip() or sender_email
    clean_filename = re.sub(r"[^a-zA-Z0-9._\-]", "_", pdf_filename or "dashboard.pdf")
    if not clean_filename.lower().endswith(".pdf"):
        clean_filename += ".pdf"

    user_note = (body or "").strip()
    currency_label = (display_currency or "INR").upper()
    filter_text = "; ".join(active_filters) if active_filters else "None (full dataset)"
    default_intro = (
        f"Attached is the complete PDF report for the \"{dashboard_title}\" dashboard "
        f"({widget_count} widget{'s' if widget_count != 1 else ''}, currency: {currency_label})."
    )
    plain_parts = [p for p in (user_note, default_intro, f"Active filters: {filter_text}") if p]
    plain_body = "\n\n".join(plain_parts) + f"\n\nRegards,\n{clean_sender}\nSent via Atlas"

    paragraphs_html = ""
    if user_note:
        paragraphs_html = "".join(
            f"<p style='margin:0 0 12px;color:#14213D'>{html.escape(p).replace(chr(10), '<br>')}</p>"
            for p in re.split(r"\n\s*\n", user_note)
            if p.strip()
        )
    html_body = (
        "<div style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#14213D;max-width:640px\">"
        "<div style='background:#14213D;color:#FAF7F2;padding:16px 20px;border-radius:8px 8px 0 0;"
        "border-bottom:3px solid #7B5902'>"
        "<div style='font-size:11px;letter-spacing:0.08em;color:#F7E6C4;font-weight:700'>ATLAS DASHBOARD REPORT</div>"
        f"<div style='font-size:18px;font-weight:700;margin-top:4px'>{html.escape(dashboard_title)}</div>"
        "</div>"
        "<div style='background:#FCF9F4;border:1px solid #D4CCBC;border-top:none;padding:18px 20px;border-radius:0 0 8px 8px'>"
        f"{paragraphs_html}"
        f"<p style='margin:0 0 12px;color:#3E4A63;font-size:13px'>{html.escape(default_intro)}</p>"
        "<div style='background:#FFFFFF;border:1px solid #D4CCBC;border-radius:6px;padding:10px 14px;font-size:12px;color:#3E4A63'>"
        f"<div><strong>Display Currency:</strong> {html.escape(currency_label)}</div>"
        f"<div style='margin-top:4px'><strong>Active Filters:</strong> {html.escape(filter_text)}</div>"
        f"<div style='margin-top:4px'><strong>Attachment:</strong> {html.escape(clean_filename)} (PDF)</div>"
        "</div>"
        f"<p style='margin:16px 0 0;color:#14213D'>Regards,<br>{html.escape(clean_sender)}</p>"
        "<p style='margin:8px 0 0;color:#6E778C;font-size:11px'>Sent via Atlas</p>"
        "</div></div>"
    )

    message = EmailMessage()
    message["From"] = formataddr((clean_sender, sender_email))
    message["To"] = ", ".join(recipients)
    message["Subject"] = clean_subject
    message.set_content(plain_body)
    message.add_alternative(html_body, subtype="html")
    message.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=clean_filename,
    )
    return message


def send_message(message: EmailMessage, credentials: dict, timeout: float = 30, *, request_id: str | None = None,
                 _attempt: int = 0) -> None:
    host, port = credentials["smtp_host"], int(credentials["smtp_port"])
    context = ssl.create_default_context()
    request_id = request_id or uuid4().hex
    started = time.perf_counter()
    server = None
    transmission_started = False
    accepted = False
    retrying = False
    stage = "connect"
    _LOG.info("smtp_send_started request_id=%s host=%s port=%d timeout_s=%s attempt=%d", request_id, host, port, timeout, _attempt + 1)
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
        _LOG.info("smtp_connection_established request_id=%s host=%s port=%d mode=%s",
                  request_id, host, port, "implicit_tls" if port == 465 else "starttls")
        stage = "ehlo"
        server.ehlo()
        _LOG.info("smtp_ehlo request_id=%s stage=initial", request_id)
        if port != 465:
            stage = "starttls"
            server.starttls(context=context)
            _LOG.info("smtp_starttls_negotiated request_id=%s", request_id)
            stage = "ehlo_after_tls"
            server.ehlo()
            _LOG.info("smtp_ehlo request_id=%s stage=after_tls", request_id)
        stage = "authentication"
        server.login(credentials["email"], credentials["password"])
        _LOG.info("smtp_authenticated request_id=%s", request_id)
        stage = "transmission"
        transmission_started = True
        refused = server.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
        accepted = True
        _LOG.info("smtp_message_accepted request_id=%s host=%s port=%d", request_id, host, port)
    except smtplib.SMTPAuthenticationError as exc:
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=authentication duration_s=%.3f error_type=%s",
                     request_id, stage, time.perf_counter() - started, type(exc).__name__)
        raise AuthError("The email provider rejected the login. Use a Gmail App Password where required.") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=recipient_rejected duration_s=%.3f error_type=%s",
                     request_id, stage, time.perf_counter() - started, type(exc).__name__)
        raise AuthError("The server refused one or more recipient addresses.") from exc
    except smtplib.SMTPServerDisconnected as exc:
        category = "uncertain_delivery" if transmission_started else "connection_closed"
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=%s duration_s=%.3f error_type=%s",
                     request_id, stage, category, time.perf_counter() - started, type(exc).__name__)
        if not transmission_started and _attempt == 0:
            _LOG.info("smtp_retry request_id=%s reason=pre_transmission_connection_close", request_id)
            retrying = True
            return send_message(message, credentials, timeout, request_id=request_id, _attempt=1)
        message_text = ("The SMTP connection closed during message transmission; delivery status is uncertain."
                        if transmission_started else "The SMTP server closed the connection before the message was accepted.")
        raise AuthError(message_text) from exc
    except smtplib.SMTPConnectError as exc:
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=connection duration_s=%.3f error_type=%s",
                     request_id, stage, time.perf_counter() - started, type(exc).__name__)
        if _attempt == 0:
            _LOG.info("smtp_retry request_id=%s reason=connection_error", request_id)
            retrying = True
            return send_message(message, credentials, timeout, request_id=request_id, _attempt=1)
        raise AuthError(f"Could not connect to the email provider at {host}:{port}.") from exc
    except (TimeoutError, OSError) as exc:
        category = "uncertain_delivery" if transmission_started else "connection"
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=%s duration_s=%.3f error_type=%s",
                     request_id, stage, category, time.perf_counter() - started, type(exc).__name__)
        if not transmission_started and _attempt == 0:
            _LOG.info("smtp_retry request_id=%s reason=pre_transmission_socket_error", request_id)
            retrying = True
            return send_message(message, credentials, timeout, request_id=request_id, _attempt=1)
        message_text = ("The email connection failed during transmission; delivery status is uncertain."
                        if transmission_started else f"Could not connect to the email provider at {host}:{port}.")
        raise AuthError(message_text) from exc
    except smtplib.SMTPException as exc:
        category = "message_rejected" if stage == "transmission" else "smtp_failure"
        _LOG.warning("smtp_send_failed request_id=%s stage=%s category=%s duration_s=%.3f error_type=%s",
                     request_id, stage, category, time.perf_counter() - started, type(exc).__name__)
        raise AuthError("The email provider rejected the message." if stage == "transmission" else
                        f"The email provider could not complete SMTP {stage}.") from exc
    finally:
        if server is not None:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                _LOG.info("smtp_connection_cleanup request_id=%s status=closed_with_error", request_id)
            else:
                _LOG.info("smtp_connection_cleanup request_id=%s status=success", request_id)
        _LOG.info("smtp_send_completed request_id=%s duration_s=%.3f status=%s",
                  request_id, time.perf_counter() - started,
                  "retrying" if retrying else "success" if accepted else "failure")
