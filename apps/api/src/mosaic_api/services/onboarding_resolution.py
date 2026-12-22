"""Turn one catalog event and one policy into an exact, checked plan from live facts.

Resolution only reads. It runs when a plan is made, again when an administrator approves it, and
again immediately before an automatic plan starts, so what runs is always what was last checked.
"""

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mosaic_api.deployment_capacity import CapacityType, classify_sku
from mosaic_api.domain import (
    Gateway,
    ManagementMode,
    ModelEndpoint,
    VerdictLevel,
    utc_now,
)
from mosaic_api.environments import EnvironmentCatalog, is_production, permits
from mosaic_api.errors import DomainError, NotFoundError
from mosaic_api.model_deployments import (
    DeployableModel,
    DeploymentCatalogue,
    DeploymentQuota,
    DeploymentSku,
    ModelDeploymentCreate,
)
from mosaic_api.model_onboarding import (
    HOURS_PER_MONTH,
    CatalogEvent,
    DeploymentExecutor,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingPolicyInput,
    PlanCheck,
    PlanPrice,
    PlanResolution,
    ResolvedExposure,
)
from mosaic_api.observed import ObservedModelDeployment
from mosaic_api.pricing import PriceMatch
from mosaic_api.repositories import (
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_pools import has_unapplied_changes
from mosaic_api.services.onboarding_rules import (
    GENERALLY_AVAILABLE,
    choose_capacity,
    deployment_name,
    lifecycle_reason,
    publisher_name,
    recent_automatic,
    sku_label,
)
from mosaic_api.services.pricing import PricingService

# A blocker that clears by itself. An automatic plan waits for it rather than asking a person.
ACCOUNT_BUSY = "accountBusy"


@dataclass
class ReadCache:
    """Live catalogues shared by the resolutions of one pass, so each account is read once."""

    catalogues: dict[str, asyncio.Task[DeploymentCatalogue]] = field(default_factory=dict)


def _check(code: str, result: str, message: str) -> PlanCheck:
    return PlanCheck.model_validate({"code": code, "result": result, "message": message[:1000]})


class OnboardingResolver:
    def __init__(
        self,
        *,
        endpoints: ModelEndpointRepository,
        gateways: GatewayRepository,
        environments: EnvironmentRepository,
        executors: tuple[DeploymentExecutor, ...],
        pricing: PricingService,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._endpoints = endpoints
        self._gateways = gateways
        self._environments = environments
        self._executors = executors
        self._pricing = pricing
        self._clock = clock

    def executor(self, endpoint: ModelEndpoint) -> DeploymentExecutor | None:
        return next((item for item in self._executors if item.supports(endpoint)), None)

    async def executor_for(self, tenant_id: str, endpoint_id: str) -> DeploymentExecutor:
        endpoint = await self._endpoints.get_endpoint(tenant_id, endpoint_id)
        executor = self.executor(endpoint) if endpoint is not None else None
        if executor is None:
            raise NotFoundError("This endpoint can't create deployments any more")
        return executor

    async def resolve(
        self,
        actor: Actor,
        policy: OnboardingPolicyInput,
        event: CatalogEvent,
        cache: ReadCache | None = None,
        *,
        reviewed: ModelDeploymentCreate | None = None,
    ) -> PlanResolution:
        """What the policy comes to for this event now.

        With ``reviewed``, the deployment type and capacity are that deployment's instead of being
        chosen again, so its own price and limits are what gets checked.
        """

        endpoint, environments = await asyncio.gather(
            self._endpoints.get_endpoint(actor.tenant_id, event.endpoint_id),
            load_environment_catalog(self._environments, actor.tenant_id),
        )
        if endpoint is None:
            return self._finish(
                event.endpoint_name,
                None,
                environments,
                None,
                PlanPrice(reason="The endpoint isn't registered any more."),
                ResolvedExposure(kind=policy.exposure.kind),
                [_check("endpointMissing", "block", "The endpoint isn't registered any more.")],
                target=None,
            )
        checks: list[PlanCheck] = []
        catalogue = await self._catalogue(actor, endpoint, cache or ReadCache(), checks)
        existing = await self._endpoints.list_observed_for_endpoint(
            ObservedModelDeployment, actor.tenant_id, endpoint.id, "observedModelDeployment"
        )
        same_model = [
            item
            for item in existing
            if (item.model_name or "").casefold() == event.model.model_name.casefold()
        ]
        if same_version := [
            item for item in same_model if item.model_version == event.model.model_version
        ]:
            if event.kind != "newDeploymentType":
                names = ", ".join(item.deployment_name for item in same_version)
                checks.append(
                    _check(
                        "alreadyDeployed",
                        "review",
                        f"This version already runs on the endpoint as {names}. The plan adds "
                        "another deployment of it.",
                    )
                )
        model = self._listed(policy, event, catalogue, checks)
        sku, capacity = self._sku(policy, model, catalogue, checks, reviewed)
        configuration: ModelDeploymentCreate | None = None
        price = PlanPrice(reason="No deployment type was chosen, so there is no price to check.")
        if sku is not None and capacity is not None:
            configuration = await self._configuration(
                actor, policy, event, endpoint, sku, capacity, checks
            )
            price = await self._price(actor, event, endpoint, sku, capacity)
        exposure = await self._exposure(actor, policy, event, endpoint, environments, checks)
        return self._finish(
            endpoint.name,
            endpoint,
            environments,
            configuration,
            price,
            exposure,
            checks,
            target=catalogue,
            quota=sku.quota if sku else None,
            existing=sorted(item.deployment_name for item in same_model),
            location=event.location or endpoint.capabilities.location,
            lifecycle_status=model.lifecycle_status if model else None,
        )

    async def _catalogue(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        cache: ReadCache,
        checks: list[PlanCheck],
    ) -> DeploymentCatalogue | None:
        executor = self.executor(endpoint)
        if executor is None:
            checks.append(
                _check(
                    "deploymentUnsupported",
                    "block",
                    "MOSAIC can't create deployments on this kind of endpoint.",
                )
            )
            return None
        if endpoint.management_mode != ManagementMode.MANAGE:
            checks.append(
                _check(
                    "endpointReadOnly",
                    "block",
                    f"{endpoint.name} is Read-only in MOSAIC. Turn on Manage deployments for it.",
                )
            )
        task = cache.catalogues.get(endpoint.id)
        if task is None:
            task = asyncio.ensure_future(executor.catalogue(actor, endpoint.id))
            cache.catalogues[endpoint.id] = task
        try:
            catalogue = await task
        except DomainError as error:
            checks.append(
                _check(
                    "catalogUnavailable",
                    "block",
                    f"MOSAIC couldn't read what the account offers now. {error.message}",
                )
            )
            return None
        if catalogue.access.can_deploy:
            checks.append(
                _check("canDeploy", "pass", "MOSAIC may create deployments on this account.")
            )
        else:
            checks.append(_check("deploymentDenied", "block", catalogue.access.message))
        if catalogue.blocking_run_id:
            checks.append(
                _check(
                    ACCOUNT_BUSY,
                    "block",
                    "Another deployment on this account is running or unconfirmed.",
                )
            )
        return catalogue

    @staticmethod
    def _listed(
        policy: OnboardingPolicyInput,
        event: CatalogEvent,
        catalogue: DeploymentCatalogue | None,
        checks: list[PlanCheck],
    ) -> DeployableModel | None:
        if catalogue is None:
            return None
        model = next(
            (item for item in catalogue.models if item.reference() == event.model), None
        )
        if model is None:
            checks.append(
                _check(
                    "notListed", "block", "The account's catalog doesn't list this version now."
                )
            )
            return None
        checks.append(_listing_check(policy, model))
        return model

    @staticmethod
    def _sku(
        policy: OnboardingPolicyInput,
        model: DeployableModel | None,
        catalogue: DeploymentCatalogue | None,
        checks: list[PlanCheck],
        reviewed: ModelDeploymentCreate | None,
    ) -> tuple[DeploymentSku | None, int | None]:
        if catalogue is None or model is None:
            return None, None
        reasons: list[str] = []
        offered = {item.name.casefold(): item for item in model.skus}
        if reviewed is not None:
            sku = offered.get(reviewed.sku_name.casefold())
            if sku is not None:
                return sku, reviewed.capacity
            checks.append(
                _check(
                    "noDeploymentType",
                    "block",
                    f"{sku_label(reviewed.sku_name)} isn't offered for it now.",
                )
            )
            return None, None
        for wanted in policy.deployment.sku_preference:
            sku = offered.get(wanted.casefold())
            if sku is None:
                reasons.append(f"{sku_label(wanted)} isn't offered for it")
                continue
            capacity, reason = choose_capacity(
                sku.capacity, sku.quota, policy.deployment.capacity
            )
            if capacity is None:
                reasons.append(f"{sku_label(sku.name)}: {catalogue.quota_error or reason}")
                continue
            assert sku.quota is not None
            checks.append(
                _check(
                    "quota",
                    "pass",
                    f"{_amount(sku.quota.available)} of {_amount(sku.quota.limit)} "
                    f"{sku_label(sku.name)} quota is free. The plan uses {capacity}.",
                )
            )
            return sku, capacity
        checks.append(
            _check(
                "noDeploymentType",
                "block",
                "None of the policy's deployment types can be used. " + "; ".join(reasons) + ".",
            )
        )
        return None, None

    async def _configuration(
        self,
        actor: Actor,
        policy: OnboardingPolicyInput,
        event: CatalogEvent,
        endpoint: ModelEndpoint,
        sku: DeploymentSku,
        capacity: int,
        checks: list[PlanCheck],
    ) -> ModelDeploymentCreate | None:
        name = deployment_name(policy.deployment.name_template, event.model, sku.name)
        executor = self.executor(endpoint)
        assert executor is not None
        try:
            configuration = ModelDeploymentCreate(
                deployment_name=name,
                model=event.model,
                sku_name=sku.name,
                capacity=capacity,
                version_upgrade_option=policy.deployment.version_upgrade_option,
            )
            taken = await executor.name_taken(actor, endpoint.id, name)
        except DomainError as error:
            checks.append(_check("nameUnverified", "block", error.message))
            return None
        except ValueError:
            checks.append(
                _check(
                    "nameInvalid",
                    "block",
                    f"The policy's naming gives {name!r}, which isn't valid.",
                )
            )
            return None
        checks.append(
            _check(
                "nameTaken",
                "block",
                f"A deployment called {name} already exists. MOSAIC never replaces one.",
            )
            if taken
            else _check("nameFree", "pass", f"No deployment is called {name}.")
        )
        return configuration

    async def _price(
        self,
        actor: Actor,
        event: CatalogEvent,
        endpoint: ModelEndpoint,
        sku: DeploymentSku,
        capacity: int,
    ) -> PlanPrice:
        proposed = ObservedModelDeployment(
            id="proposed",
            tenant_id=actor.tenant_id,
            endpoint_id=endpoint.id,
            snapshot_id="proposed",
            deployment_name="proposed",
            model_name=event.model.model_name,
            model_version=event.model.model_version,
            model_format=event.model.model_format,
            model_publisher=event.model.model_publisher,
            sku_name=sku.name,
            sku_capacity=capacity,
        )
        if not endpoint.capabilities.location and event.location:
            endpoint = endpoint.model_copy(
                update={
                    "capabilities": endpoint.capabilities.model_copy(
                        update={"location": event.location}
                    )
                }
            )
        try:
            found = await self._pricing.quote(actor.tenant_id, endpoint, proposed)
        except DomainError as error:
            return PlanPrice(reason=f"The price list couldn't be read. {error.message}")
        if not isinstance(found, PriceMatch):
            return PlanPrice(reason=f"The price list has no price for {event.model.model_name}.")
        entry = found.entry
        monthly = entry.monthly_amount
        if monthly is None and entry.ptu_hourly is not None:
            monthly = round(entry.ptu_hourly * capacity * HOURS_PER_MONTH, 2)
        return PlanPrice(
            input_per_million=entry.input_per_million,
            output_per_million=entry.output_per_million,
            monthly_cost=monthly,
            source=str(entry.origin),
        )

    async def _exposure(
        self,
        actor: Actor,
        policy: OnboardingPolicyInput,
        event: CatalogEvent,
        endpoint: ModelEndpoint,
        environments: EnvironmentCatalog,
        checks: list[PlanCheck],
    ) -> ResolvedExposure:
        choice = policy.exposure
        if choice.publication is not None:
            gateway = await self._gateways.get_gateway(
                actor.tenant_id, choice.publication.gateway_id
            )
            _gateway_checks(gateway, endpoint, environments, checks)
            return ResolvedExposure(
                kind="publication",
                publication=choice.publication,
                gateway_id=choice.publication.gateway_id,
                gateway_name=gateway.name if gateway else None,
            )
        if choice.pool is None:
            return ResolvedExposure()
        pool = await self._gateways.get_model_pool(actor.tenant_id, choice.pool.pool_id)
        if pool is None:
            checks.append(_check("poolMissing", "block", "The policy's pool doesn't exist."))
            return ResolvedExposure(kind="pool", pool_id=choice.pool.pool_id)
        gateway = await self._gateways.get_gateway(actor.tenant_id, pool.gateway_id)
        _gateway_checks(gateway, endpoint, environments, checks)
        if not pool.has_applied_api():
            checks.append(
                _check("poolNotPublished", "block", f"Publish {pool.display_name} first.")
            )
        elif has_unapplied_changes(pool):
            checks.append(
                _check(
                    "poolHasChanges",
                    "block",
                    f"{pool.display_name} has saved changes nobody has applied. Apply or undo "
                    "them first, so this plan doesn't put them on the gateway.",
                )
            )
        if pool.vendor and pool.vendor.casefold() != event.model.model_format.casefold():
            checks.append(
                _check(
                    "poolVendor",
                    "block",
                    f"{pool.display_name} serves {pool.vendor} models, and this one is from "
                    f"{publisher_name(event.model)}.",
                )
            )
        served = next(
            (
                item
                for item in pool.models
                if (item.model_name or "").casefold() == event.model.model_name.casefold()
                and (
                    item.allow_mixed_versions
                    or item.expected_version == event.model.model_version
                )
            ),
            None,
        )
        if served is None and pool.governed_access is None:
            checks.append(
                _check(
                    "poolOpen",
                    "review",
                    f"{pool.display_name} doesn't use governed access, so everyone who can call "
                    "the pool could call the new model straight away.",
                )
            )
        return ResolvedExposure(
            kind="pool",
            gateway_id=pool.gateway_id,
            gateway_name=gateway.name if gateway else None,
            pool_id=pool.id,
            pool_name=pool.display_name,
            pool_model_name=served.public_name if served else None,
            joins_existing_model=served is not None,
        )

    def _finish(
        self,
        endpoint_name: str,
        endpoint: ModelEndpoint | None,
        environments: EnvironmentCatalog,
        configuration: ModelDeploymentCreate | None,
        price: PlanPrice,
        exposure: ResolvedExposure,
        checks: list[PlanCheck],
        *,
        target: DeploymentCatalogue | None,
        quota: DeploymentQuota | None = None,
        existing: list[str] | None = None,
        location: str | None = None,
        lifecycle_status: str | None = None,
    ) -> PlanResolution:
        key = endpoint.environment if endpoint else None
        definition = next((item for item in environments.environments if item.key == key), None)
        facts = {
            "endpoint": endpoint.id if endpoint else None,
            "environment": key,
            "production": is_production(environments, key),
            "target": target.target.model_dump(mode="json") if target and target.target else None,
            "configuration": configuration.model_dump(mode="json") if configuration else None,
            "lifecycle": lifecycle_status,
            "price": price.model_dump(mode="json"),
            "exposure": exposure.model_dump(mode="json"),
            # Only what a person would weigh. Quota left over changes by the minute.
            "checks": sorted(check.code for check in checks if check.result != "pass"),
        }
        return PlanResolution(
            resolved_at=self._clock(),
            digest=hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest(),
            endpoint_name=endpoint_name,
            location=location,
            environment=key,
            environment_name=definition.display_name if definition else None,
            production=definition.production if definition else None,
            configuration=configuration,
            quota=quota,
            price=price,
            exposure=exposure,
            existing_deployments=existing or [],
            checks=checks,
        )


def _amount(value: float) -> str:
    return f"{value:,.10g}"


def _listing_check(policy: OnboardingPolicyInput, model: DeployableModel) -> PlanCheck:
    status = (model.lifecycle_status or "").casefold()
    if status == "deprecated":
        return _check("deprecated", "block", "The provider is retiring this version.")
    if status == GENERALLY_AVAILABLE:
        return _check("listed", "pass", "The catalog lists this version as generally available.")
    label = (
        f"as {model.lifecycle_status}"
        if model.lifecycle_status
        else "without saying whether it is generally available"
    )
    listed = f"The catalog lists this version {label}."
    # The status can change after the version was found, so the policy is asked about it again.
    if (reason := lifecycle_reason(policy, model.lifecycle_status)) is not None:
        return _check("lifecycleNotCovered", "review", f"{listed} {reason}")
    return _check("notGenerallyAvailable", "pass", listed)


def _gateway_checks(
    gateway: Gateway | None,
    endpoint: ModelEndpoint,
    environments: EnvironmentCatalog,
    checks: list[PlanCheck],
) -> None:
    if gateway is None:
        checks.append(_check("gatewayMissing", "block", "The gateway isn't registered any more."))
        return
    if gateway.azure_cloud != endpoint.azure_cloud:
        checks.append(
            _check(
                "gatewayCloud",
                "block",
                f"{gateway.name} and the endpoint are in different Azure clouds.",
            )
        )
    if gateway.management_mode != ManagementMode.MANAGE or not gateway.access.can_write:
        checks.append(
            _check("gatewayReadOnly", "block", f"MOSAIC can't publish on {gateway.name} now.")
        )
    verdict = permits(environments, gateway.environment, endpoint.environment)
    if verdict.level == VerdictLevel.BLOCKED:
        checks.append(_check("environmentBlocked", "block", verdict.reason))
    elif verdict.level == VerdictLevel.WARNING:
        checks.append(_check("environmentWarning", "review", verdict.reason))


def automatic_checks(
    policy: OnboardingPolicyInput, resolution: PlanResolution, *, recent_deployments: int
) -> list[PlanCheck]:
    """The policy's own limits. Each one that isn't met leaves the plan for a person."""

    limits = policy.guardrails
    found: list[PlanCheck] = []

    def review(code: str, message: str) -> None:
        found.append(_check(code, "review", message))

    if resolution.production is None:
        review(
            "environmentUnclassified",
            f"{resolution.endpoint_name} has no environment, so MOSAIC can't tell whether it is "
            "production.",
        )
    elif resolution.production and not limits.production_opt_in:
        review(
            "productionNotAllowed",
            f"{resolution.endpoint_name} is in {resolution.environment_name}, and the policy "
            "doesn't allow production.",
        )
    if recent_deployments >= limits.max_automatic_deployments:
        review(
            "automaticLimit",
            f"The policy already deployed {recent_deployments} in the last 30 days, which is its "
            "limit.",
        )
    configuration = resolution.configuration
    if configuration is None:
        return found
    price = resolution.price
    provisioned = (
        classify_sku(configuration.sku_name)[0] == CapacityType.PROVISIONED
        or "provisioned" in configuration.sku_name.casefold()
    )
    if not price.known:
        review("noPrice", f"{price.reason} The policy's cost limits can't be checked.")
    elif provisioned:
        if limits.max_monthly_cost is None:
            review(
                "provisionedNeedsLimit",
                "Reserved capacity is billed even when idle, and the policy has no monthly limit.",
            )
        elif price.monthly_cost is None or price.monthly_cost > limits.max_monthly_cost:
            cost = f"${price.monthly_cost:,.2f}" if price.monthly_cost is not None else "unknown"
            review(
                "monthlyCost",
                f"It would cost {cost} a month, over the policy's "
                f"${limits.max_monthly_cost:,.2f}.",
            )
    else:
        for label, actual, ceiling in (
            ("Input", price.input_per_million, limits.max_input_price),
            ("Output", price.output_per_million, limits.max_output_price),
        ):
            if ceiling is not None and (actual is None or actual > ceiling):
                shown = f"${actual:,.2f}" if actual is not None else "an unknown amount"
                review(
                    f"{label.casefold()}Price",
                    f"{label} costs {shown} per million tokens, over the policy's "
                    f"${ceiling:,.2f}.",
                )
    return found


def automatic_stops(
    policy: OnboardingPolicy,
    resolution: PlanResolution,
    plans: Iterable[OnboardingPlan],
    now: datetime,
    *,
    besides: str | None = None,
) -> list[PlanCheck]:
    """Everything that leaves an automatic plan for a person, in the order they'd want to hear it.

    First what blocks it, then the policy's own limits, then what needs someone's judgment.
    """

    recent = recent_automatic(plans, policy.id, now, besides=besides)
    return [
        *resolution.blocked(),
        *automatic_checks(policy, resolution, recent_deployments=recent),
        *(item for item in resolution.checks if item.result == "review"),
    ]


def retry_after(now: datetime) -> datetime:
    return now + timedelta(minutes=5)


__all__ = [
    "ACCOUNT_BUSY",
    "OnboardingResolver",
    "ReadCache",
    "automatic_checks",
    "automatic_stops",
    "retry_after",
]
