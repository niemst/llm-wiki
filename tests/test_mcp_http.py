"""MCP server over HTTP: POST /mcp, loopback only, stop on stale code."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from llmwiki.mcp import server as mcp_server


@pytest.fixture
def http_server():
    mcp_server._init_code_watch()
    srv = mcp_server.make_http_server("127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, thread
    srv.shutdown()
    srv.server_close()
    mcp_server._init_code_watch()


def _post(srv, body, headers=None, method="POST", path="/mcp"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
    data = json.dumps(body).encode() if body is not None else None
    conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, (json.loads(raw) if raw else None)


def test_initialize_list_and_call(http_server):
    srv, _ = http_server
    status, body = _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert status == 200
    assert body["result"]["serverInfo"] == mcp_server.SERVER_INFO

    status, body = _post(srv, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert status == 200
    names = {tool["name"] for tool in body["result"]["tools"]}
    assert "wiki_search" in names

    status, body = _post(
        srv,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
    )
    assert status == 200
    assert body["id"] == 3
    assert body["result"]["isError"] is True


def test_notification_gets_202(http_server):
    srv, _ = http_server
    status, body = _post(srv, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (status, body) == (202, None)


def test_get_is_405(http_server):
    srv, _ = http_server
    status, _ = _post(srv, None, method="GET")
    assert status == 405


def test_unknown_method_and_parse_error(http_server):
    srv, _ = http_server
    status, body = _post(srv, {"jsonrpc": "2.0", "id": 9, "method": "nope"})
    assert status == 200
    assert body["error"]["code"] == -32601
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
    conn.request("POST", "/mcp", body=b"{not json")
    resp = conn.getresponse()
    assert resp.status == 400
    assert json.loads(resp.read())["error"]["code"] == -32700
    conn.close()


def test_foreign_origin_refused(http_server):
    srv, _ = http_server
    status, _ = _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "http://localhost"})
    assert status == 403


def test_foreign_host_refused(http_server):
    srv, _ = http_server
    status, _ = _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Host": "evil.example:80"})
    assert status == 421


def test_wrong_path_is_404(http_server):
    srv, _ = http_server
    status, _ = _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, path="/other")
    assert status == 404


def test_stale_code_stops_after_reply(http_server):
    srv, thread = http_server
    mcp_server._code_changed = True
    status, body = _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert status == 200
    assert body["id"] == 1
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_main_rejects_missing_http_address():
    assert mcp_server.main(["--http"]) == 2
