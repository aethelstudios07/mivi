"""Optional Gmail, Google Calendar, Telegram, and Slack integrations.

Reads ``credentials.json`` / ``token.json`` for Google APIs and optional
``TELEGRAM_BOT_TOKEN`` / ``SLACK_BOT_TOKEN`` from ``.env``. Never crashes when
unconfigured and always requires ``confirmed=True`` before sending messages.
"""

from __future__ import annotations

import base64
import sys
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import requests

from mivi.core.config import (
    GOOGLE_CREDENTIALS_PATH,
    GOOGLE_TOKEN_PATH,
    SLACK_BOT_TOKEN,
    SLACK_DEFAULT_CHANNEL,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_DEFAULT_CHAT_ID,
    is_configured_key,
)

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]

_HTTP_TIMEOUT = 12
_cache_lock = threading.Lock()
_last_gmail_ids: list[str] = []

_GOOGLE_SETUP_MSG = (
    "Google is not configured yet: place credentials.json in the Mivi folder "
    "and run `python integrations.py --auth` once."
)
_TELEGRAM_SETUP_MSG = "Telegram is not configured: set TELEGRAM_BOT_TOKEN in .env."
_SLACK_SETUP_MSG = "Slack is not configured: set SLACK_BOT_TOKEN in .env."


def _load_google_creds():
    """Return valid OAuth credentials from token.json, or (None, setup_message)."""
    if not GOOGLE_TOKEN_PATH.is_file():
        return None, _GOOGLE_SETUP_MSG
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_file(str(GOOGLE_TOKEN_PATH), GOOGLE_SCOPES)
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                GOOGLE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
            else:
                return None, _GOOGLE_SETUP_MSG
        return creds, None
    except ImportError as exc:
        return None, f"Missing Google API dependency: {exc.name}"
    except Exception:
        return None, _GOOGLE_SETUP_MSG


def _google_service(api: str, version: str):
    creds, err = _load_google_creds()
    if err or creds is None:
        return None, err or _GOOGLE_SETUP_MSG
    try:
        from googleapiclient.discovery import build

        return build(api, version, credentials=creds, cache_discovery=False), None
    except ImportError as exc:
        return None, f"Missing Google API dependency: {exc.name}"
    except Exception as exc:
        return None, f"Google {api} init failed: {exc}"


def _extract_email_body(payload: dict[str, Any]) -> str:
    body_data = payload.get("body", {}).get("data")
    mime = (payload.get("mimeType") or "").lower()
    if body_data and (mime == "text/plain" or not payload.get("parts")):
        return base64.urlsafe_b64decode(body_data + "==").decode("utf-8", errors="replace").strip()
    for part in payload.get("parts") or []:
        text = _extract_email_body(part)
        if text:
            return text
    return ""


def _header(headers: list[dict[str, str]], name: str) -> str:
    target = name.lower()
    for h in headers:
        if (h.get("name") or "").lower() == target:
            return (h.get("value") or "").strip()
    return ""


