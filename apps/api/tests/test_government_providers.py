"""Providers outside Azure behind an Azure Government gateway: Anthropic and OpenAI (ADR 0041).

AWS Bedrock came first, and ``test_bedrock_govcloud.py`` covers it. The Anthropic API, the OpenAI
API and OpenAI-compatible hosts follow the same rules: the key is in an Azure Government vault,
MOSAIC never reads it, and every review says that requests leave Azure Government. Nothing here
calls Azure or a provider. ``test_government_key_refusals.py`` holds everything that stays refused.
"""

import json
import re
from dataclasses import replace
from typing import Any

import pytest
from key_vault_double import SECRET_URI, VAULT_NAME
from mosaic_api.domain import (
    AccessEvaluation,
    ApiShape,
    DeclaredDeploymentCreate,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelListSettings,
    ModelProvider,
    PublishRunStatus,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.anthropic import KEY_NOT_CHECKED_MESSAGE as ANTHROPIC_UNCHECKED
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.integrations.bedrock_govcloud import (
    CALL_LIMITS_ONLY,
    government_key_refused,
    provider_leaves_government_notice,
)
from mosaic_api.integrations.openai_api import KEY_NOT_CHECKED_MESSAGE as OPENAI_UNCHECKED
from mosaic_api.integrations.openai_api import region_notice
from mosaic_api.integrations.provider_list_source import MODEL_LISTS, ProviderListSource
from mosaic_api.services.model_lifecycle import unsupported_reason
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_anthropic_pools import ANTHROPIC_ID, OPUS, _add_anthropic
from test_bedrock_endpoints import BEDROCK_ID, _add_bedrock
from test_bedrock_govcloud import (
    GOV_REGION,
    GOV_RUNTIME,
    GOV_SECRET_URI,
    GOVCLOUD_ENTRY,
    GovernmentHarness,
    GovernmentWorld,
)
from test_government_key_refusals import CONNECTION, GOVERNMENT, KEYS_ONLY, use_government_arm
from test_key_endpoints import ACTOR, KEY
from test_key_publishing import GATEWAY_KEY, TOKENS, forwarded
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import _member, _model
from test_pool_backend_keys import _fragment, _key_secret
from test_pool_governed import GovernedEstate

CLAUDE_ID = "claude-sonnet-4-6"
CHAT_ID = "gpt-fictional-1"
OPENAI_EUROPE = "https://eu.api.openai.com"
COMPATIBLE = "https://models.example.com/openai/v1"

ANTHROPIC_NOTICE = (
    "Requests leave Azure Government for the Anthropic API. Anthropic processes prompts and "
    "responses outside Azure, where Azure Government's authorizations don't cover them. Check "
    "that this is allowed for your data."
)
OPENAI_NOTICE = (
    "Requests leave Azure Government for the OpenAI API. OpenAI processes prompts and responses "
    "outside Azure, where Azure Government's authorizations don't cover them. Check that this is "
    "allowed for your data."
)
COMPATIBLE_NOTICE = (
    "Requests go to models.example.com. MOSAIC can't tell where that server runs, so assume "
    "prompts and responses leave Azure Government unless you know otherwise. Check that this is "
    "allowed for your data."
)


def _declared(model: str, shape: ApiShape) -> DeclaredDeploymentCreate:
    return DeclaredDeploymentCreate(deployment_name=model, model_name=model, api_shape=shape)


ANTHROPIC: dict[str, Any] = {
    "provider": "anthropic",
    "endpoint": ANTHROPIC_ORIGIN,
    "name": "Claude for Government",
    "deployments": [_declared(CLAUDE_ID, ApiShape.ANTHROPIC_MESSAGES)],
}
OPENAI: dict[str, Any] = {
    "provider": "openAi",
    "endpoint": OPENAI_EUROPE,
    "name": "OpenAI for Government",
    "environment": "development",
    "deployments": [_declared(CHAT_ID, ApiShape.OPENAI_CHAT)],
}
COMPATIBLE_CHAT: dict[str, Any] = {
    "provider": "openAiCompatible",
    "compatible_chat": True,
    "endpoint": COMPATIBLE,
    "name": "Fictional chat for Government",
    "environment": "development",
    "deployments": [_declared(CHAT_ID, ApiShape.OPENAI_CHAT)],
}
PROVIDERS = [
    pytest.param(ANTHROPIC, ANTHROPIC_NOTICE, "Anthropic", id="anthropic"),
    pytest.param(OPENAI, OPENAI_NOTICE, "OpenAI", id="openai"),
    pytest.param(COMPATIBLE_CHAT, COMPATIBLE_NOTICE, "the provider", id="openai-compatible"),
]
EACH = [pytest.param(item.values[0], id=item.id) for item in PROVIDERS]


@pytest.fixture(autouse=True)
def confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every format's runtime checks recorded, so these don't depend on what's been proven."""

    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(
            replace(proof, record="offline-test") if proof.shape == "openAiChat" else proof
            for proof in generative_protocols.RUNTIME_PROOFS
        ),
    )


