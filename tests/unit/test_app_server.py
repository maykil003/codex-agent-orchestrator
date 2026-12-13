"""The app-server JSON-RPC client, exercised against a stub that speaks the wire.

The stub is a real subprocess speaking the documented protocol (no ``jsonrpc``
header on the wire, newline-delimited JSON), so this tests our framing, id
matching, and error handling rather than a mock object.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from codex_orchestrator.codex.app_server import AppServerClient, JsonRpcError, probe_app_server

# Built from parts to keep every character literal in the written stub.
STUB_LINES = [
    '"""Fake codex app-server: answers initialize, errors on unknown methods."""',
    "import json",
    "import sys",
    "",
    "",
    "def send(message):",
    "    sys.stdout.write(json.dumps(message) + chr(10))",
    "    sys.stdout.flush()",
    "",
    "",
    'send({"method": "thread/started", "params": {"threadId": "stub"}})',
    "for line in sys.stdin:",
    "    line = line.strip()",
    "    if not line:",
    "        continue",
    "    request = json.loads(line)",
    '    if "id" not in request:',
    "        continue",
    '    if request.get("method") == "initialize":',
    '        send({"id": request["id"], "result": {',
    '            "userAgent": "codex-cli/0.0.0-stub",',
    '            "codexHome": "/tmp/codex-home",',
    '            "platformOs": "linux" if sys.platform.startswith("linux") else "windows",',
    '            "platformFamily": "unix",',
    "        }})",
    '    elif request.get("method") == "boom":',
    '        send({"id": request["id"], "error": {"code": -32601, "message": "method not found"}})',
    "    else:",
    '        send({"id": request["id"], "result": {"ok": True}})',
]


@pytest.fixture
def stub_path(tmp_path: Path) -> Path:
    path = tmp_path / "fake_app_server.py"
    path.write_text("\n".join(STUB_LINES) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def client(stub_path: Path) -> AppServerClient:
    process = subprocess.Popen(
        [sys.executable, str(stub_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    connection = AppServerClient(process)
    yield connection
    connection.close()


def test_initialize_handshake_skips_unsolicited_notifications(client: AppServerClient) -> None:
    result = client.initialize()
    assert result["userAgent"] == "codex-cli/0.0.0-stub"
    assert result["codexHome"] == "/tmp/codex-home"
    assert result["platformFamily"] == "unix"
    # The leading notification was queued and skipped, not confused for the answer.
    assert client.request("getStatus", timeout=10) == {"ok": True}


def test_server_errors_surface_as_jsonrpc_errors(client: AppServerClient) -> None:
    client.initialize()
    with pytest.raises(JsonRpcError, match="method not found"):
        client.request("boom", timeout=10)


def test_missing_response_times_out(client: AppServerClient) -> None:
    client.initialize()
    original_send = client._send
    client._send = lambda message: None  # swallow the request so nothing answers
    try:
        with pytest.raises(Exception, match="no response"):
            client.request("neverAnswered", timeout=0.5)
    finally:
        client._send = original_send


def test_probe_reports_missing_binary() -> None:
    probe = probe_app_server("definitely-not-a-real-binary-xyz", timeout=5)
    assert probe.ok is False
    assert "not found" in probe.error