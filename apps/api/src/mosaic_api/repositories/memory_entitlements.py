from collections.abc import Iterable, Sequence
from heapq import nlargest

from mosaic_api.approval_answers import require_policy_answer_evidence
from mosaic_api.approvals import ApprovalDecisionProvenance, ApprovalPolicy
from mosaic_api.cost_center_change_requests import CostCenterChangeRequest, change_guard_id
from mosaic_api.cost_center_delegation import (
    ReviewItem,
    ReviewKind,
    ReviewPosition,
    review_sort_key,
    review_time_key,
)
from mosaic_api.cost_center_membership_requests import MembershipRequest, membership_guard_id
from mosaic_api.cost_center_requests import CostCenterRequest
from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import (
    AccessRequest,
    AccessRequestState,
    AuditEvent,
    Entitlement,
    RequestFormHead,
    RequestFormRevision,
    new_id,
)
from mosaic_api.errors import ConflictError
from mosaic_api.notifications import NotificationEvent, NotificationEventType
from mosaic_api.repositories.access_request_writes import (
    require_unchanged_form,
)
from mosaic_api.repositories.base import DirectoryRepository
from mosaic_api.repositories.change_request_writes import (
    CHANGE_REQUEST_CHANGED,
    CHANGE_REQUEST_OPEN,
    validate_change_write,
)
from mosaic_api.repositories.cost_center_request_writes import (
    REQUEST_CHANGED,
    require_request_change,
    validate_request_write,
)
from mosaic_api.repositories.membership_request_writes import (
    MEMBERSHIP_CHANGED,
    validate_membership_write,
)
from mosaic_api.services.approval_events import grant_event
from mosaic_api.services.notification_events import access_request_event


