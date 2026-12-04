"""OTP / verification-code retrieval from IMAP mailboxes.

Read-only: messages are fetched with ``BODY.PEEK[]`` so nothing is marked as
seen.  Python stdlib only (imaplib, email), which keeps the broker image small.

CLI
---
    python -m app.otp --account demo --sender noreply --timeout 60
"""
from __future__ import annotations

import argparse
import calendar
import email
import imaplib
import json
import os
import re
import sys
import time
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

DEFAULT_ACCOUNTS = os.getenv("FF_MAIL_ACCOUNTS", "mail_accounts.json")
DEFAULT_ACCOUNT = os.getenv("FF_MAIL_ACCOUNT", "default")
DEFAULT_PATTERN = r"\b(\d{6})\b"
DEFAULT_LOOKBACK_S = 900.0

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# --------------------------------------------------------------------------- #
# pure helpers (unit-tested, no network)
# --------------------------------------------------------------------------- #
class _HTMLText(HTMLParser):
    """Very small HTML -> text converter (no external deps)."""

    _BLOCK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BLOCK:
            self._parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self._parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        joined = "".join(self._parts).replace("\xa0", " ").replace("\u202f", " ")
        return re.sub(r"\s+", " ", joined).strip()


def html_to_text(html: str) -> str:
    """Strip tags/entities so codes inside HTML markup are still found."""
    if not html:
        return ""
    parser = _HTMLText()
    try:
        parser.feed(html)
        parser.close()
        return parser.text()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)


def _despace_digits(text: str) -> str:
    """Join digit groups split by whitespace ("123 456" -> "123456")."""
    return re.sub(r"(?<=\d)[\s\u00a0\u202f]+(?=\d)", "", text)


def extract_code(text: str, pattern: str = DEFAULT_PATTERN) -> str | None:
    """Return the first capture-group match of *pattern* in *text*.

    OTPs are sometimes rendered as "123&nbsp;456"; when the first pass finds
    nothing, whitespace between digit groups is collapsed and matched again.

    Raises ``ValueError`` for an invalid/empty regular expression.
    """
    if not text:
        return None
    if not pattern:
        raise ValueError("empty pattern")
    rx = re.compile(pattern, re.IGNORECASE)
    for candidate in (text, _despace_digits(text)):
        match = rx.search(candidate)
        if match:
            return match.group(1) if match.groups() else match.group(0)
    return None


def decode_mime_header(value: str | None) -> str:
    """Decode RFC 2047 headers (``=?utf-8?B?...?=``) into plain text."""
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def message_text(msg: Message) -> str:
    """Extract readable text, preferring text/plain and falling back to HTML."""
    plain: list[str] = []
    html: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            continue
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            body = payload.decode(charset, errors="replace")
        except LookupError:
            body = payload.decode("utf-8", errors="replace")
        (plain if ctype == "text/plain" else html).append(body)
    if plain:
        return "\n".join(plain)
    return "\n".join(html_to_text(h) for h in html)


def message_timestamp(msg: Message) -> float | None:
    """Epoch seconds from the Date header, or None when unparseable."""
    raw = msg.get("Date")
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).timestamp()
    except Exception:
        return None


def imap_since(value: float | None, *, now: float | None = None) -> str:
    """Format an epoch as an IMAP ``SINCE`` date (day granularity, UTC)."""
    if value is None:
        value = (now if now is not None else time.time()) - DEFAULT_LOOKBACK_S
    tm = time.gmtime(value)
    return f"{tm.tm_mday:02d}-{_MONTHS[tm.tm_mon - 1]}-{tm.tm_year}"


def load_accounts(path: str | os.PathLike[str] = DEFAULT_ACCOUNTS) -> dict[str, dict]:
    """Load ``{"accounts": [...]}`` (or a bare list) keyed by account id."""
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    items = data.get("accounts", []) if isinstance(data, dict) else data
    out: dict[str, dict] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        key = item.get("id") or item.get("email")
        if key:
            out[str(key)] = item
    return out


def account_settings(account: dict) -> dict:
    """Normalise an account record into connection settings."""
    imap = account.get("imap") or {}
    host = imap.get("host") or account.get("imap_host")
    port = int(imap.get("port") or account.get("imap_port") or 993)
    tls = (imap.get("tls") or account.get("imap_tls") or "SSL").upper()
    user = account.get("email") or account.get("user")
    password = (account.get("app_password") or account.get("password")
                or account.get("account_password"))
    return {
        "host": host,
        "port": port,
        "ssl": tls != "STARTTLS" and tls != "NONE",
        "starttls": tls == "STARTTLS",
        "user": user,
        "password": password,
        "email": account.get("email"),
    }


# --------------------------------------------------------------------------- #
# IMAP
# --------------------------------------------------------------------------- #
def _open_mailbox(settings: dict):
    if not settings["host"]:
        raise ValueError("account has no imap.host")
    if not settings["user"] or not settings["password"]:
        raise ValueError("account has no imap credentials")
    if settings["ssl"]:
        conn = imaplib.IMAP4_SSL(settings["host"], settings["port"], timeout=30)
    else:
        conn = imaplib.IMAP4(settings["host"], settings["port"], timeout=30)
        if settings["starttls"]:
            conn.starttls()
    conn.login(settings["user"], settings["password"])
    return conn


