"""A contact's change requests: they ask, an administrator decides, MOSAIC applies.

Nothing a contact sends here writes a budget. Approval is recorded before the change is applied,
through the services administrators use, so a failed apply never loses or repeats a decision.
"""

import json
from dataclasses import dataclass
from datetime import datetime

import structlog

from mosaic_api.budgets import BudgetUpdate, BudgetView, ReviewedChange
from mosaic_api.cost_center_change_requests import (
    AdminChangeRequest,
    AdminChangeRequestDetail,
    ChangeApproval,
    ChangeDenial,
    ChangeRequestCreate,
    ChangeStanding,
    ChangeValue,
    ContactChangeRequest,
    CostCenterChangeRequest,
    OtherChange,
    ProposedChange,
    RoleBudgetChange,
    SharedBudgetChange,
)
from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import AccessRequestState, AuditEvent, deterministic_id, new_id, utc_now
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.repositories.base import CostCenterRepository, EntitlementRepository
from mosaic_api.repositories.change_request_writes import CHANGE_APPLYING
from mosaic_api.role_budgets import RoleBudgetsUpdate, RoleBudgetsView, RoleLimit
from mosaic_api.services.budgets import BudgetService
from mosaic_api.services.contact_access import active_contact_ids, contact_roles, shown_name
from mosaic_api.services.cost_center_delegation import CostCenterDelegationService
from mosaic_api.services.directory import Actor
from mosaic_api.services.notification_events import change_request_event, notification_record_id
from mosaic_api.services.role_budgets import RoleBudgetService

logger = structlog.get_logger()
CENTER_GONE = "This cost center no longer exists."
ROLE_GONE = "This role no longer exists in the cost center."
APPLY_FAILED = "MOSAIC couldn't apply this change. Try applying it again."
REVIEW_STALE = "The request or the value it changes was updated. Reload it before deciding."


@dataclass(frozen=True)
class _Current:
    """What the change would replace, read once and bound into the review revision."""

    value: ChangeValue | None
    updated_at: datetime | None = None
    budget: BudgetView | None = None
    roles: RoleBudgetsView | None = None
    blocked: str | None = None


def _same_limits(left: list[RoleLimit], right: list[RoleLimit]) -> bool:
    def key(limits: list[RoleLimit]) -> set[tuple[str, str, float]]:
        return {(item.unit, item.period, item.amount) for item in limits}

    return key(left) == key(right)