def _build_mime_base64(to: str, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["To"] = to.strip()
    msg["Subject"] = subject.strip()
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


# ---------------------------------------------------------------------------
# Gmail Tools
# ---------------------------------------------------------------------------


def gmail_list_unread(max_results: int = 5) -> tuple[bool, str]:
    """List unread Gmail messages with sender, subject, and index."""
    service, err = _google_service("gmail", "v1")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        limit = max(1, min(20, int(max_results)))
        listing = (
            service.users()
            .messages()
            .list(userId="me", q="is:unread", maxResults=limit)
            .execute()
        )
        items = listing.get("messages") or []
        if not items:
            with _cache_lock:
                _last_gmail_ids.clear()
            return True, "No unread emails."

        lines: list[str] = []
        ids: list[str] = []
        for idx, item in enumerate(items, start=1):
            mid = item["id"]
            ids.append(mid)
            meta = (
                service.users()
                .messages()
                .get(userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject"])
                .execute()
            )
            headers = meta.get("payload", {}).get("headers") or []
            sender = _header(headers, "From") or "Unknown"
            subject = _header(headers, "Subject") or "(no subject)"
            lines.append(f"{idx}. {sender} — {subject}")
        with _cache_lock:
            _last_gmail_ids[:] = ids
        return True, f"Unread emails ({len(lines)}):\n" + "\n".join(lines)
    except Exception as exc:
        return False, f"Gmail list failed: {exc}"


def gmail_read(message_id: str) -> tuple[bool, str]:
    """Read a Gmail message by ID or 1-based index from the last unread listing."""
    raw = str(message_id or "").strip()
    if not raw:
        return False, "Specify an email number or message ID."
    if raw.isdigit():
        idx = int(raw)
        with _cache_lock:
            if not 1 <= idx <= len(_last_gmail_ids):
                return False, "Email number not found. List unread emails first."
            raw = _last_gmail_ids[idx - 1]

    service, err = _google_service("gmail", "v1")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        data = service.users().messages().get(userId="me", id=raw, format="full").execute()
        payload = data.get("payload") or {}
        headers = payload.get("headers") or []
        sender = _header(headers, "From") or "Unknown"
        subject = _header(headers, "Subject") or "(no subject)"
        body = _extract_email_body(payload) or (data.get("snippet") or "").strip()
        body = body[:3000]
        return True, f"From: {sender}\nSubject: {subject}\n\n{body}"
    except Exception as exc:
        return False, f"Gmail read failed: {exc}"


def gmail_draft(to: str, subject: str, body: str) -> tuple[bool, str]:
    """Save a Gmail draft without sending."""
    recipient = (to or "").strip()
    subj = (subject or "").strip()
    content = (body or "").strip()
    if not recipient or not content:
        return False, "Recipient and body are required to create a draft."

    service, err = _google_service("gmail", "v1")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        raw_msg = _build_mime_base64(recipient, subj, content)
        service.users().drafts().create(
            userId="me", body={"message": {"raw": raw_msg}}
        ).execute()
        return True, f"Gmail draft saved for {recipient} (subject: {subj or '(none)'})."
    except Exception as exc:
        return False, f"Gmail draft failed: {exc}"


def gmail_send(to: str, subject: str, body: str, confirmed: bool = False) -> tuple[bool, str]:
    """Send an email via Gmail ONLY when ``confirmed`` is strictly ``True``."""
    if confirmed is not True:
        return False, "Refused to send email: explicit confirmation is required."
    recipient = (to or "").strip()
    subj = (subject or "").strip()
    content = (body or "").strip()
    if not recipient or not content:
        return False, "Recipient and body are required to send an email."

    service, err = _google_service("gmail", "v1")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        raw_msg = _build_mime_base64(recipient, subj, content)
        service.users().messages().send(userId="me", body={"raw": raw_msg}).execute()
        return True, f"Email sent to {recipient}."
    except Exception as exc:
        return False, f"Gmail send failed: {exc}"


# ---------------------------------------------------------------------------
# Google Calendar Tools
# ---------------------------------------------------------------------------


def cal_list_events(max_results: int = 10, days: int = 7) -> tuple[bool, str]:
    """List upcoming Google Calendar events."""
    service, err = _google_service("calendar", "v3")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        limit = max(1, min(30, int(max_results)))
        span = max(1, min(90, int(days)))
        now = datetime.now(timezone.utc)
        time_min = now.isoformat().replace("+00:00", "Z")
        time_max = (now + timedelta(days=span)).isoformat().replace("+00:00", "Z")
        events_res = (
            service.events()
            .list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                maxResults=limit,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )
        events = events_res.get("items") or []
        if not events:
            return True, f"No upcoming events in the next {span} day(s)."
        lines = []
        for ev in events:
            start = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""
            title = (ev.get("summary") or "(untitled)").strip()
            lines.append(f"- {start}: {title}")
        return True, f"Upcoming events ({len(lines)}):\n" + "\n".join(lines)
    except Exception as exc:
        return False, f"Calendar list failed: {exc}"


def _parse_iso_dt(value: str) -> datetime:
    raw = (value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def cal_add_event(
    summary: str,
    start_iso: str,
    end_iso: str | None = None,
    description: str = "",
) -> tuple[bool, str]:
    """Create a Google Calendar event (defaults to 1 hour if ``end_iso`` is omitted)."""
    title = (summary or "").strip()
    if not title or not (start_iso or "").strip():
        return False, "Event summary and start time (ISO format) are required."
    try:
        start_dt = _parse_iso_dt(start_iso)
        end_dt = _parse_iso_dt(end_iso) if end_iso else start_dt + timedelta(hours=1)
        if end_dt <= start_dt:
            return False, "Event end time must be after start time."
    except ValueError:
        return False, "Invalid ISO date/time format for calendar event."

    service, err = _google_service("calendar", "v3")
    if err or service is None:
        return False, err or _GOOGLE_SETUP_MSG
    try:
        event = {
            "summary": title,
            "description": (description or "").strip(),
            "start": {"dateTime": start_dt.isoformat()},
            "end": {"dateTime": end_dt.isoformat()},
        }
        service.events().insert(calendarId="primary", body=event).execute()
        return True, f"Added calendar event: {title} ({start_dt:%Y-%m-%d %H:%M})."
    except Exception as exc:
        return False, f"Calendar add failed: {exc}"


# ---------------------------------------------------------------------------
# Telegram & Slack Tools
# ---------------------------------------------------------------------------


def telegram_send(chat_id: str, text: str, confirmed: bool = False) -> tuple[bool, str]:
    """Send a Telegram bot message ONLY when ``confirmed`` is strictly ``True``."""
    if confirmed is not True:
        return False, "Refused to send Telegram message: explicit confirmation is required."
    if not is_configured_key(TELEGRAM_BOT_TOKEN):
        return False, _TELEGRAM_SETUP_MSG
    target = str(chat_id or TELEGRAM_DEFAULT_CHAT_ID or "").strip()
    body = str(text or "").strip()
    if not target or not body:
        return False, "Telegram chat_id and message text are required."
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": target, "text": body},
            timeout=_HTTP_TIMEOUT,
        )
        if resp.status_code == 200 and resp.json().get("ok"):
            return True, f"Sent Telegram message to {target}."
        return False, f"Telegram send failed (HTTP {resp.status_code})."
    except Exception as exc:
        return False, f"Telegram send error: {type(exc).__name__}"


def slack_send(channel: str, text: str, confirmed: bool = False) -> tuple[bool, str]:
    """Send a Slack bot message ONLY when ``confirmed`` is strictly ``True``."""
    if confirmed is not True:
        return False, "Refused to send Slack message: explicit confirmation is required."
    if not is_configured_key(SLACK_BOT_TOKEN):
        return False, _SLACK_SETUP_MSG
    target = str(channel or SLACK_DEFAULT_CHANNEL or "").strip()
    body = str(text or "").strip()
    if not target or not body:
        return False, "Slack channel and message text are required."
    try:
        resp = requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {SLACK_BOT_TOKEN}"},
            json={"channel": target, "text": body},
            timeout=_HTTP_TIMEOUT,
        )
        data = resp.json() if resp.status_code == 200 else {}
        if data.get("ok"):
            return True, f"Sent Slack message to {target}."
        err = data.get("error") or f"HTTP {resp.status_code}"
        return False, f"Slack send failed: {err}"
    except Exception as exc:
        return False, f"Slack send error: {type(exc).__name__}"


def _run_interactive_google_auth() -> int:
    if not GOOGLE_CREDENTIALS_PATH.is_file():
        print(_GOOGLE_SETUP_MSG)
        return 1
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(GOOGLE_CREDENTIALS_PATH), GOOGLE_SCOPES)
    creds = flow.run_local_server(port=0)
    GOOGLE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    print(f"Saved OAuth token to {GOOGLE_TOKEN_PATH}")
    return 0


if __name__ == "__main__" and "--auth" in sys.argv:
    raise SystemExit(_run_interactive_google_auth())
