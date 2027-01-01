"""Looks once at each new model, and holds what cost centers' rules would add. See ADR 0058.

It writes model availability events and adoptions, with their audit entries and one notice. It never
writes a cost center, a rule, a bound, a class, a publication, a model or a gateway. The one grant
it can cause is a group's, for an add with Automatic access that a person already approved and
whose grant couldn't be made then.

It takes no lease of its own. A model's event and its adds are saved together, and the adds are only
ever created, under IDs that come from the model and the cost center. If they take more than one
save, each replaces the version of the event that the one before it left. So two workers can't both
finish a model, and the one that's late writes nothing more. A later run goes on with the cost
centers that matched at first, by the rules those have then. A held add is a proposal, checked again
before anything comes of it.
"""

import asyncio
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

import structlog

from mosaic_api.budgets import budget_id
from mosaic_api.cost_centers import CostCenter, CostCenterBook
from mosaic_api.domain import utc_now
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    ADOPTION_INTEGRATION,
    Adoption,
    AdoptionPolicy,
    AdoptionSettings,
    AdoptionStatus,
    AvailabilityEvent,
    adoption_id,
    availability_event_id,
)
from mosaic_api.notifications import (
    NotificationAudience,
    NotificationEvent,
    NotificationEventType,
    NotificationSubject,
    NotificationTemplateData,
)
from mosaic_api.repositories import BudgetRepository, CostCenterRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services.adoption_review import AdoptionReviewService
from mosaic_api.services.adoption_rules import (
    ModelFacts,
    Proposal,
    propose,
    with_decision,
    with_history,
)
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.entitlements import EntitlementService, GovernedRecords
from mosaic_api.services.model_adoption import (
    ModelAdoptionService,
    PublishedModel,
    adoption_audit,
)
from mosaic_api.services.notification_events import build_notification_event

logger = structlog.get_logger()

ADOPTION_ACTOR = "system:model-adoption"
# How long a new model may wait for a class. Rules never look at one that got none in that time.
CLASS_WITHIN = timedelta(days=30)
MODELS_A_RUN = 5
# Of a run's 300 seconds. No try is started after that, and none takes longer than that, so new
# models always have a third of the run.
CENTERS_A_RUN = 20
GRANTS_WITHIN_SECONDS = 100
# With the audit entry, well inside the 100 operations and 2 MB of one Cosmos DB transaction.
ADDS_A_SAVE = 40


class _MadeElsewhereError(Exception):
    """Another worker created one of these records first, so nothing in this save was written."""


@dataclass(frozen=True)
class _Run:
    """What one run reads once, for every model it looks at."""

    settings: AdoptionSettings
    records: GovernedRecords
    policies: list[AdoptionPolicy]
    book: CostCenterBook
    budgets: frozenset[str]