@pytest.fixture
def world() -> GovernmentWorld:
    return GovernmentWorld()


# -- registering one ------------------------------------------------------------------------------


class TestRegistration:
    @pytest.mark.parametrize(("provider", "notice", "holder"), PROVIDERS)
    async def test_registers_with_its_key_in_a_government_vault_and_never_reads_it(
        self, world: GovernmentWorld, provider: dict[str, Any], notice: str, holder: str
    ) -> None:
        gateway_id = await world.add_government_gateway()
        world.grant()

        registered = await world.register(**provider)
        endpoint = await world.service.preflight(ACTOR, registered.id, check_provider_key=True)

        assert (endpoint.azure_cloud, endpoint.azure_connection_id) == ("government", CONNECTION)
        credential = world.endpoint_repository.credentials[endpoint.credential_reference_id or ""]
        assert str(credential.secret_uri) == GOV_SECRET_URI
        assert endpoint.key_stored_by_mosaic is False
        # The endpoint's page says where requests go from the moment it's registered.
        assert registered.capabilities.notes[0] == notice
        assert endpoint.capabilities.notes[0] == notice
        assert any("never reads the key" in note for note in endpoint.capabilities.notes)
        # Even when an administrator asks for the key to be checked, it's never read or sent.
        world.untouched()
        assert (endpoint.status, endpoint.access.can_read) == (ModelEndpointStatus.PENDING, False)
        assert endpoint.access.evaluation == AccessEvaluation.NOT_EVALUATED
        assert endpoint.access.message == (
            f"The secret is in Key Vault {VAULT_NAME}. MOSAIC doesn't read keys kept in Azure "
            f"Government, or send keys to {holder}, so an authorized gateway request is what "
            f"tells whether {holder} accepts it."
        )
        [runtime] = endpoint.runtime_access
        assert (runtime.gateway_id, runtime.can_invoke) == (gateway_id, True)

    @pytest.mark.parametrize("provider", EACH)
    async def test_the_key_has_to_be_in_a_government_vault(
        self, world: GovernmentWorld, provider: dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError, match=re.escape(".vault.usgovcloudapi.net")):
            await world.register(**provider, credential_secret_uri=SECRET_URI)
        assert world.endpoint_repository.endpoints == {}

        endpoint = await world.register(**provider)
        with pytest.raises(ValidationError, match=re.escape(".vault.usgovcloudapi.net")):
            await world.service.update(
                ACTOR,
                endpoint.id,
                ModelEndpointUpdate.model_validate({"credential_secret_uri": SECRET_URI}),
            )
        world.untouched()

    @pytest.mark.parametrize("provider", EACH)
    async def test_mosaic_takes_no_key_for_one(
        self, world: GovernmentWorld, provider: dict[str, Any]
    ) -> None:
        # The schema refuses a pasted key for a compatible host, and the service for the others.
        with pytest.raises((ValidationError, SchemaError)) as error:
            await world.register(**provider, credential_secret_uri=None, api_key=KEY)
        assert KEY not in str(error.value)
        assert world.endpoint_repository.endpoints == {}

        endpoint = await world.register(**provider)
        with pytest.raises(ValidationError, match="Store the new key as a new version"):
            await world.service.update(
                ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr("fictional-new-key"))
            )
        world.untouched()

    @pytest.mark.parametrize("provider", EACH)
    async def test_it_needs_an_azure_government_connection(
        self, world: GovernmentWorld, provider: dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError, match="require an Azure management connection"):
            await world.register(**provider, azure_connection_id=None)

    @pytest.mark.parametrize("provider", EACH)
    def test_a_commercial_one_still_takes_no_connection(self, provider: dict[str, Any]) -> None:
        with pytest.raises(SchemaError, match="no Azure resource or connection"):
            ModelEndpointCreate.model_validate(
                {**provider, "credential_secret_uri": SECRET_URI, "azure_connection_id": CONNECTION}
            )

    async def test_each_azure_cloud_registers_a_compatible_host_once(
        self, world: GovernmentWorld
    ) -> None:
        government = await world.register(**COMPATIBLE_CHAT)
        commercial = await world.register(
            **COMPATIBLE_CHAT, azure_cloud="commercial", azure_connection_id=None,
            credential_secret_uri=SECRET_URI,
        )

        assert government.id != commercial.id
        assert government.credential_reference_id != commercial.credential_reference_id
        assert not any("Azure Government" in note for note in commercial.capabilities.notes)
        with pytest.raises(ConflictError, match="already registered"):
            await world.register(**COMPATIBLE_CHAT)

    @pytest.mark.parametrize(
        ("url", "reason"),
        [
            ("https://fabrikam-aoai.openai.azure.us/openai/v1", "Azure AI address"),
            ("https://fabrikam-aoai.openai.azure.com/openai/v1", "different Azure cloud"),
        ],
    )
    async def test_an_azure_address_isnt_registered_as_a_compatible_host(
        self, world: GovernmentWorld, url: str, reason: str
    ) -> None:
        with pytest.raises(ValidationError, match=reason):
            await world.register(**{**COMPATIBLE_CHAT, "endpoint": url})
        assert world.endpoint_repository.endpoints == {}


    @pytest.mark.parametrize("provider", EACH[:2])
    async def test_its_model_list_is_never_read_because_that_takes_the_key(
        self, world: GovernmentWorld, provider: dict[str, Any]
    ) -> None:
        endpoint = await world.register(**provider)
        assert endpoint.provider in MODEL_LISTS
        with pytest.raises(ValidationError, match="never reads a key kept in Azure Government"):
            await world.service.update(
                ACTOR, endpoint.id, ModelEndpointUpdate(read_model_list=True)
            )
        assert world.endpoint_repository.endpoints[endpoint.id].model_list is None

        # Written straight to the record, it still reads nothing.
        settings = ModelListSettings(
            enabled=True, changed_by=ACTOR.object_id, changed_at=utc_now()
        )
        switched_on = endpoint.model_copy(update={"model_list": settings})
        with pytest.raises(ValidationError, match="never reads a key kept in Azure Government"):
            await world.service.provider_key(switched_on)

        async def unused(*_: Any) -> Any:
            raise AssertionError("nothing is read")

        source = ProviderListSource(unused, unused, unused, unused)
        assert not source.supports(switched_on)
        assert source.supports(endpoint.model_copy(update={"azure_cloud": "commercial"}))
        assert "never reads a key kept in Azure Government" in unsupported_reason(switched_on)
        world.untouched()


