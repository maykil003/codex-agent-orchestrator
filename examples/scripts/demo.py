"""Runnable offline demo: a real orchestrator lifecycle without Codex.

Every task uses the bundled ``mock`` executor, so this runs anywhere:
no network, no credentials, no Codex install. It exercises the same machinery
the Codex path uses — claiming, dependencies, retries with backoff,
checkpoints, control commands, recovery, and the event log.

Run it:

    python examples/scripts/demo.py

Or with the CLI (see examples/goals/ for the equivalent goal files).
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

# Allow running from a source checkout without installing.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from codex_orchestrator.config import load_config  # noqa: E402
from codex_orchestrator.events import EventBus  # noqa: E402
from codex_orchestrator.goals import (  # noqa: E402
    GoalSpec,
    SubgoalSpec,
    TaskSpec,
    create_goal_from_spec,
)
from codex_orchestrator.models import AgentRecord  # noqa: E402
from codex_orchestrator.orchestrator import Orchestrator  # noqa: E402

ALL_ROLES = ("worker", "researcher", "reviewer")


def build_spec() -> GoalSpec:
    return GoalSpec(
        title="Ship the usage report",
        description="A three-phase goal with a deliberately flaky task.",
        subgoals=(
            SubgoalSpec(
                title="Research",
                tasks=(
                    TaskSpec(
                        title="Map the reporting module",
                        prompt="map it",
                        agent_role="researcher",
                        executor="mock",
                        metadata={"mock": {"delay": 0.1, "output": "12 public functions"}},
                    ),
                ),
            ),
            SubgoalSpec(
                title="Implement",
                depends_on=("Research",),
                tasks=(
                    TaskSpec(
                        title="Write the endpoint",
                        prompt="write it",
                        executor="mock",
                        metadata={
                            "mock": {
                                "delay": 0.1,
                                "fail_times": 2,
                                "fail_message": "transient upstream error",
                                "output": "endpoint added; 128 tests pass",
                            }
                        },
                    ),
                ),
            ),
            SubgoalSpec(
                title="Verify",
                depends_on=("Implement",),
                tasks=(
                    TaskSpec(
                        title="Run the suite",
                        prompt="verify",
                        agent_role="reviewer",
                        executor="mock",
                        metadata={"mock": {"delay": 0.1, "output": "128 passed, 0 failed"}},
                    ),
                ),
            ),
        ),
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cao-demo-") as tmp:
        config = load_config(
            overrides={
                "home": str(Path(tmp) / "state"),
                "workers": 3,
                "poll_interval_seconds": 0.02,
                "heartbeat_interval_seconds": 0.5,
                "stale_run_seconds": 30.0,
            }
        )
        orch = Orchestrator(config)
        print(f"state directory: {config.core.home}")

        spec = build_spec()
        goal = create_goal_from_spec(orch.store, spec)
        orch.events.publish("goal.created", "goal", entity_id=goal.id, payload={"title": goal.title})

        print(f"goal {goal.id}: {goal.title}")
        for task in orch.store.list_tasks(goal_id=goal.id):
            print(f"  task {task.title} ({task.status}, role {task.agent_role})")

        print("\nstarting 3 workers (roles: worker, researcher, reviewer)...")
        started = time.monotonic()
        orch.start(workers=3, roles=ALL_ROLES)
        deadline = started + 60
        try:
            while time.monotonic() < deadline:
                status = orch.store.get_goal(goal.id).status
                if status != "active":
                    break
                time.sleep(0.05)
        finally:
            orch.stop()

        goal = orch.store.get_goal(goal.id)
        print(f"\ngoal {goal.status} in {time.monotonic() - started:.1f}s")
        for task in orch.store.list_tasks(goal_id=goal.id):
            print(f"  {task.status:<10} {task.title} (attempts: {task.attempts})")
            if task.result.get("output"):
                print(f"      output: {task.result['output']}")

        runs = [run for task in orch.store.list_tasks(goal_id=goal.id) for run in orch.store.list_runs(task_id=task.id)]
        print(f"\nruns: {len(runs)} (retries included)")
        for run in runs:
            print(f"  attempt {run.attempt}: {run.status}")

        snapshot = orch.status()
        agents = orch.store.list_agents()
        print(f"\nagents: {len(agents)} registered: " + ", ".join(f"{a.name}({a.status})" for a in agents))
        health = orch.health()
        print("health: " + ", ".join(f"{check.name}={check.status.value}" for check in health))
        orch.close()
        return 0 if goal.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())