"""Discovery in Azure Government: fictional accounts, not proof that a sovereign API agrees."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import cast
from uuid import uuid4

import httpx
import pytest
from aoai_double import AI_RESOURCE_ID, FakeCognitiveServices
from azure.core.credentials_async import AsyncTokenCredential
from mosaic_api.azure_connections import AzureConnectionService
from mosaic_api.clouds import AzureCloud, cloud_profile
from mosaic_api.domain import CognitiveServicesResourceId, ModelEndpointCreate
from mosaic_api.errors import NotFoundError, ValidationError
from mosaic_api.integrations.aoai.client import CognitiveServicesClient
from mosaic_api.integrations.aoai.lifecycle_source import AzureAccountLifecycleSource
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.azure_connections import AzureClientRegistry
from mosaic_api.model_lifecycle import DiscoveryRun
from mosaic_api.repositories import (
    InMemoryCostCenterRepository,
    InMemoryDirectoryRepository,
    InMemoryEnvironmentRepository,
    InMemoryGatewayRepository,
    InMemoryMcpEndpointRepository,
    InMemoryModelEndpointRepository,
)
from mosaic_api.services.model_endpoints import ModelEndpointService
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from test_cloud_routing import ACTOR, ScopedCredential, valid_connection

COMMERCIAL_HOST = "management.azure.com"
GOVERNMENT_HOST = "management.usgovcloudapi.net"
OLD = {"format": "OpenAI", "name": "gpt-4o", "version": "2024-08-06"}
NEW = {"format": "OpenAI", "name": "gpt-4o", "version": "2024-11-20"}


@dataclass
class Estate:
    """One account path that exists in both clouds, with a different catalog in each."""

    lifecycle: ModelLifecycleService
    clouds: dict[str, FakeCognitiveServices]
    credentials: dict[str, ScopedCredential]
    commercial_id: str = ""
    government_id: str = ""
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    next_link: str | None = None
    refuse_connection: bool = False

    async def discover(self, endpoint_id: str) -> DiscoveryRun:
        return await self.lifecycle.discover(ACTOR, endpoint_id, uuid4())


@pytest.fixture
async def estate() -> AsyncIterator[Estate]:
    clouds = {COMMERCIAL_HOST: FakeCognitiveServices(), GOVERNMENT_HOST: FakeCognitiveServices()}
    for fake in clouds.values():
        fake.models, fake.deployments = [OLD], []

    def handler(request: httpx.Request) -> httpx.Response:
        built.sent.append((request.method, request.url.host, request.url.path))
        response = clouds[request.url.host].handler(request)
        if request.url.host != GOVERNMENT_HOST or response.status_code != 200:
            return response
        payload = response.json()
        if request.url.path == AI_RESOURCE_ID:
            payload["location"] = "usgovvirginia"
            payload["properties"]["endpoint"] = "https://fictional.openai.azure.us"
        if request.url.path.endswith("/models") and built.next_link:
            payload["nextLink"] = built.next_link
        return httpx.Response(200, json=payload)

    async def validate(tenant: str, connection: str | None, cloud: AzureCloud) -> None:
        await valid_connection(tenant, connection, cloud)
        if built.refuse_connection:
            raise ValidationError("The Azure connection belongs to a different Azure cloud")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        credentials = {
            cloud: ScopedCredential(f"{cloud}-principal") for cloud in ("commercial", "government")
        }
        arms = {
            cloud: ArmClient(
                cast(AsyncTokenCredential, credentials[cloud]),
                client=http,
                base_url=cloud_profile(cast(AzureCloud, cloud)).arm_endpoint,
                scope=cloud_profile(cast(AzureCloud, cloud)).arm_scope,
            )
            for cloud in credentials
        }
        gateways, endpoints = InMemoryGatewayRepository(), InMemoryModelEndpointRepository()
        directory = InMemoryDirectoryRepository()
        built = Estate(
            ModelLifecycleService(
                endpoints,
                gateways=gateways,
                environments=InMemoryEnvironmentRepository(
                    gateways, endpoints, InMemoryMcpEndpointRepository()
                ),
                cost_centers=InMemoryCostCenterRepository(directory),
                sources=[
                    AzureAccountLifecycleSource(
                        lambda item: CognitiveServicesClient(arms[item.azure_cloud], item),
                        validate,
                    )
                ],
            ),
            clouds,
            credentials,
        )
        service = ModelEndpointService(
            endpoints,
            gateway_repository=gateways,
            client_factory=lambda item: CognitiveServicesClient(arms[item.azure_cloud], item),
            connection_validator=valid_connection,
        )
        built.commercial_id = (
            await service.register(ACTOR, ModelEndpointCreate(azure_resource_id=AI_RESOURCE_ID))
        ).id
        built.government_id = (
            await service.register(
                ACTOR,
                ModelEndpointCreate(
                    azure_resource_id=AI_RESOURCE_ID,
                    azure_cloud="government",
                    azure_connection_id="connection-one",
                ),
            )
        ).id
        built.sent.clear()
        for credential in credentials.values():
            credential.scopes.clear()
        yield built


async def test_government_is_read_only_through_its_own_connection(estate: Estate) -> None:
    run = await estate.discover(estate.government_id)
    assert run.status == "complete", run.findings
    assert (run.source.cloud, run.source.location) == ("government", "usgovvirginia")
    assert run.source.connection_id == "connection-one"
    # Three reads of one account, on Government's own host, and nothing else.
    assert sorted(estate.sent) == [
        ("GET", GOVERNMENT_HOST, AI_RESOURCE_ID),
        ("GET", GOVERNMENT_HOST, f"{AI_RESOURCE_ID}/deployments"),
        ("GET", GOVERNMENT_HOST, f"{AI_RESOURCE_ID}/models"),
    ]
    assert estate.credentials["commercial"].scopes == []
    assert set(estate.credentials["government"].scopes) == {
        ("https://management.usgovcloudapi.net/.default",)
    }


async def test_the_same_account_path_in_two_clouds_stays_apart(estate: Estate) -> None:
    await estate.discover(estate.commercial_id)
    government = await estate.discover(estate.government_id)
    estate.clouds[GOVERNMENT_HOST].models = [OLD, NEW]
    await estate.discover(estate.government_id)

    ours = await estate.lifecycle.list_proposals(ACTOR, estate.commercial_id)
    theirs = await estate.lifecycle.list_proposals(ACTOR, estate.government_id)
    assert [item.change for item in ours.items] == ["baseline"]
    assert sorted(item.change for item in theirs.items) == ["new", "unchanged"]
    assert not {item.id for item in ours.items} & {item.id for item in theirs.items}
    with pytest.raises(NotFoundError):
        await estate.lifecycle.get_run(ACTOR, estate.commercial_id, government.id)


async def test_a_refused_connection_reads_nothing(estate: Estate) -> None:
    estate.refuse_connection = True
    run = await estate.discover(estate.government_id)
    assert run.status == "failed"
    assert run.findings == ["The Azure connection belongs to a different Azure cloud"]
    assert estate.sent == []


@pytest.mark.parametrize("connection", [None, "host"])
async def test_mosaics_own_identity_never_reads_government(connection: str | None) -> None:
    """The app's real client registry refuses, so nothing falls back to the host's identity."""

    host = ScopedCredential("host-principal")

    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"Nothing may be sent: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as http:
        credential = cast(AsyncTokenCredential, host)
        registry = AzureClientRegistry(
            cast(AzureConnectionService, None),
            host_arm=ArmClient(credential, client=http),
            host_credential=credential,
            host_logs=None,
        )
        resource = CognitiveServicesResourceId.parse(
            AI_RESOURCE_ID, azure_cloud="government", azure_connection_id=connection
        )
        with pytest.raises(ValidationError, match="require a Government Azure connection"):
            registry.arm_for(resource)
    assert host.scopes == []


@pytest.mark.parametrize(
    "link",
    [
        # Another cloud's host never gets Government's token, whatever the page says.
        f"https://{COMMERCIAL_HOST}{AI_RESOURCE_ID}/models?page=2",
        # A catalog that never ends isn't a complete one.
        f"https://{GOVERNMENT_HOST}{AI_RESOURCE_ID}/models?page=2",
    ],
)
async def test_an_unfinished_catalog_keeps_the_last_complete_read(
    estate: Estate, link: str
) -> None:
    complete = await estate.discover(estate.government_id)
    estate.sent.clear()
    # The next pages would say the version is gone.
    estate.clouds[GOVERNMENT_HOST].models = []
    estate.next_link = link
    run = await estate.discover(estate.government_id)
    assert run.status == "partial", run.findings
    assert {host for _, host, _ in estate.sent} == {GOVERNMENT_HOST}
    listed = await estate.lifecycle.list_proposals(ACTOR, estate.government_id)
    assert listed.last_complete is not None and listed.last_complete.id == complete.id
    assert listed.evidence_current is False
    assert [(item.change, item.listed) for item in listed.items] == [("baseline", True)]
