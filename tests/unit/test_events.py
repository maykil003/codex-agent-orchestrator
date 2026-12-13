"""Event bus: durable fan-out with subscriber isolation."""

from __future__ import annotations

from codex_orchestrator.events import EventBus


def test_events_are_persisted_with_ids(store) -> None:
    bus = EventBus(store)
    first = bus.publish("goal.created", "goal", entity_id="goal_1", payload={"title": "x"})
    second = bus.info("task.succeeded", "task", entity_id="task_1")
    assert first.id is not None and second.id is not None
    assert second.id > first.id
    assert store.list_events()[0].payload == {"title": "x"}


def test_subscribers_are_isolated_from_each_other(store) -> None:
    bus = EventBus(store)
    seen: list[str] = []

    def broken(event) -> None:
        raise RuntimeError("boom")

    def working(event) -> None:
        seen.append(event.type)

    bus.subscribe(broken)
    bus.subscribe(working)
    bus.publish("task.started", "task", entity_id="task_1")
    assert seen == ["task.started"]
    bus.unsubscribe(working)
    bus.publish("task.succeeded", "task", entity_id="task_1")
    assert seen == ["task.started"]


def test_publish_without_sink_still_fans_out() -> None:
    bus = EventBus(None)
    seen: list[str] = []
    bus.subscribe(lambda event: seen.append(event.type))
    event = bus.warning("quota.blocked", "quota")
    assert seen == ["quota.blocked"]
    assert event.level == "warning"
    assert event.id is None