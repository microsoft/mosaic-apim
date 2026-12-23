"""Which sign-in audiences MOSAIC may name for an MCP server. Offline: nothing calls Entra."""

from unittest.mock import AsyncMock

import pytest
from conftest import build_mcp_service
from mcp_double import FakeMcpServer, build_http_client
from mosaic_api.clouds import (
    GRAPH_HOSTS,
    LOG_ANALYTICS_HOSTS,
    cloud_profile,
    is_azure_service_host,
)
from mosaic_api.config import Settings
from mosaic_api.domain import (
    KEY_VAULT_HOST_SUFFIXES,
    McpAuthMode,
    McpEndpointCreate,
    McpEndpointUpdate,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.mcp import admit_mcp_url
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
    # A wider domain than the server's address, whoever owns it.
    "https://example.com",
    "https://com",
    "https://example.com.contoso.com",
    "https://mcp.example.com@contoso.com",
    # Not one well-formed audience.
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
    "https://MCP.example.com/mcp",
]


@pytest.mark.parametrize(
    ("server", "audience", "accepted"),
    [
        ("https://contoso.azurewebsites.net/mcp", "https://contoso.azurewebsites.net", True),
        ("https://contoso.azurewebsites.net/mcp", "https://azurewebsites.net", False),
        ("https://contoso.services.ai.azure.com/mcp", "https://ai.azure.com", False),
        ("https://contoso.co.uk/mcp", "https://contoso.co.uk", True),
        ("https://contoso.co.uk/mcp", "https://co.uk", False),
        ("https://contoso.westeurope.azurecontainer.io/mcp", "https://azurecontainer.io", False),
        ("https://contoso.github.io/mcp", "https://github.io", False),
        ("https://mcp.example.com:8443/mcp", "https://mcp.example.com", True),
        # Behind Azure Relay, only the application's own audience is the server's.
        ("https://contoso.servicebus.windows.net/mcp", "api://contoso-mcp", True),
        (
            "https://contoso.servicebus.windows.net/mcp",
            "https://contoso.servicebus.windows.net",
            False,
        ),
        (
            "https://contoso.servicebus.usgovcloudapi.net/mcp",
            "https://contoso.servicebus.usgovcloudapi.net/.default",
            False,
        ),
        ("https://contoso.azure-api.net/mcp", "api://contoso-mcp", True),
    ],
)
def test_only_the_servers_exact_address_counts(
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


def _with_key(audience: str) -> McpEndpointCreate:
    return McpEndpointCreate.model_validate(
        {
            "endpoint": URL,
            "resourceAudience": audience,
            "credentialSecretUri": "https://kv.vault.azure.net/secrets/mcp-token",
        }
    )


async def test_a_server_that_uses_a_key_isnt_held_to_an_audience(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository
) -> None:
    service = build_mcp_service(fake_mcp, repository=mcp_repository)
    issue_token = AsyncMock(return_value="entra-token")
    service._token_resolver = issue_token

    endpoint = await service.register(ACTOR, _with_key("https://graph.microsoft.com"))

    assert endpoint.status == "connected"
    assert endpoint.resource_audience is None

    # One saved with the audience it never used keeps working too.
    mcp_repository.endpoints[endpoint.id] = endpoint.model_copy(
        update={"resource_audience": "https://graph.microsoft.com"}
    )
    assert (await service.sync_now(ACTOR, endpoint.id)).status == "succeeded"
    assert (await service.preflight(ACTOR, endpoint.id)).status == "connected"
    issue_token.assert_not_awaited()


async def test_no_path_from_a_key_to_managed_identity_skips_the_rule(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository
) -> None:
    resolver = AsyncMock(return_value="entra-token")
    service = build_mcp_service(fake_mcp, repository=mcp_repository)
    service._token_resolver = resolver
    keyed = await service.register(ACTOR, _with_key("https://graph.microsoft.com"))

    # The same address in the other mode, while it's registered and after it's removed.
    for _ in range(2):
        with pytest.raises(ValidationError, match="own audience"):
            await service.register(ACTOR, _create("https://graph.microsoft.com"))
        if keyed.id in mcp_repository.endpoints:
            await service.delete(ACTOR, keyed.id)

    # A record whose mode changed some other way.
    mcp_repository.endpoints[keyed.id] = keyed.model_copy(
        update={
            "auth_mode": McpAuthMode.MANAGED_IDENTITY,
            "resource_audience": "https://graph.microsoft.com",
        }
    )
    assert (await service.sync_now(ACTOR, keyed.id)).status == "failed"
    resolver.assert_not_awaited()


@pytest.mark.parametrize("domain", ["servicebus.windows.net", "servicebus.usgovcloudapi.net"])
async def test_a_server_behind_azure_relay_needs_its_applications_audience(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository, domain: str
) -> None:
    service = build_mcp_service(fake_mcp, repository=mcp_repository)
    issue_token = AsyncMock(return_value="entra-token")
    service._token_resolver = issue_token
    address = f"https://contoso.{domain}"

    def server(name: str, **sign_in: str) -> McpEndpointCreate:
        return McpEndpointCreate.model_validate({"endpoint": f"{address}/{name}/mcp", **sign_in})

    with pytest.raises(ValidationError, match="MCP server's own"):
        await service.register(ACTOR, server("refused", resourceAudience=address))
    issue_token.assert_not_awaited()
    assert fake_mcp.requests == []
    assert mcp_repository.endpoints == {}

    secret = "https://kv.vault.azure.net/secrets/mcp-token"
    for allowed in (server("key", credentialSecretUri=secret), server("open")):
        assert (await service.register(ACTOR, allowed)).status == "connected"
    issue_token.assert_not_awaited()

    entra = await service.register(ACTOR, server("entra", resourceAudience="api://contoso-mcp"))
    assert entra.status == "connected"
    issue_token.assert_awaited_once_with("api://contoso-mcp")


AZURE_SERVICES = [
    "https://management.azure.com",
    "https://westeurope.management.azure.com",
    "https://Management.Azure.com.",
    "https://management.usgovcloudapi.net",
    "https://management.core.windows.net",
    "https://api.loganalytics.azure.com",
    "https://api.loganalytics.io",
    "https://api.loganalytics.us",
    "https://graph.microsoft.com",
    "https://graph.microsoft.us",
    "https://dod-graph.microsoft.us",
    "https://contoso.vault.azure.net",
    "https://contoso.vault.usgovcloudapi.net",
    "https://contoso.managedhsm.azure.net",
    "https://contoso.documents.azure.com",
    "https://contoso.documents.azure.us",
    "https://contoso.blob.core.windows.net",
    "https://contoso.queue.core.usgovcloudapi.net",
    "https://contoso.z01.blob.storage.azure.net",
]


@pytest.mark.parametrize("address", AZURE_SERVICES)
def test_azures_own_services_are_never_mcp_servers(address: str) -> None:
    for allow_private in (False, True):
        with pytest.raises(ValidationError, match="service endpoints"):
            admit_mcp_url(f"{address}/mcp", allow_private=allow_private)


def test_every_azure_service_mosaic_calls_is_refused() -> None:
    fields = Settings.model_fields
    called = [str(fields[name].default) for name in ("log_analytics_endpoint", "graph_endpoint")]
    for cloud in ("commercial", "government"):
        profile = cloud_profile(cloud)
        called += [profile.arm_endpoint, profile.log_analytics_endpoint]
    called += [f"https://{host}" for host in LOG_ANALYTICS_HOSTS | GRAPH_HOSTS]
    called += [f"https://contoso{suffix}" for suffix in KEY_VAULT_HOST_SUFFIXES]

    assert [url for url in called if not is_azure_service_host(url)] == []


@pytest.mark.parametrize(
    "address",
    [
        "https://management.example.com/mcp",
        "https://notmanagement.azure.com/mcp",
        "https://contoso.azurewebsites.net/mcp",
        "https://contoso.eastus2.azurecontainerapps.io/mcp",
        "https://contoso.azure-api.net/mcp",
        # Azure Relay, in front of a customer's own server.
        "https://contoso.servicebus.windows.net/tools/mcp",
    ],
)
def test_a_customers_server_isnt_an_azure_service(address: str) -> None:
    assert admit_mcp_url(address) == address


@pytest.mark.parametrize("mode", list(McpAuthMode))
async def test_an_azure_service_is_refused_and_sent_nothing(
    fake_mcp: FakeMcpServer, mcp_repository: InMemoryMcpEndpointRepository, mode: McpAuthMode
) -> None:
    address = "https://management.azure.com"
    resolver = AsyncMock(return_value="entra-token")
    service = build_mcp_service(fake_mcp, repository=mcp_repository)
    service._token_resolver = resolver
    request: dict[str, object] = {"endpoint": f"{address}/mcp", "authMode": mode}
    if mode == McpAuthMode.MANAGED_IDENTITY:
        request["resourceAudience"] = address
    if mode == McpAuthMode.API_KEY:
        request["credentialSecretUri"] = "https://kv.vault.azure.net/secrets/mcp-token"

    with pytest.raises(ValidationError, match="service endpoints"):
        await service.register(ACTOR, McpEndpointCreate.model_validate(request))
    assert mcp_repository.endpoints == {}

    # One saved before MOSAIC refused them.
    saved = await service.register(ACTOR, _create("api://contoso-mcp"))
    mcp_repository.endpoints[saved.id] = saved.model_copy(
        update={
            "endpoint": f"{address}/mcp",
            "auth_mode": mode,
            "resource_audience": address if mode == McpAuthMode.MANAGED_IDENTITY else None,
        }
    )
    fake_mcp.requests.clear()
    resolver.reset_mock()

    assert (await service.sync_now(ACTOR, saved.id)).status == "failed"
    checked = await service.preflight(ACTOR, saved.id)

    assert "service endpoints" in (checked.access.message or "")
    resolver.assert_not_awaited()
    assert fake_mcp.requests == []
