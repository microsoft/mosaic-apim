"""Approves, checks again and dismisses the adds that wait for a person. See ADR 0058.

Only approving changes a cost center. The others save only the add, over the version that was read.
"""

import asyncio
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog

from mosaic_api.budgets import budget_id
from mosaic_api.cost_centers import (
    CostCenter,
    CostCenterResourceAccessMode,
    exact_resource_key,
)
from mosaic_api.domain import utc_now
from mosaic_api.errors import ConflictError, NotFoundError
from mosaic_api.model_adoption import (
    ADOPTION_INTEGRATION,
    OPEN_ADOPTIONS,
    Adoption,
    AdoptionApproval,
    AdoptionCheck,
    AdoptionDecision,
    AdoptionDismissal,
    AdoptionOutcome,
    AdoptionStatus,
    CopiedLimits,
)
from mosaic_api.notifications import (
    NotificationAudience,
    NotificationEvent,
    NotificationEventType,
    NotificationSubject,
    NotificationTemplateData,
)
from mosaic_api.repositories import (
    BudgetRepository,
    CostCenterRepository,
    GatewayRepository,
)
from mosaic_api.repositories.model_adoption import CHANGED, ModelAdoptionRepository
from mosaic_api.services.adoption_rules import (
    LIMIT_CHECKS,
    Proposal,
    has_settings,
    rule_limits,
    rule_since,
    with_decision,
    with_history,
    with_model_added,
)
from mosaic_api.services.cost_centers import (
    cost_center_audit,
    load_book,
    stored_cost_center,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.model_access import leased_write
from mosaic_api.services.model_adoption import ModelAdoptionService, adoption_audit
from mosaic_api.services.model_classes import ADOPTION_SCOPE
from mosaic_api.services.notification_events import build_notification_event

logger = structlog.get_logger()

# Someone edited the cost center or the add between the read and the write.
APPROVAL_TRIES = 3


@dataclass(frozen=True)
class _Look:
    """An add, checked again but not saved."""

    adoption: Adoption
    # As it was read. None when it's gone.
    center: CostCenter | None
    # Why it has lost its point, if it has.
    superseded: str = ""


class AdoptionReviewService:
    def __init__(
        self,
        repository: ModelAdoptionRepository,
        *,
        adoption: ModelAdoptionService,
        centers: CostCenterRepository,
        gateways: GatewayRepository,
        budgets: BudgetRepository,
        entitlements: EntitlementService,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._adoption = adoption
        self._centers = centers
        self._gateways = gateways
        self._budgets = budgets
        self._entitlements = entitlements
        self._clock = clock

    async def list_adoptions(
        self,
        actor: Actor,
        *,
        statuses: Collection[AdoptionStatus] = (),
        cost_center_id: str | None = None,
        skip: int = 0,
    ) -> list[Adoption]:
        """The newest first. Without a status, those that still wait for someone."""

        return await self._repository.list_adoptions(
            actor.tenant_id,
            statuses=statuses or OPEN_ADOPTIONS,
            cost_center_id=cost_center_id,
            skip=skip,
        )

    async def get(self, actor: Actor, adoption_id: str) -> Adoption:
        found = await self._repository.get_adoption(actor.tenant_id, adoption_id)
        if found is None:
            raise NotFoundError("MOSAIC has no such add", details={"id": adoption_id})
        return found

    async def _open(self, actor: Actor, adoption_id: str) -> Adoption:
        adoption = await self.get(actor, adoption_id)
        if adoption.status not in OPEN_ADOPTIONS:
            raise ConflictError(
                "This is no longer waiting for anyone.",
                details={"reason": "notHeld", "status": str(adoption.status)},
            )
        return adoption

    async def dismiss(
        self, actor: Actor, adoption_id: str, payload: AdoptionDismissal
    ) -> Adoption:
        """Decide against it. It works with the switch off too, and nothing else changes."""

        adoption = await self._open(actor, adoption_id)
        now = self._clock()
        return await self._save(
            actor,
            with_history(adoption, now, actor.object_id, "dismissed", payload.note).model_copy(
                update={
                    "status": AdoptionStatus.DISMISSED,
                    "decided_by": actor.object_id,
                    "decided_as": "administrator",
                    "decided_at": now,
                }
            ),
            "dismissed",
        )

    async def check(self, actor: Actor, adoption_id: str) -> Adoption:
        """Decide again with today's facts and bounds, and save what comes of it.

        The rule, access and limits stay as they were when the model was new. Only if the rule
        copies another model's limits, and those limits are what blocks the add, does it take the
        ones the other model has now.
        """

        look = await self._look_again(actor, await self._open(actor, adoption_id))
        if look.superseded:
            return await self._supersede(actor, look.adoption, look.superseded)
        return await self._save_checked(actor, look.adoption)

    async def approve(
        self, actor: Actor, adoption_id: str, payload: AdoptionApproval
    ) -> Adoption:
        """Give the cost center the model, if this is still what the person saw.

        Everything is checked again first. The lease keeps classes, bounds and rules as they were
        checked until it's written. The versions that were read do the same for the cost center and
        the add, so a change to either starts another try.
        """

        async with self._adoption.lease(actor.tenant_id) as lease:
            added = await self._add(actor, adoption_id, payload.expected_digest, lease)
        if added.access_synced is not False:
            return added
        # The add is saved, whatever happens to the group's grant. The worker finishes that.
        try:
            return await self.finish_access(actor, added)
        except Exception as error:
            logger.warning(
                "model_adoption_access_not_finished",
                adoption_id=added.id,
                error_type=type(error).__name__,
                exc_info=True,
            )
            return await self.get(actor, adoption_id)

    async def _add(
        self, actor: Actor, adoption_id: str, expected_digest: str, lease: str
    ) -> Adoption:
        for _ in range(APPROVAL_TRIES):
            before = await self._open(actor, adoption_id)
            look = await self._look_again(actor, before)
            adoption, center = look.adoption, look.center
            if look.superseded or center is None:
                await self._supersede(actor, adoption, look.superseded)
                raise ConflictError(
                    f"{look.superseded} Nothing was added.", details={"reason": "superseded"}
                )
            if adoption.status == AdoptionStatus.BLOCKED or adoption.digest != expected_digest:
                if adoption.digest != before.digest:
                    adoption = await self._save_checked(actor, adoption)
                blocked = adoption.status == AdoptionStatus.BLOCKED
                raise ConflictError(
                    "Something has to be fixed before this can be added."
                    if blocked
                    else "This has changed since you looked at it. Look at it again first.",
                    details={
                        "reason": "blocked" if blocked else "adoptionChanged",
                        "digest": adoption.digest,
                    },
                )
            if center.etag is None:
                # General, before anyone has changed it. The next try reads it as it's saved now.
                await stored_cost_center(self._centers, actor, center.id)
                continue
            now = self._clock()
            added = with_history(adoption, now, actor.object_id, "approved").model_copy(
                update={
                    "status": AdoptionStatus.ADDED,
                    "access_synced": False if adoption.access == "automatic" else None,
                    "decided_by": actor.object_id,
                    "decided_as": "administrator",
                    "decided_at": now,
                }
            )
            async with leased_write(
                self._gateways, actor.tenant_id, ADOPTION_SCOPE, lease
            ) as fence:
                try:
                    await self._repository.commit_add(
                        with_model_added(center, added, now),
                        added,
                        cost_center_audit(
                            actor,
                            "costCenter.modelAdded",
                            center.id,
                            {
                                "adoptionId": added.id,
                                "modelApiId": added.resource.id,
                                "access": added.access,
                            },
                        ),
                        adoption_audit(
                            actor, "modelAdoption.approved", added.id, _details(added)
                        ),
                        _added_notice(added),
                        fence,
                    )
                    return added
                except ConflictError:
                    # The cost center or the add changed since it was read.
                    logger.info("model_adoption_approval_read_again", adoption_id=added.id)
        raise ConflictError(
            "This cost center kept changing, so nothing was added. Try again.",
            details={"reason": "costCenterChanged"},
        )

    async def finish_access(self, actor: Actor, adoption: Adoption) -> Adoption:
        """Make the group's grant for an approved add with Automatic access, and note that it's
        done. The cost center decides what's granted, so this can be run again at any time.

        The sync leaves out a model that can't be used at the moment, without an error. Then the
        grant is still to come, and the next run tries again.
        """

        made = False
        center = await self._centers.get_cost_center(actor.tenant_id, adoption.cost_center_id)
        wanted = center is not None and (
            center.access_mode_for(adoption.resource) == CostCenterResourceAccessMode.AUTOMATIC
        )
        if center is not None and wanted:
            key = exact_resource_key(adoption.resource)
            made = any(
                grant.enabled
                and grant.revocation is None
                and exact_resource_key(grant.resource) == key
                for grant in await self._entitlements.sync_cost_center_access(actor, center.id)
            )
        latest = await self.get(actor, adoption.id)
        if latest.access_synced is not False or (wanted and not made):
            return latest
        # Nothing to make if the cost center is gone, or no longer gives it to every member.
        finished = latest.model_copy(
            update={"access_synced": True if wanted else None, "updated_at": self._clock()}
        )
        try:
            return await self._save(actor, finished, "accessFinished")
        except ConflictError:
            # The worker and the approval can both get here, and either may be first.
            latest = await self.get(actor, adoption.id)
            if latest.access_synced is False:
                raise
            return latest

    async def _look_again(self, actor: Actor, adoption: Adoption) -> _Look:
        """The add as today's facts and bounds have it. Saves nothing."""

        settings = await self._adoption.current_settings(actor.tenant_id)
        if not settings.enabled:
            raise ConflictError(
                "Adding new models by rule is off.", details={"reason": "off"}
            )
        records = self._entitlements.governed_records(actor.tenant_id)
        book = await load_book(self._centers, actor.tenant_id)
        center = book.get(adoption.cost_center_id)
        if center is None:
            return _Look(adoption, None, "The cost center is gone.")
        api = (await records.model_apis()).get(adoption.resource.id)
        if api is None or api.created_at != adoption.model_created_at:
            return _Look(adoption, center, "The model was removed.")
        if has_settings(center, adoption.resource):
            return _Look(adoption, center, "The cost center already has settings for the model.")
        published = [
            item
            for item in await self._adoption.published_models(actor.tenant_id, records)
            if item.facts.resource.id == adoption.resource.id
        ]
        if not published:
            raise ConflictError(
                "MOSAIC doesn't publish this model at the moment.",
                details={"reason": "notPublished"},
            )
        [facts] = await self._adoption.priced(
            actor.tenant_id, await self._adoption.classified(actor, published)
        )
        if isinstance(adoption.rule.limits, CopiedLimits) and any(
            item.code in LIMIT_CHECKS for item in adoption.checks
        ):
            # These limits are what blocks it, so nobody could approve them. What the other model
            # has now counts, or setting that right would never help.
            person, pool = rule_limits(adoption.rule, center)
            adoption = adoption.model_copy(update={"person": person, "pool": pool})
        proposal = Proposal(adoption.rule, adoption.access, adoption.person, adoption.pool)
        refused = [
            *await self._adoption.stale_limits(center, records),
            *await self._adoption.refused(actor, center, facts.resource, proposal, records),
        ]
        budget, policy = await asyncio.gather(
            self._budgets.get_budget(actor.tenant_id, budget_id(actor.tenant_id, center.id)),
            self._repository.get_policy(actor.tenant_id, center.id),
        )
        decision = self._adoption.decide(
            settings, center, facts, proposal, refused, has_budget=budget is not None
        )
        if facts.class_key in adoption.rule.classes:
            decision = decision.model_copy(
                update={
                    "checks": [
                        *decision.checks, *rule_since(policy, center, facts, adoption.rule)
                    ]
                }
            )
        else:
            decision = AdoptionDecision(
                outcome=AdoptionOutcome.BLOCKED,
                checks=[
                    AdoptionCheck(
                        code="classChanged",
                        result="block",
                        message="The model's class is no longer one the rule covers.",
                    ),
                    # The bounds on the class it has now don't matter to a rule that doesn't fit.
                    *(item for item in decision.checks if item.code != "classNotAllowed"),
                ],
            )
        return _Look(with_decision(adoption, facts, decision, settings.revision), center)

    async def _save_checked(self, actor: Actor, adoption: Adoption) -> Adoption:
        return await self._save(
            actor, with_history(adoption, self._clock(), actor.object_id, "checked"), "checked"
        )

    async def _supersede(self, actor: Actor, adoption: Adoption, why: str) -> Adoption:
        now = self._clock()
        return await self._save(
            actor,
            with_history(adoption, now, actor.object_id, "superseded", why).model_copy(
                update={
                    "status": AdoptionStatus.SUPERSEDED,
                    "decided_as": "system",
                    "decided_at": now,
                }
            ),
            "superseded",
        )

    async def _save(self, actor: Actor, adoption: Adoption, action: str) -> Adoption:
        try:
            await self._repository.record(
                [adoption],
                adoption_audit(
                    actor, f"modelAdoption.{action}", adoption.id, _details(adoption)
                ),
            )
        except ConflictError as exc:
            raise ConflictError(CHANGED, details={"reason": "adoptionChanged"}) from exc
        return adoption


def _details(adoption: Adoption) -> Mapping[str, Any]:
    return {
        "costCenterId": adoption.cost_center_id,
        "modelApiId": adoption.resource.id,
        "status": str(adoption.status),
        "checks": [item.code for item in adoption.checks],
    }


def _added_notice(adoption: Adoption) -> NotificationEvent:
    model, center = adoption.model_name[:200], adoption.cost_center_name[:200]
    how = {
        "automatic": "Every member gets it once the gateway plan is applied.",
        "requestOnly": "Members can ask for it now.",
        None: "Anyone who asks for it there gets these limits.",
    }[adoption.access]
    return build_notification_event(
        tenant_id=adoption.tenant_id,
        event_type=NotificationEventType.GRANT_CREATED,
        source_id=adoption.id,
        source_revision=str(adoption.status),
        occurred_at=adoption.decided_at or adoption.updated_at,
        origin="modelAdoption",
        subject=NotificationSubject(
            resource=adoption.resource,
            cost_center_id=adoption.cost_center_id,
            integration=ADOPTION_INTEGRATION,
        ),
        audience=NotificationAudience(include_administrators=True),
        data=NotificationTemplateData(
            resource_name=model,
            summary=f"{model} was added to {center}, as its rule proposed. {how}",
            requires_plan_apply=adoption.access == "automatic",
        ),
    )
