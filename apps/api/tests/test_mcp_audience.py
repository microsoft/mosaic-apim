"""Which sign-in audiences MOSAIC may name for an MCP server. Offline: nothing calls Entra."""

from unittest.mock import AsyncMock

import pytest
from conftest import build_mcp_service
from mcp_double import FakeMcpServer, build_http_client
from mosaic_api.domain import McpEndpointCreate, McpEndpointUpdate
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.mcp.audience import mcp_audience_reason
from mosaic_api.repositories import (
    InMemoryEntitlementRepository,
    InMemoryGatewayRepository,
    InMemoryMcpEndpointRepository,
)
from mosaic_api.services import McpEndpointService
from mosaic_api.services.directory import Actor
from mosaic_api.services.mcp_endpoints import build_mcp_client_factory

ACTOR = Actor(object_id="admin-object-id", tenant_id="tenant-test")
URL = "https://mcp.example.com/mcp"

REFUSED = [
    # A Microsoft service's, in the forms an administrator might type.
    "https://graph.microsoft.com",
    "HTTPS://Graph.Microsoft.com/.default",
    "https://cognitiveservices.azure.com/",
    # An application ID alone doesn't say whose application it is.
    "5f1c2c5e-6b0a-4c39-9d3e-0f6f0c2f7a11",
    "api://AzureADTokenExchange",
    "api://azureadtokenexchangeusgov/.default",
    # Another server's.
    "https://other.example.com",
    "https://example.com.contoso.com",
    "https://mcp.example.com@contoso.com",
    # Not one well-formed audience.
    "https://com",
    "http://mcp.example.com",
    "https://mcp.example.com:8443",
    "https://mcp.example.com?x=1",
    "api://contoso-mcp/.default api://contoso-other/.default",
    "api://",
    "urn:contoso:mcp",
]
ACCEPTED = [
    "api://contoso-mcp",
    "api://5f1c2c5e-6b0a-4c39-9d3e-0f6f0c2f7a11/.default",
    "https://mcp.example.com",
    "https://example.com/mcp",
]


@pytest.mark.parametrize(
    ("server", "audience", "accepted"),
    [
        ("https://contoso.azurewebsites.net/mcp", "https://contoso.azurewebsites.net", True),
        ("https://contoso.azurewebsites.net/mcp", "https://azurewebsites.net", False),
        ("https://contoso.services.ai.azure.com/mcp", "https://ai.azure.com", False),
        ("https://contoso.azure-api.net/mcp", "api://contoso-mcp", True),
    ],
)
def test_only_the_exact_address_counts_on_a_domain_servers_share(
    server: str, audience: str, accepted: bool
) -> None:
    assert (mcp_audience_reason(server, audience) is None) is accepted


def _service(
    server: FakeMcpServer, repository: InMemoryMcpEndpointRepository, resolver: AsyncMock
) -> McpEndpointService:
    return McpEndpointService(
        repository,
        gateway_repository=InMemoryGatewayRepository(),
        entitlement_repository=InMemoryEntitlementRepository(),
        client_factory=build_mcp_client_factory(build_http_client(server)),
        token_resolver=resolver,
    )


def _create(audience: str) -> McpEndpointCreate:
    return McpEndpointCreate.model_validate({"endpoint": URL, "resourceAudience": audience})


@pytest.mark.parametrize("audience", REFUSED)
async def test_registration_asks_for_no_token(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository, audience: str
) -> None:
    resolver = AsyncMock(return_value="entra-token")

    with pytest.raises(ValidationError):
        await _service(fake_mcp, mcp_repository, resolver).register(ACTOR, _create(audience))

    resolver.assert_not_awaited()
    assert fake_mcp.requests == []
    assert mcp_repository.endpoints == {}


@pytest.mark.parametrize("audience", ACCEPTED)
async def test_an_applications_own_audience_still_works(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository, audience: str
) -> None:
    resolver = AsyncMock(return_value="entra-token")

    endpoint = await _service(fake_mcp, mcp_repository, resolver).register(ACTOR, _create(audience))

    resolver.assert_awaited_once_with(audience)
    assert endpoint.status == "connected"


async def test_an_update_is_held_to_the_same_rule(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository
) -> None:
    service = build_mcp_service(fake_mcp, repository=mcp_repository)
    endpoint = await service.register(ACTOR, _create("api://contoso-mcp"))

    with pytest.raises(ValidationError, match="own audience"):
        await service.update(
            ACTOR, endpoint.id, McpEndpointUpdate(resource_audience="https://graph.microsoft.com")
        )

    assert (await service.get_endpoint(ACTOR, endpoint.id)).resource_audience == "api://contoso-mcp"


@pytest.mark.parametrize("connection", [None, "connection-one"])
async def test_a_server_saved_before_the_rule_gets_no_token(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository, connection: str | None
) -> None:
    resolver = AsyncMock(return_value="entra-token")
    service = _service(fake_mcp, mcp_repository, resolver)
    service._connection_token_resolver = resolver
    endpoint = await service.register(ACTOR, _create("api://contoso-mcp"))
    mcp_repository.endpoints[endpoint.id] = endpoint.model_copy(
        update={
            "resource_audience": "https://graph.microsoft.com",
            "azure_connection_id": connection,
        }
    )
    resolver.reset_mock()
    fake_mcp.requests.clear()

    run = await service.sync_now(ACTOR, endpoint.id)
    checked = await service.preflight(ACTOR, endpoint.id)

    assert run.status == "failed"
    assert checked.access.can_discover is False
    assert "own audience" in (checked.access.message or "")
    resolver.assert_not_awaited()
    assert fake_mcp.requests == []
