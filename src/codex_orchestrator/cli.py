"""The ``codex-orchestrator`` command line.

Every subcommand is a thin adapter: argument parsing, then one orchestrator
call, then a human- or machine-readable rendering (``--json`` everywhere it
matters). Long-running commands (``run``, ``worker``, ``dashboard``) block;
everything else is a single shot against durable state, so the CLI is safe to
script from cron, CI, or a terminal multiplexer.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .__about__ import __version__
from .defaults import DEFAULT_CONFIG_TOML
from .errors import OrchestratorError
from .logging_setup import configure_logging


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    elif isinstance(payload, str):
        print(payload)


def _goal_line(goal) -> str:
    paused = " (paused)" if goal.paused else ""
    return f"{goal.id}  {goal.status:<9} {goal.title}{paused}"


def _task_line(task) -> str:
    paused = " paused" if task.paused else ""
    retry = f" {task.attempts}/{task.max_attempts}" if task.attempts else ""
    error = f"  error: {task.last_error}" if task.last_error else ""
    return f"{task.id}  {task.status:<9}{retry:<8} {task.title}{paused}{error}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-orchestrator",
        description="Goal-driven orchestration for OpenAI Codex agents.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--home", help="state directory (default: ./.codex-orchestrator or $CODEX_ORCHESTRATOR_HOME)")
    parser.add_argument("--config", help="path to orchestrator.toml (or $CODEX_ORCHESTRATOR_CONFIG)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # --- init
    init = subparsers.add_parser("init", help="create the state directory and a default config")
    init.add_argument("--force", action="store_true", help="overwrite an existing orchestrator.toml")
    init.add_argument("--path", help="directory to initialize (default: the configured home)")

    # --- goals
    goal = subparsers.add_parser("goal", help="manage goals")
    goal_sub = goal.add_subparsers(dest="goal_command", required=True)
    goal_add = goal_sub.add_parser("add", help="add a goal")
    goal_add.add_argument("file", nargs="?", help="TOML goal file")
    goal_add.add_argument("--title", help="goal title (without a file)")
    goal_add.add_argument("--prompt", help="single-task prompt (with --title)")
    goal_add.add_argument("--description", default="")
    goal_add.add_argument("--priority", type=int, default=0)
    goal_add.add_argument("--plan", action="store_true", help="attach the research/implement/verify skeleton")
    goal_add.add_argument("--with-codex", action="store_true", help="ask Codex to expand the goal (needs auth)")
    goal_list = goal_sub.add_parser("list", help="list goals")
    goal_list.add_argument("--status", help="filter: active|completed|failed|cancelled")
    goal_show = goal_sub.add_parser("show", help="show one goal with its subgoals and tasks")
    goal_show.add_argument("id")
    goal_delete = goal_sub.add_parser("delete", help="delete a goal and its tasks")
    goal_delete.add_argument("id")

    # --- plan
    plan = subparsers.add_parser("plan", help="expand a goal description into a task plan")
    plan.add_argument("--title", required=True)
    plan.add_argument("--description", default="")
    plan.add_argument("--with-codex", action="store_true", help="let Codex write the plan (needs auth)")
    plan.add_argument("--create", action="store_true", help="create the planned goal in the store")

    # --- tasks
    task = subparsers.add_parser("task", help="manage tasks")
    task_sub = task.add_subparsers(dest="task_command", required=True)
    task_add = task_sub.add_parser("add", help="add a task to a goal")
    task_add.add_argument("goal_id")
    task_add.add_argument("--title", required=True)
    task_add.add_argument("--prompt", required=True)
    task_add.add_argument("--depends-on", nargs="*", default=[], help="task ids")
    task_add.add_argument("--executor", default=None, help="codex|mock|<plugin>")
    task_add.add_argument("--role", default="worker")
    task_add.add_argument("--priority", type=int, default=0)
    task_list = task_sub.add_parser("list", help="list tasks")
    task_list.add_argument("--goal", dest="goal_id")
    task_list.add_argument("--status")
    task_show = task_sub.add_parser("show", help="show one task with its runs")
    task_show.add_argument("id")

    # --- run / worker

    run = subparsers.add_parser("run", help="reconcile state and process the queue until interrupted")
    run.add_argument("--workers", type=int, help="override orchestrator.workers")
    run.add_argument("--roles", nargs="*", default=["worker"], help="task roles these workers serve")
    run.add_argument("--no-dashboard", action="store_true")
    run.add_argument("--once", action="store_true", help="drain the ready queue once, then exit")
    run.add_argument("--timeout", type=float, default=3600.0, help="with --once: stop after N seconds")

    worker = subparsers.add_parser("worker", help="run a single worker slot (multi-process deployments)")
    worker.add_argument("--name", help="agent name (default: <host>-wN)")
    worker.add_argument("--roles", nargs="*", default=["worker"], help="task roles this slot serves")

    # --- control
    for name, help_text in (
        ("pause", "pause a goal, subgoal, or task (running work finishes, nothing new starts)"),
        ("resume", "resume a paused goal, subgoal, or task"),
        ("cancel", "cancel a goal, subgoal, or task tree"),
    ):
        control = subparsers.add_parser(name, help=help_text)
        control.add_argument("kind", choices=["goal", "subgoal", "task"])
        control.add_argument("id")
        control.add_argument("--keep-running", action="store_true", help="cancel: leave running runs alone")
    retry = subparsers.add_parser("retry", help="requeue a failed or cancelled task")
    retry.add_argument("task_id")
    status = subparsers.add_parser("status", help="snapshot of goals, tasks, runs, quota, and health")
    status.add_argument("--events", type=int, default=15)
    subparsers.add_parser("events", help="tail the durable event log")
    events = subparsers.add_parser("events-tail", help="follow the event log live")
    events.add_argument("--interval", type=float, default=1.0)

    # --- schedules
    cron = subparsers.add_parser("cron", help="scheduled goals")
    cron_sub = cron.add_subparsers(dest="cron_command", required=True)
    cron_add = cron_sub.add_parser("add", help="add a schedule")
    cron_add.add_argument("name")
    cron_add.add_argument("cron", help='5-field cron, e.g. "0 9 * * 1"')
    cron_add.add_argument("prompt")
    cron_add.add_argument("--template", help="TOML goal-template file")
    cron_sub.add_parser("list")
    cron_rm = cron_sub.add_parser("remove")
    cron_rm.add_argument("name")
    cron_next = cron_sub.add_parser("next", help="preview the next run times of a cron expression")
    cron_next.add_argument("cron")
    cron_next.add_argument("--count", type=int, default=5)

    # --- dashboard
    dash = subparsers.add_parser("dashboard", help="serve the live web dashboard")
    dash.add_argument("--host")
    dash.add_argument("--port", type=int)

    # --- doctor
    doctor = subparsers.add_parser("doctor", help="diagnose install, database, and Codex integration")
    doctor.add_argument("--probe-app-server", action="store_true", help="hand-shake with the Codex app server")
    return parser


def _open(args):
    from .orchestrator import open_orchestrator

    orchestrator = open_orchestrator(args.config, home=args.home)
    log_level = "DEBUG" if args.verbose else orchestrator.config.logging.level
    configure_logging(orchestrator.config)
    orchestrator.log.setLevel(log_level)
    return orchestrator


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except OrchestratorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


def _dispatch(args) -> int:
    command = args.command

    if command == "init":
        return _cmd_init(args)

    if command == "goal":
        return _cmd_goal(args)
    if command == "plan":
        return _cmd_plan(args)
    if command == "task":
        return _cmd_task(args)
    if command in ("run", "worker"):
        return _cmd_run(args)
    if command in ("pause", "resume", "cancel"):
        return _cmd_control(args)
    if command == "retry":
        return _cmd_retry(args)
    if command == "status":
        return _cmd_status(args)
    if command in ("events", "events-tail"):
        return _cmd_events(args)
    if command == "cron":
        return _cmd_cron(args)
    if command == "dashboard":
        return _cmd_dashboard(args)
    if command == "doctor":
        return _cmd_doctor(args)
    parser = build_parser()
    parser.error(f"unknown command {command}")
    return 2


# --------------------------------------------------------------------- commands


def _cmd_init(args) -> int:
    from .config import resolve_home

    home = Path(resolve_home(args.home, None)) if args.home else None
    from .orchestrator import open_orchestrator

    orchestrator = open_orchestrator(args.config, home=home)
    target = Path(args.path) if args.path else orchestrator.config.core.home
    target.mkdir(parents=True, exist_ok=True)
    config_file = target / "orchestrator.toml"
    if config_file.exists() and not args.force:
        print(f"exists: {config_file} (use --force to overwrite)")
    else:
        config_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        print(f"wrote: {config_file}")
    home_dir = orchestrator.config.ensure_home()
    print(f"state:  {home_dir}")
    print(f"db:     {orchestrator.config.core.db_path}")
    print()
    print("next: add a goal file, or `codex-orchestrator goal add --title ... --prompt ...`, then `run`")
    return 0


def _cmd_goal(args) -> int:
    orchestrator = _open(args)
    try:
        sub = args.goal_command
        if sub == "add":
            if args.file:
                goal = orchestrator.add_goal_file(args.file)
            elif args.title:
                if args.with_codex:
                    return _plan_with_codex(orchestrator, args)
                goal = orchestrator.add_goal(
                    title=args.title,
                    prompt=args.prompt or "",
                    description=args.description,
                    priority=args.priority,
                )
                if not args.prompt and not args.plan:
                    pass  # add_goal already chose the skeleton when no prompt was given
            else:
                print("error: provide a goal file or --title", file=sys.stderr)
                return 2
            _emit({"goal_id": goal.id, "title": goal.title}, args.json)
            if not args.json:
                print(_goal_line(goal))
            return 0
        if sub == "list":
            goals = orchestrator.store.list_goals(status=args.status)
            if args.json:
                _emit([{"id": g.id, "title": g.title, "status": g.status, "paused": g.paused} for g in goals], True)
            else:
                for goal in goals:
                    print(_goal_line(goal))
                if not goals:
                    print("no goals yet")
            return 0
        if sub == "show":
            goal = orchestrator.store.get_goal(args.id)
            subgoals = orchestrator.store.list_subgoals(goal.id)
            tasks = orchestrator.store.list_tasks(goal_id=goal.id, limit=1000)
            if args.json:
                _emit(
                    {
                        "goal": {"id": goal.id, "title": goal.title, "description": goal.description, "status": goal.status},
                        "subgoals": [
                            {"id": s.id, "title": s.title, "status": s.status, "depends_on": s.depends_on}
                            for s in subgoals
                        ],
                        "tasks": [{"id": t.id, "title": t.title, "status": t.status, "depends_on": t.depends_on} for t in tasks],
                    },
                    True,
                )
            else:
                print(_goal_line(goal))
                for subgoal in subgoals:
                    print(f"  [subgoal] {subgoal.id} {subgoal.status} {subgoal.title}")
                for task in tasks:
                    print(f"  {_task_line(task)}")
            return 0
        if sub == "delete":
            orchestrator.store.delete_goal(args.id)
            print(f"deleted goal {args.id}")
            return 0
    finally:
        orchestrator.close()
    return 2


def _plan_with_codex(orchestrator, args) -> int:
    from .codex.client import CodexClient, CodexRunRequest
    from .planner import codex_plan_prompt, parse_codex_plan

    client = CodexClient(orchestrator.config.codex, orchestrator.log)
    result = client.run(CodexRunRequest(prompt=codex_plan_prompt(args.title, args.description), sandbox="read-only"))
    draft = parse_codex_plan(args.title, result.final_response)
    if draft.spec is None:
        print(f"codex plan could not be parsed: {draft.error}", file=sys.stderr)
        print(draft.raw_text)
        return 3
    if args.json:
        _emit({"plan": "parsed", "subgoals": [s.title for s in draft.spec.subgoals]}, True)
    else:
        print(f"plan for {draft.spec.title!r}: {len(draft.spec.subgoals)} subgoals")
        for subgoal in draft.spec.subgoals:
            print(f"  {subgoal.title}: {len(subgoal.tasks)} task(s)")
    if getattr(args, "create", False):
        from .goals import create_goal_from_spec

        goal = create_goal_from_spec(orchestrator.store, draft.spec)
        print(f"created goal {goal.id}")
    return 0


def _cmd_plan(args) -> int:
    from .planner import codex_plan_prompt, parse_codex_plan, skeleton_plan

    orchestrator = _open(args)
    try:
        if args.with_codex:
            from .codex.client import CodexClient, CodexRunRequest

            client = CodexClient(orchestrator.config.codex, orchestrator.log)
            result = client.run(
                CodexRunRequest(prompt=codex_plan_prompt(args.title, args.description), sandbox="read-only")
            )
            draft = parse_codex_plan(args.title, result.final_response)
            if draft.spec is None:
                print(f"error: {draft.error}", file=sys.stderr)
                print(draft.raw_text)
                return 3
            spec = draft.spec
        else:
            spec = skeleton_plan(args.title, args.description)
        if args.create:
            from .goals import create_goal_from_spec

            goal = create_goal_from_spec(orchestrator.store, spec)
            _emit({"goal_id": goal.id, "title": goal.title, "subgoals": [s.title for s in spec.subgoals]}, args.json)
            return 0
        if args.json:
            _emit(
                {
                    "title": spec.title,
                    "subgoals": [
                        {"title": s.title, "tasks": [t.title for t in s.tasks]} for s in spec.subgoals
                    ],
                    "tasks": [t.title for t in spec.tasks],
                },
                True,
            )
        else:
            print(f"plan for {spec.title!r}")
            for subgoal in spec.subgoals:
                print(f"  {subgoal.title}")
                for task in subgoal.tasks:
                    print(f"    - {task.title}")
            for task in spec.tasks:
                print(f"  (goal-level) {task.title}")
        return 0
    finally:
        orchestrator.close()


def _cmd_task(args) -> int:
    orchestrator = _open(args)
    try:
        if args.task_command == "add":
            task = orchestrator.store.create_task(
                goal_id=args.goal_id,
                title=args.title,
                prompt=args.prompt,
                depends_on=list(args.depends_on),
                priority=args.priority,
                executor=args.executor or orchestrator.config.codex.executor,
                agent_role=args.role,
            )
            _emit({"task_id": task.id, "title": task.title}, args.json)
            if not args.json:
                print(_task_line(task))
            return 0
        if args.task_command == "list":
            tasks = orchestrator.store.list_tasks(
                goal_id=args.goal_id, status=args.status, limit=500
            )
            if args.json:
                _emit([{"id": t.id, "title": t.title, "status": t.status, "attempts": t.attempts} for t in tasks], True)
            else:
                for task in tasks:
                    print(_task_line(task))
                if not tasks:
                    print("no tasks")
            return 0
        if args.task_command == "show":
            task = orchestrator.store.get_task(args.id)
            runs = orchestrator.store.list_runs(task_id=task.id)
            if args.json:
                _emit(
                    {
                        "task": {"id": task.id, "title": task.title, "status": task.status, "prompt": task.prompt},
                        "runs": [
                            {"id": r.id, "attempt": r.attempt, "status": r.status, "error": r.error} for r in runs
                        ],
                    },
                    True,
                )
            else:
                print(_task_line(task))
                print(f"  prompt: {task.prompt}")
                for run in runs:
                    print(f"  run {run.id} attempt={run.attempt} status={run.status} error={run.error or '-'}")
            return 0
    finally:
        orchestrator.close()
    return 2


def _cmd_run(args) -> int:
    orchestrator = _open(args)
    if args.command == "worker":
        orchestrator.start(workers=1)
    else:
        workers = args.workers
        dashboard = not args.no_dashboard
        if args.once:
            orchestrator.reconcile()
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                decision = orchestrator.quota.can_start()
                claimed = None
                if decision.allowed:
                    claimed = orchestrator.store.claim_next_task(
                        worker="once",
                        agent_id=None,
                        roles=list(args.roles),
                        max_active_runs=orchestrator.config.quota.max_concurrent_tasks,
                    )
                if claimed is None:
                    stats = orchestrator.store.stats()
                    if not stats["tasks_pending"] and not stats["tasks_running"]:
                        break
                    time.sleep(orchestrator.config.core.poll_interval_seconds)
                    continue
                orchestrator.pool._execute(_slot_for(orchestrator), None, claimed)
            stats = orchestrator.store.stats()
            print(
                f"drained: {stats['tasks_succeeded']} succeeded, {stats['tasks_failed']} failed, "
                f"{stats['tasks_pending']} pending"
            )
            return 0
        orchestrator.run_forever(workers=workers, dashboard=dashboard, roles=tuple(args.roles))
    return 0


def _slot_for(orchestrator):
    from .runner import WorkerSlot

    return WorkerSlot(name="cli-once", roles=("worker",))


def _cmd_control(args) -> int:
    orchestrator = _open(args)
    try:
        kind, target = args.kind, args.id
        if args.command == "pause":
            result = orchestrator.pause(kind, target)
        elif args.command == "resume":
            result = orchestrator.resume(kind, target)
        else:
            result = orchestrator.cancel(kind, target, cancel_running=not args.keep_running)
        _emit(result, args.json)
        if not args.json:
            print(json.dumps(result, indent=2, default=str))
        return 0
    finally:
        orchestrator.close()


def _cmd_retry(args) -> int:
    orchestrator = _open(args)
    try:
        result = orchestrator.retry(args.task_id)
        _emit(result, args.json)
        if not args.json:
            print(json.dumps(result, indent=2, default=str))
        return 0
    finally:
        orchestrator.close()


def _cmd_status(args) -> int:
    orchestrator = _open(args)
    try:
        snapshot = orchestrator.status(limit=args.events)
        snapshot["health"] = [
            {"name": c.name, "status": c.status.value, "detail": c.detail} for c in orchestrator.health()
        ]
        _emit(snapshot, args.json)
        if not args.json:
            stats = snapshot["stats"]
            print("tasks      " + "  ".join(f"{key}={value}" for key, value in sorted(stats.items())))
            print(f"running    {len(snapshot['running'])}")
            for run in snapshot["running"]:
                print(f"  {run['task_id']} attempt {run['attempt']} on {run['worker']}")
            print(f"ready      {len(snapshot['ready'])}")
            for task in snapshot["ready"]:
                print(f"  {task['id']} {task['title']}")
            print(f"agents     {len(snapshot['agents'])}")
            print(f"quota      {snapshot['quota']}")
            print(f"events     {len(snapshot['events'])}")
        return 0
    finally:
        orchestrator.close()


def _cmd_events(args) -> int:
    orchestrator = _open(args)
    try:
        last_id = 0
        while True:
            events = orchestrator.store.list_events(since_id=last_id, limit=100)
            for event in events:
                last_id = max(last_id, event.id)
                if args.json:
                    print(json.dumps({"id": event.id, "ts": event.ts, "type": event.type, "entity": event.entity,
                                      "entity_id": event.entity_id, "level": event.level}, ensure_ascii=False))
                else:
                    print(f"{event.id:>6}  {event.ts[11:19]}  {event.level:<7} {event.type:<22} {event.entity_id or ''}")
            if args.command == "events":
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    finally:
        orchestrator.close()


def _cmd_cron(args) -> int:
    orchestrator = _open(args)
    try:
        if args.cron_command == "add":
            template = {}
            if args.template:
                import tomllib

                with open(args.template, "rb") as handle:
                    template = tomllib.load(handle)
            schedule = orchestrator.create_schedule(
                name=args.name, cron=args.cron, prompt=args.prompt, template=template
            )
            _emit({"schedule_id": schedule.id, "name": schedule.name, "next_run_at": schedule.next_run_at}, args.json)
            if not args.json:
                print(f"schedule {schedule.id} next run {schedule.next_run_at}")
            return 0
        if args.cron_command == "list":
            schedules = orchestrator.store.list_schedules()
            if args.json:
                _emit(
                    [
                        {"id": s.id, "name": s.name, "cron": s.cron, "enabled": s.enabled,
                         "last_run_at": s.last_run_at, "next_run_at": s.next_run_at}
                        for s in schedules
                    ],
                    True,
                )
            else:
                for schedule in schedules:
                    state = "on " if schedule.enabled else "off"
                    print(f"{schedule.id}  {state} {schedule.cron:<12} next={schedule.next_run_at} {schedule.name}")
                if not schedules:
                    print("no schedules")
            return 0
        if args.cron_command == "remove":
            orchestrator.store.delete_schedule(orchestrator.store.get_schedule_by_name(args.name).id)
            print(f"removed schedule {args.name}")
            return 0
        if args.cron_command == "next":
            upcoming = orchestrator.scheduler.preview(args.cron, args.count)
            _emit({"cron": args.cron, "next": upcoming}, args.json)
            if not args.json:
                for stamp in upcoming:
                    print(stamp)
            return 0
    finally:
        orchestrator.close()
    return 2


def _cmd_dashboard(args) -> int:
    from .dashboard import serve

    orchestrator = _open(args)
    server = serve(orchestrator, host=args.host, port=args.port)
    print(f"dashboard on {server.url} (Ctrl-C to stop)")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.shutdown()
    finally:
        orchestrator.close()
    return 0


def _cmd_doctor(args) -> int:
    orchestrator = _open(args)
    try:
        outcomes = orchestrator.health()
        rows = []
        for outcome in outcomes:
            rows.append({"check": outcome.name, "status": outcome.status.value, "detail": outcome.detail})
        payload: dict[str, Any] = {"checks": rows}
        if args.probe_app_server:
            payload["app_server"] = orchestrator.app_server_probe()
        auth = orchestrator.auth_status()
        payload["auth"] = {"mode": auth.mode.value, "authenticated": auth.authenticated, "detail": auth.detail}
        payload["executors"] = orchestrator.executors.names()
        _emit(payload, args.json)
        if not args.json:
            for outcome in outcomes:
                marker = {"ok": "OK  ", "warning": "WARN", "error": "FAIL"}[outcome.status.value]
                print(f"[{marker}] {outcome.name:<14} {outcome.detail}")
            print(f"[INFO] auth             {auth.mode.value}: {auth.detail}")
            print(f"[INFO] executors        {', '.join(orchestrator.executors.names())}")
            if args.probe_app_server:
                probe = payload["app_server"]
                if probe["ok"]:
                    print(f"[ OK ] app-server       {probe['info']['user_agent']} (codex home {probe['info']['codex_home']})")
                else:
                    print(f"[WARN] app-server       {probe['error']}")
            if not auth.authenticated:
                from .codex.auth import login_instructions

                print()
                print(login_instructions())
        healthy = all(outcome.status.value != "error" for outcome in outcomes)
        return 0 if healthy else 1
    finally:
        orchestrator.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())