class InMemoryEntitlementRepository:
    def __init__(
        self,
        *,
        notification_events: dict[tuple[str, str], NotificationEvent] | None = None,
        approval_policies: dict[tuple[str, str], ApprovalPolicy] | None = None,
        directory_repository: DirectoryRepository | None = None,
        cost_centers: dict[tuple[str, str], CostCenter] | None = None,
    ) -> None:
        self.entitlements: dict[str, Entitlement] = {}
        self.access_requests: dict[str, AccessRequest] = {}
        self.request_form_heads: dict[str, RequestFormHead] = {}
        self.request_form_revisions: dict[tuple[str, int], RequestFormRevision] = {}
        self.cost_center_requests: dict[tuple[str, str], CostCenterRequest] = {}
        self.membership_requests: dict[tuple[str, str], MembershipRequest] = {}
        self.membership_guards: dict[tuple[str, str], str] = {}
        self.change_requests: dict[tuple[str, str], CostCenterChangeRequest] = {}
        self.change_guards: dict[tuple[str, str], str] = {}
        self.audit_events: dict[str, AuditEvent] = {}
        self.notification_events = notification_events if notification_events is not None else {}
        self.approval_policies = approval_policies if approval_policies is not None else {}
        self._notification_directory = directory_repository
        self._cost_centers = cost_centers

    def _check_center(
        self, center: CostCenter | None, tenant_id: str, center_id: str | None,
    ) -> None:
        if center is None:
            return
        if (
            self._cost_centers is None or center_id is None
            or center.tenant_id != tenant_id or center.id != center_id or not center.etag
        ):
            raise ValueError("The delegated decision requires its exact center version")
        current = self._cost_centers.get((tenant_id, center_id))
        if current is None or current.etag != center.etag:
            raise ConflictError("The cost center changed; reload the approval")

    async def ready(self) -> bool:
        return True

    async def list_review_items(
        self, tenant_id: str, center_id: str, reviewer_id: str, state: str, kind: ReviewKind,
        *, before: ReviewPosition | None, limit: int,
    ) -> list[ReviewItem]:
        records: Iterable[AccessRequest | MembershipRequest] = (
            self.access_requests.values()
            if kind == "resourceAccess"
            else self.membership_requests.values()
        )
        return nlargest(limit, (
            ReviewItem(
                id=item.id, kind=kind, state=item.state, created_at=item.created_at,
                requester=(
                    item.requester_name or item.requester_username
                    if isinstance(item, AccessRequest) else item.requester_name
                ),
                title=(
                    (item.resource_snapshot and item.resource_snapshot.display_name)
                    or "Resource access"
                    if isinstance(item, AccessRequest) else "Cost center membership"
                ),
            )
            for item in records
            if item.tenant_id == tenant_id
            and (item.cost_center_id if isinstance(item, AccessRequest) else item.cost_center.id)
            == center_id
            and item.state == state
            and item.requester_object_id.casefold() != reviewer_id.casefold()
            and (before is None or (review_time_key(item.created_at), kind, item.id) < before.key)
        ), key=review_sort_key)

    async def close(self) -> None:
        return None

    async def record_audit(self, event: AuditEvent) -> None:
        self.audit_events[event.id] = event

    async def list_entitlements(
        self,
        tenant_id: str,
        *,
        subject_id: str | None = None,
        resource_id: str | None = None,
    ) -> list[Entitlement]:
        items = [
            item
            for item in self.entitlements.values()
            if item.tenant_id == tenant_id
            and (subject_id is None or item.subject.id == subject_id)
            and (resource_id is None or item.resource.id == resource_id)
        ]
        return sorted(items, key=lambda item: (item.resource.kind, item.resource.id, item.id))

    async def get_entitlement(self, tenant_id: str, entitlement_id: str) -> Entitlement | None:
        entitlement = self.entitlements.get(entitlement_id)
        return entitlement if entitlement and entitlement.tenant_id == tenant_id else None

    async def create_entitlement(
        self, entitlement: Entitlement, audit_event: AuditEvent
    ) -> Entitlement:
        event = await self._grant_event(
            entitlement, audit_event, NotificationEventType.GRANT_CREATED
        )
        if entitlement.id in self.entitlements:
            raise ConflictError("This subject is already entitled to this resource")
        self.entitlements[entitlement.id] = entitlement
        self.audit_events[audit_event.id] = audit_event
        self.notification_events[(event.tenant_id, event.id)] = event
        return entitlement

    async def save_entitlement(
        self, entitlement: Entitlement, audit_event: AuditEvent
    ) -> Entitlement:
        event = await self._grant_event(
            entitlement,
            audit_event,
            (
                NotificationEventType.GRANT_CHANGED
                if entitlement.enabled
                else NotificationEventType.GRANT_REVOKED
            ),
        )
        self.entitlements[entitlement.id] = entitlement
        self.audit_events[audit_event.id] = audit_event
        self.notification_events[(event.tenant_id, event.id)] = event
        return entitlement

    async def delete_entitlement(self, entitlement: Entitlement, audit_event: AuditEvent) -> None:
        event = await self._grant_event(
            entitlement, audit_event, NotificationEventType.GRANT_REVOKED
        )
        if await self.get_entitlement(entitlement.tenant_id, entitlement.id):
            del self.entitlements[entitlement.id]
            self.audit_events[audit_event.id] = audit_event
            self.notification_events[(event.tenant_id, event.id)] = event

    async def _grant_event(
        self, entitlement: Entitlement, audit_event: AuditEvent, event_type: NotificationEventType
    ) -> NotificationEvent:
        principal = (
            await self._notification_directory.get_principal(
                entitlement.tenant_id, entitlement.subject.id
            )
            if self._notification_directory and entitlement.subject.kind != "group"
            else None
        )
        return grant_event(
            entitlement,
            audit_event,
            event_type,
            user_object_id=(
                principal.object_id if principal and entitlement.subject.kind == "user" else None
            ),
            subject_object_id=principal.object_id if principal else None,
        )

    async def list_access_requests(
        self,
        tenant_id: str,
        *,
        requester_object_id: str | None = None,
        state: str | None = None,
        cost_center_id: str | None = None,
    ) -> list[AccessRequest]:
        items = [
            item
            for item in self.access_requests.values()
            if item.tenant_id == tenant_id
            and (requester_object_id is None or item.requester_object_id == requester_object_id)
            and (state is None or str(item.state) == state)
            and (cost_center_id is None or item.cost_center_id == cost_center_id)
        ]
        return [
            item.model_copy(deep=True)
            for item in sorted(items, key=lambda item: item.created_at, reverse=True)
        ]

    async def get_access_request(
        self, tenant_id: str, request_id: str, *, requester_object_id: str | None = None,
        review_center_ids: frozenset[str] | None = None,
    ) -> AccessRequest | None:
        access_request = self.access_requests.get(request_id)
        return (
            access_request.model_copy(deep=True)
            if access_request and access_request.tenant_id == tenant_id
            and (
                requester_object_id is None
                or access_request.requester_object_id == requester_object_id
            )
            and (review_center_ids is None or (
                access_request.cost_center_id is not None
                and access_request.cost_center_id in review_center_ids
            ))
            else None
        )

    async def get_request_form_head(self, tenant_id: str) -> RequestFormHead | None:
        head = self.request_form_heads.get(tenant_id)
        return head.model_copy(deep=True) if head else None

    async def get_request_form_revision(
        self, tenant_id: str, revision: int,
    ) -> RequestFormRevision | None:
        record = self.request_form_revisions.get((tenant_id, revision))
        return record.model_copy(deep=True) if record else None

    async def publish_request_form(
        self, head: RequestFormHead, revision: RequestFormRevision, audit: AuditEvent,
    ) -> RequestFormRevision:
        current = self.request_form_heads.get(head.tenant_id)
        if (
            (current.etag if current else None) != head.etag
            or head.revision != (current.revision if current else 0) + 1
            or revision.revision != head.revision
            or revision.tenant_id != head.tenant_id
            or audit.tenant_id != head.tenant_id
            or (head.tenant_id, revision.revision) in self.request_form_revisions
        ):
            raise ConflictError("The request form changed; reload before publishing.")
        saved = revision.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.request_form_revisions[(head.tenant_id, revision.revision)] = saved
        self.request_form_heads[head.tenant_id] = head.model_copy(
            update={"etag": new_id("etag")}, deep=True
        )
        self.audit_events[audit.id] = audit
        return saved.model_copy(deep=True)

    async def create_access_request(
        self, access_request: AccessRequest, audit_event: AuditEvent,
        *, form_guard: RequestFormHead | None = None,
        review_events: Sequence[NotificationEvent] = (),
    ) -> AccessRequest:
        return await self.create_access_request_with_events(
            access_request, audit_event, [access_request_event(access_request), *review_events],
            form_guard=form_guard,
        )

    async def create_access_request_with_events(
        self,
        request: AccessRequest,
        audit_event: AuditEvent,
        events: Sequence[NotificationEvent],
        *, form_guard: RequestFormHead | None = None,
    ) -> AccessRequest:
        if request.id in self.access_requests:
            raise ConflictError("You already have an open request for this resource")
        if form_guard is not None:
            current = self.request_form_heads.get(request.tenant_id)
            if (
                form_guard.tenant_id != request.tenant_id
                or (current.etag if current else None) != form_guard.etag
                or (current.revision if current else 0) != form_guard.revision
            ):
                raise ConflictError(
                    "The request form changed during submission. Reload and review it.",
                    details={"reason": "requestFormWriteConflict"},
                )
        saved = self._save_request_events(request, audit_event, events)
        if form_guard is not None:
            self.request_form_heads[request.tenant_id] = form_guard.model_copy(
                update={"etag": new_id("etag")}, deep=True
            )
        return saved

    async def save_access_request(
        self, access_request: AccessRequest, audit_event: AuditEvent, *,
        center_guard: CostCenter | None = None,
    ) -> AccessRequest:
        event = access_request_event(access_request, by_contact=center_guard is not None)
        self._check_center(center_guard, access_request.tenant_id, access_request.cost_center_id)
        return await self.save_access_request_with_events(
            access_request, audit_event, [event]
        )

    def _save_request_events(
        self, request: AccessRequest, audit_event: AuditEvent, events: Sequence[NotificationEvent]
    ) -> AccessRequest:
        if any(event.tenant_id != request.tenant_id for event in events):
            raise ValueError("Notification events must belong to the source tenant")
        saved = request.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.access_requests[request.id] = saved
        self.audit_events[audit_event.id] = audit_event
        for event in events:
            self.notification_events[(event.tenant_id, event.id)] = event
        return saved.model_copy(deep=True)

    async def save_access_request_with_events(
        self,
        request: AccessRequest,
        audit_event: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> AccessRequest:
        stored = self.access_requests.get(request.id)
        require_unchanged_form(stored, request)
        if request.etag and (stored is None or stored.etag != request.etag):
            raise ConflictError("The access request changed; reload it and try again")
        return self._save_request_events(request, audit_event, events)

    async def approve_access_request(
        self,
        access_request: AccessRequest,
        entitlement: Entitlement,
        audit_events: Sequence[AuditEvent],
        *,
        center_guard: CostCenter | None = None,
    ) -> AccessRequest:
        event = access_request_event(access_request, by_contact=center_guard is not None)
        self._check_center(center_guard, access_request.tenant_id, access_request.cost_center_id)
        return await self.approve_access_request_with_events(
            access_request, entitlement, audit_events, [event]
        )

    async def list_cost_center_requests(
        self,
        tenant_id: str,
        *,
        requester_object_id: str | None = None,
        state: str | None = None,
    ) -> list[CostCenterRequest]:
        return sorted(
            (
                item.model_copy(deep=True)
                for item in self.cost_center_requests.values()
                if item.tenant_id == tenant_id
                and (requester_object_id is None or item.requester_object_id == requester_object_id)
                and (state is None or str(item.state) == state)
            ),
            key=lambda item: (item.created_at, item.id),
            reverse=True,
        )

    async def list_membership_requests(
        self,
        tenant_id: str,
        *,
        requester_object_id: str | None = None,
        state: str | None = None,
        cost_center_id: str | None = None,
    ) -> list[MembershipRequest]:
        return sorted(
            [
                item.model_copy(deep=True)
                for (tenant, _), item in self.membership_requests.items()
                if tenant == tenant_id
                and (requester_object_id is None or item.requester_object_id == requester_object_id)
                and (state is None or item.state == state)
                and (cost_center_id is None or item.cost_center.id == cost_center_id)
            ],
            key=lambda item: (item.created_at, item.id),
            reverse=True,
        )

    async def get_membership_request(
        self,
        tenant_id: str,
        request_id: str,
        *,
        review_center_ids: frozenset[str] | None = None,
    ) -> MembershipRequest | None:
        item = self.membership_requests.get((tenant_id, request_id))
        if item is None or (
            review_center_ids is not None and item.cost_center.id not in review_center_ids
        ):
            return None
        return item.model_copy(deep=True)

    async def create_membership_request(
        self,
        request: MembershipRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> MembershipRequest:
        validated = validate_membership_write(request, audit, events)
        key = (request.tenant_id, request.id)
        guard_key = (request.tenant_id, membership_guard_id(request))
        if key in self.membership_requests or guard_key in self.membership_guards:
            raise ConflictError("An active membership request already exists for this center")
        return self._save_membership_events(validated, audit, events)

    async def save_membership_request(
        self,
        request: MembershipRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
        *,
        center_guard: CostCenter | None = None,
    ) -> MembershipRequest:
        self._check_center(center_guard, request.tenant_id, request.cost_center.id)
        previous = self.membership_requests.get((request.tenant_id, request.id))
        if not request.etag or previous is None or previous.etag != request.etag:
            raise ConflictError(MEMBERSHIP_CHANGED)
        validated = validate_membership_write(request, audit, events, previous)
        return self._save_membership_events(validated, audit, events)

    def _save_membership_events(
        self,
        request: MembershipRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> MembershipRequest:
        if audit.id in self.audit_events or any(
            (event.tenant_id, event.id) in self.notification_events for event in events
        ):
            raise ConflictError(MEMBERSHIP_CHANGED)
        guard_key = (request.tenant_id, membership_guard_id(request))
        owner = self.membership_guards.get(guard_key)
        if request.active and owner not in {None, request.id}:
            raise ConflictError(MEMBERSHIP_CHANGED)
        saved = request.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.membership_requests[(request.tenant_id, request.id)] = saved
        if request.active:
            self.membership_guards[guard_key] = request.id
        elif owner == request.id:
            del self.membership_guards[guard_key]
        self.audit_events[audit.id] = audit.model_copy(deep=True)
        for event in events:
            self.notification_events[(event.tenant_id, event.id)] = event.model_copy(deep=True)
        return saved.model_copy(deep=True)

    async def list_change_requests(
        self,
        tenant_id: str,
        *,
        state: str | None = None,
        cost_center_id: str | None = None,
    ) -> list[CostCenterChangeRequest]:
        return sorted(
            [
                item.model_copy(deep=True)
                for (tenant, _), item in self.change_requests.items()
                if tenant == tenant_id
                and (state is None or item.state == state)
                and (cost_center_id is None or item.cost_center.id == cost_center_id)
            ],
            key=lambda item: (item.created_at, item.id),
            reverse=True,
        )

    async def get_change_request(
        self, tenant_id: str, request_id: str
    ) -> CostCenterChangeRequest | None:
        stored = self.change_requests.get((tenant_id, request_id))
        return stored.model_copy(deep=True) if stored is not None else None

    async def create_change_request(
        self,
        request: CostCenterChangeRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
        *,
        center_guard: CostCenter,
    ) -> CostCenterChangeRequest:
        self._check_center(center_guard, request.tenant_id, request.cost_center.id)
        validated = validate_change_write(request, audit, events)
        if (request.tenant_id, request.id) in self.change_requests or (
            request.tenant_id,
            change_guard_id(request),
        ) in self.change_guards:
            raise ConflictError(CHANGE_REQUEST_OPEN)
        return self._save_change_events(validated, audit, events)

    async def save_change_request(
        self,
        request: CostCenterChangeRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
        *,
        center_guard: CostCenter | None = None,
    ) -> CostCenterChangeRequest:
        self._check_center(center_guard, request.tenant_id, request.cost_center.id)
        previous = self.change_requests.get((request.tenant_id, request.id))
        if not request.etag or previous is None or previous.etag != request.etag:
            raise ConflictError(CHANGE_REQUEST_CHANGED)
        return self._save_change_events(
            validate_change_write(request, audit, events, previous), audit, events
        )

    def _save_change_events(
        self,
        request: CostCenterChangeRequest,
        audit: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> CostCenterChangeRequest:
        if audit.id in self.audit_events or any(
            (event.tenant_id, event.id) in self.notification_events for event in events
        ):
            raise ConflictError(CHANGE_REQUEST_CHANGED)
        saved = request.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.change_requests[(request.tenant_id, request.id)] = saved
        guard_key = (request.tenant_id, change_guard_id(request))
        if request.pending:
            self.change_guards[guard_key] = request.id
        elif self.change_guards.get(guard_key) == request.id:
            del self.change_guards[guard_key]
        self.audit_events[audit.id] = audit.model_copy(deep=True)
        for event in events:
            self.notification_events[(event.tenant_id, event.id)] = event.model_copy(deep=True)
        return saved.model_copy(deep=True)

    async def get_cost_center_request(
        self, tenant_id: str, request_id: str
    ) -> CostCenterRequest | None:
        stored = self.cost_center_requests.get((tenant_id, request_id))
        return stored.model_copy(deep=True) if stored is not None else None

    async def create_cost_center_request(
        self,
        request: CostCenterRequest,
        audit_event: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> CostCenterRequest:
        validated = validate_request_write(request, audit_event, events)
        if (request.tenant_id, request.id) in self.cost_center_requests:
            raise ConflictError(REQUEST_CHANGED)
        if request.state != AccessRequestState.PENDING or request.approval is not None:
            raise ValueError("A new cost center request must be pending and unclaimed")
        return self._save_cost_center_request_events(validated, audit_event, events)

    async def save_cost_center_request(
        self,
        request: CostCenterRequest,
        audit_event: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> CostCenterRequest:
        validated = validate_request_write(request, audit_event, events)
        if not request.etag:
            raise ValueError("A cost center request decision requires its read ETag")
        stored = self.cost_center_requests.get((request.tenant_id, request.id))
        if stored is None or stored.etag != request.etag:
            raise ConflictError(REQUEST_CHANGED)
        require_request_change(stored, validated)
        return self._save_cost_center_request_events(validated, audit_event, events)

    def _save_cost_center_request_events(
        self,
        request: CostCenterRequest,
        audit_event: AuditEvent,
        events: Sequence[NotificationEvent],
    ) -> CostCenterRequest:
        if audit_event.id in self.audit_events or any(
            (event.tenant_id, event.id) in self.notification_events for event in events
        ):
            raise ConflictError(REQUEST_CHANGED)
        saved = request.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.cost_center_requests[(request.tenant_id, request.id)] = saved
        self.audit_events[audit_event.id] = audit_event.model_copy(deep=True)
        for event in events:
            self.notification_events[(event.tenant_id, event.id)] = event.model_copy(deep=True)
        return saved.model_copy(deep=True)

    async def approve_access_request_with_events(
        self,
        request: AccessRequest,
        entitlement: Entitlement,
        audit_events: Sequence[AuditEvent],
        events: Sequence[NotificationEvent],
        *,
        provenance: ApprovalDecisionProvenance | None = None,
        policy_guard: ApprovalPolicy | None = None,
    ) -> AccessRequest:
        require_policy_answer_evidence(request, provenance, policy_guard)
        access_request = request
        if provenance:
            access_request = request.model_copy(
                update={"approval_provenance": provenance.model_dump(mode="json", by_alias=True)}
            )
        if any(event.tenant_id != request.tenant_id for event in events):
            raise ValueError("Notification events must belong to the source tenant")
        if not audit_events:
            raise ValueError("Approval requires at least one audit event")
        created_event = grant_event(
            entitlement,
            audit_events[0],
            NotificationEventType.GRANT_CREATED,
            user_object_id=request.requester_object_id,
            request_id=request.id,
        )
        if policy_guard:
            current_policy = self.approval_policies.get((policy_guard.tenant_id, policy_guard.id))
            if current_policy is None or (
                current_policy.etag != policy_guard.etag or not current_policy.enabled
            ):
                raise ConflictError("The approval policy changed; evaluate the request again")
        # The checks and writes run with no await between them, which is what makes this
        # all-or-nothing in a single event loop. It stands in for the Cosmos batch's etag and
        # create preconditions.
        stored = self.access_requests.get(access_request.id)
        require_unchanged_form(stored, access_request)
        if (
            stored is None
            or stored.tenant_id != access_request.tenant_id
            or stored.state != AccessRequestState.PENDING
            or stored.etag != access_request.etag
            or entitlement.id in self.entitlements
        ):
            raise ConflictError(
                "The access request was decided or its grant already exists; reload it and try "
                "again"
            )
        self.entitlements[entitlement.id] = entitlement
        saved = access_request.model_copy(update={"etag": new_id("etag")}, deep=True)
        self.access_requests[access_request.id] = saved
        for event in audit_events:
            self.audit_events[event.id] = event
        for notification in events:
            self.notification_events[(notification.tenant_id, notification.id)] = notification
        self.notification_events[(created_event.tenant_id, created_event.id)] = created_event
        return saved.model_copy(deep=True)
