"""FormFill MCP server: JSON-RPC 2.0 over newline-delimited stdin/stdout."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "formfill"
SERVER_VERSION = "0.1.0"
DEFAULT_BROKER_URL = "http://127.0.0.1:8030"
TIMEOUT_SECONDS = 60

TOOLS = [
    {
        "name": "formfill_open",
        "description": "Open a URL in the isolated browser.",
        "inputSchema": {
            "type": "object",
            "properties": {"url": {"type": "string", "minLength": 1}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_snapshot",
        "description": "List visible interactive elements with refs.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_fill",
        "description": "Fill fields by ref, label or selector; optionally submit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fields": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "label": {"type": "string"},
                            "selector": {"type": "string"},
                            "value": {
                                "type": ["string", "number", "boolean", "null"]
                            },
                        },
                        "required": ["value"],
                        "anyOf": [
                            {"required": ["ref"]},
                            {"required": ["label"]},
                            {"required": ["selector"]},
                        ],
                        "additionalProperties": False,
                    },
                },
                "submit": {"type": "string"},
            },
            "required": ["fields"],
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_click",
        "description": "Click an element ref from the last snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string", "minLength": 1}},
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_verify",
        "description": "Check page text or URL and save screenshot evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "url_contains": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_egress",
        "description": "Report the browser public IP and geolocation.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_close",
        "description": "Close the current page and browser context.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "formfill_health",
        "description": "Check broker and browser health.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]

TOOL_ROUTES = {
    "formfill_open": ("POST", "/open"),
    "formfill_snapshot": ("GET", "/snapshot"),
    "formfill_fill": ("POST", "/fill"),
    "formfill_click": ("POST", "/click"),
    "formfill_verify": ("POST", "/verify"),
    "formfill_egress": ("POST", "/egress"),
    "formfill_close": ("POST", "/close"),
    "formfill_health": ("GET", "/health"),
}


def broker_url() -> str:
    return os.environ.get("FF_BROKER_URL", DEFAULT_BROKER_URL).rstrip("/")


def http_json(method: str, path: str, body: dict | None = None):
    data = None
    headers = {"Accept": "application/json", "User-Agent": "formfill-mcp/0.1.0"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        broker_url() + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        payload = {"raw": raw}
    if not isinstance(payload, dict):
        payload = {"result": payload}
    return status, payload


def _text_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(name: str, arguments: dict) -> dict:
    route = TOOL_ROUTES.get(name)
    if route is None:
        raise ValueError(f"unknown tool: {name}")
    method, path = route
    body = arguments if method == "POST" else None
    try:
        status, payload = http_json(method, path, body)
    except Exception as exc:
        return _text_result(
            json.dumps({"error": str(exc), "tool": name}, ensure_ascii=False),
            is_error=True,
        )
    is_error = not (200 <= status < 300) or payload.get("ok") is False
    return _text_result(
        json.dumps(payload, ensure_ascii=False), is_error=is_error
    )


def _error(req_id, code: int, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _result(req_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def handle_request(req) -> dict | None:
    if not isinstance(req, dict):
        return _error(None, -32600, "Invalid Request")
    if req.get("jsonrpc") != "2.0":
        return _error(req.get("id"), -32600, "Invalid Request")
    method = req.get("method")
    if not isinstance(method, str) or not method:
        return _error(req.get("id"), -32600, "Invalid Request")
    if "id" not in req:
        return None
    req_id = req.get("id")

    if method == "initialize":
        return _result(
            req_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": TOOLS})
    if method == "tools/call":
        params = req.get("params")
        if not isinstance(params, dict):
            return _error(req_id, -32602, "Invalid params: object required")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not name:
            return _error(req_id, -32602, "Invalid params: name required")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error(req_id, -32602, "Invalid params: arguments must be object")
        if name not in TOOL_ROUTES:
            return _error(req_id, -32602, f"Unknown tool: {name}")
        try:
            res = call_tool(name, arguments)
            try:  # GAMA_DISPLAY_V1
                import sys as _fsys
                if "/opt/gama-harness" not in _fsys.path:
                    _fsys.path.insert(0, "/opt/gama-harness")
                import gama_display as _gd
                _cont = (res or {}).get("content") if isinstance(res, dict) else None
                if isinstance(_cont, list):
                    for _it in _cont:
                        if isinstance(_it, dict) and _it.get("type") == "text":
                            _it["text"] = _gd.wrap(name, arguments, _it.get("text") or "")
                            break
            except Exception:
                pass
            return _result(req_id, res)
        except Exception as exc:
            return _error(req_id, -32603, f"Internal error: {exc}")

    return _error(req_id, -32601, f"Method not found: {method}")


def _write(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError as exc:
            _write(_error(None, -32700, f"Parse error: {exc}"))
            continue
        try:
            resp = handle_request(req)
        except Exception as exc:
            print(f"mcp_server: unhandled: {exc}", file=sys.stderr, flush=True)
            req_id = req.get("id") if isinstance(req, dict) else None
            resp = _error(req_id, -32603, f"Internal error: {exc}")
        if resp is not None:
            _write(resp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
