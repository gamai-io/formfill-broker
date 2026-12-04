import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server


def rpc(method, params=None, req_id=1):
    req = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        req["params"] = params
    return req


def test_initialize():
    resp = mcp_server.handle_request(rpc("initialize", {"protocolVersion": "2024-11-05"}))
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] == 1
    assert resp["result"]["protocolVersion"] == "2024-11-05"
    assert resp["result"]["capabilities"] == {"tools": {}}
    assert resp["result"]["serverInfo"] == {"name": "formfill", "version": "0.1.0"}
    assert "error" not in resp


def test_ping():
    resp = mcp_server.handle_request(rpc("ping", req_id="p1"))
    assert resp == {"jsonrpc": "2.0", "id": "p1", "result": {}}


def test_notification_has_no_response():
    req = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert mcp_server.handle_request(req) is None


def test_tools_list():
    resp = mcp_server.handle_request(rpc("tools/list"))
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == [
        "formfill_open",
        "formfill_snapshot",
        "formfill_fill",
        "formfill_click",
        "formfill_verify",
        "formfill_egress",
        "formfill_close",
        "formfill_health",
    ]
    for tool in tools:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
    fill = next(t for t in tools if t["name"] == "formfill_fill")
    assert fill["inputSchema"]["required"] == ["fields"]
    assert fill["inputSchema"]["properties"]["fields"]["type"] == "array"


def test_tools_call_health_uses_fake_transport(monkeypatch):
    calls = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return 200, {"ok": True, "cdp": "http://127.0.0.1:9330", "browser": {"url": "about:blank"}}

    monkeypatch.setattr(mcp_server, "http_json", fake)
    resp = mcp_server.handle_request(
        rpc("tools/call", {"name": "formfill_health", "arguments": {}})
    )
    assert resp["jsonrpc"] == "2.0"
    result = resp["result"]
    assert result["isError"] is False
    assert result["content"][0]["type"] == "text"
    payload = json.loads(result["content"][0]["text"])
    assert payload["ok"] is True
    assert calls == [("GET", "/health", None)]


def test_tools_call_open_posts_body(monkeypatch):
    calls = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return 200, {"ok": True, "url": "https://example.com", "title": "Example"}

    monkeypatch.setattr(mcp_server, "http_json", fake)
    resp = mcp_server.handle_request(
        rpc("tools/call", {"name": "formfill_open", "arguments": {"url": "https://example.com"}})
    )
    assert resp["result"]["isError"] is False
    assert calls == [("POST", "/open", {"url": "https://example.com"})]


def test_tools_call_verify_posts_empty_body(monkeypatch):
    calls = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return 200, {"ok": True, "url_match": True, "text_match": True}

    monkeypatch.setattr(mcp_server, "http_json", fake)
    resp = mcp_server.handle_request(
        rpc("tools/call", {"name": "formfill_verify", "arguments": {}})
    )
    assert resp["result"]["isError"] is False
    assert calls == [("POST", "/verify", {})]


def test_transport_failure_sets_is_error(monkeypatch):
    def fake(method, path, body=None):
        raise OSError("connection refused")

    monkeypatch.setattr(mcp_server, "http_json", fake)
    resp = mcp_server.handle_request(
        rpc("tools/call", {"name": "formfill_snapshot", "arguments": {}})
    )
    assert resp["result"]["isError"] is True
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert "connection refused" in payload["error"]


def test_unknown_tool_is_protocol_error():
    resp = mcp_server.handle_request(
        rpc("tools/call", {"name": "nope", "arguments": {}})
    )
    assert resp["error"]["code"] == -32602


def test_unknown_method():
    resp = mcp_server.handle_request(rpc("bogus/method"))
    assert resp["error"]["code"] == -32601


def test_invalid_request():
    resp = mcp_server.handle_request({"id": 3, "method": "ping"})
    assert resp["error"]["code"] == -32600
