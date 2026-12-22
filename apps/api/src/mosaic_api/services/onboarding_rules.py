"""Pure onboarding rules: what a policy covers, how much to deploy, and when it may act.

Every function here is deterministic and reads nothing, so a preview, a plan, and the check
immediately before an automatic deployment all reach the same answer from the same facts.
"""

import math
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from zoneinfo import ZoneInfo

from mosaic_api.model_deployments import DeploymentCapacity, DeploymentModelRef, DeploymentQuota
from mosaic_api.model_onboarding import (
    AUTOMATIC_WINDOW_DAYS,
    CapacityChoice,
    CatalogEvent,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingPolicyInput,
)
from mosaic_api.scheduling import WeeklySchedule
from mosaic_api.services.approvals import schedule_open

GENERALLY_AVAILABLE = "generallyavailable"
_RETIRING = {"deprecating", "deprecated"}
_NAME_LENGTH = 64


def _fold(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def publisher_name(model: DeploymentModelRef) -> str:
    return model.model_publisher or model.model_format


def sku_label(name: str) -> str:
    """A deployment type in words, as the console writes it: "Global Standard"."""

    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name.removesuffix("Managed"))


def not_covered(policy: OnboardingPolicyInput, event: CatalogEvent) -> list[str]:
    """Why the policy leaves this event alone. Empty when it covers it."""

    match = policy.match
    reasons: list[str] = []
    if event.endpoint_id not in policy.endpoint_ids:
        reasons.append("It is on an endpoint this policy doesn't name.")
    if event.kind not in match.events:
        reasons.append(
            {
                "newModel": "The policy doesn't cover new models.",
                "newVersion": "The policy doesn't cover new versions.",
                "newDeploymentType": "The policy doesn't cover new deployment types.",
            }[event.kind]
        )
    if match.providers and event.provider not in match.providers:
        reasons.append("Its provider isn't one the policy names.")
    if match.publishers and not {
        _fold(event.model.model_publisher),
        _fold(event.model.model_format),
    } & {_fold(item) for item in match.publishers}:
        reasons.append(f"{publisher_name(event.model)} isn't a publisher the policy names.")
    name = event.model.model_name.casefold()
    if match.name_patterns and not any(
        fnmatchcase(name, pattern.casefold()) for pattern in match.name_patterns
    ):
        reasons.append("Its name doesn't match.")
    offered = {_fold(item) for item in event.capabilities}
    if missing := [item for item in match.capabilities if _fold(item) not in offered]:
        reasons.append(f"The catalog doesn't list {', '.join(missing)} for it.")
    if match.regions and _fold(event.location) not in {_fold(item) for item in match.regions}:
        reasons.append(f"{event.location or 'Its region'} isn't a region the policy names.")
    if (reason := lifecycle_reason(policy, event.lifecycle_status)) is not None:
        reasons.append(reason)
    return reasons


def lifecycle_reason(policy: OnboardingPolicyInput, lifecycle_status: str | None) -> str | None:
    """Why the policy leaves a version with this status alone, or None when it covers it."""

    status = _fold(lifecycle_status)
    if status in _RETIRING:
        return "The provider is retiring it."
    if status != GENERALLY_AVAILABLE and not policy.match.include_preview:
        # A version with no status counts as preview: nothing says it is ready.
        return "It isn't generally available, and the policy doesn't include previews."
    return None


def overlap_reason(
    name: str, others: Iterable[OnboardingPolicy], event: CatalogEvent
) -> str | None:
    """Why the automatic policy ``name`` can't decide this event alone, or None when it can."""

    covering = [item for item in others if item.enabled and not not_covered(item, event)]
    if not covering:
        return None
    asking = next((item.name for item in covering if item.mode == "stageForApproval"), None)
    if asking is not None:
        return f"{asking} also covers this model, and it asks first."
    names = ", ".join([name, *(item.name for item in covering)])
    return f"More than one automatic policy covers this model: {names}."[:1000]


def recent_automatic(
    plans: Iterable[OnboardingPlan], policy_id: str, now: datetime, *, besides: str | None = None
) -> int:
    """How many deployments the policy started by itself in the window its limit counts."""

    window = now - timedelta(days=AUTOMATIC_WINDOW_DAYS)
    return sum(
        plan.automatic
        and plan.policy_id == policy_id
        and plan.id != besides
        and plan.decided_at is not None
        and plan.decided_at > window
        for plan in plans
    )


def deployment_name(template: str, model: DeploymentModelRef, sku_name: str) -> str:
    """The template filled in, with anything a deployment name can't hold replaced."""

    filled = (
        template.replace("{model}", model.model_name)
        .replace("{version}", model.model_version)
        .replace("{sku}", sku_name)
    )
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", filled).strip("-._")
    if len(name) <= _NAME_LENGTH:
        return name
    # Keep the end, which is where the version is, so two versions never share a name.
    tail = re.sub(r"[^A-Za-z0-9._-]+", "-", model.model_version).strip("-._")[-24:]
    return f"{name[: _NAME_LENGTH - len(tail) - 1].rstrip('-._')}-{tail}"


def choose_capacity(
    bounds: DeploymentCapacity, quota: DeploymentQuota | None, choice: CapacityChoice
) -> tuple[int | None, str]:
    """The capacity to ask for, or None and why there isn't one."""

    if quota is None:
        return None, "the provider doesn't say which quota it uses"
    if quota.blocked:
        return None, "its quota is blocked"
    free = math.floor(quota.available)
    minimum = max(bounds.minimum or 1, 1)
    if choice.strategy == "fixed":
        assert choice.fixed is not None
        target = choice.fixed
        if target > free:
            return None, f"only {free} of its quota is free and the policy asks for {target}"
        if bounds.maximum is not None and target > bounds.maximum:
            return None, f"the provider allows at most {bounds.maximum} at once"
    else:
        limits = [limit for limit in (choice.ceiling, bounds.maximum) if limit is not None]
        target = min([free, *limits])
    if bounds.allowed_values:
        fitting = [value for value in bounds.allowed_values if value <= target]
        chosen = max(fitting, default=0)
    elif bounds.step:
        base = bounds.minimum or 0
        chosen = base + ((target - base) // bounds.step) * bounds.step if target >= base else 0
    else:
        chosen = target
    if choice.strategy == "fixed" and chosen != target:
        return None, f"the provider doesn't offer a size of {target}"
    if chosen < minimum:
        return None, (
            "no quota is free" if free < 1 else f"it needs at least {minimum} and {free} is free"
        )
    return chosen, ""


def next_opening(schedule: WeeklySchedule, now: datetime) -> datetime:
    """``now`` while a window is open, otherwise when the next one starts."""

    if schedule_open(schedule, now):
        return now
    zone = ZoneInfo(schedule.time_zone)
    local = now.astimezone(zone)
    starts = []
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        for window in schedule.windows:
            if day.weekday() not in window.days_of_week:
                continue
            hour, minute = map(int, window.start_time.split(":"))
            start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
            if start > now:
                starts.append(start)
    return min(starts)


def earliest_start(policy: OnboardingPolicyInput, event: CatalogEvent, now: datetime) -> datetime:
    """When an automatic policy may first act on this event: old enough, and inside its hours."""

    ready = max(now, event.detected_at + timedelta(hours=policy.guardrails.minimum_age_hours))
    schedule = policy.guardrails.schedule
    return next_opening(schedule, ready) if schedule is not None else ready
