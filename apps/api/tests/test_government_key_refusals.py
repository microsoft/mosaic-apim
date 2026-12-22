"""What an Azure Government gateway still refuses to reach with an API key.

A Government gateway reaches an Azure backend with its own managed identity, never with a key.
Seven separate checks say so: two when a model is published, two when a pool is assessed, one in
each policy renderer, and the endpoint service's own key checks. AWS Bedrock is the one exception
(ADR 0041), and ``test_bedrock_govcloud.py`` covers it. These tests hold every other case at the
check that refuses it, so letting Bedrock through can't let anything else through with it.

Registration refuses these endpoints too, so each test writes the record straight to the
repository. That is the point: every later check has to hold on its own.
"""

import re
from typing import Any

import pytest
from apim_double import FakeApim
from key_vault_double import SECRET_URI, FakeKeyStore
from mosaic_api.domain import (
    ApiShape,
    DeclaredDeployment,
    EndpointAuthMode,
    ModelAccessSettings,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointUpdate,
    ModelProvider,
    model_access_subscription_name,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.integrations.pool_policy import PoolRoute, PoolTarget
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_access_policy import _anthropic, _snapshot
from test_external_chat_publishing import MODEL as CHAT_MODEL
from test_external_chat_publishing import _harness as _chat_harness
from test_external_chat_publishing import _publication as _chat_publication
from test_government_runtime import _government_arm
from test_key_endpoints import ACTOR, CLAUDE, GPT, KEY, KeyWorld
from test_key_publishing import TOKENS, KeyHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import Estate, _gpt4o, _member, _model
from test_pool_backend_keys import _key_secret
from test_pool_policy_governed import GPT as POOL_GPT
from test_pool_policy_governed import _grant as _pool_grant
from test_pool_policy_governed import _pool
from test_pool_policy_governed import _render as _render_pool
from test_pool_policy_governed import _snapshot as _pool_snapshot

OPENAI_ORIGIN = "https://api.openai.com"

CONNECTION = "government-connection"
GOVERNMENT: dict[str, Any] = {"azure_cloud": "government", "azure_connection_id": CONNECTION}
GOVERNMENT_SECRET_URI = "https://kv-contoso-gov.vault.usgovcloudapi.net/secrets/fabrikam-key"
KEYS_ONLY = ModelAccessSettings(keys_enabled=True, entra_enabled=False)
IDENTITY_REQUIRED = "Government.*managed identity"
SAME_CLOUD = "must be in the same Azure cloud"
# The two kinds of Azure resource a key can reach, each with the host it has in Azure Government.
AZURE_KEYED = [
    pytest.param(
        ModelProvider.AZURE_AI_FOUNDRY,
        "https://fabrikam-foundry.cognitiveservices.azure.us",
        id="foundry",
    ),
    pytest.param(
        ModelProvider.AZURE_OPENAI, "https://fabrikam-aoai.openai.azure.us", id="azure-openai"
    ),
]


def use_government_arm(service: Any, apim: FakeApim) -> None:
    """Reach the API Management double through Azure Government's Resource Manager."""

    arm = _government_arm(apim.handler)
    service._client_factory = lambda resource: ApimClient(arm, resource)
    service._writer_factory = lambda resource: ApimWriter(arm, resource)


async def _harness(*, gateway: dict[str, Any] | None = None, **endpoint: Any) -> KeyHarness:
    """The key-publishing harness, with its gateway and endpoint records moved between clouds."""

    harness = KeyHarness(governed=True)
    await harness.setup()
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update=GOVERNMENT if gateway is None else gateway
    )
    _change_endpoint(harness, **endpoint)
    return harness


def _change_endpoint(harness: KeyHarness, **changes: Any) -> None:
    endpoints = harness.world.endpoint_repository.endpoints
    current = endpoints[harness.endpoint_id]
    endpoints[harness.endpoint_id] = ModelEndpoint.model_validate(
        {**current.model_dump(by_alias=False), **changes}
    )


