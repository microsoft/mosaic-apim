"""Build the audit entries and notifications that commit with onboarding records."""

import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from mosaic_api.domain import AuditEvent, new_id
from mosaic_api.model_onboarding import (
    MAX_HISTORY,
    CatalogEvent,
    OnboardingPlan,
    PlanHistoryEntry,
    PlanStatus,
)
from mosaic_api.notifications import (
    NotificationAudience,
    NotificationEvent,
    NotificationEventType,
    NotificationSeverity,
    NotificationSubject,
    NotificationTemplateData,
)
from mosaic_api.services.notification_events import build_notification_event
from mosaic_api.services.onboarding_rules import sku_label

ORIGIN = "modelOnboarding"


def onboarding_audit(
    actor_object_id: str,
    tenant_id: str,
    action: str,
    resource_id: str,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    return AuditEvent(
        id=new_id("audit"),
        tenant_id=tenant_id,
        action=action,
        resource_type="modelOnboarding",
        resource_id=resource_id,
        actor_object_id=actor_object_id,
        details=details or {},
    )


def plan_audit(actor_object_id: str, plan: OnboardingPlan, action: str) -> AuditEvent:
    configuration = plan.resolution.configuration
    return onboarding_audit(
        actor_object_id,
        plan.tenant_id,
        f"modelOnboardingPlan.{action}",
        plan.id,
        {
            "eventId": plan.event_id,
            "endpointId": plan.endpoint_id,
            "policyId": plan.policy_id,
            "policyRevision": plan.policy_revision,
            "digest": plan.resolution.digest,
            "automatic": plan.automatic,
            "deploymentName": configuration.deployment_name if configuration else None,
            "reason": plan.reason,
        },
    )


def model_label(name: str, version: str) -> str:
    return f"{name} ({version})"


def detected_notification(events: Sequence[CatalogEvent], total: int) -> NotificationEvent:
    """One notification per read, however many models it found."""

    first = events[0]
    names = [model_label(item.model.model_name, item.model.model_version) for item in events[:5]]
    more = total - len(names)
    listed = ", ".join(names) + (f" and {more} more" if more > 0 else "")
    if total == 1 and first.kind == "newDeploymentType":
        summary = (
            f"{first.endpoint_name} now offers {sku_label(first.added_sku_name or '')} for "
            f"{listed}. "
            "Open New models to see what MOSAIC did about it."
        )
    else:
        summary = (
            f"{first.endpoint_name} now lists {listed}. "
            "Open New models to see what MOSAIC did about it."
        )
    identity = hashlib.sha256("|".join(sorted(item.id for item in events)).encode()).hexdigest()
    return build_notification_event(
        tenant_id=first.tenant_id,
        event_type=NotificationEventType.MODEL_DETECTED,
        source_id=first.run_id,
        source_revision=identity,
        occurred_at=first.detected_at,
        origin=ORIGIN,
        subject=NotificationSubject(
            catalog_event_id=first.id if total == 1 else None,
            endpoint_id=first.endpoint_id,
            endpoint_kind="model",
            integration="modelCatalog",
        ),
        audience=NotificationAudience(include_administrators=True),
        data=NotificationTemplateData(resource_name=first.endpoint_name, summary=summary[:1000]),
    )


_PLAN_EVENTS: dict[PlanStatus, tuple[NotificationEventType, NotificationSeverity]] = {
    PlanStatus.STAGED: (NotificationEventType.ONBOARDING_STAGED, "information"),
    PlanStatus.APPLIED: (NotificationEventType.ONBOARDING_APPLIED, "information"),
    PlanStatus.FAILED: (NotificationEventType.ONBOARDING_FAILED, "error"),
    PlanStatus.NEEDS_ATTENTION: (
        NotificationEventType.ONBOARDING_NEEDS_ATTENTION,
        "warning",
    ),
}


def plan_notification(plan: OnboardingPlan, at: datetime) -> NotificationEvent | None:
    """What administrators hear when a plan needs them, finishes, or goes wrong."""

    found = _PLAN_EVENTS.get(plan.status)
    if found is None:
        return None
    event_type, severity = found
    model = model_label(plan.model.model_name, plan.model.model_version)
    where = plan.resolution.endpoint_name
    if plan.status == PlanStatus.STAGED:
        summary = (
            f"{model} was not deployed on {where}. {plan.reason} "
            "Its plan waits for you."
            if plan.reason
            else f"The policy {plan.policy.name} prepared a plan to deploy {model} on {where}. "
            "Nothing happens until an administrator approves it."
        )
    elif plan.status == PlanStatus.APPLIED:
        done = {
            "none": f"{model} was deployed on {where}.",
            "publication": f"{model} was deployed on {where} and published on "
            f"{plan.resolution.exposure.gateway_name}.",
            "pool": f"{model} was deployed on {where} and added to "
            f"{plan.resolution.exposure.pool_name}.",
        }[plan.resolution.exposure.kind]
        by = (
            f"The policy {plan.policy.name} did this without asking. "
            if plan.automatic
            else ""
        )
        summary = f"{done} {by}Nobody can call it until a cost center is given access."
    else:
        summary = f"Onboarding {model} on {where} stopped. {plan.reason or ''}".strip()
    return build_notification_event(
        tenant_id=plan.tenant_id,
        event_type=event_type,
        source_id=plan.id,
        source_revision=f"{plan.revision}:{plan.status}",
        occurred_at=at,
        origin=ORIGIN,
        correlation_id=plan.event_id,
        severity=severity,
        subject=NotificationSubject(
            catalog_event_id=plan.event_id,
            endpoint_id=plan.endpoint_id,
            endpoint_kind="model",
            integration=ORIGIN,
        ),
        audience=NotificationAudience(include_administrators=True),
        data=NotificationTemplateData(
            resource_name=plan.model.model_name[:200], summary=summary[:1000]
        ),
    )


def with_history(
    plan: OnboardingPlan, actor: str, action: str, note: str | None, at: datetime
) -> OnboardingPlan:
    entry = PlanHistoryEntry(at=at, actor=actor, action=action, note=note[:1000] if note else None)
    return plan.model_copy(update={"history": [*plan.history, entry][-MAX_HISTORY:]})
