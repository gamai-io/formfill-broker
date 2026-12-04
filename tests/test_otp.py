"""Unit tests for app.otp — pure functions only, no live IMAP."""
from __future__ import annotations

import calendar
import json
import time
from email.message import EmailMessage

import pytest

from app import otp

PLAIN_BODY = """Hello,

Your verification code is 481920. It expires in 10 minutes.

If you did not request this, ignore this email.
"""

HTML_BODY = """<html><body>
  <p>Sign in to your account</p>
  <div>Your code: <b>730&nbsp;415</b></div>
  <script>var x = 999999;</script>
</body></html>"""


def test_extract_code_plain_text():
    assert otp.extract_code(PLAIN_BODY) == "481920"


def test_extract_code_ignores_scripts_and_handles_entities():
    text = otp.html_to_text(HTML_BODY)
    assert "999999" not in text
    # "730&nbsp;415" is one code split by a non-breaking space.
    assert otp.extract_code(text) == "730415"


def test_extract_code_returns_none_without_match():
    assert otp.extract_code("no digits here") is None
    assert otp.extract_code("") is None


def test_extract_code_word_boundary_rejects_longer_numbers():
    assert otp.extract_code("order 1234567 shipped") is None


def test_extract_code_custom_pattern():
    assert otp.extract_code("Code: AB-7781", r"\b([A-Z]{2}-\d{4})\b") == "AB-7781"


def test_extract_code_bad_pattern_raises():
    with pytest.raises(ValueError):
        otp.extract_code("123456", "")


def _message(plain: str | None = None, html: str | None = None,
             subject: str = "Your code", sender: str = "Example <no-reply@example.com>",
             date: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    if date:
        msg["Date"] = date
    if plain is not None and html is None:
        msg.set_content(plain)
    elif plain is None and html is not None:
        msg.set_content(html, subtype="html")
    else:
        msg.set_content(plain or "")
        msg.add_alternative(html or "", subtype="html")
    return msg


def test_message_text_prefers_plain():
    msg = _message(plain=PLAIN_BODY, html=HTML_BODY)
    text = otp.message_text(msg)
    assert "481920" in text
    assert "<html>" not in text


def test_message_text_falls_back_to_html():
    msg = _message(html="<p>Your code is <b>552211</b></p>")
    text = otp.message_text(msg)
    assert "<p>" not in text
    assert otp.extract_code(text) == "552211"


def test_message_timestamp_parses_date_header():
    msg = _message(plain="x", date="Tue, 20 Oct 2026 12:34:56 +0200")
    ts = otp.message_timestamp(msg)
    assert ts is not None
    assert time.gmtime(ts).tm_year == 2026


def test_decode_mime_header():
    assert otp.decode_mime_header("=?utf-8?B?VGVzdCDEhw==?=") == "Test ć"


def test_imap_since_format():
    stamp = calendar.timegm(time.strptime("2026-10-20", "%Y-%m-%d"))
    assert otp.imap_since(stamp) == "20-Oct-2026"


def test_load_accounts_and_settings(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": [
        {"id": "demo", "email": "demo@example.com",
         "imap": {"host": "imap.example.com", "port": 993, "tls": "SSL"},
         "password": "secret"},
        {"id": "gmail", "email": "x@gmail.com",
         "imap": {"host": "imap.gmail.com", "port": 993},
         "app_password": "app-secret"},
    ]}), encoding="utf-8")

    accounts = otp.load_accounts(path)
    assert set(accounts) == {"demo", "gmail"}

    cfg = otp.account_settings(accounts["demo"])
    assert cfg["host"] == "imap.example.com"
    assert cfg["port"] == 993
    assert cfg["ssl"] is True
    assert cfg["password"] == "secret"

    cfg2 = otp.account_settings(accounts["gmail"])
    assert cfg2["password"] == "app-secret"


def test_wait_for_code_unknown_account(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text('{"accounts": []}', encoding="utf-8")
    result = otp.wait_for_code(account_id="nope", timeout_s=0, accounts_path=path)
    assert result["ok"] is False
    assert "unknown account" in result["error"]


def test_wait_for_code_bad_pattern(tmp_path):
    result = otp.wait_for_code(timeout_s=0, pattern="(",
                               accounts_path=tmp_path / "missing.json")
    assert result["ok"] is False
    assert "bad pattern" in result["error"]