class TestPublishing:
    @pytest.mark.parametrize(("provider", "url"), AZURE_KEYED)
    @pytest.mark.parametrize("deployment", ["claude-sonnet-4-5", "gpt-4-1"])
    async def test_an_azure_backend_with_a_key_cant_be_published(
        self, provider: ModelProvider, url: str, deployment: str
    ) -> None:
        harness = await _harness(provider=provider, endpoint=url, **GOVERNMENT)
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.publish(deployment, enforcement=TOKENS)

    @pytest.mark.parametrize(("provider", "url"), AZURE_KEYED)
    async def test_a_saved_publication_of_one_cant_be_planned_or_applied(
        self, provider: ModelProvider, url: str
    ) -> None:
        # Published while everything was Commercial, then moved, so only the backend check is left.
        harness = await _harness(gateway={})
        publication_id = await harness.publish(governed_access=KEYS_ONLY)
        gateways = harness.world.gateway_repository
        gateways.gateways[harness.gateway_id] = gateways.gateways[harness.gateway_id].model_copy(
            update=GOVERNMENT
        )
        _change_endpoint(harness, provider=provider, endpoint=url, **GOVERNMENT)
        use_government_arm(harness.service, harness.apim)
        publication = gateways.publications[publication_id].model_copy(
            update={"azure_cloud": "government", "provider": provider}
        )
        gateways.publications[publication_id] = publication
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.service._backend(
                publication,
                harness.world.endpoint_repository.endpoints[harness.endpoint_id],
                gateways.gateways[harness.gateway_id],
            )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.service.plan(ACTOR, publication_id)
        assert harness.apim.write_paths("PUT") == []

    @pytest.mark.parametrize(
        ("gateway", "endpoint"),
        [
            pytest.param(GOVERNMENT, {}, id="government-gateway"),
            pytest.param({}, GOVERNMENT, id="commercial-gateway"),
        ],
    )
    async def test_a_backend_in_the_other_azure_cloud_cant_be_published(
        self, gateway: dict[str, Any], endpoint: dict[str, Any]
    ) -> None:
        harness = await _harness(gateway=gateway, **endpoint)
        with pytest.raises(ValidationError, match=SAME_CLOUD):
            await harness.publish()

    async def test_the_anthropic_api_cant_be_published(self) -> None:
        # It has Bedrock's API shape and a key, but no Azure Government exception.
        harness = await _harness(
            provider=ModelProvider.ANTHROPIC, endpoint=ANTHROPIC_ORIGIN, **GOVERNMENT
        )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.publish(governed_access=KEYS_ONLY)

    async def test_an_openai_compatible_endpoint_cant_be_published(self) -> None:
        harness = await _chat_harness()
        gateways = harness.world.gateway_repository.gateways
        gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(update=GOVERNMENT)
        _change_endpoint(harness, **GOVERNMENT)
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.publish(CHAT_MODEL, governed_access=KEYS_ONLY)

    async def test_the_openai_api_cant_be_published(self) -> None:
        harness = await _chat_harness()
        gateways = harness.world.gateway_repository.gateways
        gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(update=GOVERNMENT)
        _change_endpoint(
            harness,
            provider=ModelProvider.OPENAI,
            compatible_chat=False,
            endpoint=OPENAI_ORIGIN,
            **GOVERNMENT,
        )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await harness.publish(CHAT_MODEL, governed_access=KEYS_ONLY)

    async def test_a_commercial_bedrock_endpoint_cant_serve_a_government_gateway(self) -> None:
        # Its key is in a Commercial Key Vault, which a Government gateway's identity can't read.
        harness = await _harness(
            provider=ModelProvider.AWS_BEDROCK,
            endpoint="https://bedrock-mantle.us-gov-west-1.api.aws",
        )
        with pytest.raises(ValidationError, match=SAME_CLOUD):
            await harness.publish()