# -- publishing one -------------------------------------------------------------------------------


async def _harness(provider: dict[str, Any]) -> GovernmentHarness:
    harness = GovernmentHarness()
    await harness.setup(**provider)
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"environment": "development"}
    )
    return harness


class TestPublishing:
    async def test_claude_on_the_anthropic_api_is_published_and_the_review_says_so(self) -> None:
        harness = await _harness(ANTHROPIC)
        publication_id = await harness.publish(CLAUDE_ID)
        publication = await harness.service.get_publication(ACTOR, publication_id)
        assert (publication.azure_cloud, publication.governed_access) == ("government", KEYS_ONLY)

        plan = await harness.service.plan(ACTOR, publication_id)
        assert ANTHROPIC_NOTICE in plan.warnings
        assert CALL_LIMITS_ONLY in plan.warnings
        # Check key can't run there, so the review doesn't tell anyone to choose it.
        assert ANTHROPIC_UNCHECKED not in plan.warnings
        assert any("or send keys to Anthropic" in warning for warning in plan.warnings)

        run = await harness.apply(publication_id)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        written = harness.apim.written
        key = written[f"namedValues/{publication.backend_key_name}"]["properties"]
        assert key["keyVault"]["secretIdentifier"] == GOV_SECRET_URI
        assert KEY not in json.dumps(harness.apim.http_calls)
        harness.world.untouched()  # type: ignore[attr-defined]

    async def test_a_token_limit_for_claude_is_still_refused(self) -> None:
        harness = await _harness(ANTHROPIC)
        with pytest.raises(ValidationError, match=r"(?i)token"):
            await harness.publish(CLAUDE_ID, enforcement=TOKENS)

    @pytest.mark.parametrize(
        ("provider", "notice"),
        [
            pytest.param(OPENAI, OPENAI_NOTICE, id="openai"),
            pytest.param(COMPATIBLE_CHAT, COMPATIBLE_NOTICE, id="openai-compatible"),
        ],
    )
    async def test_a_chat_model_is_published_and_the_review_says_so(
        self, provider: dict[str, Any], notice: str
    ) -> None:
        harness = await _harness(provider)
        publication_id = await harness.publish(CHAT_ID, enforcement=TOKENS)
        publication = await harness.service.get_publication(ACTOR, publication_id)
        assert (publication.azure_cloud, publication.governed_access) == ("government", KEYS_ONLY)

        plan = await harness.service.plan(ACTOR, publication_id)
        assert notice in plan.warnings
        # One notice says where requests go. The commercial wording would say it a second time.
        assert not any("leave Azure for" in warning for warning in plan.warnings)
        assert OPENAI_UNCHECKED not in plan.warnings
        if provider is OPENAI:
            assert region_notice("eu.api.openai.com") in plan.warnings

        run = await harness.apply(publication_id)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        written = harness.apim.written
        key = written[f"namedValues/{publication.backend_key_name}"]["properties"]
        assert key["keyVault"]["secretIdentifier"] == GOV_SECRET_URI
        headers, _ = forwarded(
            harness.fragment(publication.fragment_name),
            {str(publication.backend_key_name): GATEWAY_KEY},
        )
        assert headers["authorization"] == f"Bearer {GATEWAY_KEY}"
        assert not any(value.startswith("caller") for value in headers.values())
        harness.world.untouched()  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        ("provider", "model"),
        [
            pytest.param(ANTHROPIC, CLAUDE_ID, id="anthropic"),
            pytest.param(OPENAI, CHAT_ID, id="openai"),
            pytest.param(COMPATIBLE_CHAT, CHAT_ID, id="openai-compatible"),
        ],
    )
    async def test_a_key_that_moves_to_another_cloud_cant_be_planned(
        self, provider: dict[str, Any], model: str
    ) -> None:
        # The update refuses it. Written straight to the record, the plan refuses it too.
        harness = await _harness(provider)
        enforcement = {} if provider is ANTHROPIC else {"enforcement": TOKENS}
        publication_id = await harness.publish(model, **enforcement)
        records = harness.world.endpoint_repository
        reference = records.endpoints[harness.endpoint_id].credential_reference_id or ""
        records.credentials[reference] = records.credentials[reference].model_copy(
            update={"secret_uri": SECRET_URI}
        )
        with pytest.raises(ValidationError, match="is in another Azure cloud"):
            await harness.service.plan(ACTOR, publication_id)


