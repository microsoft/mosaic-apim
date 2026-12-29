"""A run that's saved again after its notification was recorded never stops the ones after it.

Recovery saves an interrupted run again, with the same status and another time. One pass turns the
runs of a whole tenant into notifications, so a run it couldn't get past used to hold up everything
behind it. Every gateway, service and person is fictional.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mosaic_api.domain import (
    Entitlement,
    EntitlementResource,
    EntitlementResourceKind,
    EntitlementRuntime,
    EntitlementSubject,
    EntitlementSubjectKind,
    GatewaySyncRun,
    McpEndpointSyncRun,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelEndpointSyncRun,
    PublishedResourceKind,
    PublishRun,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError
from mosaic_api.notifications import NotificationEvent, NotificationEventType
from mosaic_api.repositories.base import GatewayRepository
from mosaic_api.repositories.memory_notifications import InMemoryNotificationRepository
from mosaic_api.repositories.notifications import NotificationPersistence
from mosaic_api.services.notification_sources import (
    InMemoryNotificationRunSource,
    NotificationSourceService,
    OperationRun,
)
from mosaic_api.services.operational_notification_events import publish_run_event
from mosaic_api.services.scheduled_features import ScheduledFeatureWorker
from structlog.testing import capture_logs
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import _interrupt
from test_notification_repository import store
from test_pool_governed import GovernedEstate, governed
from test_self_hosted_fence import Local, LocalMcp, LocalModel, dies
from test_self_hosted_gone import Clock, clock, edge, mcp

__all__ = ["clock", "edge", "governed", "mcp", "store"]
NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
LATER = NOW + timedelta(minutes=5)
SOURCES = "notificationSources"


class Interrupted:
    """A run that was interrupted, and still holds the lock on what it was changing."""

    def __init__(self, local: Local | None = None, pools: GovernedEstate | None = None) -> None:
        self.local, self.pools = local, pools
        self.service: Any = local.service if local else pools and pools.service
        self.actor: Any = local.actor if local else POOL_ACTOR
        self.runs: dict[str, PublishRun] = self.service._repository.publish_runs

    async def start(self, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> str:
        if self.pools is not None:
            pool = await self.pools.governed_pool()
            await self.pools.publish(pool.id)
            run = await _interrupt(self.pools, await self.pools.pool(pool.id))
            await self.service._interrupted(pool, run, "The process was stopped.")
            self.target = pool.id
            return run.id
        assert self.local is not None
        await self.local.publish()
        clock.advance(minutes=1)
        run_id = await self.local.start(monkeypatch, asyncio.CancelledError())
        await self.local.finish(run_id)
        self.target = self.local.publication_id
        return run_id

    async def recover(self, clock: Clock, run_id: str) -> PublishRun:
        if self.local is not None:
            await self.local.record(await self.local.measure())
            clock.advance(minutes=1)
        return await self.release(self.target, run_id)

    async def release(self, target: str, run_id: str) -> PublishRun:
        run: PublishRun = await self.service.recover_interrupted(
            self.actor, target, run_id=run_id, confirm_quiesced=True
        )
        return run


@pytest.fixture(params=["model", "mcp", "pool"])
def interrupted(request: pytest.FixtureRequest, clock: Clock) -> Interrupted:
    if request.param == "pool":
        return Interrupted(pools=request.getfixturevalue("governed"))
    if request.param == "model":
        return Interrupted(LocalModel(request.getfixturevalue("edge")))
    return Interrupted(LocalMcp(request.getfixturevalue("mcp")))


def last_saved(run: OperationRun) -> datetime:
    return run.completed_at or run.updated_at


@pytest.mark.parametrize("attempt", ["worked", "failed", "died", "stillGoing"])
async def test_recovering_a_run_never_stops_later_notifications(
    interrupted: Interrupted, clock: Clock, monkeypatch: pytest.MonkeyPatch, attempt: str
) -> None:
    run_id = await interrupted.start(clock, monkeypatch)
    before = interrupted.runs[run_id]
    assert before.status == PublishRunStatus.INTERRUPTED
    syncs: dict[str, GatewaySyncRun] = {}
    repository = InMemoryNotificationRepository()
    source = NotificationSourceService(
        repository,
        InMemoryNotificationRunSource(interrupted.runs, syncs),
        tenant_id=before.tenant_id,
    )
    await source.reconcile()
    notified = dict(repository.events)
    assert [event.source_id for event in notified.values()].count(run_id) == 1
    clock.advance(minutes=1)

    establish_deny = interrupted.service._establish_deny

    async def not_confirmed(*_args: object, **_kwargs: object) -> tuple[bool, list[str]]:
        return False, ["The refusal couldn't be confirmed."]

    async def with_a_pass_in_between(*args: Any, **kwargs: Any) -> tuple[bool, list[str]]:
        await args[3](PublishedResourceKind.API_POLICY, "policy", False, "policy")
        await source.reconcile()
        result: tuple[bool, list[str]] = await establish_deny(*args, **kwargs)
        return result

    with monkeypatch.context() as patched:
        if attempt == "died":
            patched.setattr(interrupted.service, "_record_state", dies)
            with pytest.raises(asyncio.CancelledError):
                await interrupted.recover(clock, run_id)
        else:
            if attempt != "worked":
                patched.setattr(
                    interrupted.service, "_establish_deny",
                    not_confirmed if attempt == "failed" else with_a_pass_in_between,
                )
            await interrupted.recover(clock, run_id)
    after = interrupted.runs[run_id]
    assert after.status == PublishRunStatus.INTERRUPTED
    # A pool's progress is saved without a time, so a recovery that died left the earlier one.
    if not (interrupted.pools and attempt == "died"):
        assert last_saved(after) > last_saved(before)

    syncs["sync"] = GatewaySyncRun(
        id="sync", tenant_id=before.tenant_id, gateway_id="gateway", status="failed"
    )
    await source.reconcile()
    added = {key: event for key, event in repository.events.items() if key not in notified}
    assert [event.source_id for event in added.values()] == ["sync"]
    assert {key: repository.events[key] for key in notified} == notified


async def test_a_released_change_lock_without_a_publication_is_notified(
    interrupted: Interrupted,
) -> None:
    """Its publication is gone, so the record of it names no gateway."""

    tenant = interrupted.actor.tenant_id
    await interrupted.service._repository.acquire_publication_lock(tenant, "gone", "mutation_1")
    run = await interrupted.release("gone", "mutation_1")
    assert run.gateway_id == ""
    repository = InMemoryNotificationRepository()
    await NotificationSourceService(
        repository, InMemoryNotificationRunSource(interrupted.runs), tenant_id=tenant
    ).reconcile()
    [event] = repository.events.values()
    assert event.source_id == "mutation_1" and event.subject.gateway_id is None


# -- both stores ---------------------------------------------------------------------------------


Store = tuple[NotificationPersistence, Any]
SUBJECT = EntitlementSubject(kind=EntitlementSubjectKind.USER, id="person")
GRANT = Entitlement(
    id="grant",
    tenant_id="tenant",
    subject=SUBJECT,
    resource=EntitlementResource(kind=EntitlementResourceKind.MODEL_API, id="model"),
    runtime=EntitlementRuntime.model_validate(
        {"publicationId": "publication", "status": "unknown"}
    ),
)


def failed_run(kind: str, identifier: str, *, started: datetime = NOW) -> OperationRun:
    common: dict[str, Any] = {
        "id": identifier, "tenant_id": "tenant", "started_at": started, "updated_at": started,
    }
    if kind == "publish":
        return PublishRun(
            **common, publication_id="publication", gateway_id="gateway", plan_id="plan",
            plan_digest="digest", status=PublishRunStatus.INTERRUPTED,
            access_snapshot=ModelAccessSnapshot(
                version=1, settings=ModelAccessSettings(),
                grants=[ModelAccessGrant(
                    entitlement_id="grant", subject=SUBJECT, object_id="person-object",
                    display_name="Person", subscription_name="subscription", enabled=True,
                    intent_digest="intent",
                )],
            ),
        )
    if kind == "gateway":
        return GatewaySyncRun(**common, gateway_id="gateway", status="failed")
    model = ModelEndpointSyncRun if kind == "modelEndpoint" else McpEndpointSyncRun
    return model(**common, endpoint_id="endpoint", status="failed")


def passes(repository: NotificationPersistence, runs: dict[str, Any]) -> NotificationSourceService:
    return NotificationSourceService(
        repository, InMemoryNotificationRunSource(runs), tenant_id="tenant",
        resolve_grant=AsyncMock(return_value=GRANT), clock=lambda: LATER,
    )


async def recorded(repository: NotificationPersistence) -> list[NotificationEvent]:
    """Everything waiting to be sent."""

    claims = await repository.claim_events(
        "tenant", "test", now=LATER, lease_seconds=60, limit=100
    )
    return sorted((claim.event for claim in claims), key=lambda event: event.id)


@pytest.mark.parametrize("kind", ["publish", "gateway", "modelEndpoint", "mcpEndpoint"])
async def test_a_run_saved_again_is_notified_once(store: Store, kind: str) -> None:
    repository, _ = store
    runs = {"run": failed_run(kind, "run")}
    await passes(repository, runs).reconcile()

    runs["run"] = runs["run"].model_copy(
        update={"completed_at": LATER, "updated_at": LATER, "errors": ["Saved again."]}
    )
    runs["next"] = failed_run(kind, "next", started=LATER)
    await passes(repository, runs).reconcile()

    events = await recorded(repository)
    # Somebody whose access the run was to change is told too, once each.
    each = 2 if kind == "publish" else 1
    first = [event for event in events if event.source_id == "run"]
    assert len(first) == each and {event.occurred_at for event in first} == {NOW}
    assert len(events) == 2 * each


async def test_a_tenant_that_was_stuck_catches_up_by_itself(store: Store) -> None:
    repository, _ = store
    run = failed_run("publish", "run")
    assert isinstance(run, PublishRun)
    event = publish_run_event(run)
    assert event is not None and await repository.append_event(event)
    runs = {
        "run": run.model_copy(update={"completed_at": LATER, "updated_at": LATER}),
        "waiting": failed_run("gateway", "waiting", started=LATER),
    }
    await repository.update_worker_state(
        "tenant", SOURCES,
        lambda state: state.model_copy(
            update={"last_error": "Processing failed.", "heartbeat_at": NOW}
        ),
    )
    await ScheduledFeatureWorker(
        repository, AsyncMock(spec=GatewayRepository), passes(repository, runs).reconcile,
        tenant_id="tenant", name=SOURCES, interval_seconds=15, clock=lambda: LATER,
    ).run_once()

    state = await repository.get_worker_state("tenant", SOURCES)
    assert state and state.last_error is None and state.last_succeeded_at == LATER
    assert "waiting" in {item.source_id for item in await recorded(repository)}


@pytest.mark.parametrize("differs", ["severity", "origin", "subject", "audience", "data"])
async def test_two_different_events_cant_share_an_id(store: Store, differs: str) -> None:
    repository, _ = store
    run = failed_run("publish", "run")
    assert isinstance(run, PublishRun)
    event = publish_run_event(run)
    assert event is not None and await repository.append_event(event)
    changes: dict[str, Any] = {
        "severity": "warning", "origin": "elsewhere",
        "subject": event.subject.model_copy(update={"gateway_id": "another"}),
        "audience": event.audience.model_copy(update={"user_object_ids": ["another"]}),
        "data": event.data.model_copy(update={"summary": "Something else happened."}),
    }
    with pytest.raises(ConflictError, match="already identifies other facts") as refused:
        await repository.append_event(event.model_copy(update={differs: changes[differs]}))
    assert refused.value.details["differs"] == [differs]
    again = event.model_copy(update={"occurred_at": LATER, "created_at": LATER})
    assert not await repository.append_event(again)
    [stored] = await recorded(repository)
    assert stored.model_dump(exclude={"etag"}) == event.model_dump(exclude={"etag"})


@pytest.mark.parametrize("problem", ["otherFacts", "cantBeMade"])
async def test_one_run_that_cant_be_notified_doesnt_hold_up_the_rest(
    store: Store, problem: str
) -> None:
    repository, _ = store
    identifier = "run" if problem == "otherFacts" else "r" * 300
    run = failed_run("publish", identifier)
    if problem == "otherFacts":
        assert isinstance(run, PublishRun)
        event = publish_run_event(run)
        assert event is not None
        data = event.data.model_copy(update={"summary": "What an older version said."})
        await repository.append_event(event.model_copy(update={"data": data}))
    runs = {"run": run, "next": failed_run("gateway", "next", started=LATER)}
    with capture_logs() as logs:
        await passes(repository, runs).reconcile()

    events = await recorded(repository)
    assert "next" in {event.source_id for event in events}
    if problem == "otherFacts":
        # What was already recorded stays, and the person waiting for access still hears of it.
        assert [event.data.summary for event in events if event.id == event_id(run)] == [
            "What an older version said."
        ]
        assert NotificationEventType.ACCESS_APPLY_FAILED in {event.event_type for event in events}
    skipped = [log for log in logs if log["event"] == "notification_event_not_recorded"]
    assert skipped and {log["log_level"] for log in skipped} == {"error"}
    assert {log["run_id"] for log in skipped} == {identifier}
    assert {log["reason"] for log in skipped} == {
        "alreadyRecordedDifferently" if problem == "otherFacts" else "invalidFacts"
    }
    assert all(log["fields"] for log in skipped)
    assert "older version" not in str(logs) and "person-object" not in str(logs)


def event_id(run: OperationRun) -> str:
    assert isinstance(run, PublishRun)
    event = publish_run_event(run)
    assert event is not None
    return event.id


async def test_a_save_that_lost_a_race_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is stored under the event's ID, so moving on would lose it."""

    repository = InMemoryNotificationRepository(clock=lambda: LATER)
    source = passes(repository, {"run": failed_run("gateway", "run")})

    async def lost(*_args: object, **_kwargs: object) -> None:
        raise ConflictError("The record changed.")

    with monkeypatch.context() as patched:
        patched.setattr(repository, "_commit", lost)
        with pytest.raises(ConflictError):
            await source.reconcile()
    assert not repository.events and not repository.records
    await source.reconcile()
    assert [event.source_id for event in repository.events.values()] == ["run"]
