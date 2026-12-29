"""A proof run counts only for what the gateway holds since the last run on a publication ended.

Any run can send the gateway an allow, even one that fails and is closed again (ADR 0035). So a
proof measured before a run ended says nothing about what it left behind, whenever it's recorded.
Each test runs for a model and for an MCP server. Every gateway, service and person is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from mosaic_api.domain import (
    PublishedResourceKind,
    PublishRun,
    PublishRunStatus,
    SelfHostedEvidence,
    SelfHostedEvidenceCreate,
    utc_now,
)
from mosaic_api.errors import ConflictError
from mosaic_api.services.self_hosted import MCP_RUNTIME_RULES, RUNTIME_RULES
from test_governed_lifecycle import ACTOR, USER
from test_mcp_publishing import ACTOR as MCP_ACTOR
from test_self_hosted_evidence import CLOSED
from test_self_hosted_gone import Clock, Edge, McpEdge, clock, edge, mcp
from test_self_hosted_mcp_publishing import verified as mcp_verified

__all__ = ["clock", "edge", "mcp"]
NOT_FENCED = "not confirmed fenced"
TOO_EARLY = "[Mm]ake a new proof run"


class Local:
    """A publication nobody can call, and an apply that would let somebody in."""

    actor: Any
    service: Any
    gateways: Any
    where: tuple[str, str]
    records: dict[str, SelfHostedEvidence]
    rules: str
    activation: str
    publication_id: str
    reports = 0

    async def publish(self) -> None:
        raise NotImplementedError

    async def let_somebody_in(self) -> None:
        raise NotImplementedError

    async def unpublish(self) -> PublishRun:
        raise NotImplementedError

    async def run(self, run_id: str) -> PublishRun:
        raise NotImplementedError

    async def start(self, monkeypatch: pytest.MonkeyPatch, ends: BaseException) -> str:
        """Start the apply and hold it just before it lets the caller in. It ends with ``ends``."""

        self.reached, self.release = asyncio.Event(), asyncio.Event()

        async def hold(*_args: object, **_kwargs: object) -> None:
            self.reached.set()
            await self.release.wait()
            raise ends

        await self.let_somebody_in()
        monkeypatch.setattr(self.service, self.activation, hold)
        run_id = await self.apply()
        await asyncio.wait_for(self.reached.wait(), timeout=10)
        return run_id

    async def apply(self) -> str:
        plan = await self.service.plan(self.actor, self.publication_id)
        return (await self.service.apply(self.actor, self.publication_id, plan.id)).id

    async def stop_before_its_end(
        self, monkeypatch: pytest.MonkeyPatch, state: str
    ) -> tuple[str, Callable[[bool], Awaitable[PublishRun]]]:
        """Run an apply until its result is on the publication, but not yet its end on the run.

        Returns the run and what lets it go on, or with ``dies`` ends its process right there.
        """

        reached, release, finish_run = asyncio.Event(), asyncio.Event(), self.service._finish_run
        dying = False

        async def held(*args: Any, **kwargs: Any) -> None:
            reached.set()
            await release.wait()
            if dying:
                raise asyncio.CancelledError
            await finish_run(*args, **kwargs)

        async def go_on(dies: bool) -> PublishRun:
            nonlocal dying
            dying = dies
            with monkeypatch.context() as patched:
                if dies:
                    patched.setattr(self.service, "_interrupted", unrecorded)
                release.set()
                await self.service.wait_for_idle()
            monkeypatch.setattr(self.service, "_finish_run", finish_run)
            return await self.run(run_id)

        monkeypatch.setattr(self.service, "_finish_run", held)
        if state == "failed":
            run_id = await self.start(monkeypatch, ConflictError("The apply failed."))
            self.release.set()
        else:
            run_id = await self.apply()
        await asyncio.wait_for(reached.wait(), timeout=10)
        stored = await self.service.get_publication(self.actor, self.publication_id)
        assert stored.access_state == state and stored.last_run_id == run_id
        assert (await self.run(run_id)).completed_at is None
        return run_id, go_on

    async def finish(self, run_id: str) -> PublishRun:
        self.release.set()
        await self.service.wait_for_idle()
        return await self.run(run_id)

    async def measure(self) -> SelfHostedEvidenceCreate:
        """What the verifier reports now: the gateway refuses the callers it used to serve."""

        self.reports += 1
        return SelfHostedEvidenceCreate(
            publication_id=self.publication_id, rules_revision=self.rules, checked_at=utc_now(),
            fence="confirmed", report_sha256=f"{self.reports:x}".rjust(64, "f"),
            verifier_version="1.0",
        )

    async def record(self, report: SelfHostedEvidenceCreate) -> SelfHostedEvidence:
        return await self.gateways.record_self_hosted_evidence(self.actor, *self.where, report)

    async def recover(self, run_id: str) -> PublishRun:
        return await self.service.recover_interrupted(
            self.actor, self.publication_id, run_id=run_id, confirm_quiesced=True
        )

    async def needs_a_new_proof(self) -> None:
        """Nothing recorded so far allows an unpublish, and a proof made now does."""

        with pytest.raises(ConflictError, match=NOT_FENCED):
            await self.unpublish()
        await self.record(await self.measure())
        run = await self.unpublish()
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors


async def unrecorded(*_args: object, **_kwargs: object) -> None:
    """A process that died records nothing about it."""


async def dies(*_args: object, **_kwargs: object) -> None:
    raise asyncio.CancelledError


class LocalModel(Local):
    rules, activation = RUNTIME_RULES, "_require_runtime_activation"

    def __init__(self, edge: Edge) -> None:
        self.edge, self.actor, self.service = edge, ACTOR, edge.harness.service
        self.gateways, self.where = edge.harness.gateway_service, (edge.gateway_id, edge.runtime.id)
        self.records = edge.harness.gateways.self_hosted_evidence
        self.publication_id = edge.publication_id

    async def publish(self) -> None:
        await self.edge.apply()

    async def let_somebody_in(self) -> None:
        await self.edge.record(CLOSED)
        await self.edge.harness.grant(ACTOR.object_id)

    async def unpublish(self) -> PublishRun:
        return await self.edge.unpublish()

    async def run(self, run_id: str) -> PublishRun:
        return await self.service.get_run(self.actor, run_id)


class LocalMcp(Local):
    rules, activation = MCP_RUNTIME_RULES, "_require_activation"

    def __init__(self, mcp: McpEdge) -> None:
        self.mcp, self.actor, self.service = mcp, MCP_ACTOR, mcp.harness.service
        self.gateways = mcp.harness.gateways
        self.where = (mcp.harness.gateway_id, mcp.choice.runtime_id or "")
        self.records = mcp.harness.gateway_repository.self_hosted_evidence

    async def publish(self) -> None:
        self.publication_id = await self.mcp.publish()

    async def let_somebody_in(self) -> None:
        server = (await self.mcp.publication(self.publication_id)).mcp_server_id
        person = await self.mcp.harness.principal("caller", USER)
        await self.mcp.harness.entitlement("grant", "user", person.id, server)

    async def start(self, monkeypatch: pytest.MonkeyPatch, ends: BaseException) -> str:
        self.service._self_hosted_evidence = mcp_verified
        run_id = await super().start(monkeypatch, ends)
        self.mcp.use_recorded_evidence()
        return run_id

    async def unpublish(self) -> PublishRun:
        return await self.mcp.unpublish(self.publication_id)

    async def run(self, run_id: str) -> PublishRun:
        return await self.service.get_run(self.actor, self.publication_id, run_id)


@pytest.fixture(params=["model", "mcp"])
def local(request: pytest.FixtureRequest, clock: Clock) -> Local:
    if request.param == "model":
        return LocalModel(request.getfixturevalue("edge"))
    return LocalMcp(request.getfixturevalue("mcp"))


@pytest.mark.parametrize("measured", ["before", "during"])
async def test_a_proof_from_before_a_failed_run_ended_is_refused_after_it(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, measured: str
) -> None:
    """The run may have let somebody in before it was closed again."""

    await local.publish()
    clock.advance(minutes=1)
    report = await local.measure()
    clock.advance(minutes=1)
    run_id = await local.start(monkeypatch, ConflictError("The apply failed."))
    clock.advance(minutes=1)
    if measured == "during":
        report = await local.measure()
        clock.advance(minutes=1)
    run = await local.finish(run_id)
    assert run.status == PublishRunStatus.FAILED and run.completed_at
    assert report.checked_at < run.completed_at
    assert (report.checked_at > run.started_at) is (measured == "during")

    clock.advance(minutes=1)
    before = dict(local.records)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(report)
    assert local.records == before
    await local.needs_a_new_proof()


async def test_a_proof_recorded_while_a_run_is_going_never_allows_an_unpublish(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MOSAIC can't tell this run from one whose process died, which a proof has to recover."""

    await local.publish()
    clock.advance(minutes=1)
    run_id = await local.start(monkeypatch, ConflictError("The apply failed."))
    clock.advance(minutes=1)
    await local.record(await local.measure())
    clock.advance(minutes=1)
    assert (await local.finish(run_id)).status == PublishRunStatus.FAILED
    await local.needs_a_new_proof()


