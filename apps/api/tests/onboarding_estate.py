"""One fictional estate for the onboarding tests, with a clock the tests move.

The real discovery, deployment, publishing, pool and pricing services run against the Azure and
API Management doubles, so a test sees every request MOSAIC would send.
"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from aoai_double import AI_RESOURCE_ID, FakeDeploymentServices, role_assignment
from apim_double import APIM_PRINCIPAL_ID, CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from conftest import (
    _no_sleep,
    build_aoai_arm_client,
    build_arm_client,
    build_endpoint_service,
    build_gateway_service,
    build_model_pool_service,
)
from mosaic_api.domain import (
    AZURE_OPENAI_USER_ROLE_ID,
    AuditEvent,
    GatewayCreate,
    GatewayUpdate,
    ManagementMode,
    ModelEndpointCreate,
    ModelEndpointUpdate,
    new_id,
)
from mosaic_api.integrations.aoai.client import CognitiveServicesClient
from mosaic_api.integrations.aoai.lifecycle_source import AzureAccountLifecycleSource
from mosaic_api.integrations.aoai.writer import ModelDeploymentWriter
from mosaic_api.integrations.apim.client import ApimClient
from mosaic_api.integrations.apim.writer import ApimWriter
from mosaic_api.model_onboarding import (
    CatalogEventView,
    OnboardingPolicy,
    OnboardingPolicySave,
    OnboardingSettingsUpdate,
)
from mosaic_api.repositories import (
    InMemoryCostCenterRepository,
    InMemoryDirectoryRepository,
    InMemoryEntitlementRepository,
    InMemoryEnvironmentRepository,
    InMemoryGatewayRepository,
    InMemoryMcpEndpointRepository,
    InMemoryModelEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.repositories.memory_model_onboarding import InMemoryModelOnboardingRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_deployments import ModelDeploymentService
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from mosaic_api.services.model_onboarding import build_model_onboarding
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.publishing import PublishingService

# IDs like Entra's: a governed API's policy names the tenant whose tokens it takes.
TENANT = "aaaaaaaa-1111-4aaa-8aaa-aaaaaaaaaaaa"
RUNTIME_CLIENT_ID = "22222222-2222-2222-2222-222222222222"
ADMIN = Actor(object_id="onboarding-admin", tenant_id=TENANT)
# A Tuesday morning in New York. The estate's clock starts here, whatever the real date is.
START = datetime(2026, 12, 22, 15, tzinfo=UTC)
# A Saturday night, weeks after START. Every estate test runs with this as the real date, so one
# that reads the real clock fails now, not when its own dates have passed.
REAL_DATE = datetime(2027, 1, 30, 23, tzinfo=UTC)
OLD = "2024-11-20"
NEW = {"name": "gpt-4.1", "version": "2025-04-14"}


def catalog_model(
    name: str, version: str, *, skus: tuple[str, ...] = ("GlobalStandard",), **changes: Any
) -> dict[str, Any]:
    return {
        "format": "OpenAI",
        "name": name,
        "version": version,
        "lifecycleStatus": "GenerallyAvailable",
        "capabilities": {"chatCompletion": "true"},
        "skus": [
            {
                "name": sku,
                "usageName": f"quota-{sku}",
                "capacity": {"minimum": 1, "maximum": 100, "step": 1, "default": 10},
            }
            for sku in skus
        ],
        **changes,
    }


def set_real_date(monkeypatch: pytest.MonkeyPatch, today: datetime) -> None:
    """Make ``utc_now`` run on from ``today`` everywhere, as if the tests were run then."""

    shift = today - datetime.now(UTC)

    class Shifted(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime.now(tz) + shift

    monkeypatch.setattr("mosaic_api.domain.datetime", Shifted)


async def _yield(_seconds: float) -> None:
    """No waiting, but the deployment and publish tasks still get their turn."""
    await asyncio.sleep(0)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def move(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class OnboardingEstate:
    def __init__(self, *, hosting_verified: bool = True) -> None:
        self.clock = Clock()
        self.azure = FakeDeploymentServices()
        self.azure.models = [catalog_model("gpt-4o", OLD)]
        # The gateway's identity may call the account, as it must before anything is published.
        self.azure.role_assignments.append(
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        )
        self.apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS, sku_name="Developer")
        self.gateways = InMemoryGatewayRepository()
        self.endpoints = InMemoryModelEndpointRepository()
        self.repository = InMemoryModelOnboardingRepository()
        self.environments = InMemoryEnvironmentRepository(
            self.gateways, self.endpoints, InMemoryMcpEndpointRepository()
        )
        self.gateway_service = build_gateway_service(self.apim, self.gateways)
        self.endpoint_service = build_endpoint_service(
            self.azure, repository=self.endpoints, gateway_repository=self.gateways
        )
        directory = InMemoryDirectoryRepository()
        cost_centers = InMemoryCostCenterRepository(directory)
        entitlements = InMemoryEntitlementRepository(directory_repository=directory)
        gateway_arm = build_arm_client(self.apim)
        self.publishing = PublishingService(
            self.gateways,
            endpoint_repository=self.endpoints,
            directory_repository=directory,
            entitlement_repository=entitlements,
            cost_center_repository=cost_centers,
            environment_repository=self.environments,
            client_factory=lambda resource: ApimClient(gateway_arm, resource),
            writer_factory=lambda resource: ApimWriter(gateway_arm, resource),
            model_runtime_client_id=RUNTIME_CLIENT_ID,
        )
        self.pools = build_model_pool_service(
            self.apim,
            self.gateways,
            self.endpoints,
            environment_repository=self.environments,
            directory_repository=directory,
            entitlement_repository=entitlements,
            cost_center_repository=cost_centers,
        )
        self.pricing = PricingService(
            InMemoryPricingRepository(),
            endpoint_repository=self.endpoints,
            gateway_repository=self.gateways,
            clock=self.clock,
        )
        self.deployments = self.deployment_service()
        arm = build_aoai_arm_client(self.azure)
        self.lifecycle = ModelLifecycleService(
            self.endpoints,
            gateways=self.gateways,
            environments=self.environments,
            cost_centers=cost_centers,
            sources=[AzureAccountLifecycleSource(lambda item: CognitiveServicesClient(arm, item))],
            clock=self.clock,
        )
        self.hosting_verified = hosting_verified
        self.onboarding = self.onboarding_service()
        self.endpoint_id = self.gateway_id = ""

    def deployment_service(self) -> ModelDeploymentService:
        arm = build_aoai_arm_client(self.azure)
        return ModelDeploymentService(
            self.endpoints,
            gateway_repository=self.gateways,
            endpoint_service=self.endpoint_service,
            client_factory=lambda resource: CognitiveServicesClient(arm, resource),
            writer_factory=lambda resource: ModelDeploymentWriter(arm, resource),
            sleep=_no_sleep,
            poll_attempts=3,
        )

    def onboarding_service(self) -> Any:
        """A new one is what an API restart gives: only saved records carry over."""

        self.lifecycle._listeners.clear()
        return build_model_onboarding(
            self.repository,
            tenant_id=TENANT,
            lifecycle=self.lifecycle,
            endpoints=self.endpoints,
            gateways=self.gateways,
            environments=self.environments,
            executors=(self.deployments,),
            pricing=self.pricing,
            publishing=self.publishing,
            pools=self.pools,
            hosting_verified=self.hosting_verified,
            clock=self.clock,
            sleep=_yield,
        )

    async def setup(self, *, environment: str | None = "development") -> None:
        gateway = await self.gateway_service.register(
            ADMIN, GatewayCreate.model_validate({"azure_resource_id": RESOURCE_ID})
        )
        await self.gateway_service.sync_now(ADMIN, gateway.id)
        await self.gateway_service.update(
            ADMIN, gateway.id, GatewayUpdate(management_mode=ManagementMode.MANAGE)
        )
        self.gateway_id = gateway.id
        endpoint = await self.endpoint_service.register(
            ADMIN, ModelEndpointCreate(azure_resource_id=AI_RESOURCE_ID)
        )
        await self.endpoint_service.sync_now(ADMIN, endpoint.id)
        await self.endpoint_service.update(
            ADMIN, endpoint.id, ModelEndpointUpdate(management_mode="manage")
        )
        self.endpoint_id = endpoint.id
        await self.classify(environment)
        await self.discover()

    async def classify(self, environment: str | None) -> None:
        audit = AuditEvent(
            id=new_id("audit"),
            tenant_id=TENANT,
            action="test.classified",
            resource_type="test",
            resource_id="test",
            actor_object_id="test",
        )
        endpoint = await self.endpoints.get_endpoint(TENANT, self.endpoint_id)
        gateway = await self.gateways.get_gateway(TENANT, self.gateway_id)
        assert endpoint is not None and gateway is not None
        await self.endpoints.save_endpoint(
            endpoint.model_copy(update={"environment": environment}), audit
        )
        await self.gateways.save_gateway(
            gateway.model_copy(update={"environment": environment}), audit
        )

    async def discover(self) -> None:
        # Later than the last read, as it always is, so the newest one is never in doubt.
        self.clock.move(seconds=1)
        run = await self.lifecycle.discover(ADMIN, self.endpoint_id, uuid4())
        assert run.status == "complete", run.findings

    async def release(self, *models: dict[str, Any]) -> None:
        """The provider lists more, and an administrator reads the catalog."""

        self.azure.models = [*self.azure.models, *models]
        await self.discover()

    def policy(self, **changes: Any) -> OnboardingPolicySave:
        payload: dict[str, Any] = {
            "name": "GPT-4 family",
            "enabled": True,
            "enableConfirmed": True,
            "match": {"namePatterns": ["gpt-4*"]},
            "endpointIds": [self.endpoint_id],
            "deployment": {
                "skuPreference": ["GlobalStandard"],
                "capacity": {"strategy": "maxAvailable", "ceiling": 40},
            },
        }
        payload.update(changes)
        return OnboardingPolicySave.model_validate(payload)

    async def save_policy(self, **changes: Any) -> OnboardingPolicy:
        return await self.onboarding.save_policy(ADMIN, self.policy(**changes))

    def publish_exposure(self) -> dict[str, Any]:
        return {"kind": "publication", "publication": {"gatewayId": self.gateway_id}}

    async def automate(self, *, watch: bool = False) -> None:
        settings = await self.onboarding.settings(TENANT)
        await self.onboarding.update_settings(
            ADMIN,
            OnboardingSettingsUpdate(
                expected_revision=settings.revision,
                watch_enabled=watch,
                automation_enabled=True,
            ),
        )

    async def stop_automation(self) -> None:
        settings = await self.onboarding.settings(TENANT)
        await self.onboarding.update_settings(
            ADMIN,
            OnboardingSettingsUpdate(
                expected_revision=settings.revision, watch_enabled=False, automation_enabled=False
            ),
        )

    async def run_pass(self) -> None:
        await self.onboarding.run_once()
        await self.settle()

    async def settle(self) -> None:
        await self.onboarding._runner.wait_for_idle()

    async def views(self) -> list[CatalogEventView]:
        return await self.onboarding.list_events(ADMIN)

    async def view(self, model: str = "gpt-4.1") -> CatalogEventView:
        return next(item for item in await self.views() if item.event.model.model_name == model)

    async def approve(self, model: str = "gpt-4.1") -> CatalogEventView:
        view = await self.view(model)
        assert view.plan is not None
        await self.onboarding.approve(ADMIN, view.event.id, view.plan.resolution.digest)
        await self.settle()
        return await self.view(model)

    def existing(self) -> list[dict[str, Any]]:
        """The deployments nobody here created, to compare before and after."""

        created = {item["name"] for item in self.azure.writes}
        return deepcopy([item for item in self.azure.deployments if item["name"] not in created])

    def notified(self) -> list[str]:
        return [str(item.event_type) for item in self.repository.notification_events.values()]

    def audited(self) -> list[str]:
        return [item.action for item in self.repository.audit_events.values()]

    async def aclose(self) -> None:
        await self.onboarding.aclose()
        await self.deployments.aclose()
        await self.publishing.aclose()
        await self.pools.aclose()
        await self.endpoint_service.aclose()
        await self.gateway_service.aclose()