@pytest.fixture
async def estate() -> Estate:
    """The pool estate, with aoai-key reached by a key that's in Key Vault."""

    built = Estate()
    await built.setup()
    await _key_secret(built, "aoai-key", SECRET_URI)
    return built


class TestPools:
    async def test_an_azure_member_with_a_key_cant_be_added(self, estate: Estate) -> None:
        await estate.update_gateway(**GOVERNMENT)
        await estate.update_endpoint("aoai-key", **GOVERNMENT)
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await estate.create("Keyed", _gpt4o("aoai-key"))

    async def test_a_foundry_claude_member_with_a_key_cant_be_added(self, estate: Estate) -> None:
        # It has Bedrock's API shape and Bedrock's kind of key, but it's an Azure resource.
        await estate.update_gateway(**GOVERNMENT)
        await estate.update_endpoint(
            "aoai-key",
            provider=ModelProvider.AZURE_AI_FOUNDRY,
            endpoint="https://aoai-key.cognitiveservices.azure.us/",
            declared_deployments=[DeclaredDeployment(**CLAUDE.model_dump(by_alias=False))],
            **GOVERNMENT,
        )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await estate.create("Keyed", _model(_member("aoai-key", CLAUDE.deployment_name)))

    async def test_an_anthropic_api_member_cant_be_added(self, estate: Estate) -> None:
        await estate.update_gateway(**GOVERNMENT)
        await estate.update_endpoint(
            "aoai-key",
            provider=ModelProvider.ANTHROPIC,
            endpoint=ANTHROPIC_ORIGIN,
            declared_deployments=[DeclaredDeployment(**CLAUDE.model_dump(by_alias=False))],
            **GOVERNMENT,
        )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await estate.create("Keyed", _model(_member("aoai-key", CLAUDE.deployment_name)))

    async def test_a_saved_pool_with_one_cant_be_planned(self, estate: Estate) -> None:
        pool = await _moved_pool(estate)
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            await estate.service.plan(POOL_ACTOR, pool)
        assert estate.apim.write_paths("PUT") == []

    async def test_a_saved_pool_with_one_shows_it_as_a_problem(self, estate: Estate) -> None:
        # With nothing declared there's no API to judge, so the member's own check is what's left.
        pool = await _moved_pool(estate, declared_deployments=[])
        detail = await estate.service.detail(POOL_ACTOR, pool)
        assert any(re.search(IDENTITY_REQUIRED, problem) for problem in detail.problems)

    async def test_a_member_in_the_other_azure_cloud_cant_be_added(self, estate: Estate) -> None:
        await estate.update_gateway(**GOVERNMENT)
        with pytest.raises(ValidationError, match=SAME_CLOUD):
            await estate.create("Keyed", _gpt4o("aoai-key"))


async def _moved_pool(estate: Estate, **endpoint: Any) -> str:
    """A pool saved while everything was Commercial, whose records are all Government now."""

    pool = await estate.create("Keyed", _gpt4o("aoai-key"))
    await estate.update_gateway(**GOVERNMENT)
    await estate.update_endpoint("aoai-key", **GOVERNMENT, **endpoint)
    use_government_arm(estate.service, estate.apim)
    pools = estate.gateway_repository.model_pools
    pools[pool.id] = pools[pool.id].model_copy(
        update={"azure_cloud": "government", "governed_access": KEYS_ONLY}
    )
    return pool.id


