"""Configuration: TOML file + environment + explicit overrides, then validation.

Resolution order for the state directory (``home``):

1. explicit ``home=`` argument (``--home`` on the CLI)
2. ``$CODEX_ORCHESTRATOR_HOME``
3. ``[orchestrator] home`` in the config file
4. ``./.codex-orchestrator``

Resolution order for the config file:
``--config`` > ``$CODEX_ORCHESTRATOR_CONFIG`` > ``<home>/orchestrator.toml``.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .errors import ConfigError

CONFIG_ENV_VAR = "CODEX_ORCHESTRATOR_CONFIG"
HOME_ENV_VAR = "CODEX_ORCHESTRATOR_HOME"
DEFAULT_HOME_DIRNAME = ".codex-orchestrator"
DEFAULT_CONFIG_NAME = "orchestrator.toml"
SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def default_home() -> Path:
    """State directory when nothing is configured: ``./.codex-orchestrator``."""
    return (Path.cwd() / DEFAULT_HOME_DIRNAME).resolve()


@dataclass(frozen=True)
class CoreConfig:
    home: Path
    workers: int = 2
    poll_interval_seconds: float = 1.0
    heartbeat_interval_seconds: float = 5.0
    stale_run_seconds: float = 120.0
    shutdown_timeout_seconds: float = 15.0
    event_retention: int = 5000

    @property
    def db_path(self) -> Path:
        return self.home / "orchestrator.db"

    @property
    def log_path(self) -> Path:
        return self.home / "orchestrator.log"

    @property
    def workspace_path(self) -> Path:
        """Directory task workspaces live in (relative to the home)."""
        return self.home / "workspaces"


@dataclass(frozen=True)
class CodexConfig:
    binary: str = "codex"
    model: str = ""
    sandbox: str = "workspace-write"
    timeout_seconds: float = 1800.0
    executor: str = "codex"
    extra_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class DashboardConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8787


@dataclass(frozen=True)
class SecurityConfig:
    allowed_workspaces: tuple[str, ...] = ()
    redact: bool = True
    max_output_chars: int = 20000


@dataclass(frozen=True)
class QuotaConfig:
    max_concurrent_tasks: int = 4
    max_tokens_per_hour: int = 0  # 0 = unlimited
    max_tasks_per_hour: int = 0  # 0 = unlimited
    retry_base_delay_seconds: float = 2.0
    retry_max_delay_seconds: float = 300.0
    retry_max_attempts: int = 5
    retry_jitter: float = 0.2


@dataclass(frozen=True)
class SchedulerConfig:
    enabled: bool = True
    check_interval_seconds: float = 30.0


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    file: str = "orchestrator.log"


@dataclass(frozen=True)
class OrchestratorConfig:
    core: CoreConfig
    codex: CodexConfig = CodexConfig()
    dashboard: DashboardConfig = DashboardConfig()
    security: SecurityConfig = SecurityConfig()
    quota: QuotaConfig = QuotaConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    logging: LoggingConfig = LoggingConfig()
    plugin_paths: tuple[str, ...] = ()

    def ensure_home(self) -> Path:
        """Create the state directory tree if missing and return it."""
        self.core.home.mkdir(parents=True, exist_ok=True)
        self.core.workspace_path.mkdir(parents=True, exist_ok=True)
        return self.core.home


def _section(data: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, Mapping):
        raise ConfigError(f"config section [{name}] must be a table")
    return value


def _known_keys(section: Mapping[str, Any], dataclass_type: type) -> None:
    allowed = set(dataclass_type.__dataclass_fields__)  # type: ignore[attr-defined]
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ConfigError(f"unknown keys: {', '.join(unknown)}")


def _number(section: Mapping[str, Any], key: str, current: float) -> float:
    value = section.get(key, current)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number, got {value!r}")
    return float(value)


def _text(section: Mapping[str, Any], key: str, current: str) -> str:
    value = section.get(key, current)
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string, got {value!r}")
    return value


def _boolean(section: Mapping[str, Any], key: str, current: bool) -> bool:
    value = section.get(key, current)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be a boolean, got {value!r}")
    return value


def build_config(
    core: CoreConfig,
    *,
    codex: Mapping[str, Any] | None = None,
    dashboard: Mapping[str, Any] | None = None,
    security: Mapping[str, Any] | None = None,
    quota: Mapping[str, Any] | None = None,
    scheduler: Mapping[str, Any] | None = None,
    logging: Mapping[str, Any] | None = None,
    plugin_paths: tuple[str, ...] | None = None,
) -> OrchestratorConfig:
    """Merge raw TOML sections over the defaults and validate the result."""
    codex = codex or {}
    dashboard = dashboard or {}
    security = security or {}
    quota = quota or {}
    scheduler = scheduler or {}
    logging = logging or {}

    for name, section in (
        ("codex", codex),
        ("dashboard", dashboard),
        ("security", security),
        ("quota", quota),
        ("scheduler", scheduler),
        ("logging", logging),
    ):
        _known_keys(section, {"codex": CodexConfig, "dashboard": DashboardConfig, "security": SecurityConfig,
                              "quota": QuotaConfig, "scheduler": SchedulerConfig, "logging": LoggingConfig}[name])

    config = OrchestratorConfig(
        core=core,
        codex=replace(
            CodexConfig(),
            binary=_text(codex, "binary", CodexConfig.binary),
            model=_text(codex, "model", CodexConfig.model),
            sandbox=_text(codex, "sandbox", CodexConfig.sandbox),
            executor=_text(codex, "executor", CodexConfig.executor),
            timeout_seconds=_number(codex, "timeout_seconds", CodexConfig.timeout_seconds),
            extra_args=tuple(codex.get("extra_args", []) or ()),
        ),
        dashboard=replace(
            DashboardConfig(),
            enabled=_boolean(dashboard, "enabled", DashboardConfig.enabled),
            host=_text(dashboard, "host", DashboardConfig.host),
        ),
        security=replace(
            SecurityConfig(),
            redact=_boolean(security, "redact", SecurityConfig.redact),
            max_output_chars=int(_number(security, "max_output_chars", SecurityConfig.max_output_chars)),
            allowed_workspaces=tuple(str(p) for p in security.get("allowed_workspaces", []) or []),
        ),
        quota=replace(
            QuotaConfig(),
            max_concurrent_tasks=int(_number(quota, "max_concurrent_tasks", QuotaConfig.max_concurrent_tasks)),
            max_tokens_per_hour=int(_number(quota, "max_tokens_per_hour", QuotaConfig.max_tokens_per_hour)),
            max_tasks_per_hour=int(_number(quota, "max_tasks_per_hour", QuotaConfig.max_tasks_per_hour)),
            retry_base_delay_seconds=_number(quota, "retry_base_delay_seconds", QuotaConfig.retry_base_delay_seconds),
            retry_max_delay_seconds=_number(quota, "retry_max_delay_seconds", QuotaConfig.retry_max_delay_seconds),
            retry_max_attempts=int(_number(quota, "retry_max_attempts", QuotaConfig.retry_max_attempts)),
            retry_jitter=_number(quota, "retry_jitter", QuotaConfig.retry_jitter),
        ),
        scheduler=replace(
            SchedulerConfig(),
            enabled=_boolean(scheduler, "enabled", SchedulerConfig.enabled),
            check_interval_seconds=_number(scheduler, "check_interval_seconds", SchedulerConfig.check_interval_seconds),
        ),
        logging=replace(
            LoggingConfig(),
            level=_text(logging, "level", LoggingConfig.level).upper(),
            file=_text(logging, "file", LoggingConfig.file),
        ),
        plugin_paths=plugin_paths if plugin_paths is not None else tuple(),
    )
    if dashboard:
        port = dashboard.get("port", DashboardConfig.port)
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise ConfigError(f"dashboard.port must be an integer 1-65535, got {port!r}")
        config = replace(config, dashboard=replace(config.dashboard, port=port))
    return config


def validate(config: OrchestratorConfig) -> None:
    """Raise :class:`ConfigError` for anything that cannot work at runtime."""
    core = config.core
    if core.workers < 1:
        raise ConfigError("orchestrator.workers must be >= 1")
    if core.poll_interval_seconds <= 0:
        raise ConfigError("orchestrator.poll_interval_seconds must be > 0")
    if core.heartbeat_interval_seconds <= 0:
        raise ConfigError("orchestrator.heartbeat_interval_seconds must be > 0")
    if core.stale_run_seconds < core.heartbeat_interval_seconds:
        raise ConfigError("orchestrator.stale_run_seconds must be >= heartbeat_interval_seconds")
    if core.event_retention < 100:
        raise ConfigError("orchestrator.event_retention must be >= 100")
    if config.codex.sandbox not in SANDBOX_MODES:
        raise ConfigError(f"codex.sandbox must be one of {', '.join(SANDBOX_MODES)}")
    if not config.codex.binary:
        raise ConfigError("codex.binary must not be empty")
    if not config.codex.executor:
        raise ConfigError("codex.executor must not be empty")
    if config.codex.timeout_seconds <= 0:
        raise ConfigError("codex.timeout_seconds must be > 0")
    if config.quota.max_concurrent_tasks < 1:
        raise ConfigError("quota.max_concurrent_tasks must be >= 1")
    if config.quota.retry_max_attempts < 1:
        raise ConfigError("quota.retry_max_attempts must be >= 1")
    if config.quota.retry_base_delay_seconds <= 0:
        raise ConfigError("quota.retry_base_delay_seconds must be > 0")
    if config.quota.retry_max_delay_seconds < config.quota.retry_base_delay_seconds:
        raise ConfigError("quota.retry_max_delay_seconds must be >= retry_base_delay_seconds")
    if not 0 <= config.quota.retry_jitter <= 1:
        raise ConfigError("quota.retry_jitter must be between 0 and 1")
    if config.scheduler.check_interval_seconds <= 0:
        raise ConfigError("scheduler.check_interval_seconds must be > 0")
    if config.logging.level not in LOG_LEVELS:
        raise ConfigError(f"logging.level must be one of {', '.join(LOG_LEVELS)}")
    for entry in config.security.allowed_workspaces:
        path = Path(entry).expanduser()
        if not path.is_absolute():
            raise ConfigError(f"security.allowed_workspaces entries must be absolute: {entry!r}")


def resolve_home(explicit: str | Path | None, file_home: str | None) -> Path:
    """Pick the state directory: CLI flag > env var > config file > default."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(HOME_ENV_VAR)
    if env:
        return Path(env).expanduser().resolve()
    if file_home:
        return Path(file_home).expanduser().resolve()
    return default_home()


