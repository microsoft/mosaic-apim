"""Pure event builders; callers persist events with the source mutation, never fire-and-forget."""

import hashlib
import json
from datetime import UTC, datetime

from mosaic_api.cost_center_change_requests import CostCenterChangeRequest
from mosaic_api.cost_center_membership_requests import MembershipRequest
from mosaic_api.cost_center_requests import CostCenterRequest
from mosaic_api.domain import AccessRequest, CostCenterRef
from mosaic_api.notifications import (
    NotificationAudience,
    NotificationEvent,
    NotificationEventType,
    NotificationSeverity,
    NotificationSubject,
    NotificationTemplateData,
    notification_category,
)


def notification_record_id(prefix: str, *parts: str) -> str:
    """Length-framed, case-sensitive identities also preserve opaque ETags and period instants."""

    encoded = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(encoded).hexdigest()}"


def notification_event_id(
    tenant_id: str, event_type: NotificationEventType | str, source_id: str, source_revision: str
) -> str:
    return notification_record_id(
        "notificationEvent", tenant_id, str(event_type), source_id, source_revision
    )


def notification_preferences_id(tenant_id: str, user_object_id: str, persona: str) -> str:
    return notification_record_id(
        "notificationPreferences", tenant_id.casefold(), user_object_id.casefold(), persona
    )


def build_notification_event(
    *,
    tenant_id: str,
    event_type: NotificationEventType,
    source_id: str,
    source_revision: str,
    occurred_at: datetime,
    origin: str,
    subject: NotificationSubject,
    audience: NotificationAudience,
    data: NotificationTemplateData | None = None,
    correlation_id: str | None = None,
    severity: NotificationSeverity = "information",
) -> NotificationEvent:
    """Reuse the same source revision on retries/reconciliation; occurrence time is not the key."""

    return NotificationEvent(
        id=notification_event_id(tenant_id, event_type, source_id, source_revision),
        tenant_id=tenant_id,
        event_type=event_type,
        category=notification_category(event_type),
        source_id=source_id,
        source_revision=source_revision,
        occurred_at=occurred_at,
        created_at=occurred_at,
        updated_at=occurred_at,
        origin=origin,
        correlation_id=correlation_id,
        severity=severity,
        subject=subject,
        audience=audience,
        data=data or NotificationTemplateData(),
    )


def access_request_event(
    request: AccessRequest,
    *,
    origin: str = "entitlements",
    correlation_id: str | None = None,
    by_contact: bool = False,
) -> NotificationEvent:
    """One deterministic lifecycle event per final request state, with no requester free text."""

    event_type = {
        "pending": NotificationEventType.REQUEST_SUBMITTED,
        "approved": NotificationEventType.REQUEST_APPROVED,
        "denied": NotificationEventType.REQUEST_DENIED,
        "withdrawn": NotificationEventType.REQUEST_WITHDRAWN,
    }[request.state]
    occurred_at = request.decided_at or request.created_at
    return build_notification_event(
        tenant_id=request.tenant_id,
        event_type=event_type,
        source_id=request.id,
        source_revision=f"{request.state}:{occurred_at.astimezone(UTC).isoformat()}",
        occurred_at=occurred_at,
        origin=origin,
        correlation_id=correlation_id,
        subject=NotificationSubject(
            request_id=request.id,
            resource=request.resource,
            entitlement_id=request.granted_entitlement_id,
            cost_center_id=request.cost_center_id,
        ),
        audience=NotificationAudience(
            user_object_ids=[request.requester_object_id], include_administrators=True
        ),
        data=NotificationTemplateData(
            summary=(
                f"A cost-center contact {request.state} this resource-access request."
                if by_contact
                else None
            ),
            requires_plan_apply=request.state == "approved",
        ),
    )


def cost_center_request_event(request: CostCenterRequest) -> NotificationEvent:
    event_type = {
        "pending": NotificationEventType.REQUEST_SUBMITTED,
        "approved": NotificationEventType.REQUEST_APPROVED,
        "denied": NotificationEventType.REQUEST_DENIED,
        "withdrawn": NotificationEventType.REQUEST_WITHDRAWN,
    }[request.state]
    summary = {
        "pending": "A cost center creation request is ready for administrator review.",
        "approved": (
            "The cost center request was approved. Open it for group setup, requester "
            "membership, and any remaining administrator action."
        ),
        "denied": "The cost center creation request was declined.",
        "withdrawn": "The cost center creation request was withdrawn.",
    }[request.state]
    occurred_at = request.decided_at or request.created_at
    return build_notification_event(
        tenant_id=request.tenant_id,
        event_type=event_type,
        source_id=request.id,
        source_revision=f"{request.state}:{occurred_at.astimezone(UTC).isoformat()}",
        occurred_at=occurred_at,
        origin="costCenterRequests",
        subject=NotificationSubject(
            request_id=request.id,
            request_kind="costCenter",
            cost_center_id=request.cost_center_id,
        ),
        audience=NotificationAudience(
            user_object_ids=[request.requester_object_id], include_administrators=True
        ),
        data=NotificationTemplateData(summary=summary),
    )


