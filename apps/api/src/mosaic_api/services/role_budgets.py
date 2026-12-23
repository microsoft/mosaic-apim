"""Judges each person against their role's budgets in a cost center. See ADR 0033.

``BudgetService`` calls :meth:`RoleBudgetService.judge` inside its check, under the same lease, and
then writes the gateways' lists. Nothing here is a second loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog

from mosaic_api.budgets import BudgetGatewayView, BudgetLevel, ReviewedChange
from mosaic_api.cost_centers import CostCenterBook
from mosaic_api.domain import AuditEvent, new_id, utc_now
from mosaic_api.errors import ConflictError, NotFoundError
from mosaic_api.integrations.graph import DirectoryLookup
from mosaic_api.repositories import BudgetRepository, CostCenterRepository
from mosaic_api.role_budgets import (
    BudgetRole,
    PersonBlock,
    PersonUse,
    PortalRoleBudget,
    RoleBudgets,
    RoleBudgetState,
    RoleBudgetsUpdate,
    RoleBudgetsView,
    RolePersonView,
    active_blocks,
    is_hot_person,
    judge_person,
    level_for,
    limit_statuses,
    role_budgets_id,
    role_for,
    worst_share,
)
from mosaic_api.services.analytics import AnalyticsService
from mosaic_api.services.budget_gate import BlockedListGate
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.portal import PortalService

logger = structlog.get_logger()

# How long a person's groups are remembered, so a change of role takes up to this long to count.
MEMBERSHIP_TTL = timedelta(minutes=30)
MEMBERSHIP_CACHE = 20_000
GRAPH_CONCURRENCY = 20
# People listed on a cost center's page. The counts cover everyone.
PEOPLE_ROWS = 200
# A person's own figures in the portal can be this old, so page views don't each read a month.
PORTAL_TTL = timedelta(minutes=2)
# A state is saved again while it's removed only by a check, so a few tries are plenty.
CLEAR_ATTEMPTS = 5
SYSTEM_ACTOR = "system:budgets"
READ_FAILED = "MOSAIC couldn't read what people used. It tries again at the next check."
NO_PRICES = "This deployment doesn't price usage, so MOSAIC can't judge people's budgets."
CHECKS_OFF = (
    "Budget checks are off in this deployment (MOSAIC_BUDGETS_ENABLED), so no one is blocked."
)
_SEVERITY: dict[BudgetLevel, int] = {"blocked": 0, "exceeded": 1, "warning": 2, "ok": 3}

Usage = dict[str, dict[str, PersonUse]]


def _people(usage: Usage, cost_center_id: str) -> list[PersonUse]:
    """The people who used a cost center, leaving out applications and agents."""

    return [
        use
        for use in usage.get(cost_center_id, {}).values()
        if use.reported and use.person is not False
    ]


@dataclass
class RoleCheck:
    """What judging the roles changed."""

    changed: bool = False
    # Whether someone is close enough to a budget to be checked again soon.
    hot: bool = False
    # Whether any cost center has roles, whose days and weeks then matter to the loop.
    active: bool = False


@dataclass
class _Person:
    use: PersonUse
    role: BudgetRole | None
    resolved: bool = True


@dataclass
class _Cached:
    at: datetime
    usage: Usage = field(default_factory=dict)


class RoleBudgetService:
    def __init__(
        self,
        repository: BudgetRepository,
        *,
        cost_center_repository: CostCenterRepository,
        gate: BlockedListGate,
        analytics: AnalyticsService | None,
        directory: DirectoryLookup | None,
        portal: PortalService | None,
        tenant_id: str,
        priced: bool = True,
        enabled: bool = True,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._cost_centers = cost_center_repository
        self._gate = gate
        self._analytics = analytics if priced else None
        self._directory = directory
        self._portal = portal
        self._tenant_id = tenant_id
        self._enabled = enabled
        self._clock = clock
        self._groups: dict[tuple[str, frozenset[str]], tuple[datetime, set[str]]] = {}
        self._portal_usage: dict[frozenset[str], _Cached] = {}
        # Set by the budget service: judge these cost centers' roles now, and write the gateways.
        self.recheck: Callable[[str], Awaitable[None]] | None = None

    # -- who holds which role ---------------------------------------------------------------

    async def _groups_of(self, object_id: str, wanted: frozenset[str]) -> set[str] | None:
        now = self._clock()
        cached = self._groups.get((object_id, wanted))
        if cached is not None and now - cached[0] < MEMBERSHIP_TTL:
            return cached[1]
        if self._directory is None:
            return None
        try:
            found = await self._directory.member_groups(object_id, sorted(wanted))
        except Exception:
            logger.warning("role_membership_unreadable")
            return None
        if len(self._groups) >= MEMBERSHIP_CACHE:
            self._groups.clear()
        self._groups[(object_id, wanted)] = (now, found)
        return found

    async def _assign(
        self, roles: Sequence[BudgetRole], people: Collection[PersonUse]
    ) -> list[_Person]:
        """Each person's role. Someone whose groups can't be read, when it matters, has none."""

        wanted = frozenset(
            member.object_id for role in roles for member in role.members if member.kind == "group"
        )
        semaphore = asyncio.Semaphore(GRAPH_CONCURRENCY)

        async def one(use: PersonUse) -> _Person:
            try:
                # Someone named before any group needs no directory read.
                return _Person(use, role_for(roles, use.object_id, None if wanted else ()))
            except LookupError:
                pass
            async with semaphore:
                groups = await self._groups_of(use.object_id, wanted)
            try:
                return _Person(use, role_for(roles, use.object_id, groups))
            except LookupError:
                return _Person(use, None, resolved=False)

        return list(await asyncio.gather(*(one(use) for use in people)))

    async def _usage(self, cost_center_ids: Collection[str]) -> tuple[Usage | None, str | None]:
        if self._analytics is None:
            return None, NO_PRICES
        try:
            usage = await self._analytics.person_use(self._tenant_id, sorted(cost_center_ids))
        except Exception:
            logger.exception("role_budget_usage_failed")
            return None, READ_FAILED
        return (usage, None) if usage is not None else (None, NO_PRICES)

    # -- the check --------------------------------------------------------------------------

    async def judge(self, book: CostCenterBook, *, only: Collection[str] | None) -> RoleCheck:
        """Judge the roles of the cost centers in ``only``, or of every one when it's None."""

        result = RoleCheck()
        plans: list[RoleBudgets] = []
        for plan in await self._repository.list_role_budgets(self._tenant_id):
            if book.get(plan.cost_center_id) is None:
                await self._remove(plan, SYSTEM_ACTOR, reason="costCenterDeleted")
                result.changed = True
                continue
            result.active = True
            if only is None or plan.cost_center_id in only:
                plans.append(plan)
        if only is None:
            kept = {plan.cost_center_id for plan in plans}
            for state in await self._repository.list_role_budget_states(self._tenant_id):
                if state.cost_center_id not in kept:
                    # Left by a removal that didn't finish, or by a check that was under way.
                    result.changed |= await self._clear_state(
                        state.cost_center_id, SYSTEM_ACTOR, reason="removed"
                    )
        if not plans:
            return result
        usage, error = await self._usage([plan.cost_center_id for plan in plans])
        for plan in plans:
            people = (
                None
                if usage is None
                else await self._assign(plan.roles, _people(usage, plan.cost_center_id))
            )
            changed, hot = await self._judge_plan(plan, people, error)
            result.changed |= changed
            result.hot |= hot
        return result

    async def _judge_plan(
        self, plan: RoleBudgets, people: list[_Person] | None, error: str | None
    ) -> tuple[bool, bool]:
        now = self._clock()
        added: list[str] = []
        removed: list[str] = []

        def change(state: RoleBudgetState) -> RoleBudgetState:
            before = dict(active_blocks(state, now))
            after = self._blocks(plan, people, before, now)
            added[:] = sorted(set(after) - set(before))
            removed[:] = sorted(set(state.blocked) - set(after))
            return state.model_copy(update={"blocked": after, "evaluated_at": now, "error": error})

        saved = await self._repository.update_role_budget_state(
            plan.tenant_id, plan.cost_center_id, change
        )
        for action, object_ids in (
            ("budget.personBlocked", added),
            ("budget.personUnblocked", removed),
        ):
            for object_id in object_ids:
                block = saved.blocked.get(object_id)
                await self._audit(
                    plan.cost_center_id,
                    action,
                    SYSTEM_ACTOR,
                    {
                        "personObjectId": object_id,
                        "roleId": block.role_id if block is not None else None,
                    },
                )
        hot = plan.action == "block" and any(
            person.role is not None
            and person.use.object_id not in saved.blocked
            and is_hot_person(person.role, person.use)
            for person in people or []
        )
        return bool(added or removed), hot

    @staticmethod
    def _blocks(
        plan: RoleBudgets,
        people: list[_Person] | None,
        before: dict[str, PersonBlock],
        now: datetime,
    ) -> dict[str, PersonBlock]:
        if plan.action != "block":
            return {}
        if people is None:
            # Nothing is known now, so nothing changes until a period ends or roles are edited.
            return before
        after: dict[str, PersonBlock] = {}
        for person in people:
            object_id = person.use.object_id
            previous = before.get(object_id)
            if not person.resolved or person.use.person is None:
                if previous is not None:
                    after[object_id] = previous
                continue
            if person.role is None:
                continue
            block = judge_person(person.role, person.use, previous, now)
            if block is not None:
                after[object_id] = block
        return after

    async def _audit(
        self, cost_center_id: str, action: str, actor: str, details: dict[str, object]
    ) -> None:
        try:
            await self._repository.record_audit(
                self._event(cost_center_id, action, actor, details)
            )
        except Exception:
            logger.exception("role_budget_audit_failed", action=action)

    def _event(
        self, cost_center_id: str, action: str, actor: str, details: dict[str, object]
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=self._tenant_id,
            action=action,
            resource_type="roleBudgets",
            resource_id=role_budgets_id(self._tenant_id, cost_center_id),
            actor_object_id=actor,
            details={"costCenterId": cost_center_id, **details},
        )

    async def _remove(self, plan: RoleBudgets, actor: str, *, reason: str) -> None:
        await self._repository.delete_role_budgets(
            plan,
            self._event(plan.cost_center_id, "roleBudgets.deleted", actor, {"reason": reason}),
        )
        await self._clear_state(plan.cost_center_id, actor, reason=reason)

    async def _clear_state(self, cost_center_id: str, actor: str, *, reason: str) -> bool:
        """Lift everyone's block under a cost center that has no roles, and record each.

        Roles can be set again meanwhile, and their check saves its own blocks here. So the state
        is read before looking for roles, and only the version read is deleted: whatever a check
        saves after that look is kept, and read again. Returns whether anyone was blocked.
        """

        for _ in range(CLEAR_ATTEMPTS):
            state = await self._repository.get_role_budget_state(self._tenant_id, cost_center_id)
            if state is None:
                return False
            if await self._repository.get_role_budgets(self._tenant_id, cost_center_id):
                return False
            if not await self._repository.delete_role_budget_state(
                self._tenant_id, cost_center_id, etag=state.etag
            ):
                continue
            for object_id, block in sorted(state.blocked.items()):
                await self._audit(
                    cost_center_id,
                    "budget.personUnblocked",
                    actor,
                    {"personObjectId": object_id, "roleId": block.role_id, "reason": reason},
                )
            return bool(state.blocked)
        # The next full check clears it. The gateways ignore it until then, as it has no roles.
        return False

    # -- administrators ---------------------------------------------------------------------

    async def _book(self, cost_center_id: str) -> CostCenterBook:
        book = await load_book(self._cost_centers, self._tenant_id)
        if book.get(cost_center_id) is None:
            raise NotFoundError("Cost center not found", details={"id": cost_center_id})
        return book

    async def view(self, actor: Actor, cost_center_id: str) -> RoleBudgetsView:
        book = await self._book(cost_center_id)
        ref = book.ref(cost_center_id)
        assert ref is not None
        plan = await self._repository.get_role_budgets(actor.tenant_id, cost_center_id)
        view = RoleBudgetsView(cost_center=ref)
        if plan is None:
            return view
        now = self._clock()
        view.roles = plan.roles
        view.action = plan.action
        view.updated_at = plan.updated_at
        view.updated_by = plan.updated_by
        state = await self._repository.get_role_budget_state(actor.tenant_id, cost_center_id)
        blocked = active_blocks(state, now) if state is not None and plan.action == "block" else {}
        view.evaluated_at = state.evaluated_at if state is not None else None
        view.blocked = len(blocked)
        if not self._enabled:
            view.notes.append(CHECKS_OFF)
        if state is not None and state.error:
            view.notes.append(state.error)
        usage, error = await self._usage([cost_center_id])
        if error is not None and error not in view.notes:
            view.notes.append(error)
        found = _people(usage or {}, cost_center_id)
        rows: list[tuple[float, RolePersonView]] = []
        for person in await self._assign(plan.roles, found):
            if not person.resolved or person.use.person is None:
                view.unresolved += 1
                continue
            if person.role is None:
                view.uncovered += 1
                continue
            block = blocked.get(person.use.object_id)
            level = level_for(person.role, person.use, blocked=block is not None)
            view.near += level == "warning"
            view.over += level == "exceeded"
            rows.append(
                (
                    worst_share(person.role, person.use),
                    RolePersonView(
                        object_id=person.use.object_id,
                        name=person.use.name,
                        detail=person.use.detail,
                        role_id=person.role.id,
                        role_name=person.role.name,
                        level=level,
                        blocked_at=block.blocked_at if block is not None else None,
                        limits=limit_statuses(person.role, person.use, now),
                    ),
                )
            )
        rows.sort(key=lambda row: (_SEVERITY[row[1].level], -row[0], row[1].name.casefold()))
        view.people_total = len(rows)
        view.people = [row for _, row in rows[:PEOPLE_ROWS]]
        if plan.action == "block":
            view.gateways = await self._gateways(actor.tenant_id)
            left_out = max(
                (
                    item.people_left_out
                    for item in await self._repository.list_gate_states(actor.tenant_id)
                ),
                default=0,
            )
            if left_out:
                view.notes.append(
                    f"{left_out} blocked people, across every cost center, don't fit in the "
                    "gateways' lists, so the gateways still allow their calls."
                )
        return view

    async def _gateways(self, tenant_id: str) -> list[BudgetGatewayView]:
        """Whether each managed gateway holds the people blocked now."""

        wanted, _ = await self._gate.people(tenant_id)
        states = {
            item.gateway_id: item for item in await self._repository.list_gate_states(tenant_id)
        }
        views: list[BudgetGatewayView] = []
        for gateway in await self._gate.gateways(tenant_id):
            state = states.get(gateway.id)
            views.append(
                BudgetGatewayView(
                    gateway_id=gateway.id,
                    name=gateway.name,
                    enforcing=state is not None and state.error is None and state.people == wanted,
                    synced_at=state.synced_at if state is not None else None,
                    error=state.error if state is not None else None,
                )
            )
        return views

    async def save(
        self,
        actor: Actor,
        cost_center_id: str,
        request: RoleBudgetsUpdate,
        *,
        change: ReviewedChange | None = None,
    ) -> RoleBudgetsView:
        await self._book(cost_center_id)
        current = await self._repository.get_role_budgets(actor.tenant_id, cost_center_id)
        if change is not None:
            change.require(current.updated_at if current is not None else None)
        now = self._clock()
        plan = RoleBudgets(
            id=role_budgets_id(actor.tenant_id, cost_center_id),
            tenant_id=actor.tenant_id,
            cost_center_id=cost_center_id,
            roles=request.roles,
            action=request.action,
            created_at=current.created_at if current is not None else now,
            updated_at=now,
            updated_by=actor.object_id,
            etag=current.etag if current is not None else None,
        )
        await self._repository.save_role_budgets(
            plan,
            self._event(
                cost_center_id,
                "roleBudgets.updated" if current is not None else "roleBudgets.created",
                actor.object_id,
                {
                    "action": plan.action,
                    "roles": [
                        {
                            "id": role.id,
                            "name": role.name,
                            "default": role.default,
                            "members": len(role.members),
                            "limits": [
                                f"{limit.amount:g} {limit.unit}/{limit.period}"
                                for limit in role.limits
                            ],
                        }
                        for role in plan.roles
                    ],
                    **({"changeRequestId": change.request_id} if change is not None else {}),
                },
            ),
        )
        # An administrator who just changed a group's members can save to have it read again.
        self._groups.clear()
        self._portal_usage.clear()
        if self.recheck is not None:
            await self.recheck(cost_center_id)
        return await self.view(actor, cost_center_id)

    async def delete(self, actor: Actor, cost_center_id: str) -> None:
        plan = await self._repository.get_role_budgets(actor.tenant_id, cost_center_id)
        if plan is None:
            raise NotFoundError("No roles are set", details={"costCenterId": cost_center_id})
        await self._remove(plan, actor.object_id, reason="removed")
        self._portal_usage.clear()
        if self.recheck is not None:
            await self.recheck(cost_center_id)

    # -- the portal -------------------------------------------------------------------------

    async def for_caller(self, actor: Actor) -> list[PortalRoleBudget]:
        """The caller's own budgets under each cost center they hold a grant in."""

        if self._portal is None:
            return []
        held = await self._portal.my_entitlements(actor, include_disabled=True)
        mine = {
            item.entitlement.cost_center_id
            for item in held
            if item.entitlement.enabled and item.entitlement.revocation is None
        }
        plans = [
            plan
            for plan in await self._repository.list_role_budgets(actor.tenant_id)
            if plan.cost_center_id in mine
        ]
        if not plans:
            return []
        now = self._clock()
        key = frozenset(plan.cost_center_id for plan in plans)
        cached = self._portal_usage.get(key)
        if cached is None or now - cached.at >= PORTAL_TTL:
            usage, error = await self._usage(key)
            if usage is None:
                raise ConflictError(error or READ_FAILED)
            if len(self._portal_usage) >= 100:
                self._portal_usage.clear()
            cached = self._portal_usage[key] = _Cached(now, usage)
        book = await load_book(self._cost_centers, actor.tenant_id)
        states = {
            item.cost_center_id: item
            for item in await self._repository.list_role_budget_states(actor.tenant_id)
        }
        object_id = actor.object_id.lower()
        found: list[PortalRoleBudget] = []
        for plan in plans:
            ref = book.ref(plan.cost_center_id)
            use = cached.usage.get(plan.cost_center_id, {}).get(object_id) or PersonUse(
                object_id=object_id, name=""
            )
            [person] = await self._assign(plan.roles, [use])
            if ref is None or person.role is None or use.person is False:
                continue
            state = states.get(plan.cost_center_id)
            blocked = (
                plan.action == "block"
                and state is not None
                and object_id in active_blocks(state, now)
            )
            found.append(
                PortalRoleBudget(
                    cost_center=ref,
                    role_name=person.role.name,
                    level=level_for(person.role, use, blocked=blocked),
                    action=plan.action,
                    limits=limit_statuses(person.role, use, now),
                )
            )
        return sorted(found, key=lambda item: (_SEVERITY[item.level], item.cost_center.name))