def resolve_config_path(explicit: str | Path | None, home: Path) -> Path | None:
    """Pick the config file: CLI flag > env var > <home>/orchestrator.toml if it exists."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(CONFIG_ENV_VAR)
    if env:
        return Path(env).expanduser().resolve()
    candidate = home / DEFAULT_CONFIG_NAME
    return candidate if candidate.is_file() else None


def load_config(
    config_path: str | Path | None = None,
    *,
    home: str | Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> OrchestratorConfig:
    """Load, merge, and validate the effective configuration.

    ``overrides`` may carry ``core`` field names to force values (used by tests
    and the CLI to point at a temporary home).
    """
    overrides = dict(overrides or {})
    # The home must be resolved before we can look for the config file, but the
    # file itself may declare a home. Read the file first from the explicit /
    # env location when there is one.
    if config_path is not None:
        path = Path(config_path).expanduser().resolve()
    else:
        env = os.environ.get(CONFIG_ENV_VAR)
        path = Path(env).expanduser().resolve() if env else None

    data: dict[str, Any] = {}
    if path is None:
        # No explicit file: the home comes from flags/env/defaults first.
        core_home = resolve_home(home, None)
        path = resolve_config_path(None, core_home)
    if path is not None:
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        with open(path, "rb") as handle:
            data = tomllib.load(handle)

    file_home = _section(data, "orchestrator").get("home")
    core_home = resolve_home(home, str(file_home) if file_home else None)

    core_section = _section(data, "orchestrator")
    _known_keys(core_section, CoreConfig)
    # ``home`` is not a CoreConfig field; it drives path resolution only.
    core_section = {k: v for k, v in core_section.items() if k != "home"}

    defaults = CoreConfig(home=core_home)
    core = replace(
        defaults,
        workers=int(_number(core_section, "workers", defaults.workers)),
        poll_interval_seconds=_number(core_section, "poll_interval_seconds", defaults.poll_interval_seconds),
        heartbeat_interval_seconds=_number(
            core_section, "heartbeat_interval_seconds", defaults.heartbeat_interval_seconds
        ),
        stale_run_seconds=_number(core_section, "stale_run_seconds", defaults.stale_run_seconds),
        shutdown_timeout_seconds=_number(
            core_section, "shutdown_timeout_seconds", defaults.shutdown_timeout_seconds
        ),
        event_retention=int(_number(core_section, "event_retention", defaults.event_retention)),
    )
    for key, value in overrides.items():
        if not hasattr(core, key):
            raise ConfigError(f"unknown override: {key}")
        if key == "home":
            value = Path(value).expanduser().resolve()
        core = replace(core, **{key: value})

    plugins_section = _section(data, "plugins")
    plugin_paths = tuple(str(p) for p in plugins_section.get("paths", []) or [])

    config = build_config(
        core,
        codex=_section(data, "codex"),
        dashboard=_section(data, "dashboard"),
        security=_section(data, "security"),
        quota=_section(data, "quota"),
        scheduler=_section(data, "scheduler"),
        logging=_section(data, "logging"),
        plugin_paths=plugin_paths,
    )
    validate(config)
    return config