def membership_request_event(
    request: MembershipRequest, *, by_contact: bool = False
) -> NotificationEvent:
    event_type = {
        "pending": NotificationEventType.REQUEST_SUBMITTED,
        "approved": NotificationEventType.REQUEST_APPROVED,
        "denied": NotificationEventType.REQUEST_DENIED,
        "withdrawn": NotificationEventType.REQUEST_WITHDRAWN,
    }[request.state]
    summary = {
        "pending": "A cost center membership request is ready for administrator review.",
        "approved": (
            "The membership request was approved. Open it for directory membership status "
            "and any remaining administrator action. Resource access is separate."
        ),
        "denied": "The cost center membership request was declined.",
        "withdrawn": "The cost center membership request was withdrawn.",
    }[request.state]
    if by_contact:
        summary = f"A cost-center contact decided this. {summary}"
    return build_notification_event(
        tenant_id=request.tenant_id,
        event_type=event_type,
        source_id=request.id,
        # An approved request can be saved again in the same state, and two saves can share a
        # timestamp. The version a save replaces is used up by it, so it identifies that save.
        source_revision=f"{request.state}:{request.membership_state}:{request.etag or 'new'}",
        occurred_at=request.updated_at,
        origin="costCenterMembershipRequests",
        subject=NotificationSubject(
            request_id=request.id,
            request_kind="costCenterMembership",
            cost_center_id=request.cost_center.id,
        ),
        audience=NotificationAudience(
            user_object_ids=[request.requester_object_id],
            include_administrators=True,
        ),
        data=NotificationTemplateData(summary=summary),
    )


def review_needed_events(
    request: AccessRequest | MembershipRequest, center: CostCenterRef, contact_ids: list[str]
) -> list[NotificationEvent]:
    """Ask a center's contacts to review a request. Nothing when nobody is assigned.

    Administrators aren't addressed: the request's own submitted event reaches them.
    """

    if not contact_ids:
        return []
    membership = isinstance(request, MembershipRequest)
    what = "membership" if membership else "resource-access"
    return [
        build_notification_event(
            tenant_id=request.tenant_id,
            event_type=NotificationEventType.REQUEST_PENDING_REVIEW,
            source_id=request.id,
            source_revision=f"review:{request.created_at.astimezone(UTC).isoformat()}",
            occurred_at=request.created_at,
            origin="costCenterContacts",
            subject=NotificationSubject(
                request_id=request.id,
                request_kind="costCenterMembership" if membership else None,
                review_kind="costCenterMembership" if membership else "resourceAccess",
                cost_center_id=center.id,
            ),
            audience=NotificationAudience(user_object_ids=contact_ids),
            data=NotificationTemplateData(
                summary=(
                    f"A {what} request for {center.name} needs your review. "
                    "Sign in to MOSAIC to decide it."
                )
            ),
        )
    ]


def change_request_event(
    request: CostCenterChangeRequest, contact_ids: list[str]
) -> NotificationEvent:
    """Tell administrators and the requester, and once decided, the center's other contacts."""

    center = request.cost_center.name
    event_type = {
        "pending": NotificationEventType.REQUEST_SUBMITTED,
        "approved": NotificationEventType.REQUEST_APPROVED,
        "denied": NotificationEventType.REQUEST_DENIED,
        "withdrawn": NotificationEventType.REQUEST_WITHDRAWN,
    }[request.state]
    summary = {
        "pending": f"A contact asked to change {center}. An administrator reviews it.",
        "approved": {
            "notApplicable": (
                f"The change to {center} was approved. An administrator makes it by hand."
            ),
            "applied": f"The approved change to {center} has been applied.",
            "closed": f"The approved change to {center} was closed without being applied.",
        }.get(
            request.apply_state,
            f"The change to {center} was approved. Open it to see when it's applied.",
        ),
        "denied": f"The change to {center} was declined. Open it for the reason.",
        "withdrawn": f"The request to change {center} was withdrawn.",
    }[request.state]
    decided = request.state in {"approved", "denied"}
    return build_notification_event(
        tenant_id=request.tenant_id,
        event_type=event_type,
        source_id=request.id,
        source_revision=(
            f"{request.state}:{request.apply_state}:{request.updated_at.astimezone(UTC).isoformat()}"
        ),
        occurred_at=request.updated_at,
        origin="costCenterChangeRequests",
        subject=NotificationSubject(
            request_id=request.id,
            request_kind="costCenterChange",
            cost_center_id=request.cost_center.id,
        ),
        audience=NotificationAudience(
            user_object_ids=list(
                dict.fromkeys(
                    [request.requester_object_id, *(contact_ids if decided else [])]
                )
            ),
            include_administrators=True,
        ),
        data=NotificationTemplateData(summary=summary),
    )
