from collections.abc import Callable, Sequence
from uuid import uuid4

from mosaic_api.budget_notifications import BudgetNotificationOutbox
from mosaic_api.budgets import (
    Budget,
    BudgetState,
    EmailSettings,
    GateState,
    budget_state_id,
    gate_state_id,
)
from mosaic_api.domain import AuditEvent, utc_now
from mosaic_api.errors import ConflictError
from mosaic_api.role_budgets import RoleBudgets, RoleBudgetState, role_budget_state_id

ROLES_CHANGED = "The roles changed; reload them and try again"
BUDGET_CHANGED = "The budget changed; reload it and try again"
EMAIL_CHANGED = "The email settings changed; reload them and try again"


class InMemoryBudgetRepository:
    """Budgets and their state for local runs and tests. Every read returns a copy.

    Nothing awaits between a state's read and its write, so no other writer can come between them.
    """

    def __init__(self) -> None:
        self.budgets: dict[tuple[str, str], Budget] = {}
        self.email: dict[str, EmailSettings] = {}
        self.states: dict[tuple[str, str], BudgetState] = {}
        self.role_budgets: dict[tuple[str, str], RoleBudgets] = {}
        self.role_states: dict[tuple[str, str], RoleBudgetState] = {}
        self.gates: dict[tuple[str, str], GateState] = {}
        self.audit_events: dict[str, AuditEvent] = {}
        self.notification_outboxes: dict[tuple[str, str], BudgetNotificationOutbox] = {}

    async def ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    async def record_audit(self, event: AuditEvent) -> None:
        self.audit_events[event.id] = event

    async def list_budgets(self, tenant_id: str) -> list[Budget]:
        return sorted(
            (
                item.model_copy(deep=True)
                for (tenant, _), item in self.budgets.items()
                if tenant == tenant_id
            ),
            key=lambda item: item.id,
        )

    async def get_budget(self, tenant_id: str, budget_id: str) -> Budget | None:
        item = self.budgets.get((tenant_id, budget_id))
        return None if item is None else item.model_copy(deep=True)

    async def save_budget(self, budget: Budget, audit_event: AuditEvent) -> Budget:
        key = (budget.tenant_id, budget.id)
        current = self.budgets.get(key)
        if (current is None) != (budget.etag is None) or (
            current is not None and current.etag != budget.etag
        ):
            raise ConflictError(BUDGET_CHANGED)
        stored = budget.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.budgets[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def delete_budget(self, budget: Budget, audit_event: AuditEvent) -> None:
        key = (budget.tenant_id, budget.id)
        current = self.budgets.get(key)
        if current is None or current.etag != budget.etag:
            raise ConflictError(BUDGET_CHANGED)
        del self.budgets[key]
        self.audit_events[audit_event.id] = audit_event

    async def get_email_settings(self, tenant_id: str) -> EmailSettings | None:
        item = self.email.get(tenant_id)
        return None if item is None else item.model_copy(deep=True)

    async def save_email_settings(
        self, settings: EmailSettings, audit_event: AuditEvent
    ) -> EmailSettings:
        current = self.email.get(settings.tenant_id)
        if (current is None) != (settings.etag is None) or (
            current is not None and current.etag != settings.etag
        ):
            raise ConflictError(EMAIL_CHANGED)
        stored = settings.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.email[settings.tenant_id] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def list_budget_states(self, tenant_id: str) -> list[BudgetState]:
        return [
            state.model_copy(deep=True)
            for (tenant, _), state in sorted(self.states.items())
            if tenant == tenant_id
        ]

    async def get_budget_state(self, tenant_id: str, budget_id: str) -> BudgetState | None:
        state = self.states.get((tenant_id, budget_state_id(tenant_id, budget_id)))
        return None if state is None else state.model_copy(deep=True)

    async def update_budget_state(
        self,
        tenant_id: str,
        budget_id: str,
        change: Callable[[BudgetState], BudgetState],
    ) -> BudgetState:
        return await self.update_budget_state_with_outbox(
            tenant_id, budget_id, change, lambda _state: []
        )

    async def update_budget_state_with_outbox(
        self, tenant_id: str, budget_id: str, change: Callable[[BudgetState], BudgetState],
        outboxes: Callable[[BudgetState], Sequence[BudgetNotificationOutbox]],
    ) -> BudgetState:
        state_id = budget_state_id(tenant_id, budget_id)
        current = self.states.get((tenant_id, state_id))
        changed = change(
            current.model_copy(deep=True)
            if current is not None
            else BudgetState(id=state_id, tenant_id=tenant_id, budget_id=budget_id)
        )
        stored = changed.model_copy(
            update={
                "id": state_id,
                "tenant_id": tenant_id,
                "budget_id": budget_id,
                "updated_at": utc_now(),
                "etag": uuid4().hex,
            },
            deep=True,
        )
        pending = list(outboxes(stored))
        if any(
            item.tenant_id != tenant_id or item.budget.id != budget_id for item in pending
        ):
            raise ConflictError("Budget outbox writes need one budget and tenant")
        staged = dict(self.notification_outboxes)
        mutations = 0
        for item in pending:
            key = (tenant_id, item.id)
            existing = self.notification_outboxes.get(key)
            if existing is None or (
                existing.notice.delivery_owner == "legacy"
                and item.notice.delivery_owner == "notificationPipeline"
                and existing.delivery_state != "providerAccepted"
            ):
                mutations += 1
                staged[key] = item.model_copy(
                    update={"etag": uuid4().hex}, deep=True
                ) if existing is None else existing.model_copy(update={
                    "notice": item.notice.model_copy(deep=True),
                    "ready": item.ready, "delivery_state": item.delivery_state,
                    "etag": uuid4().hex,
                }, deep=True)
        if mutations > 99:
            raise ConflictError("A budget transaction supports at most 99 new notice mutations")
        self.notification_outboxes = staged
        self.states[(tenant_id, state_id)] = stored
        return stored.model_copy(deep=True)

    async def list_notification_outboxes(self, tenant_id: str) -> list[BudgetNotificationOutbox]:
        return [
            item.model_copy(deep=True) for (tenant, _), item in self.notification_outboxes.items()
            if tenant == tenant_id
        ]

    async def get_notification_outbox(
        self, tenant_id: str, outbox_id: str
    ) -> BudgetNotificationOutbox | None:
        item = self.notification_outboxes.get((tenant_id, outbox_id))
        return item.model_copy(deep=True) if item is not None else None

    async def save_notification_outbox(
        self, outbox: BudgetNotificationOutbox
    ) -> BudgetNotificationOutbox:
        current = self.notification_outboxes.get((outbox.tenant_id, outbox.id))
        if (current is None) != (outbox.etag is None) or (
            current is not None and current.etag != outbox.etag
        ):
            raise ConflictError("The budget notification outbox changed")
        stored = outbox.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.notification_outboxes[(outbox.tenant_id, outbox.id)] = stored
        return stored.model_copy(deep=True)

    async def delete_budget_state(
        self, tenant_id: str, budget_id: str, *, etag: str | None = None
    ) -> bool:
        key = (tenant_id, budget_state_id(tenant_id, budget_id))
        current = self.states.get(key)
        if current is None or (etag is not None and current.etag != etag):
            return False
        del self.states[key]
        return True

    async def list_role_budgets(self, tenant_id: str) -> list[RoleBudgets]:
        return [
            item.model_copy(deep=True)
            for (tenant, _), item in sorted(self.role_budgets.items())
            if tenant == tenant_id
        ]

    async def get_role_budgets(self, tenant_id: str, cost_center_id: str) -> RoleBudgets | None:
        item = self.role_budgets.get((tenant_id, cost_center_id))
        return None if item is None else item.model_copy(deep=True)

    async def save_role_budgets(self, budgets: RoleBudgets, audit_event: AuditEvent) -> RoleBudgets:
        key = (budgets.tenant_id, budgets.cost_center_id)
        current = self.role_budgets.get(key)
        if (current.etag if current is not None else None) != budgets.etag:
            raise ConflictError(ROLES_CHANGED)
        stored = budgets.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.role_budgets[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def delete_role_budgets(self, budgets: RoleBudgets, audit_event: AuditEvent) -> None:
        key = (budgets.tenant_id, budgets.cost_center_id)
        current = self.role_budgets.get(key)
        if current is None or current.etag != budgets.etag:
            raise ConflictError(ROLES_CHANGED)
        del self.role_budgets[key]
        self.audit_events[audit_event.id] = audit_event

    async def list_role_budget_states(self, tenant_id: str) -> list[RoleBudgetState]:
        return [
            item.model_copy(deep=True)
            for (tenant, _), item in sorted(self.role_states.items())
            if tenant == tenant_id
        ]

    async def update_role_budget_state(
        self,
        tenant_id: str,
        cost_center_id: str,
        change: Callable[[RoleBudgetState], RoleBudgetState],
    ) -> RoleBudgetState:
        key = (tenant_id, cost_center_id)
        identity = {
            "id": role_budget_state_id(tenant_id, cost_center_id),
            "tenant_id": tenant_id,
            "cost_center_id": cost_center_id,
        }
        current = self.role_states.get(key) or RoleBudgetState.model_validate(identity)
        stored = change(current.model_copy(deep=True)).model_copy(
            update={**identity, "updated_at": utc_now(), "etag": uuid4().hex}, deep=True
        )
        self.role_states[key] = stored
        return stored.model_copy(deep=True)

    async def get_role_budget_state(
        self, tenant_id: str, cost_center_id: str
    ) -> RoleBudgetState | None:
        item = self.role_states.get((tenant_id, cost_center_id))
        return None if item is None else item.model_copy(deep=True)

    async def delete_role_budget_state(
        self, tenant_id: str, cost_center_id: str, *, etag: str | None = None
    ) -> bool:
        key = (tenant_id, cost_center_id)
        current = self.role_states.get(key)
        if current is None or (etag is not None and current.etag != etag):
            return False
        del self.role_states[key]
        return True

    async def list_gate_states(self, tenant_id: str) -> list[GateState]:
        return [
            state.model_copy(deep=True)
            for (tenant, _), state in sorted(self.gates.items())
            if tenant == tenant_id
        ]

    async def update_gate_state(
        self,
        tenant_id: str,
        gateway_id: str,
        change: Callable[[GateState], GateState],
    ) -> GateState:
        state_id = gate_state_id(tenant_id, gateway_id)
        current = self.gates.get((tenant_id, state_id))
        changed = change(
            current.model_copy(deep=True)
            if current is not None
            else GateState(id=state_id, tenant_id=tenant_id, gateway_id=gateway_id)
        )
        stored = changed.model_copy(
            update={
                "id": state_id,
                "tenant_id": tenant_id,
                "gateway_id": gateway_id,
                "updated_at": utc_now(),
            },
            deep=True,
        )
        self.gates[(tenant_id, state_id)] = stored
        return stored.model_copy(deep=True)
