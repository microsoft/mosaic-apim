"""Lists, checks again and dismisses the adds that wait for a person. See ADR 0058.

None of these changes a cost center. Each saves only the add, over the version that was read.
"""

from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from typing import Any

from mosaic_api.budgets import budget_id
from mosaic_api.domain import utc_now
from mosaic_api.errors import ConflictError, NotFoundError
from mosaic_api.model_adoption import (
    OPEN_ADOPTIONS,
    Adoption,
    AdoptionCheck,
    AdoptionDecision,
    AdoptionDismissal,
    AdoptionOutcome,
    AdoptionStatus,
)
from mosaic_api.repositories import BudgetRepository, CostCenterRepository
from mosaic_api.repositories.model_adoption import CHANGED, ModelAdoptionRepository
from mosaic_api.services.adoption_rules import (
    Proposal,
    has_settings,
    with_decision,
    with_history,
)
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.model_adoption import ModelAdoptionService, adoption_audit


class AdoptionReviewService:
    def __init__(
        self,
        repository: ModelAdoptionRepository,
        *,
        adoption: ModelAdoptionService,
        centers: CostCenterRepository,
        budgets: BudgetRepository,
        entitlements: EntitlementService,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._adoption = adoption
        self._centers = centers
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

        The rule, access and limits stay as they were when the model was new.
        """

        adoption = await self._open(actor, adoption_id)
        settings = await self._adoption.current_settings(actor.tenant_id)
        if not settings.enabled:
            raise ConflictError(
                "Adding new models by rule is off.", details={"reason": "off"}
            )
        records = self._entitlements.governed_records(actor.tenant_id)
        book = await load_book(self._centers, actor.tenant_id)
        center = book.get(adoption.cost_center_id)
        if center is None:
            return await self._supersede(actor, adoption, "The cost center is gone.")
        api = (await records.model_apis()).get(adoption.resource.id)
        if api is None or api.created_at != adoption.model_created_at:
            return await self._supersede(actor, adoption, "The model was removed.")
        if has_settings(center, adoption.resource):
            return await self._supersede(
                actor, adoption, "The cost center already has settings for the model."
            )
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
        proposal = Proposal(adoption.rule, adoption.access, adoption.person, adoption.pool)
        refused = [
            *await self._adoption.stale_limits(center, records),
            *await self._adoption.refused(actor, center, facts.resource, proposal, records),
        ]
        budget = await self._budgets.get_budget(
            actor.tenant_id, budget_id(actor.tenant_id, center.id)
        )
        fits = facts.class_key in adoption.rule.classes
        decision = self._adoption.decide(
            settings, center, facts, proposal, refused, has_budget=budget is not None
        )
        if not fits:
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
        checked = with_decision(adoption, facts, decision, settings.revision)
        return await self._save(
            actor, with_history(checked, self._clock(), actor.object_id, "checked"), "checked"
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
        details: Mapping[str, Any] = {
            "costCenterId": adoption.cost_center_id,
            "modelApiId": adoption.resource.id,
            "status": str(adoption.status),
            "checks": [item.code for item in adoption.checks],
        }
        try:
            await self._repository.record(
                [adoption],
                adoption_audit(actor, f"modelAdoption.{action}", adoption.id, details),
            )
        except ConflictError as exc:
            raise ConflictError(CHANGED, details={"reason": "adoptionChanged"}) from exc
        return adoption
