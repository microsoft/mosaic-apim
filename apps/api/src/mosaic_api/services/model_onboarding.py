"""Watch model catalogs, apply onboarding policies, and decide onboarding plans (ADR 0042).

Watching and automatic deployment are separate switches, and both start off. A policy that asks
first only ever prepares a plan. An automatic policy starts one only when every limit it names is
met at that moment; otherwise the plan waits for its time, or for a person.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from itertools import batched
from typing import cast
from uuid import NAMESPACE_URL, uuid5

import structlog

from mosaic_api.domain import (
    ManagementMode,
    ModelEndpoint,
    deterministic_id,
    new_id,
    utc_now,
)
from mosaic_api.environments import is_production
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.model_deployments import DeploymentRunStatus
from mosaic_api.model_lifecycle import DiscoveryRow, DiscoveryRun
from mosaic_api.model_onboarding import (
    ONBOARDING_SYSTEM_ACTOR,
    OPEN_EVENT_DAYS,
    OPEN_PLAN_STATUSES,
    WATCHED_PATHS,
    CatalogEvent,
    CatalogEventView,
    DeploymentExecutor,
    EndpointChoice,
    EventOutcome,
    OnboardingChoices,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingPolicyInput,
    OnboardingPolicySave,
    OnboardingSettings,
    OnboardingSettingsUpdate,
    OnboardingStatus,
    PlanCheck,
    PlanResolution,
    PlanStatus,
    PlanStep,
    PolicyPreview,
    PolicyPreviewItem,
)
from mosaic_api.repositories import (
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.repositories.model_onboarding import (
    MAX_LISTED_EVENTS,
    ModelOnboardingRepository,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from mosaic_api.services.model_pools import ModelPoolService
from mosaic_api.services.onboarding_records import (
    detected_notification,
    onboarding_audit,
    plan_audit,
    plan_notification,
    with_history,
)
from mosaic_api.services.onboarding_resolution import (
    ACCOUNT_BUSY,
    OnboardingResolver,
    ReadCache,
    automatic_checks,
    automatic_stops,
    retry_after,
)
from mosaic_api.services.onboarding_rules import (
    earliest_start,
    not_covered,
    overlap_reason,
    publisher_name,
    recent_automatic,
)
from mosaic_api.services.onboarding_runner import OnboardingRunner
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.publishing import PublishingService

logger = structlog.get_logger()

READS_PER_PASS = 3
PLANS_PER_PASS = 10
PREVIEW_READS = 20
_EVENTS_PER_BATCH = 40
_RETRY_FAILED_READ = timedelta(hours=1)
_DISMISSIBLE = {
    PlanStatus.STAGED,
    PlanStatus.WAITING,
    PlanStatus.FAILED,
    PlanStatus.NEEDS_ATTENTION,
}
# Plans that still need the worker or a person, however long ago their model was found.
_UNFINISHED = {
    *OPEN_PLAN_STATUSES,
    PlanStatus.APPLYING,
    PlanStatus.FAILED,
    PlanStatus.NEEDS_ATTENTION,
}


class ModelOnboardingService:
    def __init__(
        self,
        repository: ModelOnboardingRepository,
        *,
        tenant_id: str,
        lifecycle: ModelLifecycleService,
        endpoints: ModelEndpointRepository,
        environments: EnvironmentRepository,
        resolver: OnboardingResolver,
        runner: OnboardingRunner,
        hosting_verified: bool = False,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._tenant = tenant_id
        self._lifecycle = lifecycle
        self._endpoints = endpoints
        self._environments = environments
        self._resolver = resolver
        self._runner = runner
        self._hosting_verified = hosting_verified
        self._clock = clock
        self._system = Actor(tenant_id=tenant_id, object_id=ONBOARDING_SYSTEM_ACTOR)
        self._rows: dict[str, tuple[str, list[DiscoveryRow]]] = {}
        self._recorded: set[str] = set()
        lifecycle.add_listener(self.record_events)

    async def aclose(self) -> None:
        await self._runner.aclose()

    # -- settings -------------------------------------------------------------------------------

    async def settings(self, tenant_id: str) -> OnboardingSettings:
        return await self._repository.get_settings(tenant_id) or OnboardingSettings(
            id=deterministic_id("onboardingsettings", tenant_id), tenant_id=tenant_id
        )

    async def update_settings(
        self, actor: Actor, payload: OnboardingSettingsUpdate
    ) -> OnboardingStatus:
        current = await self.settings(actor.tenant_id)
        if current.revision != payload.expected_revision:
            raise ConflictError("Someone changed these settings; reload before saving")
        if payload.automation_enabled and not self._hosting_verified:
            raise ConflictError(
                "Automatic deployment needs an API instance that is always running. Set "
                "MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON once the hosting is, then turn it on."
            )
        updated = current.model_copy(
            update={
                "watch_enabled": payload.watch_enabled,
                "watch_interval_hours": payload.watch_interval_hours,
                "automation_enabled": payload.automation_enabled,
                "revision": current.revision + 1,
                "updated_by": actor.object_id,
                "updated_at": self._clock(),
            }
        )
        await self._repository.save(
            [updated],
            [
                onboarding_audit(
                    actor.object_id,
                    actor.tenant_id,
                    "modelOnboarding.settingsUpdated",
                    updated.id,
                    {
                        "watchEnabled": updated.watch_enabled,
                        "watchIntervalHours": updated.watch_interval_hours,
                        "automationEnabled": updated.automation_enabled,
                    },
                )
            ],
        )
        return await self.status(actor)

    async def status(self, actor: Actor) -> OnboardingStatus:
        settings, endpoints, policies = await asyncio.gather(
            self.settings(actor.tenant_id),
            self._watched(actor.tenant_id),
            self._repository.list_policies(actor.tenant_id),
        )
        reads = await asyncio.gather(*(self._lifecycle.latest_reads(item) for item in endpoints))
        checked = [complete.completed_at for _, complete in reads if complete is not None]
        automatic = [item for item in policies if item.enabled and item.mode == "autoApply"]
        return OnboardingStatus(
            settings=settings,
            supported_endpoints=len(endpoints),
            last_checked_at=max((item for item in checked if item), default=None),
            failed_endpoints=[
                endpoint.name
                for endpoint, (latest, _) in zip(endpoints, reads, strict=True)
                if latest is not None and latest.status not in {"complete", "running"}
            ],
            automatic_policies=len(automatic),
            automation_blocked_reason=(
                "The API isn't set up to be always running, so nothing deploys automatically."
                if settings.automation_enabled and not self._hosting_verified
                else None
            ),
        )

    def _watches(self, endpoint: ModelEndpoint) -> bool:
        """Whether reads of this endpoint may be scheduled, raise events, or serve a policy."""
        return self._lifecycle.path(endpoint) in WATCHED_PATHS

    async def _watched(self, tenant_id: str) -> list[ModelEndpoint]:
        return [
            item
            for item in await self._endpoints.list_endpoints(tenant_id)
            if self._watches(item)
        ]

    # -- policies -------------------------------------------------------------------------------

    async def list_policies(self, actor: Actor) -> list[OnboardingPolicy]:
        return await self._repository.list_policies(actor.tenant_id)

    async def get_policy(self, actor: Actor, policy_id: str) -> OnboardingPolicy:
        policy = await self._repository.get_policy(actor.tenant_id, policy_id)
        if policy is None:
            raise NotFoundError("Onboarding policy was not found")
        return policy

    async def save_policy(
        self, actor: Actor, payload: OnboardingPolicySave, policy_id: str | None = None
    ) -> OnboardingPolicy:
        current = await self.get_policy(actor, policy_id) if policy_id else None
        if current is not None and payload.expected_revision != current.revision:
            raise ConflictError("Someone changed this policy; reload before saving")
        if payload.enabled and not payload.enable_confirmed:
            raise ValidationError("Confirm what this policy may do before turning it on")
        for endpoint_id in payload.endpoint_ids:
            endpoint = await self._endpoints.get_endpoint(actor.tenant_id, endpoint_id)
            if endpoint is None or not self._watches(endpoint):
                raise ValidationError(
                    "A policy covers only endpoints whose catalog MOSAIC can check on a schedule",
                    details={"endpointId": endpoint_id},
                )
        now = self._clock()
        policy = OnboardingPolicy(
            **payload.model_dump(exclude={"expected_revision", "enable_confirmed"}),
            id=current.id if current else new_id("onboardingpolicy"),
            tenant_id=actor.tenant_id,
            etag=current.etag if current else None,
            revision=current.revision + 1 if current else 1,
            created_at=current.created_at if current else now,
            updated_at=now,
            created_by=current.created_by if current else actor.object_id,
            updated_by=actor.object_id,
        )
        await self._repository.save(
            [policy],
            [
                onboarding_audit(
                    actor.object_id,
                    actor.tenant_id,
                    f"modelOnboardingPolicy.{'updated' if current else 'created'}",
                    policy.id,
                    {
                        "revision": policy.revision,
                        "enabled": policy.enabled,
                        "mode": policy.mode,
                    },
                )
            ],
        )
        return await self.get_policy(actor, policy.id)

    async def delete_policy(self, actor: Actor, policy_id: str, expected_revision: int) -> None:
        policy = await self.get_policy(actor, policy_id)
        if policy.revision != expected_revision:
            raise ConflictError("Someone changed this policy; reload before deleting it")
        await self._repository.delete_policy(
            policy,
            onboarding_audit(
                actor.object_id,
                actor.tenant_id,
                "modelOnboardingPolicy.removed",
                policy.id,
                {"revision": policy.revision},
            ),
        )

    async def choices(self, actor: Actor) -> OnboardingChoices:
        endpoints, catalog = await asyncio.gather(
            self._watched(actor.tenant_id),
            load_environment_catalog(self._environments, actor.tenant_id),
        )
        publishers: dict[str, str] = {}
        capabilities: dict[str, str] = {}
        skus: dict[str, str] = {}
        for endpoint in endpoints:
            for row in (await self._latest_rows(endpoint))[1]:
                name = publisher_name(row.model)
                publishers.setdefault(name.casefold(), name)
                capabilities.update({item.casefold(): item for item in row.capabilities})
                skus.update({item.casefold(): item for item in row.sku_names or []})
        return OnboardingChoices(
            endpoints=[
                EndpointChoice(
                    id=item.id,
                    name=item.name,
                    provider=item.provider,
                    location=item.capabilities.location,
                    environment=item.environment,
                    production=(
                        is_production(catalog, item.environment) if item.environment else None
                    ),
                    managed=item.management_mode == ManagementMode.MANAGE,
                )
                for item in endpoints
            ],
            publishers=sorted(publishers.values(), key=str.casefold),
            capabilities=sorted(capabilities.values(), key=str.casefold),
            sku_names=sorted(skus.values(), key=str.casefold),
        )

    async def preview(
        self, actor: Actor, policy: OnboardingPolicyInput, policy_id: str | None = None
    ) -> PolicyPreview:
        """What the policy would do with every open event now. Reads the provider; saves nothing.

        ``policy_id`` names the saved policy being edited, whose earlier automatic deployments
        count against its limit as they would when it runs.
        """

        events, plans, settings, policies = await asyncio.gather(
            self._repository.list_events(actor.tenant_id),
            self._repository.list_plans(actor.tenant_id),
            self.settings(actor.tenant_id),
            self._repository.list_policies(actor.tenant_id),
        )
        planned = {
            plan.event_id
            for plan in plans
            if plan.status not in {*OPEN_PLAN_STATUSES, PlanStatus.DISMISSED}
        }
        now = self._clock()
        events = [item for item in events if self._open(item, now) and item.id not in planned]
        covered = [item for item in events if not not_covered(policy, item)]
        read, cache = covered[:PREVIEW_READS], ReadCache()
        resolutions = await asyncio.gather(
            *(self._resolver.resolve(actor, policy, item, cache) for item in read)
        )
        others = [item for item in policies if item.id != policy_id]
        recent = recent_automatic(plans, policy_id, now) if policy_id else 0

        def judge(event: CatalogEvent, resolution: PlanResolution) -> PolicyPreviewItem:
            nonlocal recent
            blocked = resolution.blocked()
            reasons = [item.message for item in resolution.checks if item.result != "pass"]
            outcome = "wouldPrepare"
            if blocked:
                outcome = "blocked"
            elif policy.mode == "autoApply":
                limits = automatic_checks(policy, resolution, recent_deployments=recent)
                reasons.extend(item.message for item in limits)
                if (overlap := overlap_reason(policy.name, others, event)) is not None:
                    reasons.append(overlap)
                if not settings.automation_enabled:
                    reasons.append("Automatic deployment is turned off.")
                if not reasons:
                    outcome = (
                        "wouldWait" if earliest_start(policy, event, now) > now else "wouldDeploy"
                    )
                    recent += 1
            return PolicyPreviewItem.model_validate(
                {
                    "event_id": event.id,
                    "model": event.model,
                    "endpoint_name": event.endpoint_name,
                    "outcome": outcome,
                    "reasons": reasons,
                    "configuration": resolution.configuration,
                }
            )

        # Oldest first, the order in which automatic plans start and use up the policy's limit.
        judged = [
            judge(event, resolution)
            for event, resolution in reversed(list(zip(read, resolutions, strict=True)))
        ][::-1]
        left = {item.id for item in covered}
        return PolicyPreview(
            items=[
                *judged,
                *(
                    PolicyPreviewItem(
                        event_id=item.id,
                        model=item.model,
                        endpoint_name=item.endpoint_name,
                        outcome="notCovered",
                        reasons=not_covered(policy, item),
                    )
                    for item in events
                    if item.id not in left
                ),
            ],
            truncated=len(covered) > PREVIEW_READS,
        )

    # -- events ---------------------------------------------------------------------------------

    @staticmethod
    def _open(event: CatalogEvent, now: datetime) -> bool:
        return (
            event.acknowledged_at is None
            and now - event.detected_at <= timedelta(days=OPEN_EVENT_DAYS)
        )

    async def record_events(
        self, endpoint: ModelEndpoint, run: DiscoveryRun, rows: Sequence[DiscoveryRow]
    ) -> None:
        """Save an event for everything new in a complete read that doesn't have one yet."""

        if not self._watches(endpoint):
            return
        found = [
            event for row in rows if row.listed for event in self._events(endpoint, run, row)
        ]
        if not found:
            return
        known = {
            item.id
            for item in await self._repository.list_events(
                endpoint.tenant_id, endpoint_id=endpoint.id
            )
        }
        fresh = [item for item in found if item.id not in known]
        if len(known) >= MAX_LISTED_EVENTS:
            # The list was cut short, so an older event may be missing from it.
            fresh = [
                item
                for item in fresh
                if await self._repository.get_event(item.tenant_id, item.id) is None
            ]
        for index, chunk in enumerate(batched(fresh, _EVENTS_PER_BATCH)):
            await self._repository.save(
                list(chunk),
                [
                    onboarding_audit(
                        run.actor_object_id,
                        endpoint.tenant_id,
                        "modelCatalog.detected",
                        run.id,
                        {"endpointId": endpoint.id, "eventIds": [item.id for item in chunk]},
                    )
                ],
                [detected_notification(chunk, len(fresh))] if index == 0 else [],
            )

    def _events(
        self, endpoint: ModelEndpoint, run: DiscoveryRun, row: DiscoveryRow
    ) -> list[CatalogEvent]:
        kinds: list[tuple[str, str | None]] = []
        if row.change == "new":
            kinds.append(("newVersion" if row.introduces == "version" else "newModel", None))
        kinds.extend(("newDeploymentType", name) for name in row.added_sku_names)
        return [
            CatalogEvent.model_validate(
                {
                    # A version is one event whichever way it was first described.
                    "id": deterministic_id(
                        "catalogevent",
                        endpoint.tenant_id,
                        row.proposal_id,
                        sku or "listed",
                    ),
                    "tenant_id": endpoint.tenant_id,
                    "kind": kind,
                    "endpoint_id": endpoint.id,
                    "endpoint_name": endpoint.name,
                    "provider": run.source.provider,
                    "location": run.source.location,
                    "model": row.model,
                    "lifecycle_status": row.lifecycle_status,
                    "capabilities": row.capabilities,
                    "sku_names": row.sku_names or [],
                    "is_default_version": row.is_default_version,
                    "added_sku_name": sku,
                    "proposal_id": row.proposal_id,
                    "run_id": run.id,
                    "detected_at": run.completed_at or self._clock(),
                    "detected_by": (
                        "schedule"
                        if run.actor_object_id == ONBOARDING_SYSTEM_ACTOR
                        else "administrator"
                    ),
                }
            )
            for kind, sku in kinds
        ]

    async def _timeline(
        self, tenant_id: str
    ) -> tuple[list[CatalogEvent], dict[str, OnboardingPlan]]:
        """The newest events, newest first, then older ones whose plan isn't finished.

        The list of events is bounded. A plan mustn't be forgotten because newer models push its
        event off the end.
        """

        events, plans = await asyncio.gather(
            self._repository.list_events(tenant_id), self._repository.list_plans(tenant_id)
        )
        listed = {event.id for event in events}
        older = await asyncio.gather(
            *(
                self._repository.get_event(tenant_id, plan.event_id)
                for plan in plans
                if plan.status in _UNFINISHED and plan.event_id not in listed
            )
        )
        found = [event for event in older if event is not None]
        found.sort(key=lambda item: (item.detected_at, item.id), reverse=True)
        return [*events, *found], {plan.event_id: plan for plan in plans}

    async def list_events(self, actor: Actor) -> list[CatalogEventView]:
        events, by_event = await self._timeline(actor.tenant_id)
        # Newest first, and by name among models one read found.
        events.sort(key=lambda item: (item.model.model_name.casefold(), item.model.model_version))
        events.sort(key=lambda item: item.detected_at, reverse=True)
        return [_view(event, by_event.get(event.id)) for event in events]

    async def get_event(self, actor: Actor, event_id: str) -> CatalogEventView:
        event = await self._repository.get_event(actor.tenant_id, event_id)
        if event is None:
            raise NotFoundError("Catalog event was not found")
        plan = await self._repository.get_plan(actor.tenant_id, _plan_id(event))
        return _view(event, plan)

    async def acknowledge(self, actor: Actor, event_id: str) -> CatalogEventView:
        view = await self.get_event(actor, event_id)
        if view.event.acknowledged_at is None:
            now = self._clock()
            await self._repository.save(
                [
                    view.event.model_copy(
                        update={
                            "acknowledged_at": now,
                            "acknowledged_by": actor.object_id,
                            "updated_at": now,
                        }
                    )
                ],
                [
                    onboarding_audit(
                        actor.object_id, actor.tenant_id, "modelCatalog.acknowledged", event_id
                    )
                ],
            )
        return await self.get_event(actor, event_id)

    # -- decisions a person makes ----------------------------------------------------------------

    async def approve(self, actor: Actor, event_id: str, expected_digest: str) -> CatalogEventView:
        """Check live facts again, then start exactly the plan the administrator read."""

        event, plan = await self._planned(actor, event_id)
        if plan.status not in OPEN_PLAN_STATUSES:
            raise ConflictError("This plan isn't waiting for approval; reload it")
        resolution = await self._resolver.resolve(actor, plan.policy, event)
        blocked = resolution.blocked()
        if blocked or resolution.digest != expected_digest:
            await self._replace_resolution(actor, plan, resolution)
            if blocked:
                raise ConflictError(blocked[0].message, details={"reason": blocked[0].code})
            raise ConflictError(
                "Something changed since this plan was prepared. Nothing was deployed. Read the "
                "updated plan and approve it if it is still right.",
                details={"reason": "stalePlan"},
            )
        await self._begin(actor, plan, resolution, automatic=False)
        return await self.get_event(actor, event_id)

    async def dismiss(self, actor: Actor, event_id: str) -> CatalogEventView:
        _, plan = await self._planned(actor, event_id)
        if plan.status not in _DISMISSIBLE:
            raise ConflictError("This plan can't be dismissed now; reload it")
        await self._transition(actor, plan, PlanStatus.DISMISSED, "dismissed", None)
        return await self.get_event(actor, event_id)

    async def refresh(self, actor: Actor, event_id: str) -> CatalogEventView:
        """Work the plan out again from live facts and the policy as it is now."""

        event, plan = await self._planned(actor, event_id)
        if plan.status in {PlanStatus.APPLYING, PlanStatus.APPLIED}:
            raise ConflictError("This plan has started, so it can't be prepared again.")
        if _may_be_deployed(plan):
            raise ConflictError(
                "This plan's deployment was already sent. Continue the plan instead."
            )
        policy = await self._repository.get_policy(actor.tenant_id, plan.policy_id)
        if policy is not None and policy.enabled and not not_covered(policy, event):
            plan = plan.model_copy(
                update={"policy": _snapshot(policy), "policy_revision": policy.revision}
            )
        resolution = await self._resolver.resolve(actor, plan.policy, event)
        await self._transition(
            actor,
            plan.model_copy(
                update={
                    "resolution": resolution,
                    "steps": _steps(plan.policy),
                    "automatic": False,
                    "decided_by": None,
                    "decided_at": None,
                    "not_before": None,
                }
            ),
            PlanStatus.STAGED,
            "refreshed",
            None,
            notify=False,
        )
        return await self.get_event(actor, event_id)

    async def resume(self, actor: Actor, event_id: str) -> CatalogEventView:
        """Continue a plan that stopped after deploying. It never creates the deployment again.

        That includes one that was dismissed: its deployment is still there, so continuing is the
        only way to finish it.
        """

        _, plan = await self._planned(actor, event_id)
        if plan.status not in {PlanStatus.FAILED, PlanStatus.NEEDS_ATTENTION} and not (
            plan.status == PlanStatus.DISMISSED and _may_be_deployed(plan)
        ):
            raise ConflictError("This plan hasn't stopped; reload it")
        steps: list[PlanStep] = []
        for step in plan.steps:
            if step.status == "succeeded" or step.status == "pending":
                steps.append(step)
            elif step.kind == "deploy":
                if step.run_id is None or step.status == "failed":
                    raise ConflictError(
                        "The deployment itself failed. Check the plan again to start over."
                    )
                steps.append(
                    step.model_copy(
                        update={
                            "status": "running",
                            "started_at": self._clock(),
                            "refresh_retried": False,
                        }
                    )
                )
            else:
                # Plan and send again. The earlier run is finished, or a person checked it.
                steps.append(PlanStep(kind=step.kind, pool_intent=step.pool_intent))
        await self._transition(
            actor,
            plan.model_copy(
                update={
                    "steps": steps,
                    "automatic": False,
                    "decided_by": actor.object_id,
                    "decided_at": self._clock(),
                }
            ),
            PlanStatus.APPLYING,
            "continued",
            None,
        )
        self._runner.start(plan.tenant_id, plan.id)
        return await self.get_event(actor, event_id)

    async def _planned(self, actor: Actor, event_id: str) -> tuple[CatalogEvent, OnboardingPlan]:
        view = await self.get_event(actor, event_id)
        if view.plan is None:
            raise NotFoundError("This model has no onboarding plan")
        return view.event, view.plan

    # -- saving plans ----------------------------------------------------------------------------

    async def _transition(
        self,
        actor: Actor,
        plan: OnboardingPlan,
        status: PlanStatus,
        action: str,
        reason: str | None,
        *,
        notify: bool = True,
    ) -> OnboardingPlan:
        now = self._clock()
        updated = with_history(
            plan.model_copy(
                update={
                    "status": status,
                    "reason": reason,
                    "revision": plan.revision + 1 if plan.etag else plan.revision,
                    "updated_at": now,
                }
            ),
            actor.object_id,
            action,
            reason,
            now,
        )
        notification = plan_notification(updated, now) if notify else None
        await self._repository.save(
            [updated],
            [plan_audit(actor.object_id, updated, action)],
            [notification] if notification else [],
        )
        return updated

    async def _replace_resolution(
        self, actor: Actor, plan: OnboardingPlan, resolution: PlanResolution
    ) -> None:
        await self._transition(
            actor,
            plan.model_copy(update={"resolution": resolution, "not_before": None}),
            PlanStatus.STAGED,
            "refreshed",
            None,
            notify=False,
        )

    async def _begin(
        self, actor: Actor, plan: OnboardingPlan, resolution: PlanResolution, *, automatic: bool
    ) -> None:
        now = self._clock()
        await self._transition(
            actor,
            plan.model_copy(
                update={
                    "resolution": resolution,
                    "automatic": automatic,
                    "decided_by": actor.object_id,
                    "decided_at": now,
                    "not_before": None,
                }
            ),
            PlanStatus.APPLYING,
            "started" if automatic else "approved",
            None,
        )
        self._runner.start(plan.tenant_id, plan.id)

    # -- the scheduled pass ----------------------------------------------------------------------

    async def run_once(self) -> None:
        """One bounded pass: read catalogs that are due, then move plans along."""

        settings = await self.settings(self._tenant)
        endpoints = await self._watched(self._tenant)
        if settings.watch_enabled:
            await self._read_due(endpoints, settings)
        await self._catch_up(endpoints)
        await self._advance_plans(settings)

    async def _read_due(
        self, endpoints: Sequence[ModelEndpoint], settings: OnboardingSettings
    ) -> None:
        now = self._clock()
        interval = timedelta(hours=settings.watch_interval_hours)
        due: list[tuple[datetime, ModelEndpoint]] = []
        for endpoint in endpoints:
            latest, _ = await self._lifecycle.latest_reads(endpoint)
            if latest is not None:
                if latest.status == "running":
                    continue
                wait = interval if latest.status == "complete" else _RETRY_FAILED_READ
                if now - latest.started_at < wait:
                    continue
            due.append((latest.started_at if latest else datetime.min.replace(tzinfo=now.tzinfo),
                        endpoint))
        due.sort(key=lambda item: item[0])
        for _, endpoint in due[:READS_PER_PASS]:
            # The same hour gives the same request, so two workers share one read.
            hour = int(now.timestamp() // 3600)
            request_id = uuid5(NAMESPACE_URL, f"mosaic-catalog-watch|{endpoint.id}|{hour}")
            try:
                await self._lifecycle.discover(self._system, endpoint.id, request_id)
            except DomainError as error:
                logger.warning(
                    "model_catalog_read_failed", endpoint_id=endpoint.id, reason=error.message
                )

    async def _catch_up(self, endpoints: Sequence[ModelEndpoint]) -> None:
        """Save events a crash left out between a read and its events."""

        for endpoint in endpoints:
            complete, rows = await self._latest_rows(endpoint)
            if complete is None or complete.id in self._recorded:
                continue
            try:
                await self.record_events(endpoint, complete, rows)
            except ConflictError:
                # The read's own listener is saving the same events.
                continue
            self._recorded.add(complete.id)

    async def _latest_rows(
        self, endpoint: ModelEndpoint
    ) -> tuple[DiscoveryRun | None, list[DiscoveryRow]]:
        """The last complete read's rows, kept until a newer read replaces them."""

        _, complete = await self._lifecycle.latest_reads(endpoint)
        if complete is None:
            return None, []
        held = self._rows.get(endpoint.id)
        if held is None or held[0] != complete.id:
            held = complete.id, await self._lifecycle.rows(endpoint, complete)
            self._rows[endpoint.id] = held
        return complete, held[1]

    async def _advance_plans(self, settings: OnboardingSettings) -> None:
        (events, by_event), policies = await asyncio.gather(
            self._timeline(self._tenant), self._repository.list_policies(self._tenant)
        )
        enabled = [item for item in policies if item.enabled]
        deployed = await self._deployed_versions(events, by_event)
        cache, now, made = ReadCache(), self._clock(), 0
        for event in reversed(events):
            plan = by_event.get(event.id)
            try:
                if plan is None:
                    if made >= PLANS_PER_PASS or not self._open(event, now):
                        continue
                    if event.kind != "newDeploymentType" and event.proposal_id in deployed:
                        continue
                    if not await self._make_plan(event, enabled, cache):
                        continue
                    made += 1
                    plan = await self._repository.get_plan(event.tenant_id, _plan_id(event))
                    if plan is not None and plan.status == PlanStatus.WAITING:
                        await self._try_automatic(event, plan, enabled, settings, cache)
                elif plan.status == PlanStatus.APPLYING:
                    self._runner.start(plan.tenant_id, plan.id)
                elif plan.status == PlanStatus.NEEDS_ATTENTION:
                    await self._recheck(plan)
                elif plan.status in OPEN_PLAN_STATUSES:
                    if event.kind != "newDeploymentType" and event.proposal_id in deployed:
                        await self._transition(
                            self._system,
                            plan,
                            PlanStatus.SUPERSEDED,
                            "superseded",
                            f"Someone deployed it as {deployed[event.proposal_id]}.",
                        )
                    elif plan.status == PlanStatus.WAITING:
                        await self._try_automatic(event, plan, enabled, settings, cache)
            except ConflictError:
                # Someone else moved this plan. The next pass sees where it is.
                logger.info("model_onboarding_plan_changed", event_id=event.id)
            except DomainError as error:
                logger.warning(
                    "model_onboarding_plan_deferred", event_id=event.id, reason=error.message
                )

    async def _deployed_versions(
        self, events: Sequence[CatalogEvent], plans: dict[str, OnboardingPlan]
    ) -> dict[str, str]:
        """Versions the last read found deployed, for endpoints with something still open."""

        waiting = {
            event.endpoint_id
            for event in events
            if (plan := plans.get(event.id)) is None or plan.status in OPEN_PLAN_STATUSES
        }
        found: dict[str, str] = {}
        for endpoint in await self._watched(self._tenant):
            if endpoint.id not in waiting:
                continue
            for row in (await self._latest_rows(endpoint))[1]:
                if row.deployments:
                    found[row.proposal_id] = row.deployments[0].name
        return found

    async def _make_plan(
        self, event: CatalogEvent, policies: Sequence[OnboardingPolicy], cache: ReadCache
    ) -> bool:
        covering = [item for item in policies if not not_covered(item, event)]
        if not covering:
            return False
        # Asking first beats automatic, then the oldest policy. One event gets one plan.
        policy = min(
            covering, key=lambda item: (item.mode != "stageForApproval", item.created_at, item.id)
        )
        resolution = await self._resolver.resolve(self._system, policy, event, cache)
        now = self._clock()
        automatic = policy.mode == "autoApply"
        plan = OnboardingPlan(
            id=_plan_id(event),
            tenant_id=event.tenant_id,
            event_id=event.id,
            endpoint_id=event.endpoint_id,
            model=event.model,
            policy_id=policy.id,
            policy_revision=policy.revision,
            policy=_snapshot(policy),
            status=PlanStatus.WAITING if automatic else PlanStatus.STAGED,
            not_before=earliest_start(policy, event, now) if automatic else None,
            resolution=resolution,
            steps=_steps(policy),
            created_at=now,
        )
        reason = None
        if others := [item for item in covering if item.id != policy.id]:
            names = ", ".join(item.name for item in others)
            if automatic:
                plan.status, plan.not_before = PlanStatus.STAGED, None
                reason = overlap_reason(policy.name, others, event)
            else:
                plan.resolution.checks.append(
                    PlanCheck(
                        code="policiesOverlap",
                        result="review",
                        message=f"{names} also covers this model. This plan follows "
                        f"{policy.name}."[:1000],
                    )
                )
        await self._transition(self._system, plan, plan.status, "prepared", reason)
        return True

    async def _try_automatic(
        self,
        event: CatalogEvent,
        plan: OnboardingPlan,
        policies: Sequence[OnboardingPolicy],
        settings: OnboardingSettings,
        cache: ReadCache,
    ) -> None:
        """Start an automatic plan if every limit is met right now."""

        now = self._clock()
        if not settings.automation_enabled:
            await self._hand_over(plan, "Automatic deployment is turned off.")
            return
        if not self._hosting_verified:
            await self._hand_over(plan, "The API isn't set up to be always running.")
            return
        policy = next((item for item in policies if item.id == plan.policy_id), None)
        if policy is None or policy.mode != "autoApply" or not_covered(policy, event):
            await self._hand_over(
                plan, "Its policy was changed, turned off or deleted, so nothing ran automatically."
            )
            return
        edited = policy.revision != plan.policy_revision
        if edited:
            plan = plan.model_copy(
                update={
                    "policy": _snapshot(policy),
                    "policy_revision": policy.revision,
                    "steps": _steps(policy),
                }
            )
        # A policy turned on since the plan was made may cover the model too.
        others = [item for item in policies if item.id != policy.id]
        if (overlap := overlap_reason(policy.name, others, event)) is not None:
            await self._hand_over(plan, overlap)
            return
        start = earliest_start(policy, event, now)
        if start > now:
            if edited or plan.not_before != start:
                await self._wait(plan, start)
            return
        plans = await self._repository.list_plans(self._tenant)
        if any(
            item.endpoint_id == plan.endpoint_id and item.status == PlanStatus.APPLYING
            for item in plans
        ):
            return
        resolution = await self._resolver.resolve(self._system, policy, event, cache)
        plan = plan.model_copy(update={"resolution": resolution})
        blocked = resolution.blocked()
        if blocked and all(item.code == ACCOUNT_BUSY for item in blocked):
            await self._wait(plan, retry_after(now))
            return
        if stops := automatic_stops(policy, resolution, plans, now):
            listed = {item.code for item in resolution.checks}
            shown = resolution.model_copy(
                update={
                    "checks": [
                        *resolution.checks,
                        *(item for item in stops if item.code not in listed),
                    ]
                }
            )
            await self._hand_over(
                plan.model_copy(update={"resolution": shown}), stops[0].message
            )
            return
        await self._begin(self._system, plan, resolution, automatic=True)

    async def _wait(self, plan: OnboardingPlan, until: datetime) -> None:
        await self._transition(
            self._system,
            plan.model_copy(update={"not_before": until}),
            PlanStatus.WAITING,
            "waiting",
            None,
        )

    async def _hand_over(self, plan: OnboardingPlan, reason: str) -> None:
        """Leave an automatic plan for a person. It never becomes automatic again by itself."""

        await self._transition(
            self._system,
            plan.model_copy(update={"not_before": None}),
            PlanStatus.STAGED,
            "handedOver",
            reason,
        )

    async def _recheck(self, plan: OnboardingPlan) -> None:
        """Continue once someone has reconciled an unconfirmed deployment."""

        step = plan.step("deploy")
        if step is None or step.status != "needsAttention" or step.run_id is None:
            return
        executor = await self._resolver.executor_for(plan.tenant_id, plan.endpoint_id)
        run = await executor.get_run(self._runner.actor(plan), plan.endpoint_id, step.run_id)
        if run.status in {DeploymentRunStatus.RUNNING, DeploymentRunStatus.INTERRUPTED} or (
            run.status == DeploymentRunStatus.SUCCEEDED and run.refresh_status != "succeeded"
        ):
            return
        steps = [
            item.model_copy(
                update={"status": "running", "started_at": self._clock(), "message": None}
            )
            if item.kind == "deploy"
            else item
            for item in plan.steps
        ]
        await self._transition(
            self._system,
            plan.model_copy(update={"steps": steps}),
            PlanStatus.APPLYING,
            "continued",
            "The deployment's outcome is confirmed now.",
        )
        self._runner.start(plan.tenant_id, plan.id)


def _plan_id(event: CatalogEvent) -> str:
    return deterministic_id("onboardingplan", event.tenant_id, event.id)


def _may_be_deployed(plan: OnboardingPlan) -> bool:
    """Whether the plan's deployment exists, or may: it was sent and not refused."""

    deploy = plan.step("deploy")
    return (
        deploy is not None
        and deploy.status != "failed"
        and (deploy.status == "succeeded" or deploy.run_id is not None)
    )


def _snapshot(policy: OnboardingPolicyInput) -> OnboardingPolicyInput:
    return OnboardingPolicyInput.model_validate(
        policy.model_dump(include=set(OnboardingPolicyInput.model_fields))
    )


def _steps(policy: OnboardingPolicyInput) -> list[PlanStep]:
    steps = [PlanStep(kind="deploy")]
    if policy.exposure.kind == "publication":
        steps.append(PlanStep(kind="publish"))
    elif policy.exposure.kind == "pool":
        steps.append(PlanStep(kind="joinPool"))
    return steps


def _view(event: CatalogEvent, plan: OnboardingPlan | None) -> CatalogEventView:
    outcome: EventOutcome = "acknowledged" if event.acknowledged_at else "reported"
    if plan is not None:
        outcome = cast(EventOutcome, str(plan.status))
    return CatalogEventView(event=event, outcome=outcome, plan=plan)



def build_model_onboarding(
    repository: ModelOnboardingRepository,
    *,
    tenant_id: str,
    lifecycle: ModelLifecycleService,
    endpoints: ModelEndpointRepository,
    gateways: GatewayRepository,
    environments: EnvironmentRepository,
    executors: tuple[DeploymentExecutor, ...],
    pricing: PricingService,
    publishing: PublishingService,
    pools: ModelPoolService,
    hosting_verified: bool,
    clock: Callable[[], datetime] = utc_now,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ModelOnboardingService:
    resolver = OnboardingResolver(
        endpoints=endpoints,
        gateways=gateways,
        environments=environments,
        executors=executors,
        pricing=pricing,
        clock=clock,
    )
    return ModelOnboardingService(
        repository,
        tenant_id=tenant_id,
        lifecycle=lifecycle,
        endpoints=endpoints,
        environments=environments,
        resolver=resolver,
        runner=OnboardingRunner(
            repository,
            coordination=gateways,
            resolver=resolver,
            publishing=publishing,
            pools=pools,
            clock=clock,
            sleep=sleep,
        ),
        hosting_verified=hosting_verified,
        clock=clock,
    )