# -- pooling one ----------------------------------------------------------------------------------


@pytest.fixture
async def estate() -> GovernedEstate:
    """A Government gateway with Claude on Bedrock in GovCloud and on the Anthropic API."""

    built = GovernedEstate()
    await built.setup()
    await _add_bedrock(built, "bedrock-gov", url=GOV_RUNTIME, location=GOV_REGION)
    await _add_anthropic(built)
    for name in ("bedrock-gov", "anthropic-api"):
        await built.update_endpoint(name, **GOVERNMENT)
        await _key_secret(built, name, GOV_SECRET_URI)
    await built.update_gateway(**GOVERNMENT)
    use_government_arm(built.service, built.apim)
    return built


class TestPools:
    async def test_the_anthropic_api_joins_bedrock_and_each_says_where_it_goes(
        self, estate: GovernedEstate
    ) -> None:
        pool = await estate.create(
            "Claude",
            _model(
                _member("bedrock-gov", BEDROCK_ID),
                _member("anthropic-api", ANTHROPIC_ID),
                public_name=OPUS,
            ),
        )
        plan = await estate.service.plan(POOL_ACTOR, pool.id)
        assert f"{ANTHROPIC_ID} on anthropic-api: {ANTHROPIC_NOTICE}" in plan.warnings
        assert f"{BEDROCK_ID} on bedrock-gov: {GOVCLOUD_ENTRY}" in plan.warnings

        run = await estate.apply(pool.id, plan)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        for member in pool.models[0].members:
            key = estate.apim.written[f"namedValues/{backend_key_name(member.backend_name)}"]
            assert key["properties"]["keyVault"]["secretIdentifier"] == GOV_SECRET_URI
        assert "authentication-managed-identity" not in _fragment(estate, pool)

    async def test_its_key_has_to_be_in_a_government_vault(self, estate: GovernedEstate) -> None:
        pool = await estate.create(
            "Claude", _model(_member("anthropic-api", ANTHROPIC_ID), public_name=OPUS)
        )
        await _key_secret(estate, "anthropic-api", SECRET_URI)
        detail = await estate.service.detail(POOL_ACTOR, pool.id)
        assert any("is in another Azure cloud" in problem for problem in detail.problems)