@pytest.mark.parametrize("noticed", [True, False], ids=["restarted", "processDied"])
async def test_a_run_that_never_finished_can_be_recovered_but_needs_another_proof_after(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, noticed: bool
) -> None:
    """Nobody recorded when it stopped, so a proof made meanwhile can predate its last write."""

    await local.publish()
    clock.advance(minutes=1)
    before = await local.measure()
    clock.advance(minutes=1)
    if not noticed:
        monkeypatch.setattr(local.service, "_interrupted", unrecorded)
    run_id = await local.start(monkeypatch, asyncio.CancelledError())
    clock.advance(minutes=1)
    run = await local.finish(run_id)
    assert run.completed_at is None
    assert run.status == (PublishRunStatus.INTERRUPTED if noticed else PublishRunStatus.RUNNING)

    clock.advance(minutes=1)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(before)
    with pytest.raises(ConflictError, match=NOT_FENCED):
        await local.recover(run_id)
    meanwhile = await local.measure()
    await local.record(meanwhile)
    clock.advance(minutes=1)
    recovered = await local.recover(run_id)
    assert recovered.completed_at and recovered.completed_at > meanwhile.checked_at

    clock.advance(minutes=1)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(meanwhile)
    await local.needs_a_new_proof()


async def test_sending_a_report_again_never_moves_what_it_proved(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    report = await local.measure()
    recorded = (await local.record(report)).model_copy(deep=True)
    with pytest.raises(ConflictError, match="already recorded"):
        await local.record(report)
    assert local.records[recorded.id] == recorded

    clock.advance(minutes=1)
    run_id = await local.start(monkeypatch, ConflictError("The apply failed."))
    assert (await local.finish(run_id)).status == PublishRunStatus.FAILED
    clock.advance(minutes=1)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(report)
    assert local.records[recorded.id] == recorded
    await local.needs_a_new_proof()


@pytest.mark.parametrize("dies", [False, True], ids=["ends", "diesThenRecovered"])
@pytest.mark.parametrize("state", ["failed", "applied"])
async def test_a_proof_recorded_just_before_a_run_ends_never_allows_an_unpublish(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, state: str, dies: bool
) -> None:
    """The publication already shows the result then, but the run hasn't said that it's over."""

    await local.publish()
    clock.advance(minutes=1)
    run_id, go_on = await local.stop_before_its_end(monkeypatch, state)
    clock.advance(minutes=1)
    report = await local.measure()
    await local.record(report)
    clock.advance(minutes=1)
    run = await go_on(dies)
    if dies:
        assert run.status == PublishRunStatus.RUNNING and run.completed_at is None
        run = await local.recover(run_id)
    assert run.completed_at and run.completed_at > report.checked_at
    clock.advance(minutes=1)
    await local.needs_a_new_proof()


async def test_progress_saved_just_before_a_process_died_makes_earlier_reports_too_old(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Progress is saved on the run first, so the publication can miss the last of it."""

    await local.publish()
    clock.advance(minutes=1)
    run_id = await local.start(monkeypatch, ConflictError("The apply failed."))
    clock.advance(minutes=1)
    report = await local.measure()
    steps = len((await local.run(run_id)).steps)
    clock.advance(minutes=1)
    with monkeypatch.context() as patched:
        patched.setattr(local.service, "_interrupted", unrecorded)
        patched.setattr(local.service, "_record_state", dies)
        run = await local.finish(run_id)
    assert run.completed_at is None and len(run.steps) > steps
    stored = await local.service.get_publication(local.actor, local.publication_id)
    assert stored.updated_at < report.checked_at

    clock.advance(minutes=1)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(report)
    await local.record(await local.measure())
    clock.advance(minutes=1)
    assert (await local.recover(run_id)).completed_at
    clock.advance(minutes=1)
    await local.needs_a_new_proof()


@pytest.mark.parametrize("attempt", ["failed", "died", "diedBetweenSaves"])
async def test_a_recovery_that_didnt_work_makes_earlier_reports_too_old(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, attempt: str
) -> None:
    """The run has an end on record, because it could say itself that it couldn't close access."""

    async def not_confirmed(*_args: object, **_kwargs: object) -> tuple[bool, list[str]]:
        return False, ["The refusal couldn't be confirmed."]

    async def dies_after_a_write(*args: Any, **_kwargs: object) -> tuple[bool, list[str]]:
        await args[3](PublishedResourceKind.API_POLICY, "policy", False, "policy")
        raise asyncio.CancelledError

    await local.publish()
    clock.advance(minutes=1)
    run_id = await local.start(monkeypatch, ConflictError("The apply failed."))
    with monkeypatch.context() as patched:
        patched.setattr(local.service, "_establish_deny", not_confirmed)
        run = await local.finish(run_id)
    assert run.status == PublishRunStatus.INTERRUPTED and run.completed_at

    clock.advance(minutes=1)
    await local.record(await local.measure())
    unrecorded_yet = await local.measure()
    clock.advance(minutes=1)
    with monkeypatch.context() as patched:
        if attempt == "failed":
            patched.setattr(local.service, "_establish_deny", not_confirmed)
            assert (await local.recover(run_id)).status == PublishRunStatus.INTERRUPTED
        else:
            if attempt == "died":
                patched.setattr(local.service, "_establish_deny", dies_after_a_write)
            else:
                patched.setattr(local.service, "_record_state", dies)
            with pytest.raises(asyncio.CancelledError):
                await local.recover(run_id)
    assert (await local.run(run_id)).completed_at == run.completed_at

    clock.advance(minutes=1)
    with pytest.raises(ConflictError, match=TOO_EARLY):
        await local.record(unrecorded_yet)
    after_it = await local.measure()
    await local.record(after_it)
    clock.advance(minutes=1)
    recovered = await local.recover(run_id)
    assert recovered.completed_at and recovered.completed_at > after_it.checked_at
    clock.advance(minutes=1)
    await local.needs_a_new_proof()