class AdoptionWorker:
    def __init__(
        self,
        repository: ModelAdoptionRepository,
        *,
        adoption: ModelAdoptionService,
        review: AdoptionReviewService,
        centers: CostCenterRepository,
        budgets: BudgetRepository,
        entitlements: EntitlementService,
        tenant_id: str,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._adoption = adoption
        self._review = review
        self._centers = centers
        self._budgets = budgets
        self._entitlements = entitlements
        self._tenant = tenant_id
        self._actor = Actor(object_id=ADOPTION_ACTOR, tenant_id=tenant_id)
        self._clock = clock
        # Models that failed when they were last looked at. Others go before them.
        self._failed: set[str] = set()
        # Cost centers whose grants failed, each with a number that grows with every failure.
        self._no_grant: dict[str, int] = {}
        self._failures = 0

    async def run(self) -> None:
        """Finish what was approved, then look at new models. One failure doesn't stop the rest."""

        settings = await self._adoption.current_settings(self._tenant)
        if settings.started_at is None:
            return
        # A person approved these, so they're finished even after the switch is turned off.
        unfinished = await self._finish_access()
        # That can take a while, and someone may have turned it off meanwhile.
        settings = await self._adoption.current_settings(self._tenant)
        unchecked = (
            await self._look_at_new(settings, settings.started_at)
            if settings.enabled and settings.started_at is not None
            else 0
        )
        if unfinished or unchecked:
            # The worker's state shows an administrator that a run failed.
            raise RuntimeError(
                f"{unchecked} new models could not be checked against the rules, and "
                f"{unfinished} cost centers with an approved model still need their grant"
            )

    async def _finish_access(self) -> int:
        """Make the grants that couldn't be made when an add was approved. Counts failures.

        One try makes every grant of a cost center. Tries are limited by number and by time, so new
        models always get their turn. A cost center that failed goes after those that haven't, and
        after those that failed longer ago.
        """

        waiting: dict[str, list[Adoption]] = {}
        for add in await self._repository.list_unfinished(self._tenant):
            waiting.setdefault(add.cost_center_id, []).append(add)
        self._no_grant = {key: at for key, at in self._no_grant.items() if key in waiting}
        if not waiting:
            return 0
        records = self._entitlements.governed_records(self._tenant)
        started, tried, failed = monotonic(), 0, 0
        for center_id in sorted(waiting, key=lambda item: self._no_grant.get(item, 0)):
            if tried == CENTERS_A_RUN or monotonic() - started >= GRANTS_WITHIN_SECONDS:
                break
            try:
                # A sync that hangs is given up as a failure. It can be run again at any time.
                async with asyncio.timeout(GRANTS_WITHIN_SECONDS):
                    tried += await self._review.finish_access(
                        self._actor, waiting[center_id], records
                    )
                self._no_grant.pop(center_id, None)
            except Exception as error:
                tried += 1
                failed += 1
                self._failures += 1
                self._no_grant[center_id] = self._failures
                logger.warning(
                    "model_adoption_access_not_finished",
                    cost_center_id=center_id,
                    error_type=type(error).__name__,
                    exc_info=True,
                )
        return failed

    async def _look_at_new(self, settings: AdoptionSettings, started_at: datetime) -> int:
        """Look at the oldest new models. Counts failures."""

        records = self._entitlements.governed_records(self._tenant)
        ready = await self._ready(started_at, records)
        if not ready:
            return 0
        policies, book, budgets = await asyncio.gather(
            self._repository.list_policies(self._tenant),
            load_book(self._centers, self._tenant),
            self._budgets.list_budgets(self._tenant),
        )
        run = _Run(
            settings,
            records,
            [item for item in policies if item.enabled],
            book,
            frozenset(item.id for item in budgets),
        )
        failed = 0
        for model, event in ready[:MODELS_A_RUN]:
            event_id = self._event_id(model)
            self._failed.discard(event_id)
            try:
                await self._look_at(model, event, run)
            except _MadeElsewhereError:
                # The next run finds what's there and goes on from it.
                logger.info("model_adoption_met_another_run", model_api_id=model.facts.resource.id)
            except Exception as error:
                failed += 1
                self._failed.add(event_id)
                logger.warning(
                    "model_adoption_failed",
                    model_api_id=model.facts.resource.id,
                    error_type=type(error).__name__,
                    exc_info=True,
                )
        return failed

    async def _ready(
        self, started_at: datetime, records: GovernedRecords
    ) -> list[tuple[PublishedModel, AvailabilityEvent | None]]:
        """New models to look at now, the oldest first, each with its event if it was started.

        Each read happens only if the ones before it left something to look at.
        """

        new = {
            availability_event_id(self._tenant, item.id, item.created_at): item.id
            for item in (await records.model_apis()).values()
            if item.publication_id is not None and item.created_at > started_at
        }
        if not new:
            return []
        started: dict[str, AvailabilityEvent] = {}
        for event in await self._repository.list_events(self._tenant, new):
            if event.state == "started":
                started[event.id] = event
            else:
                del new[event.id]
        self._failed &= new.keys()
        if not new:
            return []
        left = set(new.values())
        found = [
            item
            for item in await self._adoption.published_models(self._tenant, records)
            if item.facts.resource.id in left and not item.facts.government
        ]
        if not found:
            return []
        now = self._clock()
        ready = sorted(
            (
                item
                for item in await self._adoption.classified(self._actor, found)
                # One without a class waits for it, until its time is up.
                if item.class_set_at is not None
                or now >= item.created_at + CLASS_WITHIN
                or self._event_id(item) in started
            ),
            key=lambda item: (
                self._event_id(item) in self._failed, item.created_at, item.facts.resource.id
            ),
        )
        return [(item, started.get(self._event_id(item))) for item in ready]

    def _event_id(self, model: PublishedModel) -> str:
        return availability_event_id(self._tenant, model.facts.resource.id, model.created_at)

    async def _look_at(
        self, model: PublishedModel, event: AvailabilityEvent | None, run: _Run
    ) -> None:
        if event is None and (
            model.class_set_at is None
            or model.class_set_at > model.created_at + CLASS_WITHIN
        ):
            expired = self._event(model, run, "expired")
            await self._create(
                [expired], "modelAdoption.expired", expired.id, {"modelApiId": expired.resource.id}
            )
            return
        [facts] = await self._adoption.priced(self._tenant, [model])
        event_id = self._event_id(model)
        # Once it was started, only the cost centers that matched then are still to come.
        left = None if event is None else set(event.waiting)
        adds: list[Adoption] = []
        for policy in run.policies:
            center = run.book.get(policy.cost_center_id)
            if center is None or (left is not None and center.id not in left):
                continue
            add = await self._proposed(event_id, model, facts, policy, center, run)
            if add is not None:
                adds.append(add)
        await self._save(
            event or self._event(model, run, "started", class_key=facts.class_key), adds
        )

    async def _save(self, event: AvailabilityEvent, adds: Sequence[Adoption]) -> None:
        """Save the adds and the event together, so neither is ever there without the other.

        What doesn't fit in one save goes into the next. Each replaces the version of the event
        that the one before it left. So a worker that decided earlier can't add to it later.
        """

        saves = [adds[at : at + ADDS_A_SAVE] for at in range(0, len(adds), ADDS_A_SAVE)] or [[]]
        for number, now_saved in enumerate(saves, start=1):
            waiting = [item.cost_center_id for later in saves[number:] for item in later]
            if waiting:
                await self._save_part(event, now_saved, waiting)
                event = await self._started(event.id, waiting)
            else:
                await self._save_last(event, now_saved)

    async def _save_part(
        self, event: AvailabilityEvent, adds: Sequence[Adoption], waiting: list[str]
    ) -> None:
        await self._create(
            [*adds, event.model_copy(update={"waiting": waiting, "updated_at": self._clock()})],
            "modelAdoption.proposed",
            event.id,
            {"modelApiId": event.resource.id, "classKey": event.class_key, **_centers(adds)},
        )

    async def _started(self, event_id: str, waiting: list[str]) -> AvailabilityEvent:
        found = await self._repository.list_events(self._tenant, [event_id])
        if not found or found[0].state != "started" or found[0].waiting != waiting:
            raise _MadeElsewhereError
        return found[0]

    async def _save_last(self, event: AvailabilityEvent, adds: Sequence[Adoption]) -> None:
        # Someone may have decided on those an earlier save made, and then nobody waits for them.
        earlier = (
            await self._repository.adoptions_of(self._tenant, event.id) if event.etag else []
        )
        count = Counter(item.status for item in (*earlier, *adds))
        held, blocked = count[AdoptionStatus.HELD], count[AdoptionStatus.BLOCKED]
        now = self._clock()
        done = event.model_copy(
            update={
                "state": "evaluated",
                "waiting": [],
                "held": held,
                "blocked": blocked,
                "evaluated_at": now,
                "updated_at": now,
            }
        )
        await self._create(
            [*adds, done],
            "modelAdoption.evaluated",
            event.id,
            {
                "modelApiId": event.resource.id,
                "classKey": event.class_key,
                "boundsRevision": event.bounds_revision,
                **_centers(adds),
            },
            [_notice(done)] if held or blocked else [],
        )

    async def _create(
        self,
        records: Sequence[AvailabilityEvent | Adoption],
        action: str,
        event_id: str,
        details: Mapping[str, Any],
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        audit = adoption_audit(self._actor, action, event_id, details)
        try:
            await self._repository.record(records, audit, notifications)
        except ConflictError as exc:
            raise _MadeElsewhereError from exc

    async def _proposed(
        self,
        event_id: str,
        model: PublishedModel,
        facts: ModelFacts,
        policy: AdoptionPolicy,
        center: CostCenter,
        run: _Run,
    ) -> Adoption | None:
        """What this cost center's rules come to, or None when they come to nothing."""

        proposal = propose(policy.rules, center, facts)
        if not isinstance(proposal, Proposal):
            return None
        refused = [
            *await self._adoption.stale_limits(center, run.records),
            *await self._adoption.refused(
                self._actor, center, facts.resource, proposal, run.records
            ),
        ]
        decision = self._adoption.decide(
            run.settings,
            center,
            facts,
            proposal,
            refused,
            has_budget=budget_id(self._tenant, center.id) in run.budgets,
        )
        now = self._clock()
        add = with_decision(
            Adoption(
                id=adoption_id(event_id, center.id),
                tenant_id=self._tenant,
                created_at=now,
                updated_at=now,
                cost_center_id=center.id,
                cost_center_name=center.name,
                resource=facts.resource,
                model_created_at=model.created_at,
                model_name=facts.name,
                class_key=facts.class_key or "",
                event_id=event_id,
                policy_id=policy.id,
                policy_revision=policy.revision,
                rule=proposal.rule,
                saved_by=policy.saved_by,
                saved_as=policy.saved_as,
                bounds_revision=run.settings.revision,
                access=proposal.access,
                person=proposal.person,
                pool=proposal.pool,
                digest="",
                status=AdoptionStatus.HELD,
            ),
            facts,
            decision,
            run.settings.revision,
        )
        return with_history(add, now, ADOPTION_ACTOR, str(add.status))

    def _event(
        self,
        model: PublishedModel,
        run: _Run,
        state: str,
        *,
        class_key: str | None = None,
    ) -> AvailabilityEvent:
        now = self._clock()
        return AvailabilityEvent.model_validate(
            {
                "id": self._event_id(model),
                "tenant_id": self._tenant,
                "created_at": now,
                "updated_at": now,
                "resource": model.facts.resource,
                "model_created_at": model.created_at,
                "model_name": model.facts.name,
                "publication_id": model.publication.id,
                "provider": model.facts.provider,
                "state": state,
                "class_key": class_key,
                "class_set_at": model.class_set_at if class_key else None,
                "bounds_revision": run.settings.revision,
                "evaluated_at": now,
            }
        )


def _centers(adds: Sequence[Adoption]) -> dict[str, list[str]]:
    """The cost centers in one save, for its audit entry."""

    return {
        str(status): [item.cost_center_id for item in adds if item.status == status]
        for status in (AdoptionStatus.HELD, AdoptionStatus.BLOCKED)
    }


def _count(number: int) -> str:
    return f"{number:,} cost center{'' if number == 1 else 's'}"


def _notice(event: AvailabilityEvent) -> NotificationEvent:
    """One for the model, however many cost centers' rules matched it."""

    parts = []
    if event.held:
        parts.append(f"It waits for approval in {_count(event.held)}.")
    if event.blocked:
        parts.append(f"In {_count(event.blocked)}, something has to be fixed first.")
    name = event.model_name[:200]
    return build_notification_event(
        tenant_id=event.tenant_id,
        event_type=NotificationEventType.REQUEST_PENDING_REVIEW,
        source_id=event.id,
        source_revision=event.state,
        occurred_at=event.evaluated_at,
        origin="modelAdoption",
        subject=NotificationSubject(
            resource=event.resource, integration=ADOPTION_INTEGRATION
        ),
        audience=NotificationAudience(include_administrators=True),
        data=NotificationTemplateData(
            resource_name=name,
            summary=" ".join([f"Cost centers' rules cover a new model, {name}.", *parts]),
        ),
    )