def _message_epoch(msg: Message, internal: bytes | None) -> float | None:
    ts = message_timestamp(msg)
    if ts is not None:
        return ts
    if internal:
        try:
            tm = imaplib.Internaldate2tuple(b"INTERNALDATE " + internal.strip())
            if tm:
                return float(calendar.timegm(tm))
        except Exception:
            pass
    return None


def wait_for_code(account_id: str = DEFAULT_ACCOUNT,
                  sender_substr: str | None = None,
                  subject_substr: str | None = None,
                  since_ts: float | None = None,
                  timeout_s: float = 120,
                  poll_s: float = 4,
                  pattern: str = DEFAULT_PATTERN,
                  accounts_path: str | os.PathLike[str] = DEFAULT_ACCOUNTS) -> dict:
    """Poll INBOX for a message containing a verification code.

    Returns ``{ok, code, subject, date, account}`` on success or
    ``{ok: False, error}`` on failure/timeout.  Messages are never marked read.
    """
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        return {"ok": False, "error": f"bad pattern: {exc}", "account": account_id}

    try:
        accounts = load_accounts(accounts_path)
    except Exception as exc:
        return {"ok": False, "error": f"accounts file: {exc}", "account": account_id}

    account = accounts.get(account_id)
    if not account:
        return {"ok": False, "error": f"unknown account: {account_id}",
                "account": account_id}

    try:
        settings = account_settings(account)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "account": account_id}

    if since_ts is None:
        since_ts = time.time() - DEFAULT_LOOKBACK_S
    since_ts = float(since_ts)
    timeout_s = max(0.0, float(timeout_s))
    poll_s = max(1.0, float(poll_s))
    deadline = time.monotonic() + timeout_s

    sender_l = (sender_substr or "").strip().lower()
    subject_l = (subject_substr or "").strip().lower()

    while True:
        conn = None
        try:
            conn = _open_mailbox(settings)
            conn.select("INBOX", readonly=True)
            typ, data = conn.search(None, "SINCE", imap_since(since_ts))
            if typ != "OK":
                raise RuntimeError(f"search failed: {typ}")
            ids = (data[0] or b"").split()
            for num in reversed(ids):  # newest first
                typ, fetched = conn.fetch(num, "(BODY.PEEK[] INTERNALDATE)")
                if typ != "OK" or not fetched:
                    continue
                item = fetched[0]
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                raw = item[1]
                # INTERNALDATE may arrive in the tuple prefix or in trailing
                # literal chunks, depending on the server.
                meta = item[0] if isinstance(item[0], bytes) else b""
                extra = b" ".join(x for x in fetched[1:] if isinstance(x, bytes))
                msg = email.message_from_bytes(raw)
                when = _message_epoch(msg, (meta + b" " + extra).strip())
                if when is not None and when < since_ts - 5:
                    continue
                sender = decode_mime_header(msg.get("From"))
                subject = decode_mime_header(msg.get("Subject"))
                if sender_l and sender_l not in sender.lower():
                    continue
                if subject_l and subject_l not in subject.lower():
                    continue
                code = extract_code(message_text(msg), rx.pattern)
                if not code:
                    continue
                stamp = time.strftime("%Y-%m-%dT%H:%M:%S",
                                      time.localtime(when if when else time.time()))
                return {"ok": True, "code": code, "subject": subject,
                        "date": stamp, "account": account_id, "from": sender}
        except Exception as exc:
            last_error = str(exc)[:300]
        else:
            last_error = "no matching message yet"
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"ok": False, "error": f"timeout after {timeout_s:g}s: {last_error}",
                    "account": account_id}
        time.sleep(min(poll_s, remaining))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_since(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    try:
        return time.mktime(time.strptime(value, "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        pass
    try:
        return time.mktime(time.strptime(value, "%Y-%m-%d"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "use epoch seconds, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.otp",
        description="Wait for an OTP code in an IMAP inbox (read-only).")
    parser.add_argument("--account", default=DEFAULT_ACCOUNT, help="account id from mail_accounts.json")
    parser.add_argument("--sender", default=None, help="substring of the From header")
    parser.add_argument("--subject", default=None, help="substring of the Subject header")
    parser.add_argument("--since", default=None, type=_parse_since,
                        help="epoch / YYYY-MM-DD[THH:MM:SS]; default: last 15 minutes")
    parser.add_argument("--timeout", default=120, type=float, help="seconds to keep polling")
    parser.add_argument("--poll", default=4, type=float, help="seconds between IMAP polls")
    parser.add_argument("--pattern", default=DEFAULT_PATTERN, help="regex with a capture group")
    parser.add_argument("--accounts", default=DEFAULT_ACCOUNTS, help="path to accounts JSON")
    args = parser.parse_args(argv)

    result = wait_for_code(account_id=args.account,
                           sender_substr=args.sender,
                           subject_substr=args.subject,
                           since_ts=args.since,
                           timeout_s=args.timeout,
                           poll_s=args.poll,
                           pattern=args.pattern,
                           accounts_path=args.accounts)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("ok"):
        return 0
    print(result.get("error", "failed"), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