class TestPolicies:
    @pytest.mark.parametrize(
        "provider",
        [
            ModelProvider.AZURE_AI_FOUNDRY,
            ModelProvider.AZURE_OPENAI,
            ModelProvider.OPENAI_COMPATIBLE,
            ModelProvider.GOOGLE_VERTEX,
            ModelProvider.ANTHROPIC,
            ModelProvider.OPENAI,
        ],
    )
    def test_a_publication_policy_never_sends_an_azure_backend_a_key(
        self, provider: ModelProvider
    ) -> None:
        publication = _anthropic(
            azure_cloud="government", provider=provider, backend_key_name="fictional-key"
        )
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            render_governed_policy(publication, _government_snapshot(publication))

    def test_an_openai_compatible_policy_never_sends_a_key(self) -> None:
        publication = _chat_publication(azure_cloud="government")
        with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
            render_governed_policy(publication, _government_snapshot(publication))

    def test_a_pool_policy_never_sends_an_azure_backend_a_key(self) -> None:
        backend = "mosaic-pool-openai-claude-aaaa1111"
        routes = [
            PoolRoute(
                POOL_GPT,
                "claude",
                (
                    PoolTarget(
                        backend, "claude", key_named_value=backend_key_name(backend)
                    ),
                ),
                1,
            )
        ]
        snapshot = _pool_snapshot(
            _pool_grant(1), entra=False, azure_cloud="government", audience=None
        )
        for shape in (ApiShape.ANTHROPIC_MESSAGES, ApiShape.AZURE_OPENAI, ApiShape.FOUNDRY_MODELS):
            with pytest.raises(ValidationError, match=IDENTITY_REQUIRED):
                _render_pool(
                    snapshot, shape=shape, routes=routes, pool=_pool(azure_cloud="government")
                )


def _government_snapshot(publication: Any) -> Any:
    snapshot = _snapshot(
        azure_cloud="government",
        audience=None,
        settings=KEYS_ONLY,
        publication_enforcement=None,
    )
    snapshot.grants = [
        grant.model_copy(
            update={
                "subscription_name": model_access_subscription_name(
                    publication.tenant_id, publication.id, grant.entitlement_id
                )
            }
        )
        for grant in snapshot.grants
    ]
    return snapshot


async def _accept(_tenant: str, _connection: str | None, _cloud: str) -> None:
    """A connection check that finds the named connection, so nothing else is what refuses."""


@pytest.fixture
async def world() -> KeyWorld:
    built = KeyWorld(key_store=FakeKeyStore())
    built.service._connection_validator = _accept
    await built.add_gateway()
    return built