# -- the rule -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"provider": ModelProvider.ANTHROPIC}, id="anthropic-elsewhere"),
        pytest.param({"provider": ModelProvider.OPENAI}, id="openai-elsewhere"),
        pytest.param({"provider": ModelProvider.AWS_BEDROCK}, id="bedrock-elsewhere"),
        pytest.param({"compatible_chat": False}, id="never-opted-into-chat"),
        pytest.param({"endpoint": "https://fabrikam.openai.azure.us"}, id="azure-government-host"),
        pytest.param({"endpoint": "https://fabrikam.openai.azure.com"}, id="azure-commercial-host"),
        pytest.param({"credential_reference_id": None, "auth_mode": "none"}, id="no-key"),
    ],
)
async def test_a_record_has_to_be_what_it_says_it_is(
    world: GovernmentWorld, changes: dict[str, Any]
) -> None:
    gateway = world.gateway_repository.gateways[await world.add_government_gateway()]
    endpoint = await world.register(**COMPATIBLE_CHAT)
    assert not government_key_refused(gateway, endpoint)
    changed = ModelEndpoint.model_validate({**endpoint.model_dump(by_alias=False), **changes})
    assert government_key_refused(gateway, changed)


async def test_an_unknown_host_is_never_said_to_be_outside_azure_government(
    world: GovernmentWorld,
) -> None:
    endpoint = await world.register(**COMPATIBLE_CHAT)
    notice = provider_leaves_government_notice(endpoint)
    assert "can't tell where that server runs" in notice
    assert "Requests leave" not in notice


def test_every_notice_ends_with_the_same_question() -> None:
    for item in PROVIDERS:
        assert str(item.values[1]).endswith("Check that this is allowed for your data.")