class CostCenterChangeRequestService:
    def __init__(
        self,
        repository: EntitlementRepository,
        centers: CostCenterRepository,
        contacts: CostCenterDelegationService,
        *,
        budgets: BudgetService,
        role_budgets: RoleBudgetService,
    ) -> None:
        self._repository = repository
        self._centers = centers
        self._contacts = contacts
        self._budgets = budgets
        self._role_budgets = role_budgets

    # -- contacts ---------------------------------------------------------------------------

    async def submit(
        self, actor: Actor, center_id: str, payload: ChangeRequestCreate
    ) -> ContactChangeRequest:
        center = await self._contacts.require_contact(actor, center_id)
        request_id = deterministic_id(
            "costCenterChangeRequest",
            actor.tenant_id,
            actor.object_id,
            str(payload.idempotency_key),
        )
        existing = await self._repository.get_change_request(actor.tenant_id, request_id)
        if existing is not None:
            return self._repeated(actor, existing, center, payload)
        current = await self._current(actor, center.id, payload.change)
        if current.value is None:
            raise NotFoundError(current.blocked or CENTER_GONE)
        if self._already(payload.change, current):
            raise ValidationError("That's what it is set to today. Ask for a different value.")
        request = CostCenterChangeRequest(
            id=request_id,
            tenant_id=actor.tenant_id,
            cost_center=center.ref(),
            requester_object_id=actor.object_id.casefold(),
            requester_name=actor.name or actor.username,
            requester_roles=contact_roles(center, actor.object_id),
            change=payload.change,
            before=current.value,
            justification=payload.justification,
        )
        try:
            saved = await self._repository.create_change_request(
                request,
                self._audit(actor, request, "submitted", request.justification),
                [change_request_event(request, [])],
                center_guard=center,
            )
        except ConflictError:
            existing = await self._repository.get_change_request(actor.tenant_id, request_id)
            if existing is None:
                raise
            return self._repeated(actor, existing, center, payload)
        return self._contact_view(actor, saved)

    def _repeated(
        self,
        actor: Actor,
        existing: CostCenterChangeRequest,
        center: CostCenter,
        payload: ChangeRequestCreate,
    ) -> ContactChangeRequest:
        if (
            existing.requester_object_id != actor.object_id.casefold()
            or existing.cost_center.id != center.id
            or existing.change != payload.change
            or existing.justification != payload.justification
        ):
            raise ConflictError("This submission key identifies a different change request")
        return self._contact_view(actor, existing)

    async def list_for_contact(self, actor: Actor, center_id: str) -> list[ContactChangeRequest]:
        center = await self._contacts.require_contact(actor, center_id)
        found = await self._repository.list_change_requests(
            actor.tenant_id, cost_center_id=center.id
        )
        await self._contacts.require_contact(actor, center.id)
        return [self._contact_view(actor, item) for item in found]

    async def get_for_contact(
        self, actor: Actor, center_id: str, request_id: str
    ) -> ContactChangeRequest:
        request, _ = await self._mine(actor, center_id, request_id)
        return self._contact_view(actor, request)

    async def withdraw(
        self, actor: Actor, center_id: str, request_id: str
    ) -> ContactChangeRequest:
        request, center = await self._mine(actor, center_id, request_id)
        if request.requester_object_id != actor.object_id.casefold():
            raise ConflictError("Only the contact who asked can withdraw this request")
        if request.state == AccessRequestState.WITHDRAWN:
            return self._contact_view(actor, request)
        if not request.pending:
            raise ConflictError("This change request has already been decided")
        saved = await self._save(
            actor,
            self._closed(actor, request, AccessRequestState.WITHDRAWN, None),
            "withdrawn",
            center_guard=center,
        )
        return self._contact_view(actor, saved)

    async def _mine(
        self, actor: Actor, center_id: str, request_id: str
    ) -> tuple[CostCenterChangeRequest, CostCenter]:
        """The request and the center it was read under, checked again after the read."""

        center = await self._contacts.require_contact(actor, center_id)
        request = await self._repository.get_change_request(actor.tenant_id, request_id)
        center = await self._contacts.require_contact(actor, center.id)
        if request is None or request.cost_center.id != center.id:
            raise NotFoundError("Change request not found")
        return request, center

    # -- administrators ---------------------------------------------------------------------

    async def list_admin(
        self, actor: Actor, *, state: AccessRequestState | None = None
    ) -> list[AdminChangeRequest]:
        found = await self._repository.list_change_requests(
            actor.tenant_id, state=str(state) if state is not None else None
        )
        return [self._admin_row(item) for item in found]

    async def get_admin(self, actor: Actor, request_id: str) -> AdminChangeRequestDetail:
        request = await self._require(actor, request_id)
        return await self._detail(actor, request, await self._current_of(actor, request))

    async def approve(
        self, actor: Actor, request_id: str, payload: ChangeApproval
    ) -> AdminChangeRequestDetail:
        request = await self._require(actor, request_id)
        if payload.amount is not None and not isinstance(request.change, SharedBudgetChange):
            raise ValidationError("Only a shared budget can be approved at a different amount")
        current = await self._current_of(actor, request)
        if request.state == AccessRequestState.APPROVED:
            if payload.amount is not None and payload.amount != request.target_amount:
                raise ConflictError("This request was already approved at another amount")
            return await self._detail(actor, request, current)
        self._require_reviewed(request, current, payload.revision)
        if not request.pending:
            raise ConflictError("This change request has already been decided")
        if current.blocked is not None:
            raise ConflictError(current.blocked)
        asked = request.target_amount
        approved = self._closed(
            actor, request, AccessRequestState.APPROVED, payload.note
        ).model_copy(
            update={
                "approved_amount": payload.amount if payload.amount != asked else None,
                # The decision and the claim to apply it commit together, so no one can close the
                # request between the decision and the budget write.
                **(
                    {}
                    if isinstance(request.change, OtherChange)
                    else {"apply_state": "pending", "apply_started_at": utc_now()}
                ),
            }
        )
        saved = await self._save(actor, approved, "approved")
        if saved.needs_apply:
            saved = await self._apply(actor, saved, current, announce=False)
        return await self._detail(actor, saved, await self._current_of(actor, saved))

    async def deny(
        self, actor: Actor, request_id: str, payload: ChangeDenial
    ) -> AdminChangeRequestDetail:
        request = await self._require(actor, request_id)
        current = await self._current_of(actor, request)
        if request.state == AccessRequestState.DENIED:
            return await self._detail(actor, request, current)
        self._require_reviewed(request, current, payload.revision)
        if not request.pending:
            raise ConflictError("This change request has already been decided")
        saved = await self._save(
            actor, self._closed(actor, request, AccessRequestState.DENIED, payload.note), "denied"
        )
        return await self._detail(actor, saved, current)

    async def apply(
        self, actor: Actor, request_id: str, revision: str
    ) -> AdminChangeRequestDetail:
        """Finish an approved change whose first attempt failed or was interrupted."""

        request = await self._require(actor, request_id)
        current = await self._current_of(actor, request)
        if request.apply_state == "applied":
            return await self._detail(actor, request, current)
        self._require_reviewed(request, current, revision)
        if not request.needs_apply:
            raise ConflictError("There is nothing to apply for this request")
        now = utc_now()
        if request.applying_at(now):
            raise ConflictError(CHANGE_APPLYING)
        if current.blocked is not None:
            raise ConflictError(current.blocked)
        claimed = await self._save(
            actor,
            request.model_copy(
                update={
                    "apply_state": "pending",
                    "apply_started_at": now,
                    "apply_error": None,
                    "updated_at": now,
                }
            ),
            "applyStarted",
            announce=False,
        )
        saved = await self._apply(actor, claimed, current, announce=True)
        return await self._detail(actor, saved, await self._current_of(actor, saved))

    async def close(
        self, actor: Actor, request_id: str, revision: str
    ) -> AdminChangeRequestDetail:
        """Give up on applying an approved change, so it stops asking for attention."""

        request = await self._require(actor, request_id)
        current = await self._current_of(actor, request)
        if request.apply_state == "closed":
            return await self._detail(actor, request, current)
        self._require_reviewed(request, current, revision)
        if not request.needs_apply:
            raise ConflictError("Only an approved change that hasn't been applied can be closed")
        now = utc_now()
        if request.applying_at(now):
            raise ConflictError(CHANGE_APPLYING)
        closed = request.model_copy(
            update={
                "apply_state": "closed",
                "apply_started_at": None,
                "apply_error": None,
                "updated_at": now,
            }
        )
        saved = await self._save(actor, closed, "closed")
        return await self._detail(actor, saved, current)

    # -- shared -----------------------------------------------------------------------------

    async def _require(self, actor: Actor, request_id: str) -> CostCenterChangeRequest:
        request = await self._repository.get_change_request(actor.tenant_id, request_id)
        if request is None:
            raise NotFoundError("Change request not found")
        return request

    async def _current_of(self, actor: Actor, request: CostCenterChangeRequest) -> _Current:
        return await self._current(actor, request.cost_center.id, request.change)

    async def _current(self, actor: Actor, center_id: str, change: ProposedChange) -> _Current:
        if await self._centers.get_cost_center(actor.tenant_id, center_id) is None:
            return _Current(value=None, blocked=CENTER_GONE)
        if isinstance(change, SharedBudgetChange):
            budget = await self._budgets.get_budget(actor, center_id)
            if budget is None:
                return _Current(value=ChangeValue())
            return _Current(
                value=ChangeValue(amount=budget.amount, action=budget.action),
                updated_at=budget.updated_at,
                budget=budget,
            )
        if isinstance(change, RoleBudgetChange):
            roles = await self._role_budgets.view(actor, center_id)
            role = next((item for item in roles.roles if item.id == change.role_id), None)
            if role is None:
                return _Current(value=None, updated_at=roles.updated_at, blocked=ROLE_GONE)
            return _Current(
                value=ChangeValue(role_name=role.name, limits=role.limits, action=roles.action),
                updated_at=roles.updated_at,
                roles=roles,
            )
        return _Current(value=ChangeValue())

    @staticmethod
    def _already(
        change: ProposedChange, current: _Current, amount: float | None = None
    ) -> bool:
        if current.value is None:
            return False
        if isinstance(change, SharedBudgetChange):
            return current.value.amount == (amount or change.amount) and (
                change.action is None or change.action == current.value.action
            )
        if isinstance(change, RoleBudgetChange):
            return _same_limits(change.limits, current.value.limits)
        return False

    async def _apply(
        self,
        actor: Actor,
        request: CostCenterChangeRequest,
        current: _Current,
        *,
        announce: bool,
    ) -> CostCenterChangeRequest:
        error: str | None = None
        if not self._already(request.change, current, request.target_amount):
            try:
                await self._write(actor, request, current)
            except DomainError as failure:
                error = failure.message[:2000] or APPLY_FAILED
            except Exception:
                logger.exception("cost_center_change_apply_failed", request_id=request.id)
                error = APPLY_FAILED
            if error is not None:
                # The budget can be saved before a later step fails. What it holds now decides.
                latest = await self._current_of(actor, request)
                if self._already(request.change, latest, request.target_amount):
                    error = None
        now = utc_now()
        finished = request.model_copy(
            update={
                "apply_state": "applied" if error is None else "failed",
                "apply_started_at": None,
                "applied_at": now if error is None else None,
                "apply_error": error,
                "updated_at": now,
            }
        )
        return await self._save(
            actor,
            finished,
            "applied" if error is None else "applyFailed",
            announce=announce and error is None,
        )

    async def _write(
        self, actor: Actor, request: CostCenterChangeRequest, current: _Current
    ) -> None:
        change = request.change
        reviewed = ReviewedChange(request_id=request.id, updated_at=current.updated_at)
        if isinstance(change, SharedBudgetChange):
            assert request.target_amount is not None
            budget = current.budget
            update = BudgetUpdate(
                amount=request.target_amount,
                action=change.action or (budget.action if budget is not None else "continue"),
            )
            if budget is not None:
                update = update.model_copy(
                    update={
                        "thresholds": budget.thresholds,
                        "recipients": budget.recipients,
                        "notify_owners": budget.notify_owners,
                    }
                )
            await self._budgets.set_budget(actor, request.cost_center.id, update, change=reviewed)
        elif isinstance(change, RoleBudgetChange):
            assert current.roles is not None
            await self._role_budgets.save(
                actor,
                request.cost_center.id,
                RoleBudgetsUpdate(
                    action=current.roles.action,
                    roles=[
                        role.model_copy(update={"limits": change.limits})
                        if role.id == change.role_id
                        else role
                        for role in current.roles.roles
                    ],
                ),
                change=reviewed,
            )

    @staticmethod
    def _closed(
        actor: Actor,
        request: CostCenterChangeRequest,
        state: AccessRequestState,
        note: str | None,
    ) -> CostCenterChangeRequest:
        now = utc_now()
        return request.model_copy(
            update={
                "state": state,
                "decided_by_object_id": actor.object_id,
                "decided_by_name": actor.name or actor.username,
                "decided_at": now,
                "decision_note": (note or "").strip() or None,
                "updated_at": now,
            }
        )

    async def _save(
        self,
        actor: Actor,
        request: CostCenterChangeRequest,
        outcome: str,
        *,
        announce: bool = True,
        center_guard: CostCenter | None = None,
    ) -> CostCenterChangeRequest:
        events = []
        if announce:
            center = await self._centers.get_cost_center(
                request.tenant_id, request.cost_center.id
            )
            contacts = (
                await active_contact_ids(self._repository, center) if center is not None else []
            )
            events = [change_request_event(request, contacts)]
        reason = request.apply_error if outcome == "applyFailed" else request.decision_note
        return await self._repository.save_change_request(
            request,
            self._audit(actor, request, outcome, reason),
            events,
            center_guard=center_guard,
        )

    @staticmethod
    def _audit(
        actor: Actor, request: CostCenterChangeRequest, outcome: str, reason: str | None
    ) -> AuditEvent:
        change = request.change
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=request.tenant_id,
            action=f"costCenterChangeRequest.{outcome}",
            resource_type="costCenterChangeRequest",
            resource_id=request.id,
            actor_object_id=actor.object_id,
            details={
                "costCenterId": request.cost_center.id,
                "change": change.kind,
                **({"roleId": change.role_id} if isinstance(change, RoleBudgetChange) else {}),
                **({"topic": change.topic} if isinstance(change, OtherChange) else {}),
                "requestedAmount": getattr(change, "amount", None),
                "approvedAmount": request.approved_amount,
                "outcome": outcome,
                "reason": reason,
            },
        )

    @staticmethod
    def _revision(request: CostCenterChangeRequest, current: _Current) -> str:
        value = current.value.model_dump(mode="json") if current.value is not None else None
        return notification_record_id(
            "changeReview",
            request.tenant_id,
            request.id,
            request.etag or "",
            current.updated_at.isoformat() if current.updated_at is not None else "",
            json.dumps(value, sort_keys=True),
        )

    def _require_reviewed(
        self, request: CostCenterChangeRequest, current: _Current, revision: str
    ) -> None:
        if revision != self._revision(request, current):
            raise ConflictError(REVIEW_STALE)

    @staticmethod
    def _contact_view(actor: Actor, request: CostCenterChangeRequest) -> ContactChangeRequest:
        return ContactChangeRequest(
            id=request.id,
            cost_center=request.cost_center,
            change=request.change,
            before=request.before,
            justification=request.justification,
            requester_name=shown_name(request.requester_name, request.requester_object_id),
            requested_by_you=request.requester_object_id == actor.object_id.casefold(),
            state=request.state,
            created_at=request.created_at,
            decided_at=request.decided_at,
            decided_by_name=shown_name(
                request.decided_by_name, request.decided_by_object_id or ""
            ),
            decision_note=request.decision_note,
            approved_amount=request.approved_amount,
            apply_state=request.apply_state,
            applied_at=request.applied_at,
        )

    @staticmethod
    def _admin_row(request: CostCenterChangeRequest) -> AdminChangeRequest:
        return AdminChangeRequest(
            **request.model_dump(by_alias=False), needs_administrator_attention=request.needs_apply
        )

    async def _detail(
        self, actor: Actor, request: CostCenterChangeRequest, current: _Current
    ) -> AdminChangeRequestDetail:
        center = await self._centers.get_cost_center(actor.tenant_id, request.cost_center.id)
        contacts = await active_contact_ids(self._repository, center) if center is not None else []
        status = current.budget.status if current.budget is not None else None
        return AdminChangeRequestDetail(
            **request.model_dump(by_alias=False),
            needs_administrator_attention=request.needs_apply,
            current=current.value,
            changed_since_request=request.pending and current.value != request.before,
            standing=(
                ChangeStanding(
                    month_to_date=status.month_to_date,
                    forecast=status.forecast,
                    used=status.used,
                )
                if status is not None
                else None
            ),
            requester_is_contact=request.requester_object_id in contacts,
            applying=request.applying_at(utc_now()),
            blocked_reason=(
                current.blocked if request.pending or request.needs_apply else None
            ),
            revision=self._revision(request, current),
        )
