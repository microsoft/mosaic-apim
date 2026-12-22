"""A contact's reads of their own cost center.

The administrator services this calls don't check who is asking. Every method here therefore
passes the contact gate first with a center the server resolved, fixes the filter to that center,
and passes the gate again before answering, so an assignment removed meanwhile wins.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

from mosaic_api.budgets import BudgetView
from mosaic_api.cost_center_contacts import (
    ContactBudget,
    ContactBudgets,
    ContactCaller,
    ContactCallerKind,
    ContactFigures,
    ContactLimit,
    ContactResource,
    ContactRole,
    ContactRoleBudgets,
    ContactRolePerson,
    ContactSummary,
    ContactTrendPoint,
    ContactUsage,
    ContactUsageRange,
)
from mosaic_api.cost_center_delegation import ReviewCenter
from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import EntitlementResourceKind, PrincipalKind, utc_now
from mosaic_api.role_budgets import RoleBudgetsView
from mosaic_api.services.analytics import AnalyticsService
from mosaic_api.services.analytics.models import (
    AnalyticsConsumerRow,
    AnalyticsFilters,
    AnalyticsKpis,
)
from mosaic_api.services.analytics.service import NOT_COUNTED_NOTE, NOT_READ_NOTE
from mosaic_api.services.analytics.views import ROW_LIMIT
from mosaic_api.services.budgets import BudgetService
from mosaic_api.services.contact_access import contact_roles, shown_name
from mosaic_api.services.cost_center_delegation import CostCenterDelegationService
from mosaic_api.services.directory import Actor
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.role_budgets import (
    CHECKS_OFF,
    NO_PRICES,
    READ_FAILED,
    RoleBudgetService,
)
from mosaic_api.services.usage import UsageService

_AGENTS = {PrincipalKind.AGENT_IDENTITY, PrincipalKind.AGENT_USER}
# Notes about the roles themselves. The administrator's view also counts blocked people across
# every cost center, which is no contact's business.
_ROLE_NOTES = {CHECKS_OFF, NO_PRICES, READ_FAILED}
# The administrator's wording sends them to a page a contact can't open.
_CONTACT_NOTES = {
    NOT_COUNTED_NOTE: (
        "Calls through a self-hosted gateway aren't counted yet. An administrator can turn that on."
    ),
    NOT_READ_NOTE: "MOSAIC couldn't read a self-hosted gateway's latest calls.",
}


def _share(cost: float | None, total: float | None) -> float | None:
    return round(cost / total, 4) if cost is not None and total else None


def _figures(kpis: AnalyticsKpis, *, best_effort: bool) -> ContactFigures:
    return ContactFigures(
        requests=kpis.requests,
        total_tokens=kpis.total_tokens,
        cost=kpis.cost,
        best_effort=best_effort,
    )


def _notes(notes: list[str]) -> list[str]:
    return [_CONTACT_NOTES.get(note, note) for note in notes]


def _budget(view: BudgetView | None) -> ContactBudget | None:
    if view is None:
        return None
    status = view.status
    return ContactBudget(
        amount=view.amount,
        thresholds=view.thresholds,
        action=view.action,
        level=status.level,
        month=status.month,
        month_to_date=status.month_to_date,
        forecast=status.forecast,
        used=status.used,
        unpriced_tokens=status.unpriced_tokens,
        blocked=status.blocked,
        best_effort=status.best_effort,
        evaluated_at=status.evaluated_at,
    )


def _role_budgets(view: RoleBudgetsView) -> ContactRoleBudgets:
    return ContactRoleBudgets(
        action=view.action,
        roles=[
            ContactRole(id=role.id, name=role.name, default=role.default, limits=role.limits)
            for role in view.roles
        ],
        people=[
            ContactRolePerson(
                name=shown_name(person.name, person.object_id),
                role_id=person.role_id,
                role_name=person.role_name,
                level=person.level,
                limits=person.limits,
            )
            for person in view.people
        ],
        people_total=view.people_total,
        uncovered=view.uncovered,
        unresolved=view.unresolved,
        notes=[note for note in view.notes if note in _ROLE_NOTES],
    )


class CostCenterContactService:
    def __init__(
        self,
        contacts: CostCenterDelegationService,
        *,
        analytics: AnalyticsService,
        budgets: BudgetService,
        role_budgets: RoleBudgetService,
        usage: UsageService,
        entitlements: EntitlementService,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._contacts = contacts
        self._analytics = analytics
        self._budgets = budgets
        self._role_budgets = role_budgets
        self._usage = usage
        self._entitlements = entitlements
        self._clock = clock or utc_now

    async def centers(self, actor: Actor) -> list[ReviewCenter]:
        return await self._contacts.centers(actor)

    async def _scope(self, actor: Actor, center_id: str) -> ReviewCenter:
        """Pass the gate again and describe the center as it is now."""

        center = await self._contacts.require_contact(actor, center_id)
        return ReviewCenter(center=center.ref(), roles=contact_roles(center, actor.object_id))

    async def summary(self, actor: Actor, center_id: str) -> ContactSummary:
        center = await self._contacts.require_contact(actor, center_id)
        today = self._clock().astimezone(UTC).date()
        month, budget = await asyncio.gather(
            self._analytics.overview(
                actor,
                AnalyticsFilters(
                    range="custom",
                    start=today.replace(day=1),
                    end=today,
                    cost_center_id=center.id,
                ),
            ),
            self._budgets.get_budget(actor, center.id),
        )
        return ContactSummary(
            scope=await self._scope(actor, center.id),
            month=_figures(month.kpis, best_effort=month.best_effort),
            forecast=month.spend.forecast if month.spend is not None else None,
            budget=_budget(budget),
            data_source=month.data_source,
            notes=_notes(month.notes),
        )

    async def usage(
        self, actor: Actor, center_id: str, window: ContactUsageRange
    ) -> ContactUsage:
        center = await self._contacts.require_contact(actor, center_id)
        filters = AnalyticsFilters(range=window, cost_center_id=center.id)
        overview, consumers, models = await asyncio.gather(
            self._analytics.overview(actor, filters),
            self._analytics.consumers(actor, filters),
            self._analytics.models(actor, filters),
        )
        total = overview.kpis.cost
        callers = [
            self._caller(row, "person", total) for row in consumers.people if row.requests
        ] + [
            self._caller(row, "application", total)
            for row in consumers.applications
            if row.requests
        ]
        resources = [
            ContactResource(
                name=row.label,
                kind=row.kind,
                gateway_name=row.gateway_name,
                requests=row.requests,
                total_tokens=row.total_tokens,
                cost=row.cost,
                best_effort=row.best_effort,
                cost_share=_share(row.cost, total),
            )
            for row in models.apis
            if row.requests
        ]
        return ContactUsage(
            scope=await self._scope(actor, center.id),
            range=window,
            totals=_figures(overview.kpis, best_effort=overview.best_effort),
            previous=(
                _figures(overview.previous, best_effort=overview.best_effort)
                if overview.previous is not None
                else None
            ),
            trend=[
                ContactTrendPoint(
                    start=point.start,
                    requests=point.requests,
                    total_tokens=point.total_tokens,
                    cost=point.cost,
                )
                for point in overview.trend
            ],
            callers=sorted(callers, key=lambda row: (-(row.cost or 0), -row.requests)),
            unidentified_requests=consumers.unidentified_requests,
            truncated=any(
                len(rows) >= ROW_LIMIT for rows in (consumers.people, consumers.applications)
            ),
            resources=sorted(resources, key=lambda row: (-(row.cost or 0), -row.requests)),
            data_source=overview.data_source,
            notes=_notes(overview.notes),
        )

    @staticmethod
    def _caller(
        row: AnalyticsConsumerRow, kind: ContactCallerKind, total: float | None
    ) -> ContactCaller:
        return ContactCaller(
            name=shown_name(row.label, row.key),
            kind="agent" if row.principal_kind in _AGENTS else kind,
            requests=row.requests,
            total_tokens=row.total_tokens,
            cost=row.cost,
            best_effort=row.best_effort,
            cost_share=_share(row.cost, total),
        )

    async def budgets(self, actor: Actor, center_id: str) -> ContactBudgets:
        center = await self._contacts.require_contact(actor, center_id)
        budget, roles, limits = await asyncio.gather(
            self._budgets.get_budget(actor, center.id),
            self._role_budgets.view(actor, center.id),
            self._limits(actor, center),
        )
        return ContactBudgets(
            scope=await self._scope(actor, center.id),
            budget=_budget(budget),
            role_budgets=_role_budgets(roles),
            limits=limits,
            keys_allowed=center.keys_allowed,
        )

    async def _limits(self, actor: Actor, center: CostCenter) -> list[ContactLimit]:
        if not center.limits:
            return []
        names, used = await asyncio.gather(
            self._entitlements.resource_display_names(
                actor, [item.resource for item in center.limits]
            ),
            self._usage.center_resource_use(actor.tenant_id, center.id),
        )
        found: list[ContactLimit] = []
        for name, item in zip(names, center.limits, strict=True):
            limit = ContactLimit(
                name=name, kind=item.resource.kind, person=item.person, pool=item.pool
            )
            if used is not None and item.pool is not None:
                key = (str(item.resource.kind), item.resource.id, item.resource.scope_id or "")
                metrics = used.get(key)
                calls = metrics.requests if metrics is not None else 0
                tokens = metrics.total_tokens if metrics is not None else 0
                limit.used_calls = calls
                limit.best_effort = metrics is not None and metrics.best_effort
                if item.resource.kind != EntitlementResourceKind.MCP_SERVER:
                    limit.used_tokens = tokens
                shares = [
                    value / allowed
                    for value, allowed in (
                        (tokens, item.pool.monthly_tokens),
                        (calls, item.pool.monthly_calls),
                    )
                    if allowed
                ]
                limit.used = round(max(shares), 4) if shares else None
            found.append(limit)
        return found
