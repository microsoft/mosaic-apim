from collections.abc import Sequence

from mosaic_api.cost_center_change_requests import CostCenterChangeRequest
from mosaic_api.domain import AccessRequestState, AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.notifications import NotificationEvent

CHANGE_REQUEST_CHANGED = "The change request changed; reload it and try again"
CHANGE_APPLYING = "This change is being applied right now. Reload it in a few minutes."
CHANGE_REQUEST_OPEN = "A request about this is already waiting. Withdraw it before asking again."
_IMMUTABLE = (
    "id",
    "tenant_id",
    "created_at",
    "cost_center",
    "requester_object_id",
    "requester_name",
    "requester_roles",
    "change",
    "before",
    "justification",
)
_DECISION = (
    "state",
    "decided_at",
    "decided_by_object_id",
    "decided_by_name",
    "decision_note",
    "approved_amount",
)


def validate_change_write(
    request: CostCenterChangeRequest,
    audit: AuditEvent,
    events: Sequence[NotificationEvent],
    previous: CostCenterChangeRequest | None = None,
) -> CostCenterChangeRequest:
    validated = CostCenterChangeRequest.model_validate(
        {**request.model_dump(by_alias=False), "etag": request.etag}
    )
    if (
        audit.tenant_id != request.tenant_id
        or audit.resource_id != request.id
        or audit.resource_type != "costCenterChangeRequest"
    ) or any(
        event.tenant_id != request.tenant_id
        or event.source_id != request.id
        or event.subject.request_id != request.id
        or event.subject.request_kind != "costCenterChange"
        or event.subject.cost_center_id != request.cost_center.id
        for event in events
    ):
        raise ValueError("A change request's audit and events must identify the same request")
    ids = [request.id, audit.id, *(event.id for event in events)]
    if len(ids) != len(set(ids)):
        raise ValueError("Request, audit and notification IDs must be distinct")
    if previous is None:
        if request.state != AccessRequestState.PENDING or request.etag:
            raise ValueError("A new change request is pending and has no ETag")
        if request.requester_object_id != audit.actor_object_id.casefold():
            raise ValueError("A new change request belongs to the person who submitted it")
        return validated
    if any(getattr(previous, field) != getattr(request, field) for field in _IMMUTABLE):
        raise ConflictError("What was asked for can't be rewritten")
    if previous.state != AccessRequestState.PENDING:
        if any(getattr(previous, field) != getattr(request, field) for field in _DECISION):
            raise ConflictError("This change request has already been decided")
        if not previous.needs_apply:
            raise ConflictError("This change request is finished")
        if request.apply_state == "closed" and previous.applying_at(request.updated_at):
            raise ConflictError(CHANGE_APPLYING)
    elif request.state != AccessRequestState.PENDING:
        if request.decided_by_object_id != audit.actor_object_id:
            raise ValueError("The decision must name its audited actor")
        if request.apply_state not in {"notApplicable", "pending"}:
            raise ValueError("Record the approval before applying the change")
    return validated
