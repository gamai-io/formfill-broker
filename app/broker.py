"""FormFill Broker — isolated browser control (MVP).

The browser runs in a Docker container; this API only talks CDP to it.
No secrets are stored here; callers pass field values per request.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from playwright.async_api import async_playwright

from .otp import wait_for_code
from .otp import DEFAULT_ACCOUNT as OTP_DEFAULT_ACCOUNT
from .uploads import save_b64

CDP = os.getenv("FF_CDP", "http://127.0.0.1:9330")
EVIDENCE = Path(os.getenv("FF_EVIDENCE", "evidence"))
EVIDENCE.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="FormFill Broker", version="0.1.0")
_pw = None
_browser = None
_ctx = None
_page = None
_refs: dict[str, str] = {}
_cdp = CDP

SNAP_JS = r"""
() => {
  const sel = 'input, textarea, select, button, a[href], [role=button], [role=combobox], [role=textbox], [role=checkbox], [role=radio], [role=listbox], [contenteditable=true]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') continue;
    const lab = el.closest('label');
    let name = (el.getAttribute('aria-label') || '').trim();
    if (!name) {
      const lb = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
        .map(id => (document.getElementById(id) || {}).innerText || '').join(' ').trim();
      if (lb) name = lb;
    }
    if (!name && lab) name = (lab.innerText || '').trim();
    if (!name) {
      const grp = el.closest('[role=radio],[role=checkbox],[role=listbox]');
      if (grp) name = (grp.getAttribute('aria-label') || grp.innerText || '').trim();
    }
    if (!name) name = (el.getAttribute('placeholder') || el.getAttribute('name') || '').trim();
    if (!name && el.tagName === 'BUTTON') name = (el.innerText || '').trim();
    if (!name && el.tagName === 'A') name = (el.innerText || '').trim().slice(0, 60);
    const ref = 'e' + (++n);
    el.setAttribute('data-ff-ref', ref);
    out.push({
      ref, tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '',
      name: name.slice(0, 80), value: (el.value || (el.isContentEditable ? el.innerText : '') || '').slice(0, 80),
      checked: !!el.checked || el.getAttribute('aria-checked') === 'true', x: Math.round(r.x), y: Math.round(r.y)
    });
  }
  return {url: location.href, title: document.title, elements: out};
}
"""


async def _dismiss_overlays(pg):
    """Cookie banners intercept pointer events; dismiss them before acting."""
    sels = [
        '#onetrust-accept-btn-handler',
        'button:has-text("Accept all")', 'button:has-text("Accept All")',
        'button:has-text("Prihvati sve")', 'button:has-text("Prihvati")',
        'button:has-text("I agree")', 'button:has-text("Slažem se")',
        '.cookie-consent button', '[class*=cookie] button',
    ]
    for sel in sels:
        try:
            loc = pg.locator(sel).first
            if await loc.count() and await loc.is_visible():
                await loc.click(timeout=2500)
                await pg.wait_for_timeout(300)
                return True
        except Exception:
            continue
    return False


class OpenIn(BaseModel):
    url: str
    timeout_ms: int = Field(default=45000, ge=5000, le=120000)
    slot: int | None = Field(default=None, ge=0, le=3)


class FieldsIn(BaseModel):
    fields: list[dict]
    submit: str | None = None


class ClickIn(BaseModel):
    ref: str


class VerifyIn(BaseModel):
    text: str | None = None
    url_contains: str | None = None
    full_page: bool = True


async def _ensure():
    global _pw, _browser, _ctx, _page, _cdp
    if _page and not _page.is_closed():
        return _page
    _pw = await async_playwright().start()
    try:
        _browser = await _pw.chromium.connect_over_cdp(_cdp, timeout=20000)
    except Exception as exc:
        raise HTTPException(503, f"CDP not reachable at {_cdp}: {exc}")
    _ctx = _browser.contexts[0] if _browser.contexts else await _browser.new_context()
    _page = await _ctx.new_page()
    return _page


@app.get("/health")
async def health():
    ok, detail = False, None
    try:
        pg = await _ensure()
        ok = not pg.is_closed()
        detail = {"url": pg.url, "title": await pg.title()}
    except Exception as exc:
        detail = str(exc)
    return {"ok": ok, "cdp": _cdp, "browser": detail}


@app.post("/open")
async def open_page(body: OpenIn):
    global _cdp, _page, _ctx, _pw, _browser
    if body.slot is not None:
        want = f"http://127.0.0.1:{9330 + body.slot}"
        if want != _cdp:
            try:
                if _page and not _page.is_closed():
                    await _page.close()
                if _ctx:
                    await _ctx.close()
                if _browser:
                    await _browser.close()
                if _pw:
                    await _pw.stop()
            except Exception:
                pass
            _page = _ctx = _browser = _pw = None
            _cdp = want
    pg = await _ensure()
    try:
        await pg.goto(body.url, wait_until="domcontentloaded", timeout=body.timeout_ms)
    except Exception as exc:
        raise HTTPException(502, f"navigate failed: {exc}")
    return {"ok": True, "url": pg.url, "title": await pg.title()}


@app.get("/snapshot")
async def snapshot():
    pg = await _ensure()
    data = await pg.evaluate(SNAP_JS)
    _refs.clear()
    for el in data["elements"]:
        _refs[el["ref"]] = el["ref"]
    return data


@app.post("/click")
async def click(body: ClickIn):
    pg = await _ensure()
    loc = pg.locator(f'[data-ff-ref="{body.ref}"]')
    if not await loc.count():
        raise HTTPException(404, f"ref {body.ref} not found (snapshot first)")
    await _dismiss_overlays(pg)
    try:
        await loc.first.click(timeout=10000)
    except Exception:
        try:
            await loc.first.click(force=True, timeout=5000)
        except Exception:
            await loc.first.evaluate("e => e.click()")
    await pg.wait_for_timeout(1000)
    return {"ok": True, "url": pg.url, "title": await pg.title()}


@app.post("/fill")
async def fill(body: FieldsIn):
    pg = await _ensure()
    done, failed = [], []
    for f in body.fields:
        ref = f.get("ref")
        val = "" if f.get("value") is None else str(f.get("value"))
        try:
            if ref:
                loc = pg.locator(f'[data-ff-ref="{ref}"]')
            else:
                key = f.get("label") or f.get("name") or f.get("selector")
                if not key:
                    raise ValueError("need ref/label/selector")
                loc = pg.get_by_label(key, exact=False)
                if not await loc.count():
                    loc = pg.locator(f'[name="{key}"]')
            if not await loc.count():
                raise ValueError("element not found")
            el = loc.first
            tag = await el.evaluate("e => e.tagName.toLowerCase()")
            typ = await el.evaluate("e => (e.getAttribute('type')||'').toLowerCase()")
            if tag == "select":
                await el.select_option(label=val)
            elif typ in ("checkbox", "radio"):
                want = val.lower() in ("1", "true", "yes", "da", "on")
                if want:
                    await el.check()
                else:
                    await el.uncheck()
            else:
                role = (await el.evaluate("e => e.getAttribute('role') || ''")).lower()
                editable = await el.evaluate("e => e.isContentEditable")
                if typ == "checkbox":
                    want = val.lower() in ("1", "true", "yes", "da", "on")
                    if want:
                        await el.check()
                    else:
                        await el.uncheck()
                elif role == "checkbox":
                    want = val.lower() in ("1", "true", "yes", "da", "on")
                    cur = (await el.get_attribute("aria-checked")) == "true"
                    if cur != want:
                        await el.click()
                elif role == "radio":
                    await el.click()
                elif editable or role in ("textbox", "combobox"):
                    await el.click()
                    await pg.keyboard.press("Control+A")
                    await pg.keyboard.type(val)
                else:
                    await el.fill(val)
            done.append(ref or key)
        except Exception as exc:
            failed.append({"field": f, "error": str(exc)[:200]})
    if body.submit:
        try:
            await _dismiss_overlays(pg)
            await pg.locator(f'[data-ff-ref="{body.submit}"]').first.click(timeout=15000)
            await pg.wait_for_timeout(1500)
        except Exception as exc:
            failed.append({"field": "submit", "error": str(exc)[:200]})
    return {"ok": not failed, "filled": done, "failed": failed, "url": pg.url}


@app.post("/verify")
async def verify(body: VerifyIn):
    pg = await _ensure()
    text = await pg.inner_text("body")
    values = await pg.evaluate("() => [...document.querySelectorAll('input,textarea,select')].map(e => e.value || '').join(' | ')")
    hay = (text + " | " + values).lower()
    ok_text = True if not body.text else (body.text.lower() in hay)
    ok_url = True if not body.url_contains else (body.url_contains in pg.url)
    name = f"{int(time.time())}-{uuid.uuid4().hex[:8]}.png"
    path = EVIDENCE / name
    await pg.screenshot(path=str(path), full_page=body.full_page)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"ok": bool(ok_text and ok_url), "text_match": ok_text, "url_match": ok_url,
            "url": pg.url, "title": await pg.title(),
            "screenshot": str(path), "sha256": sha,
            "excerpt": text.strip()[:300]}


class OtpIn(BaseModel):
    account: str = OTP_DEFAULT_ACCOUNT
    sender: str | None = None
    subject: str | None = None
    since_ts: float | None = None
    timeout_s: int = Field(default=120, ge=1, le=300)


class UploadIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    b64: str = Field(min_length=1)


@app.post("/otp")
async def otp(body: OtpIn):
    res = await asyncio.to_thread(
        wait_for_code, body.account, body.sender, body.subject,
        body.since_ts, body.timeout_s)
    return res


@app.post("/upload")
async def upload(body: UploadIn):
    try:
        saved = save_b64(body.name, body.b64)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "path": str(saved), "sha256": saved.sha256, "size": saved.size}


class EvalIn(BaseModel):
    js: str = Field(min_length=1, max_length=20000)


@app.post("/eval")
async def eval_js(body: EvalIn):
    pg = await _ensure()
    try:
        res = await pg.evaluate(body.js)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])
    return {"ok": True, "result": res}


class PressIn(BaseModel):
    key: str = Field(min_length=1, max_length=40)


@app.post("/press")
async def press(body: PressIn):
    pg = await _ensure()
    await pg.keyboard.press(body.key)
    await pg.wait_for_timeout(300)
    return {"ok": True, "url": pg.url}


class TypeIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@app.post("/type")
async def type_keys(body: TypeIn):
    pg = await _ensure()
    await pg.keyboard.type(body.text, delay=20)
    await pg.wait_for_timeout(300)
    return {"ok": True, "url": pg.url}


@app.post("/egress")
async def egress():
    pg = await _ensure()
    await pg.goto("https://ipinfo.io/json", wait_until="domcontentloaded", timeout=45000)
    body = await pg.inner_text("body")
    try:
        data = json.loads(body)
    except Exception:
        data = {"raw": body[:200]}
    return {"ok": bool(data.get("ip")), **data}


@app.post("/close")
async def close():
    global _page, _ctx
    try:
        if _page and not _page.is_closed():
            await _page.close()
        if _ctx:
            await _ctx.close()
    except Exception:
        pass
    _page = None
    _ctx = None
    return {"ok": True}
