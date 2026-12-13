"""Multi-agent coordination: registration, capacity, and liveness.

Agents are durable rows in SQLite. In-process workers register their slots on
start and heartbeat while busy; a multi-process deployment (``codex-orchestrator
worker`` per container) uses the same rows, so one process can see the fleet.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from .models import AgentRecord, AgentStatus
from .timeutil import to_iso, utcnow


@dataclass(frozen=True)
class AgentCapacity:
    agent: AgentRecord
    free_slots: int


class AgentCoordinator:
    """Thin, stateful layer over the agents table."""

    def __init__(self, store, logger_=None) -> None:
        self._store = store
        self._logger = logger_

    def register(
        self,
        *,
        name: str,
        roles: Sequence[str] | None = None,
        pid: int | None = None,
        capacity: int = 1,
        delegated_by: str | None = None,
    ) -> AgentRecord:
        agent = self._store.register_agent(
            name=name, roles=list(roles or []), pid=pid, capacity=capacity, delegated_by=delegated_by
        )
        self._log("registered agent %s (roles=%s)", agent.name, ",".join(agent.roles) or "-")
        return agent

    def bind(self, agent_id: str, task_id: str) -> AgentRecord:
        return self._store.agent_heartbeat(agent_id, current_task_id=task_id)

    def release(self, agent_id: str) -> AgentRecord:
        return self._store.agent_heartbeat(agent_id, current_task_id=None)

    def heartbeat(self, agent_id: str, task_id: str | None) -> AgentRecord:
        return self._store.agent_heartbeat(agent_id, current_task_id=task_id)

    def pause(self, agent_id: str) -> AgentRecord:
        return self._store.update_agent(agent_id, status=AgentStatus.PAUSED.value, current_task_id=None)

    def with_free_capacity(self, roles: Sequence[str] | None = None) -> list[AgentCapacity]:
        """Agents that can take another task, optionally filtered by role."""
        result: list[AgentCapacity] = []
        for agent in self._store.list_agents():
            if agent.status in (AgentStatus.PAUSED.value, AgentStatus.OFFLINE.value):
                continue
            if roles and not set(agent.roles) & set(roles) and "worker" not in agent.roles:
                continue
            busy = 1 if agent.current_task_id else 0
            free = max(agent.capacity - busy, 0)
            if free:
                result.append(AgentCapacity(agent=agent, free_slots=free))
        return result

    def mark_stale_offline(self, stale_after_seconds: float) -> list[str]:
        """Move agents whose heartbeat is older than the threshold offline."""
        cutoff = to_iso(utcnow() - timedelta(seconds=stale_after_seconds))
        offline: list[str] = []
        for agent in self._store.list_agents():
            if agent.status == AgentStatus.OFFLINE.value:
                continue
            if agent.last_heartbeat and agent.last_heartbeat < cutoff:
                self._store.update_agent(agent.id, status=AgentStatus.OFFLINE.value, current_task_id=None)
                offline.append(agent.id)
        return offline

    def fleet(self) -> dict[str, int]:
        agents = self._store.list_agents()
        counts: dict[str, int] = {}
        for agent in agents:
            counts[agent.status] = counts.get(agent.status, 0) + 1
        return counts

    def _log(self, message: str, *args: object) -> None:
        if self._logger is not None:
            self._logger.info(message, *args)