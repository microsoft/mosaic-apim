"""Recorded proof runs, and the closed, qualifying and open stages they unlock (ADR 0035)."""

from datetime import timedelta

import pytest
from mosaic_api.domain import (
    AuditEvent,
    EntitlementSubject,
    EntitlementUpdate,
    McpAccessGrant,
    McpAccessSnapshot,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    Publication,
    PublishRunStatus,
    SelfHostedEvidenceCreate,
    SelfHostedGateway,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.services.directory import Actor
from mosaic_api.services.publishing import PublishingService
from mosaic_api.services.self_hosted import (
    CHECKS,
    EVIDENCE_LIFETIME,
    RUNTIME_RULES,
    combine_evidence,
    only_narrows,
    policy_limits,
    publication_stage,
    recorded_evidence,
)
from test_governed_lifecycle import ACTOR, USER, Harness
from test_self_hosted_publishing import LOCAL, prepare

EVERYTHING = dict.fromkeys(CHECKS, "confirmed")
CLOSED = {"ingress": "confirmed", "topology": "confirmed"}
OTHER_ADMIN = Actor("99999999-9999-9999-9999-999999999999", ACTOR.tenant_id)


class Runtime:
    """A publication on a fictional runtime, read through the production evidence source."""

    def __init__(
        self, harness: Harness, gateway_id: str, runtime: SelfHostedGateway, publication_id: str
    ) -> None:
        self.harness, self.gateway_id = harness, gateway_id
        self.runtime, self.publication_id = runtime, publication_id
        self.reports = 0

    async def publication(self) -> Publication:
        return await self.harness.service.get_publication(ACTOR, self.publication_id)

    async def report(self, results: dict[str, str], **changes: object) -> SelfHostedEvidenceCreate:
        applied = (await self.publication()).applied_runtime
        self.reports += 1
        values: dict[str, object] = {
            "publication_id": self.publication_id,
            "rules_revision": RUNTIME_RULES,
            "evidence_scope": applied.evidence_scope if applied else None,
            "checked_at": utc_now(),
            "results": results,
            "observed_limits": ["tokenLimit"],
            "report_sha256": f"{self.reports:064x}",
            "verifier_version": "1.0",
        }
        return SelfHostedEvidenceCreate.model_validate(values | changes)

    async def record(self, results: dict[str, str], **changes: object):
        return await self.harness.gateway_service.record_self_hosted_evidence(
            ACTOR, self.gateway_id, self.runtime.id, await self.report(results, **changes)
        )

    async def apply(self) -> None:
        run = await self.harness.apply()
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        self.harness.model_id = (await self.publication()).model_api_id or ""

    async def review(self, actor: Actor = ACTOR):
        plan = await self.harness.service.plan(actor, self.publication_id)
        assert plan.runtime_review is not None
        return plan.runtime_review

    async def open_to_everyone(self):
        """Prove the runtime, then apply grants for the administrator and one other person."""

        await self.apply()
        await self.record(CLOSED)
        await self.harness.grant(ACTOR.object_id)
        await self.apply()
        await self.record(EVERYTHING)
        other = await self.harness.grant(USER)
        await self.apply()
        return other

    async def disable(self, grant) -> None:
        await self.harness.grants.update_entitlement(
            ACTOR, grant.id, EntitlementUpdate(enabled=False)
        )


@pytest.fixture
async def runtime() -> Runtime:
    harness, gateway, registered, publication = await prepare(qualified=False)
    harness.service._self_hosted_evidence = recorded_evidence(harness.gateways)
    harness.publication_id = publication.id
    return Runtime(harness, gateway.id, registered, publication.id)


async def test_a_publication_attaches_closed_then_qualifies_then_opens(runtime: Runtime) -> None:
    portal = runtime.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(runtime.harness.gateways)

    review = await runtime.review()
    assert review.stage == "closed" and not review.blockers
    assert {item.state for item in review.checks} == {"unproven"}
    await runtime.apply()

    own = await runtime.harness.grant(ACTOR.object_id)
    blocked = await runtime.review()
    assert blocked.stage == "qualifying" and len(blocked.blockers) == 2
    await runtime.record(CLOSED)
    assert not (await runtime.review()).blockers
    await runtime.apply()
    applied = (await runtime.publication()).applied_runtime
    assert applied and applied.stage == "qualifying"
    assert applied.qualifier_object_id == ACTOR.object_id
    info = await portal.connection(ACTOR, own.id, administrator=True)
    assert info.endpoint.startswith(LOCAL)
    with pytest.raises(ConflictError, match="not confirmed"):
        await portal.connection(OTHER_ADMIN, own.id, administrator=True)

    theirs = await runtime.harness.grant(USER)
    opening = await runtime.review()
    assert opening.stage == "open" and len(opening.blockers) == 3
    await runtime.record({"backend": "confirmed", "policy": "confirmed", "telemetry": "confirmed"})
    assert not (await runtime.review()).blockers
    await runtime.apply()
    assert (await portal.connection(OTHER_ADMIN, theirs.id, administrator=True)).endpoint


@pytest.mark.parametrize("kind", ["securityGroup", "application"])
def test_only_a_user_grant_can_qualify_even_when_it_names_the_administrator(kind: str) -> None:
    """A group of one is still a group: its membership changes without an apply."""

    def snapshot(subject: str) -> McpAccessSnapshot:
        return McpAccessSnapshot(version=1, audience="audience", grants=[McpAccessGrant(
            entitlement_id="grant", subject=EntitlementSubject(kind=subject, id="subject"),
            object_id=ACTOR.object_id, display_name="Subject", enabled=True, intent_digest="d",
        )])

    assert publication_stage(snapshot("user"), ACTOR.object_id) == "qualifying"
    assert publication_stage(snapshot(kind), ACTOR.object_id) == "open"


async def test_a_model_plan_refuses_a_grant_that_is_not_a_persons(runtime: Runtime) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    await runtime.harness.grant("22222222-2222-2222-2222-222222222222", application=True)
    with pytest.raises(ValidationError, match="only direct user grants"):
        await runtime.review()


async def test_a_model_policy_refuses_a_security_groups_grant(runtime: Runtime) -> None:
    """Its tokens are counted by grant alone, so nothing would say which member used them."""

    snapshot = ModelAccessSnapshot(version=1, settings=ModelAccessSettings(), grants=[
        ModelAccessGrant(
            entitlement_id="grant", subject=EntitlementSubject(kind="securityGroup", id="group"),
            object_id="22222222-2222-2222-2222-222222222222", display_name="Group", enabled=True,
            intent_digest="d",
        ),
    ])
    with pytest.raises(ValidationError, match="only direct user grants"):
        PublishingService._policy(await runtime.publication(), snapshot, runtime.runtime)


async def test_another_administrators_grant_does_not_qualify(runtime: Runtime) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    await runtime.harness.grant(ACTOR.object_id)
    plan = await runtime.harness.service.plan(ACTOR, runtime.publication_id)
    assert plan.runtime_review and not plan.runtime_review.blockers
    written = len(runtime.harness.apim.writes)
    with pytest.raises(ConflictError, match="not verified"):
        await runtime.harness.service.apply(OTHER_ADMIN, runtime.publication_id, plan.id)
    assert len(runtime.harness.apim.writes) == written
    applied = (await runtime.publication()).applied_runtime
    assert applied and applied.stage == "closed"


async def test_a_limit_no_run_observed_keeps_the_publication_from_opening(runtime: Runtime) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    await runtime.harness.grant(ACTOR.object_id)
    await runtime.apply()
    await runtime.record(EVERYTHING, observed_limits=[])
    await runtime.harness.grant(USER)
    review = await runtime.review()
    assert review.limits == ["tokenLimit"] and review.observed_limits == []
    assert review.blockers == [
        "No proof run has seen this runtime enforce a tokens-per-minute limit."
    ]


async def test_a_failed_check_replaces_an_earlier_confirmation(runtime: Runtime) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    await runtime.record({"ingress": "failed", "topology": "notRun"})
    await runtime.harness.grant(ACTOR.object_id)
    review = await runtime.review()
    states = {item.check: item.state for item in review.checks}
    assert states["ingress"] == "failed" and states["topology"] == "confirmed"
    assert len(review.blockers) == 1 and "ingress" in review.blockers[0]


async def test_revoking_needs_no_evidence_but_adding_does(runtime: Runtime, monkeypatch) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    await runtime.harness.grant(ACTOR.object_id)
    await runtime.apply()
    await runtime.record(EVERYTHING)
    theirs = await runtime.harness.grant(USER)
    await runtime.harness.grant("44444444-4444-4444-4444-444444444444")
    await runtime.apply()

    later = utc_now() + EVIDENCE_LIFETIME + timedelta(minutes=5)
    monkeypatch.setattr("mosaic_api.services.self_hosted.utc_now", lambda: later)
    expired = await runtime.review()
    assert {item.state for item in expired.checks} == {"expired"} and expired.blockers

    await runtime.disable(theirs)
    # The same removal, but someone who keeps access would now be held to another cost center.
    publication = await runtime.publication()
    assert publication.applied_access and publication.applied_runtime
    kept = publication.applied_access.model_copy(update={"grants": [
        grant.model_copy(update={"cost_center_code": "MOVED"})
        for grant in publication.applied_access.grants if grant.entitlement_id != theirs.id
    ]})
    scope, limits = publication.applied_runtime.evidence_scope, publication.applied_runtime.limits
    assert not only_narrows(publication, kept, scope, limits)

    review = await runtime.review()
    assert review.stage == "open" and review.narrowing and not review.blockers
    await runtime.apply()

    await runtime.harness.grant("55555555-5555-5555-5555-555555555555")
    added = await runtime.review()
    assert not added.narrowing and added.blockers


async def test_expired_evidence_withholds_connection_details_and_blocks_a_new_caller(
    runtime: Runtime, monkeypatch
) -> None:
    portal = runtime.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(runtime.harness.gateways)
    grant = await runtime.open_to_everyone()
    assert (await portal.connection(ACTOR, grant.id, administrator=True)).endpoint
    written = len(runtime.harness.apim.writes)

    later = utc_now() + EVIDENCE_LIFETIME + timedelta(minutes=5)
    monkeypatch.setattr("mosaic_api.services.self_hosted.utc_now", lambda: later)
    with pytest.raises(ConflictError, match="not confirmed"):
        await portal.connection(ACTOR, grant.id, administrator=True)
    await runtime.harness.grant("55555555-5555-5555-5555-555555555555")
    plan = await runtime.harness.service.plan(ACTOR, runtime.publication_id)
    assert plan.runtime_review and plan.runtime_review.stage == "open"
    with pytest.raises(ConflictError, match="not verified"):
        await runtime.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert len(runtime.harness.apim.writes) == written, "expiry changes nothing in APIM"


@pytest.mark.parametrize("change", [
    {"image_digest": f"sha256:{'b' * 64}"}, {"ingress_origin": "https://moved.edge.example.test"},
])
async def test_a_changed_runtime_makes_its_evidence_stale(
    runtime: Runtime, change: dict[str, str]
) -> None:
    portal = runtime.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(runtime.harness.gateways)
    grant = await runtime.open_to_everyone()
    assert not (await runtime.review()).blockers

    # MOSAIC has no way to edit a runtime today, so this stands in for one, or for a bad write.
    registered = runtime.harness.gateways.self_hosted_gateways
    registered[runtime.runtime.id] = runtime.runtime.model_copy(update=change)
    review = await runtime.review()
    assert {item.state for item in review.checks} == {"unproven"}
    assert len(review.blockers) == len(CHECKS)
    with pytest.raises(ConflictError, match="not confirmed"):
        await portal.connection(ACTOR, grant.id, administrator=True)
    with pytest.raises(ConflictError, match="Apply this publication"):
        await runtime.record(EVERYTHING)

    # Taking one person away isn't enough to get past it: the rest would keep unproven access.
    await runtime.disable(grant)
    partial = await runtime.review()
    assert partial.blockers and not partial.narrowing
    # Taking everyone away always is. This is the emergency path.
    for item in await runtime.harness.grants.list_entitlements(ACTOR):
        if item.enabled:
            await runtime.disable(item)
    closing = await runtime.review()
    assert closing.stage == "closed" and not closing.blockers
    await runtime.apply()
    applied = (await runtime.publication()).applied_runtime
    assert applied and applied.stage == "closed"


async def test_unpublishing_waits_for_callers_to_be_refused_locally(runtime: Runtime) -> None:
    await runtime.apply()
    await runtime.record(CLOSED)
    own = await runtime.harness.grant(ACTOR.object_id)
    await runtime.apply()

    service = runtime.harness.service

    async def unpublish():
        removal = await service.plan_unpublish(ACTOR, runtime.publication_id)
        run = await service.unpublish(ACTOR, runtime.publication_id, removal.id)
        await service.wait_for_idle()
        return await service.get_run(ACTOR, run.id)

    with pytest.raises(ConflictError, match="still serves callers"):
        await unpublish()
    with pytest.raises(ConflictError, match="still enabled"):
        await runtime.record({}, fence="confirmed")
    await runtime.disable(own)
    await runtime.apply()
    with pytest.raises(ConflictError, match="not confirmed fenced"):
        await unpublish()
    assert (await runtime.publication()).access_state == "applied", "a refusal leaves no lock"
    await runtime.record({}, fence="failed")
    with pytest.raises(ConflictError, match="not confirmed fenced"):
        await unpublish()
    await runtime.record({}, fence="confirmed")
    assert (await unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_a_fence_does_not_survive_a_later_apply(runtime: Runtime) -> None:
    """Letting someone back in, even briefly, may leave the runtime holding that allow."""

    await runtime.apply()
    await runtime.record(CLOSED)
    own = await runtime.harness.grant(ACTOR.object_id)
    await runtime.apply()
    await runtime.disable(own)
    await runtime.apply()
    await runtime.record({}, fence="confirmed")

    await runtime.harness.grants.update_entitlement(ACTOR, own.id, EntitlementUpdate(enabled=True))
    await runtime.apply()
    await runtime.disable(own)
    await runtime.apply()
    service = runtime.harness.service
    removal = await service.plan_unpublish(ACTOR, runtime.publication_id)
    with pytest.raises(ConflictError, match="not confirmed fenced"):
        await service.unpublish(ACTOR, runtime.publication_id, removal.id)
    await runtime.record({}, fence="confirmed")
    assert await service.unpublish(ACTOR, runtime.publication_id, removal.id)
    await service.wait_for_idle()


async def test_only_a_fresh_report_of_the_applied_configuration_is_recorded(
    runtime: Runtime,
) -> None:
    with pytest.raises(ConflictError, match="Apply this publication"):
        await runtime.record(CLOSED)
    await runtime.apply()
    for changes, error, match in (
        ({"checked_at": utc_now() - timedelta(hours=2)}, ValidationError, "within an hour"),
        ({"checked_at": utc_now() + timedelta(hours=1)}, ValidationError, "within an hour"),
        ({"checked_at": utc_now() - timedelta(minutes=30)}, ConflictError, "a new proof run"),
        ({"evidence_scope": "0" * 64}, ConflictError, "different configuration"),
        ({"rules_revision": "self-hosted-mcp/2"}, ValidationError, "different version"),
    ):
        with pytest.raises(error, match=match):
            await runtime.record(CLOSED, **changes)
    with pytest.raises(ConflictError, match="No caller was enabled"):
        await runtime.record({"telemetry": "confirmed"})
    with pytest.raises(ValidationError, match="doesn't have"):
        await runtime.record({"discovery": "confirmed"})
    with pytest.raises(ValidationError, match="any result"):
        await runtime.record({"ingress": "notRun"})
    assert not runtime.harness.gateways.self_hosted_evidence

    recorded = await runtime.record(CLOSED, observed_limits=["callQuota", "tokenLimit"])
    assert recorded.recorded_by == ACTOR.object_id
    assert recorded.observed_limits == ["tokenLimit"], "a limit the policy lacks isn't observed"
    events: list[AuditEvent] = list(runtime.harness.gateways.audit_events.values())
    assert events[-1].action == "gateway.runtimeEvidenceRecorded"
    summary = await runtime.harness.gateway_service.self_hosted_evidence(
        ACTOR, runtime.gateway_id, runtime.runtime.id
    )
    assert summary.publications[0].stage == "closed"
    assert [item.id for item in summary.records] == [recorded.id]


def test_limits_are_read_from_the_policy_itself() -> None:
    assert policy_limits(
        '<fragment><choose><when><rate-limit-by-key calls="1"/></when></choose>'
        '<quota-by-key calls="1"/><llm-token-limit tokens-per-minute="1"/>'
        '<llm-token-limit token-quota="1"/></fragment>',
        None,
    ) == ["callLimit", "callQuota", "tokenLimit", "tokenQuota"]
    assert combine_evidence([], "scope", utc_now()) is None
