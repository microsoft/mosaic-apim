"""Run an approved or automatic onboarding plan, one saved step at a time.

Every write goes through the reviewed service that already owns it. What this adds is order and
memory: the plan is saved before each write that uses it, so a restart continues from what was
recorded, and a write whose outcome isn't known is never sent again.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import structlog

from mosaic_api.domain import (
    PublicationCreate,
    PublicationStatus,
    PublishRun,
    PublishRunStatus,
    VerdictLevel,
    new_id,
    publication_id,
    utc_now,
)
from mosaic_api.errors import ConflictError, DomainError, NotFoundError
from mosaic_api.model_deployments import DeploymentRunStatus
from mosaic_api.model_onboarding import (
    ONBOARDING_SYSTEM_ACTOR,
    OnboardingPlan,
    PlanStatus,
    PlanStep,
)
from mosaic_api.model_pools import ModelPool, ModelPoolUpdate, PoolMemberSpec, PoolModelSpec
from mosaic_api.repositories import GatewayRepository
from mosaic_api.repositories.model_onboarding import ModelOnboardingRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_pools import (
    ModelPoolService,
    authored_digest,
    has_unapplied_changes,
    intent_digest,
    model_specs,
)
from mosaic_api.services.onboarding_records import plan_audit, plan_notification, with_history
from mosaic_api.services.onboarding_resolution import (
    ACCOUNT_BUSY,
    OnboardingResolver,
    automatic_stops,
)
from mosaic_api.services.onboarding_rules import earliest_start, overlap_reason
from mosaic_api.services.publishing import PublishingService

logger = structlog.get_logger()

_LEASE_SECONDS = 300
# Longer than the deployment service waits for Azure and reads the result back, so this only ends
# a wait nobody is working on any more.
_DEPLOYMENT_PATIENCE = timedelta(hours=1)
_FINISHED_PUBLISH = {PublishRunStatus.FAILED, PublishRunStatus.ROLLED_BACK}
_LOST_PUBLISH = {PublishRunStatus.ROLLBACK_FAILED, PublishRunStatus.INTERRUPTED}


class AutomationStopped(ConflictError):
    """An automatic plan may no longer write. Raised before the write, so nothing was sent."""


class OnboardingRunner:
    def __init__(
        self,
        repository: ModelOnboardingRepository,
        *,
        coordination: GatewayRepository,
        resolver: OnboardingResolver,
        publishing: PublishingService,
        pools: ModelPoolService,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_seconds: float = 3,
        max_polls: int = 1200,
    ) -> None:
        self._repository = repository
        self._coordination = coordination
        self._resolver = resolver
        self._publishing = publishing
        self._pools = pools
        self._clock = clock
        self._sleep = sleep
        self._poll_seconds = poll_seconds
        self._max_polls = max_polls
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def aclose(self) -> None:
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def wait_for_idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks.values()), return_exceptions=True)

    def start(self, tenant_id: str, plan_id: str) -> None:
        """Continue a plan in this process unless it already is."""

        if plan_id in self._tasks:
            return
        task = asyncio.create_task(self._supervise(tenant_id, plan_id), name=f"onboard:{plan_id}")
        self._tasks[plan_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(plan_id, None))

    async def _supervise(self, tenant_id: str, plan_id: str) -> None:
        try:
            await self.drive(tenant_id, plan_id)
        except Exception:
            # The plan stays ``applying`` with what it recorded, and the next pass continues it.
            logger.exception("model_onboarding_plan_interrupted", plan_id=plan_id)

    async def drive(self, tenant_id: str, plan_id: str) -> OnboardingPlan | None:
        """Advance the plan until it stops, holding a lease so only one worker does."""

        scope, owner = f"modelOnboardingPlan:{plan_id}", new_id("lease")
        try:
            await self._coordination.acquire_scope_lease(
                tenant_id, scope, owner, lease_seconds=_LEASE_SECONDS
            )
        except ConflictError:
            return None
        try:
            plan: OnboardingPlan | None = None
            for _ in range(self._max_polls):
                plan = await self._repository.get_plan(tenant_id, plan_id)
                if plan is None or plan.status != PlanStatus.APPLYING:
                    return plan
                await self._coordination.renew_scope_lease(
                    tenant_id, scope, owner, lease_seconds=_LEASE_SECONDS
                )
                if not await self.advance(plan):
                    await self._sleep(self._poll_seconds)
            return plan
        finally:
            await self._coordination.release_scope_lease(tenant_id, scope, owner)

    async def advance(self, plan: OnboardingPlan) -> bool:
        """Do the next thing the plan needs. False when it is waiting on the provider."""

        step = next((item for item in plan.steps if item.status != "succeeded"), None)
        if step is None:
            await self._move(plan, PlanStatus.APPLIED, "applied", None, completed=True)
            return True
        if step.status == "pending":
            await self._save(plan, step, status="running", started_at=self._clock(), message=None)
            return True
        if step.kind == "deploy":
            return await self._deploy(plan, step)
        if step.kind == "publish":
            return await self._publish(plan, step)
        return await self._join_pool(plan, step)

    @staticmethod
    def actor(plan: OnboardingPlan) -> Actor:
        return Actor(
            tenant_id=plan.tenant_id, object_id=plan.decided_by or ONBOARDING_SYSTEM_ACTOR
        )

    # -- saving ---------------------------------------------------------------------------------

    async def _save(self, plan: OnboardingPlan, step: PlanStep, **changes: object) -> None:
        """Record progress. Fails if another worker recorded something first."""

        changed = step.model_copy(update=changes)
        updated = plan.model_copy(
            update={
                "steps": [changed if item.kind == step.kind else item for item in plan.steps],
                "updated_at": self._clock(),
            }
        )
        actor = self.actor(plan).object_id
        action = "stepSucceeded" if changed.status == "succeeded" else "stepRecorded"
        if changed.status == "succeeded":
            updated = with_history(
                updated, actor, f"{step.kind}Succeeded", changed.message, self._clock()
            )
        await self._repository.save([updated], [plan_audit(actor, updated, action)])

    async def _move(
        self,
        plan: OnboardingPlan,
        status: PlanStatus,
        action: str,
        reason: str | None,
        *,
        step: PlanStep | None = None,
        completed: bool = False,
    ) -> None:
        now = self._clock()
        steps = plan.steps
        if step is not None:
            steps = [step if item.kind == step.kind else item for item in plan.steps]
        actor = self.actor(plan).object_id
        updated = with_history(
            plan.model_copy(
                update={
                    "status": status,
                    "reason": reason[:1000] if reason else None,
                    "steps": steps,
                    "completed_at": now if completed else None,
                    "revision": plan.revision + 1,
                    "updated_at": now,
                }
            ),
            actor,
            action,
            reason,
            now,
        )
        notification = plan_notification(updated, now)
        await self._repository.save(
            [updated],
            [plan_audit(actor, updated, action)],
            [notification] if notification else [],
        )

    async def _fail(self, plan: OnboardingPlan, step: PlanStep, message: str) -> bool:
        await self._move(
            plan,
            PlanStatus.FAILED,
            "failed",
            message,
            step=step.model_copy(
                update={
                    "status": "failed",
                    "message": message[:1000],
                    "completed_at": self._clock(),
                }
            ),
        )
        return True

    async def _ask(self, plan: OnboardingPlan, step: PlanStep, message: str) -> bool:
        await self._move(
            plan,
            PlanStatus.NEEDS_ATTENTION,
            "needsAttention",
            message,
            step=step.model_copy(update={"status": "needsAttention", "message": message[:1000]}),
        )
        return True

    async def _back_to_staged(self, plan: OnboardingPlan, step: PlanStep, message: str) -> bool:
        """Nothing was written, so the plan goes back to a person with what stopped it."""

        await self._move(
            plan.model_copy(update={"decided_by": None, "decided_at": None, "automatic": False}),
            PlanStatus.STAGED,
            "returned",
            message,
            step=PlanStep(kind=step.kind),
        )
        return True

    async def _halted(self, plan: OnboardingPlan) -> str | None:
        """Why an automatic plan may not make its next write, or None when it may.

        Turning automation or the policy off stops what hasn't been sent, not only what hasn't
        started. A plan a person approved isn't affected.
        """

        if not plan.automatic:
            return None
        settings, policy = await asyncio.gather(
            self._repository.get_settings(plan.tenant_id),
            self._repository.get_policy(plan.tenant_id, plan.policy_id),
        )
        if settings is None or not settings.automation_enabled:
            return "Automatic deployment was turned off."
        if policy is None or not policy.enabled or policy.revision != plan.policy_revision:
            return "Its policy was changed, turned off or deleted."
        return None

    def _switches(self, plan: OnboardingPlan) -> Callable[[], Awaitable[None]]:
        """For a gateway write: refuse once automation or the policy is off."""

        async def authorize() -> None:
            if (halted := await self._halted(plan)) is not None:
                raise AutomationStopped(halted)

        return authorize

    def _limits(self, plan: OnboardingPlan) -> Callable[[], Awaitable[None]]:
        """For the deployment: refuse unless everything that let the plan start still holds.

        A plan can be continued long after it started, by an API that restarted. A plan a person
        approved isn't held to the policy's limits.
        """

        async def authorize() -> None:
            if not plan.automatic:
                return
            event, policy = await asyncio.gather(
                self._repository.get_event(plan.tenant_id, plan.event_id),
                self._repository.get_policy(plan.tenant_id, plan.policy_id),
            )
            if event is None or policy is None:
                raise AutomationStopped("Its policy was changed, turned off or deleted.")
            resolution = await self._resolver.resolve(
                self.actor(plan), policy, event, reviewed=plan.resolution.configuration
            )
            policies, plans = await asyncio.gather(
                self._repository.list_policies(plan.tenant_id),
                self._repository.list_plans(plan.tenant_id),
            )
            # Read last, so nothing slow comes between the switches and the write.
            if (halted := await self._halted(plan)) is not None:
                raise AutomationStopped(halted)
            now = self._clock()
            others = [item for item in policies if item.id != policy.id]
            if (overlap := overlap_reason(policy.name, others, event)) is not None:
                raise AutomationStopped(overlap)
            if earliest_start(policy, event, now) > now:
                raise AutomationStopped("It's outside the hours its policy allows.")
            for check in automatic_stops(policy, resolution, plans, now, besides=plan.id):
                # The account's own lock is this deployment's. The service refuses another's.
                if check.code != ACCOUNT_BUSY:
                    raise AutomationStopped(check.message)

        return authorize

    # -- deploy ---------------------------------------------------------------------------------

    async def _deploy(self, plan: OnboardingPlan, step: PlanStep) -> bool:
        actor = self.actor(plan)
        executor = await self._resolver.executor_for(plan.tenant_id, plan.endpoint_id)
        configuration = plan.resolution.configuration
        assert configuration is not None
        if step.reviewed_plan_id is None:
            try:
                reviewed = await executor.plan(actor, plan.endpoint_id, configuration)
            except DomainError as error:
                return await self._back_to_staged(plan, step, error.message)
            await self._save(plan, step, reviewed_plan_id=reviewed.id)
            return True
        if step.run_id is None:
            try:
                # Idempotent for this deployment plan: after a restart it returns the same run,
                # whatever the limits say now, because that run may already have written.
                run = await executor.apply(
                    actor,
                    plan.endpoint_id,
                    step.reviewed_plan_id,
                    authorize=self._limits(plan),
                )
            except DomainError as error:
                # Apply raises only before its write. A write always leaves a run to read.
                return await self._back_to_staged(plan, step, error.message)
            await self._save(plan, step, run_id=run.id)
            return True
        run = await executor.get_run(actor, plan.endpoint_id, step.run_id)
        now = self._clock()
        abandoned = now - (step.started_at or now) >= _DEPLOYMENT_PATIENCE
        if run.status == DeploymentRunStatus.RUNNING:
            if not abandoned:
                return False
            return await self._ask(
                plan,
                step,
                "The provider hasn't confirmed the deployment. Open Deployment history on the "
                "endpoint and check its outcome. MOSAIC won't create it again.",
            )
        if run.status == DeploymentRunStatus.INTERRUPTED:
            return await self._ask(
                plan,
                step,
                f"The deployment's outcome isn't confirmed. {run.error or ''} Open Deployment "
                "history on the endpoint and check it. MOSAIC won't create it again.",
            )
        if run.status == DeploymentRunStatus.FAILED:
            message = run.error or "The provider refused the deployment."
            if not run.write_attempted:
                return await self._back_to_staged(plan, step, message)
            return await self._fail(plan, step, message)
        # Deployed. The next step needs it in the inventory.
        name = configuration.deployment_name
        if run.refresh_status in {"running", "notStarted"}:
            if not abandoned:
                return False
            return await self._ask(
                plan,
                step,
                f"{name} is deployed, but MOSAIC didn't finish reading it back. Open Deployment "
                "history on the endpoint to recover the refresh.",
            )
        if run.refresh_status == "failed" and len(plan.steps) > 1:
            if step.refresh_retried:
                return await self._ask(
                    plan,
                    step,
                    f"{name} is deployed, but MOSAIC can't read it back. "
                    f"{run.refresh_error or ''} Sync the endpoint, then continue.",
                )
            await self._save(plan, step, refresh_retried=True)
            await executor.retry_refresh(actor, plan.endpoint_id, run.id)
            return True
        await self._save(
            plan,
            step,
            status="succeeded",
            completed_at=now,
            message=f"Deployed as {name}.",
        )
        return True

    # -- publish --------------------------------------------------------------------------------

    async def _publish(self, plan: OnboardingPlan, step: PlanStep) -> bool:
        actor = self.actor(plan)
        configuration, exposure = plan.resolution.configuration, plan.resolution.exposure
        choice = exposure.publication
        assert configuration is not None and choice is not None
        name = configuration.deployment_name
        target = publication_id(plan.tenant_id, choice.gateway_id, plan.endpoint_id, name)
        if step.run_id is not None:
            return await self._follow(
                plan, step, await self._publishing.get_run(actor, step.run_id), "published"
            )
        if step.apply_sent:
            return await self._adopt_run(plan, step, target)
        if step.reviewed_plan_id is None:
            try:
                problem, reviewed_id = await self._review_publication(plan, target)
            except DomainError as error:
                problem, reviewed_id = (
                    f"{name} is deployed, but publishing it stopped. {error.message}",
                    None,
                )
            if problem is not None:
                return await self._fail(plan, step, problem)
            if reviewed_id is None:
                await self._save(
                    plan,
                    step,
                    status="succeeded",
                    completed_at=self._clock(),
                    message=f"Already published on {exposure.gateway_name}.",
                )
                return True
            await self._save(plan, step, reviewed_plan_id=reviewed_id, target_id=target)
            return True
        # Saved first: a run's ID is random, so a restart must know that one may exist.
        await self._save(plan, step, apply_sent=True)
        saved = await self._reload(plan)
        sent = _step(saved, step)
        try:
            run = await self._publishing.apply(
                actor, target, step.reviewed_plan_id, authorize=self._switches(plan)
            )
        except AutomationStopped as error:
            return await self._ask(
                saved,
                sent.model_copy(update={"apply_sent": False}),
                f"{name} is deployed but not published. {error.message} Continue to publish it.",
            )
        except DomainError as error:
            # Apply raises only before it writes to the gateway.
            return await self._fail(
                saved,
                sent.model_copy(update={"apply_sent": False}),
                f"{name} is deployed, but publishing it stopped. {error.message}",
            )
        await self._save(saved, sent, run_id=run.id)
        return True

    async def _review_publication(
        self, plan: OnboardingPlan, target: str
    ) -> tuple[str | None, str | None]:
        """A problem, or the reviewed plan's ID. Neither when it is already published."""

        actor = self.actor(plan)
        configuration, choice = plan.resolution.configuration, plan.resolution.exposure.publication
        assert configuration is not None and choice is not None
        name = configuration.deployment_name
        try:
            current = await self._publishing.get_publication(actor, target)
        except NotFoundError:
            current = None
        if (
            current is not None
            and current.has_applied_api()
            and current.status == PublicationStatus.PUBLISHED
        ):
            return None, None
        if current is None or not current.resources:
            problem = await self._unpublishable(actor, plan, choice.gateway_id, name)
            if problem is not None:
                return problem, None
            await self._publishing.create(
                actor,
                PublicationCreate(
                    gateway_id=choice.gateway_id,
                    model_endpoint_id=plan.endpoint_id,
                    deployment_name=name,
                    enforcement=choice.enforcement(),
                    governed_access=choice.access(),
                ),
            )
        elif (current.enforcement, current.governed_access) != (
            choice.enforcement(),
            choice.access(),
        ):
            # Part of it is on the gateway already, set up by someone with other limits.
            return (
                f"{name} is deployed, and someone started publishing it with different limits or "
                "access. Finish that under Published models, then continue."
            ), None
        reviewed = await self._publishing.plan(actor, target)
        if reviewed.executable is False:
            reasons = " ".join(reviewed.execution_blocked_reasons)
            return f"{name} is deployed, but it can't be published. {reasons}", None
        return None, reviewed.id

    async def _unpublishable(
        self, actor: Actor, plan: OnboardingPlan, gateway_id: str, name: str
    ) -> str | None:
        """Why this deployment can't be published as the plan says, or None when it can."""

        candidate = next(
            (
                item
                for item in await self._publishing.publishable_models(actor, gateway_id)
                if item.model_endpoint_id == plan.endpoint_id and item.deployment_name == name
            ),
            None,
        )
        if candidate is None:
            return f"{name} is deployed, but MOSAIC hasn't read it yet. Sync the endpoint."
        if not candidate.publishable:
            return (
                f"{name} is deployed, but it can't be published. "
                f"{candidate.unpublishable_reason or ''}"
            )
        if not candidate.token_limits_supported:
            # Whoever decided this plan decided on its limit. Without one it's another decision.
            return (
                f"{name} is deployed, but this gateway can't apply the plan's token limit to it. "
                "If it's fine without one, publish it yourself under Published models, then "
                "continue."
            )
        if plan.automatic:
            # A person reads these before publishing. Automation stops at them instead.
            if candidate.environment_verdict.level != VerdictLevel.ALLOWED:
                return f"{name} is deployed. {candidate.environment_verdict.reason}"
            access = candidate.runtime_access
            if access is not None and access.checked_at and not access.can_invoke:
                return (
                    f"{name} is deployed, but the gateway's identity can't call this endpoint. "
                    "Grant it access, then continue."
                )
        return None

    async def _adopt_run(self, plan: OnboardingPlan, step: PlanStep, target: str) -> bool:
        """An apply was sent before a restart. Find its run, or ask; never send another."""

        actor = self.actor(plan)
        try:
            if step.kind == "publish":
                record = await self._publishing.get_publication(actor, target)
                run = (
                    await self._publishing.get_run(actor, record.last_run_id)
                    if record.last_run_id
                    else None
                )
            else:
                pool = await self._pools.get_pool(actor, target)
                run = (
                    await self._pools.get_run(actor, target, pool.last_run_id)
                    if pool.last_run_id
                    else None
                )
        except NotFoundError:
            run = None
        if run is not None and run.plan_id == step.reviewed_plan_id:
            await self._save(plan, step, run_id=run.id)
            return True
        return await self._ask(
            plan,
            step,
            "MOSAIC restarted while sending this change to the gateway, and can't tell whether it "
            "arrived. Check it on the gateway, then continue.",
        )

    async def _follow(
        self, plan: OnboardingPlan, step: PlanStep, run: PublishRun, done: str
    ) -> bool:
        exposure = plan.resolution.exposure
        where = exposure.gateway_name if done == "published" else exposure.pool_name
        if run.status == PublishRunStatus.RUNNING:
            return False
        errors = "; ".join(run.errors) or "The run has the details."
        if run.status in _LOST_PUBLISH:
            return await self._ask(
                plan, step, f"The change to {where} needs recovery. {errors}"
            )
        if run.status in _FINISHED_PUBLISH:
            return await self._fail(
                plan, step, f"The model is deployed, but {where} refused the change. {errors}"
            )
        message = f"Published on {where}." if done == "published" else f"Added to {where}."
        if step.message and done != "published":
            message = step.message
        await self._save(
            plan, step, status="succeeded", completed_at=self._clock(), message=message
        )
        return True

    # -- pool -----------------------------------------------------------------------------------

    async def _join_pool(self, plan: OnboardingPlan, step: PlanStep) -> bool:
        actor = self.actor(plan)
        configuration, exposure = plan.resolution.configuration, plan.resolution.exposure
        assert configuration is not None and exposure.pool_id is not None
        pool_id, name = exposure.pool_id, configuration.deployment_name
        if step.run_id is not None:
            run = await self._pools.get_run(actor, pool_id, step.run_id)
            return await self._follow(plan, step, run, "pooled")
        if step.apply_sent:
            return await self._adopt_run(plan, step, pool_id)
        pool = await self._pools.get_pool(actor, pool_id)
        pending = has_unapplied_changes(pool)
        if not pending and (plan.endpoint_id, name.casefold()) in {
            (member.model_endpoint_id, member.deployment_name.casefold())
            for model in pool.models
            for member in model.members
        }:
            await self._save(
                plan,
                step,
                status="succeeded",
                completed_at=self._clock(),
                message=step.message or f"{pool.display_name} already has it.",
            )
            return True
        if (halted := await self._halted(plan)) is not None:
            return await self._ask(
                plan,
                step,
                f"{name} is deployed, but the pool isn't updated. {halted} Continue to finish it.",
            )
        if step.pool_intent is None:
            if pending:
                return await self._ask(
                    plan,
                    step,
                    f"{name} is deployed. {pool.display_name} has saved changes nobody has "
                    "applied, so MOSAIC left the pool alone. Apply or undo them, then continue.",
                )
            specs, message = self._pool_specs(plan, pool)
            try:
                changed = await self._pools.update(
                    actor,
                    pool_id,
                    ModelPoolUpdate(models=specs),
                    expected=authored_digest(pool),
                )
            except DomainError as error:
                return await self._pool_stopped(plan, step, name, error)
            await self._save(
                plan,
                step,
                pool_intent=intent_digest(changed),
                target_id=pool_id,
                message=message,
            )
            return True
        if step.reviewed_plan_id is None:
            try:
                reviewed = await self._pools.plan(actor, pool_id)
            except DomainError as error:
                return await self._pool_stopped(plan, step, name, error)
            await self._save(plan, step, reviewed_plan_id=reviewed.id)
            return True
        if intent_digest(pool) != step.pool_intent:
            return await self._ask(
                plan,
                step,
                f"{name} is deployed and saved in {pool.display_name}, but someone changed the "
                "pool before it was applied. Review the pool and apply it there.",
            )
        await self._save(plan, step, apply_sent=True)
        saved = await self._reload(plan)
        sent = _step(saved, step)
        try:
            run = await self._pools.apply(
                actor, pool_id, step.reviewed_plan_id, authorize=self._switches(plan)
            )
        except AutomationStopped as error:
            return await self._ask(
                saved,
                sent.model_copy(update={"apply_sent": False}),
                f"{name} is deployed and saved in {pool.display_name}, but not applied. "
                f"{error.message} Continue to finish it.",
            )
        except DomainError as error:
            return await self._pool_stopped(
                saved, sent.model_copy(update={"apply_sent": False}), name, error
            )
        await self._save(saved, sent, run_id=run.id)
        return True

    async def _pool_stopped(
        self, plan: OnboardingPlan, step: PlanStep, name: str, error: DomainError
    ) -> bool:
        return await self._fail(
            plan, step, f"{name} is deployed, but adding it to the pool stopped. {error.message}"
        )

    @staticmethod
    def _pool_specs(plan: OnboardingPlan, pool: ModelPool) -> tuple[list[PoolModelSpec], str]:
        """The pool's models with this deployment added, and what to say about it.

        A model the pool already serves gains a drained member, so nothing sends it traffic until
        a person turns it on. Otherwise the pool gains a model of its own, which nobody has a
        grant for.
        """

        exposure, configuration = plan.resolution.exposure, plan.resolution.configuration
        assert configuration is not None
        name = configuration.deployment_name
        specs = model_specs(pool)
        served = next(
            (
                item
                for item in specs
                if exposure.joins_existing_model and item.public_name == exposure.pool_model_name
            ),
            None,
        )
        if served is not None:
            served.members.append(
                PoolMemberSpec(
                    model_endpoint_id=plan.endpoint_id, deployment_name=name, drained=True
                )
            )
            return specs, (
                f"Added to {served.public_name} in {pool.display_name}, drained. It takes no "
                "traffic until someone turns it on."
            )
        member = PoolMemberSpec(model_endpoint_id=plan.endpoint_id, deployment_name=name)
        specs.append(PoolModelSpec(public_name=name, members=[member]))
        return specs, f"Added to {pool.display_name} as {name}."

    async def _reload(self, plan: OnboardingPlan) -> OnboardingPlan:
        found = await self._repository.get_plan(plan.tenant_id, plan.id)
        if found is None:
            raise NotFoundError("The onboarding plan was not found")
        return found


def _step(plan: OnboardingPlan, step: PlanStep) -> PlanStep:
    found = plan.step(step.kind)
    assert found is not None
    return found
