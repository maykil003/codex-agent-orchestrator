"""The Codex client: a thin, defensive wrapper over the official SDK.

Everything here talks to ``openai-codex`` (the official Python SDK), which in
turn drives the Codex app server. The wrapper adds the properties the
orchestrator needs and the SDK does not provide itself:

* cooperative cancellation (polled, plus ``interrupt`` when exposed),
* a hard timeout watchdog that cannot hang a worker slot forever,
* heartbeat ticks while a turn is running,
* usage/token normalization from whatever shape the SDK returns.

The SDK's method surface is still settling across versions, so calls are
filtered through :func:`_call_supported` against the live signature instead of
assuming one. Unknown kwargs are logged at debug level, never silently dropped
from the user's configuration without a trace.
"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..errors import CancelledError, CodexError, CodexNotAvailableError, ExecutorError
from ..timeutil import to_iso, utcnow

logger = logging.getLogger("codex_orchestrator.codex")

#: Our config vocabulary -> the SDK Sandbox enum member names.
_SANDBOX_MEMBERS = {
    "read-only": "read_only",
    "workspace-write": "workspace_write",
    "danger-full-access": "full_access",
}

#: TurnResult.status values that mean success; anything else fails with the SDK error.
_SUCCESS_STATUSES = frozenset({"completed", "succeeded", "ok", "done"})


class ThreadLike(Protocol):
    """What we use from an SDK thread object."""

    id: str

    def run(self, prompt: str) -> Any: ...


@dataclass(frozen=True)
class CodexRunRequest:
    """One task turn, ready for the SDK."""

    prompt: str
    cwd: Path | None = None
    model: str | None = None
    sandbox: str = "workspace-write"
    timeout_seconds: float = 1800.0
    resume_thread_id: str | None = None
    extra_args: tuple[str, ...] = ()


@dataclass
class CodexRunResult:
    """Normalized outcome of one Codex turn."""

    status: str  # succeeded | failed | cancelled | timeout
    final_response: str = ""
    thread_id: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    items: list[Any] = field(default_factory=list)
    error: str | None = None

    @property
    def checkpoint(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.thread_id:
            data["codex_thread_id"] = self.thread_id
        if self.items:
            data["items"] = len(self.items)
        return data


def _call_supported(func: Callable[..., Any], **kwargs: Any) -> Any:
    """Call ``func`` with only the kwargs its current signature accepts."""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):  # builtins without signatures
        return func(**kwargs)
    accepts_var_keyword = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    if accepts_var_keyword:
        return func(**kwargs)
    supported = {name: value for name, value in kwargs.items() if name in parameters}
    dropped = sorted(set(kwargs) - set(supported))
    if dropped:
        logger.debug("SDK %s does not accept %s; skipped", getattr(func, "__name__", func), dropped)
    return func(**supported)


class CodexTimeoutWatchdog:
    """Fires once, after the configured timeout, and kills a stuck turn."""

    def __init__(self, timeout_seconds: float, on_timeout: Callable[[], None]) -> None:
        self._on_timeout = on_timeout
        self._fired = threading.Event()
        self._timer = threading.Timer(max(timeout_seconds, 0.1), self._fire)
        self._timer.daemon = True

    def _fire(self) -> None:
        self._fired.set()
        self._on_timeout()

    def __enter__(self) -> CodexTimeoutWatchdog:
        self._timer.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._timer.cancel()

    @property
    def fired(self) -> bool:
        return self._fired.is_set()


class CodexClient:
    """Runs task prompts through Codex via the official Python SDK."""

    def __init__(self, config, logger_: logging.Logger | None = None) -> None:
        self._config = config  # our OrchestratorConfig.codex section
        self._binary = str(getattr(config, "binary", "codex") or "codex")
        self._log = logger_ or logger

    # ------------------------------------------------------------------ probes

    def available(self) -> bool:
        try:
            import openai_codex  # noqa: F401

            return True
        except ImportError:
            return False

    def sdk_version(self) -> str:
        try:
            from openai_codex import __version__  # type: ignore[attr-defined]

            return str(__version__)
        except Exception:
            return "unknown"

    def require_sdk(self) -> None:
        if not self.available():
            raise CodexNotAvailableError(
                "the official Codex SDK (openai-codex) is not installed; "
                "install it with: pip install openai-codex"
            )

    # --------------------------------------------------------------------- run

    def run(
        self,
        request: CodexRunRequest,
        *,
        should_cancel: Callable[[], bool] | None = None,
        heartbeat: Callable[[], None] | None = None,
    ) -> CodexRunResult:
        """Execute one turn, honouring cancellation and the timeout."""
        self.require_sdk()
        import openai_codex  # local import: optional dependency

        outcome: CodexRunResult | None = None
        try:
            session_config = self._sdk_config(openai_codex)
            factory = openai_codex.Codex
            codex = factory(session_config) if session_config is not None else factory()
            try:
                thread = self._start_thread(codex, request, openai_codex)
                outcome = self._run_turn(
                    codex,
                    thread,
                    request,
                    should_cancel=should_cancel,
                    heartbeat=heartbeat,
                )
            finally:
                self._close(codex)
        except CancelledError as exc:
            outcome = CodexRunResult(status="cancelled", error=str(exc))
        except TimeoutError as exc:
            outcome = CodexRunResult(status="timeout", error=str(exc))
        except CodexError:
            raise
        except Exception as exc:  # SDK/transport failures classified by the runner
            raise ExecutorError(f"codex turn failed: {exc}") from exc
        assert outcome is not None
        return outcome

    def _sdk_config(self, module: Any) -> Any:
        """Build the SDK CodexConfig around our configured codex binary."""
        config_cls = getattr(module, "CodexConfig", None)
        if config_cls is None:
            return None
        return _call_supported(config_cls, codex_bin=self._binary, experimental_api=True)

    @staticmethod
    def sandbox_enum(module: Any, name: str):
        """Map read-only/workspace-write/danger-full-access to the SDK enum."""
        sandbox_cls = getattr(module, "Sandbox", None)
        member = _SANDBOX_MEMBERS.get(name, "workspace_write")
        member_value = getattr(sandbox_cls, member, None) if sandbox_cls is not None else None
        if member_value is None:
            logger.debug("Sandbox enum has no member for %r; omitting", name)
            return None
        return member_value

    def _start_thread(self, codex: Any, request: CodexRunRequest, module: Any = None) -> Any:
        start = getattr(codex, "thread_start", None)
        if start is None:
            raise CodexNotAvailableError("openai-codex has no thread_start(); upgrade the SDK")
        kwargs: dict[str, Any] = {}
        if request.resume_thread_id:
            resume = getattr(codex, "thread_resume", None)
            if resume is not None:
                return _call_supported(resume, thread_id=request.resume_thread_id)
            self._log.warning("SDK cannot resume threads; starting a fresh thread")
        if request.cwd is not None:
            kwargs["cwd"] = str(request.cwd)
        if request.model:
            kwargs["model"] = request.model
        if request.sandbox and module is not None:
            sandbox = self.sandbox_enum(module, request.sandbox)
            if sandbox is not None:
                kwargs["sandbox"] = sandbox
        if request.extra_args:
            kwargs["args"] = list(request.extra_args)
        return _call_supported(start, **kwargs)

    def _run_turn(
        self,
        codex: Any,
        thread: Any,
        request: CodexRunRequest,
        *,
        should_cancel: Callable[[], bool] | None,
        heartbeat: Callable[[], None] | None,
    ) -> CodexRunResult:
        run = getattr(thread, "run", None)
        if run is None:
            raise CodexNotAvailableError("SDK thread object has no run()")
        state: dict[str, Any] = {"result": None, "error": None, "done": threading.Event()}

        def execute() -> None:
            try:
                state["result"] = _call_supported(run, prompt=request.prompt)
            except BaseException as exc:
                state["error"] = exc
            finally:
                state["done"].set()

        worker = threading.Thread(target=execute, name="codex-turn", daemon=True)
        worker.start()

        timed_out = {"value": False}

        def on_timeout() -> None:
            timed_out["value"] = True
            self._interrupt(thread)
            if not state["done"].wait(5.0):
                self._log.error("codex turn did not stop after interrupt; abandoning worker thread")

        with CodexTimeoutWatchdog(request.timeout_seconds, on_timeout):
            while not state["done"].wait(0.25):
                if heartbeat is not None:
                    heartbeat()
                if should_cancel is not None and should_cancel():
                    self._interrupt(thread)
                    state["done"].wait(5.0)
                    break

        worker.join(timeout=5.0)
        if should_cancel is not None and should_cancel() and state["result"] is None:
            return CodexRunResult(status="cancelled", error="cancelled by operator")
        if timed_out["value"] and state["result"] is None:
            return CodexRunResult(status="timeout", error=f"exceeded {request.timeout_seconds}s timeout")
        error = state["error"]
        if error is not None:
            if isinstance(error, (CancelledError, KeyboardInterrupt)):
                return CodexRunResult(status="cancelled", error=str(error))
            if isinstance(error, TimeoutError):
                return CodexRunResult(status="timeout", error=str(error))
            raise ExecutorError(f"codex turn failed: {error}") from error
        result = state["result"]
        if result is None:
            return CodexRunResult(status="failed", error="codex turn produced no result")
        return self._normalize(result, thread)

    def _interrupt(self, thread: Any) -> None:
        """Best-effort cooperative interrupt; the SDK may not support it."""
        for name in ("interrupt", "cancel", "stop"):
            func = getattr(thread, name, None)
            if callable(func):
                try:
                    _call_supported(func)
                    return
                except Exception as exc:
                    self._log.debug("interrupt via %s failed: %s", name, exc)

    def _normalize(self, result: Any, thread: Any) -> CodexRunResult:
        """Accept a TurnResult only when its own status says it succeeded."""
        status = str(getattr(result, "status", "completed") or "completed").lower()
        error = getattr(result, "error", None)
        thread_id = self._thread_id(thread, result)
        usage = self._normalize_usage(getattr(result, "usage", None))
        if status not in _SUCCESS_STATUSES:
            return CodexRunResult(
                status="failed",
                thread_id=thread_id,
                error=str(error) or f"codex turn status was {status!r}",
                usage=usage,
            )
        return CodexRunResult(
            status="succeeded",
            final_response=str(getattr(result, "final_response", "") or ""),
            thread_id=thread_id,
            usage=usage,
            items=list(getattr(result, "items", []) or []),
        )

    @staticmethod
    def _close(codex: Any) -> None:
        """Best-effort session teardown (context manager or close())."""
        closer = getattr(codex, "__exit__", None)
        if closer is not None:
            try:
                closer(None, None, None)
                return
            except Exception as exc:
                logger.debug("Codex __exit__ failed: %s", exc)
        close = getattr(codex, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:
                logger.debug("Codex close() failed: %s", exc)

    @staticmethod
    def _thread_id(thread: Any, result: Any) -> str | None:
        for candidate in (
            getattr(result, "thread_id", None),
            getattr(thread, "id", None),
            getattr(thread, "thread_id", None),
        ):
            if candidate:
                return str(candidate)
        return None

    @staticmethod
    def _normalize_usage(raw: Any) -> dict[str, int]:
        """Map any plausible usage shape onto our canonical keys."""
        if not raw:
            return {}
        if isinstance(raw, Mapping):
            data = dict(raw)
        else:
            data = {
                field_name: getattr(raw, field_name)
                for field_name in dir(raw)
                if not field_name.startswith("_") and isinstance(getattr(raw, field_name, None), (int, float))
            }
        normalized: dict[str, int] = {}
        for key in ("input_tokens", "input", "prompt_tokens", "cached_input_tokens"):
            if key in data and isinstance(data[key], (int, float)):
                normalized["input_tokens"] = int(data[key])
                break
        for key in ("output_tokens", "output", "completion_tokens", "reasoning_output_tokens"):
            if key in data and isinstance(data[key], (int, float)):
                normalized["output_tokens"] = int(data[key])
                break
        for key in ("total_tokens", "total"):
            if key in data and isinstance(data[key], (int, float)):
                normalized["total_tokens"] = int(data[key])
                break
        if "total_tokens" not in normalized:
            normalized["total_tokens"] = normalized.get("input_tokens", 0) + normalized.get("output_tokens", 0)
        model = data.get("model")
        if isinstance(model, str) and model:
            normalized["model"] = model  # type: ignore[assignment]
        return normalized


def stamp() -> str:
    """ISO timestamp helper used by callers logging turn boundaries."""
    return to_iso(utcnow())