"""Direct JSON-RPC access to the Codex app server (diagnostics and probing).

The official SDK (`openai-codex`) is the supported path for running tasks; it
speaks this protocol itself. This module exists for the cases where the
orchestrator needs the *server* rather than a turn: version/capability
reporting in ``doctor``, and a future hook point for approvals and events.

Protocol notes (from the official docs):
* JSON-RPC 2.0 over stdio, with the ``"jsonrpc": "2.0"`` header omitted on the
  wire; messages are newline-delimited JSON.
* Handshake: ``initialize`` (with ``clientInfo`` and optional
  ``capabilities.experimentalApi``) then the ``initialized`` notification.
* ``initialize`` responds with ``codexHome``, ``platformOs``,
  ``platformFamily``, and ``userAgent``.
"""

from __future__ import annotations

import contextlib
import json
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from ..__about__ import __version__
from ..errors import CodexError

SERVER_BINARY_ARGS = ("app-server",)


@dataclass(frozen=True)
class AppServerInfo:
    user_agent: str
    codex_home: str
    platform_os: str
    platform_family: str

    def as_dict(self) -> dict[str, str]:
        return {
            "user_agent": self.user_agent,
            "codex_home": self.codex_home,
            "platform_os": self.platform_os,
            "platform_family": self.platform_family,
        }


@dataclass(frozen=True)
class AppServerProbe:
    ok: bool
    info: AppServerInfo | None
    error: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "info": self.info.as_dict() if self.info else None,
            "error": self.error,
        }


class JsonRpcError(CodexError):
    """The server answered with a JSON-RPC error object."""


class AppServerClient:
    """Minimal stdio JSON-RPC client: request/notify/close, thread-safe."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        self._stdin: IO[str] = process.stdin  # type: ignore[assignment]
        self._stdout: IO[str] = process.stdout  # type: ignore[assignment]
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        self._reader = threading.Thread(target=self._pump, name="app-server-reader", daemon=True)
        self._reader.start()

    @classmethod
    def launch(cls, binary: str = "codex", *, cwd: str | Path | None = None) -> AppServerClient:
        found = shutil.which(binary)
        if found is None:
            raise CodexError(f"codex binary {binary!r} not found on PATH")
        process = subprocess.Popen(
            [found, *SERVER_BINARY_ARGS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(cwd) if cwd else None,
        )
        if process.stdin is None or process.stdout is None:
            raise CodexError("app-server did not expose stdio pipes")
        return cls(process)

    # ---------------------------------------------------------------- protocol

    def _id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def _send(self, message: dict[str, Any]) -> None:
        assert self._stdin is not None
        self._stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"method": method, "params": params or {}})

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> dict[str, Any]:
        """Send a request and wait for the response with the matching id.

        Notifications that arrive first are queued and skipped.
        """
        request_id = self._id()
        self._send({"id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexError(f"no response to {method} within {timeout}s")
            try:
                message = self._inbox.get(timeout=remaining)
            except queue.Empty:
                raise CodexError(f"no response to {method} within {timeout}s") from None
            if message.get("id") != request_id:
                continue  # a notification or an unrelated response
            if "error" in message:
                raise JsonRpcError(f"{method}: {message['error']}")
            return message.get("result") or {}

    def _pump(self) -> None:
        """Background reader: every stdout line lands on the inbox queue."""
        assert self._stdout is not None
        try:
            for line in self._stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._inbox.put(message)
        except (ValueError, OSError):
            pass

    # -------------------------------------------------------------- life cycle

    def initialize(self, *, client_name: str = "codex-agent-orchestrator", timeout: float = 30.0) -> dict[str, Any]:
        result = self.request(
            "initialize",
            {
                "clientInfo": {"name": client_name, "version": __version__, "title": "Codex Agent Orchestrator"},
                "capabilities": {"experimentalApi": True},
            },
            timeout=timeout,
        )
        self.notify("initialized")
        return result

    def close(self) -> None:
        try:
            if self._process.poll() is None:
                self._process.terminate()
                self._process.wait(timeout=10)
        except (OSError, subprocess.SubprocessError):
            with contextlib.suppress(OSError):
                self._process.kill()
        finally:
            for stream in (self._stdin, self._stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()

    def __enter__(self) -> AppServerClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def probe_app_server(binary: str = "codex", *, timeout: float = 30.0) -> AppServerProbe:
    """Launch the app server, hand-shake, and report its identity."""
    client: AppServerClient | None = None
    try:
        client = AppServerClient.launch(binary)
        result = client.initialize(timeout=timeout)
        info = AppServerInfo(
            user_agent=str(result.get("userAgent", "unknown")),
            codex_home=str(result.get("codexHome", "unknown")),
            platform_os=str(result.get("platformOs", "unknown")),
            platform_family=str(result.get("platformFamily", "unknown")),
        )
        return AppServerProbe(ok=True, info=info, error=None)
    except Exception as exc:
        return AppServerProbe(ok=False, info=None, error=str(exc))
    finally:
        if client is not None:
            client.close()