class TestEndpoints:
    @pytest.mark.parametrize(("provider", "url"), AZURE_KEYED)
    @pytest.mark.parametrize(
        "key",
        [
            {"credential_secret_uri": GOVERNMENT_SECRET_URI},
            {"credential_secret_uri": SECRET_URI},
            {"api_key": KEY},
        ],
        ids=["government-vault", "commercial-vault", "pasted"],
    )
    async def test_an_azure_resource_cant_be_registered_with_a_key(
        self, world: KeyWorld, provider: ModelProvider, url: str, key: dict[str, Any]
    ) -> None:
        # Its hostname makes the request schema refuse it, or the service does. Either way nothing
        # is read, stored or registered.
        with pytest.raises((ValidationError, SchemaError)):
            await world.service.register(
                ACTOR,
                ModelEndpointCreate.model_validate(
                    {
                        "endpoint": url,
                        "provider": provider,
                        "deployments": [GPT],
                        **key,
                        **GOVERNMENT,
                    }
                ),
            )
        _nothing_happened(world)

    async def test_an_openai_compatible_url_cant_be_registered_with_a_key(
        self, world: KeyWorld
    ) -> None:
        with pytest.raises(ValidationError, match="Government"):
            await world.service.register(
                ACTOR,
                ModelEndpointCreate.model_validate(
                    {
                        "endpoint": "https://models.example.com/v1",
                        "credential_secret_uri": GOVERNMENT_SECRET_URI,
                        **GOVERNMENT,
                    }
                ),
            )
        _nothing_happened(world)

    @pytest.mark.parametrize("cloud", [GOVERNMENT, {"azure_cloud": "government"}])
    async def test_the_anthropic_api_cant_be_registered(
        self, world: KeyWorld, cloud: dict[str, Any]
    ) -> None:
        # The request schema refuses its connection, and the service refuses it without one.
        with pytest.raises((ValidationError, SchemaError), match=r"connection|Government"):
            await world.service.register(
                ACTOR,
                ModelEndpointCreate.model_validate(
                    {
                        "endpoint": ANTHROPIC_ORIGIN,
                        "provider": ModelProvider.ANTHROPIC,
                        "name": "Fictional Claude",
                        "credential_secret_uri": GOVERNMENT_SECRET_URI,
                        "deployments": [CLAUDE],
                        **cloud,
                    }
                ),
            )
        _nothing_happened(world)

    @pytest.mark.parametrize("cloud", [GOVERNMENT, {"azure_cloud": "government"}])
    async def test_the_openai_api_cant_be_registered(
        self, world: KeyWorld, cloud: dict[str, Any]
    ) -> None:
        with pytest.raises((ValidationError, SchemaError), match=r"connection|Government"):
            await world.service.register(
                ACTOR,
                ModelEndpointCreate.model_validate(
                    {
                        "endpoint": OPENAI_ORIGIN,
                        "provider": ModelProvider.OPENAI,
                        "name": "Fictional assistant",
                        "environment": "development",
                        "credential_secret_uri": GOVERNMENT_SECRET_URI,
                        **cloud,
                    }
                ),
            )
        _nothing_happened(world)

    @pytest.mark.parametrize("cloud", ["commercial", "government"])
    @pytest.mark.parametrize(
        "url",
        [
            "https://bedrock-mantle.us-gov-west-1.api.aws.example.com",
            "https://bedrock-runtime.us-gov-west-1.amazonaws.com.example.com",
            "https://bedrock-mantle.us-gov-west-1.example.com",
            "https://example.com/bedrock-mantle.us-gov-west-1.api.aws",
            "https://bedrock-mantle.us-gov-west-1.api.aws@example.com",
            "http://bedrock-mantle.us-gov-west-1.api.aws",
            "https://bedrock-mantle-us-gov-west-1.api.aws",
        ],
    )
    def test_a_host_that_only_looks_like_bedrock_isnt(self, url: str, cloud: str) -> None:
        with pytest.raises(SchemaError):
            ModelEndpointCreate.model_validate(
                {
                    "endpoint": url,
                    "provider": "awsBedrock",
                    "credential_secret_uri": GOVERNMENT_SECRET_URI,
                    "azure_cloud": cloud,
                    "azure_connection_id": CONNECTION if cloud == "government" else None,
                }
            )

    @pytest.mark.parametrize(("provider", "url"), AZURE_KEYED)
    async def test_a_saved_azure_endpoint_with_a_key_is_never_checked_or_given_a_new_one(
        self, world: KeyWorld, provider: ModelProvider, url: str
    ) -> None:
        endpoint = await world.register()
        reads, store_calls = list(world.secret_reads), list(world.key_store.calls)  # type: ignore[union-attr]
        world.endpoint_repository.endpoints[endpoint.id] = ModelEndpoint.model_validate(
            {
                **endpoint.model_dump(by_alias=False),
                "provider": provider,
                "endpoint": url,
                "auth_mode": EndpointAuthMode.API_KEY,
                "key_stored_by_mosaic": True,
                **GOVERNMENT,
            }
        )
        with pytest.raises(ValidationError, match="Government"):
            await world.service.preflight(ACTOR, endpoint.id)
        with pytest.raises(ValidationError, match="Government"):
            await world.service.update(
                ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr("fictional-new-key"))
            )
        assert world.secret_reads == reads
        assert world.key_store is not None and world.key_store.calls == store_calls


def _nothing_happened(world: KeyWorld) -> None:
    assert world.secret_reads == []
    assert world.key_store is not None and world.key_store.calls == []
    assert world.endpoint_repository.endpoints == {}
    assert world.endpoint_repository.credentials == {}
