"""What an endpoint without a key answers when it's asked for something that takes one."""

from collections.abc import Callable
from typing import Any

import pytest
import test_anthropic_federation as anthropic
import test_openai_federation as openai
from aoai_double import AI_RESOURCE_ID
from key_vault_double import SECRET_URI
from mosaic_api.domain import (
    DeclaredDeploymentCreate,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointUpdate,
)
from mosaic_api.errors import ConflictError, ValidationError
from pydantic import SecretStr
from test_anthropic_api import SONNET_DECL
from test_key_endpoints import ACTOR, KeyWorld
from test_openai_api import _request as _openai_request

NEW_KEY = SecretStr("not-a-real-key-at-all")
CLOUDS = ["commercial", "government"]


def _anthropic_request(**overrides: object) -> dict[str, object]:
    return {
        "provider": "anthropic",
        "credential_secret_uri": SECRET_URI,
        "deployments": [SONNET_DECL],
        **overrides,
    }


# How to register each without a key, and with one.
PROVIDERS = {
    "OpenAI": (openai._create, _openai_request),
    "Anthropic": (anthropic._create, _anthropic_request),
}


@pytest.fixture
def world() -> KeyWorld:
    return KeyWorld()


@pytest.fixture(params=PROVIDERS)
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


async def _keyless(world: KeyWorld, provider: str, cloud: str = "commercial") -> ModelEndpoint:
    create: Callable[..., ModelEndpointCreate] = PROVIDERS[provider][0]
    return await world.service.register(ACTOR, create(azure_cloud=cloud))


async def _keyed(world: KeyWorld, provider: str) -> ModelEndpoint:
    request: Callable[..., dict[str, Any]] = PROVIDERS[provider][1]
    return await world.service.register(
        ACTOR, ModelEndpointCreate.model_validate(request(name="With a key"))
    )


async def _refused_key(world: KeyWorld, endpoint: ModelEndpoint) -> str:
    with pytest.raises((ConflictError, ValidationError)) as refused:
        await world.service.update(ACTOR, endpoint.id, ModelEndpointUpdate(api_key=NEW_KEY))
    return refused.value.message


@pytest.mark.parametrize("cloud", CLOUDS)
async def test_sync_says_theres_no_key_and_to_declare_the_models(
    world: KeyWorld, provider: str, cloud: str
) -> None:
    endpoint = await _keyless(world, provider, cloud)

    with pytest.raises(ConflictError) as refused:
        await world.service.start_sync(ACTOR, endpoint.id)

    assert refused.value.message == (
        f"This endpoint has no key, so MOSAIC can't read {provider}'s model list. Declare the "
        "model IDs to serve instead."
    )
    # What it says to do works.
    declared = await world.service.declare_deployment(
        ACTOR,
        endpoint.id,
        DeclaredDeploymentCreate(
            deployment_name="another-model",
            model_name="another-model",
            api_shape=endpoint.declared_deployments[0].api_shape,
        ),
    )
    assert declared.declared_deployments[-1].deployment_name == "another-model"


@pytest.mark.parametrize("cloud", CLOUDS)
async def test_a_new_key_is_told_theres_none_to_replace(
    world: KeyWorld, provider: str, cloud: str
) -> None:
    endpoint = await _keyless(world, provider, cloud)

    assert await _refused_key(world, endpoint) == (
        f"This endpoint has no key to replace: the gateway signs in to {provider} with its own "
        f"Azure identity. To use a key, register {provider} again as another endpoint."
    )
    assert world.secret_reads == [] and world.probes == []
    # What it says to do works, beside the one without a key.
    keyed = await _keyed(world, provider)
    assert keyed.id != endpoint.id and keyed.uses_backend_key()


async def test_an_azure_endpoint_in_azure_government_isnt_sent_to_a_vault_it_doesnt_use(
    world: KeyWorld,
) -> None:
    """MOSAIC reads it with its own identity, so there's no key in any vault."""

    saved = await world.service.register(
        ACTOR, ModelEndpointCreate.model_validate({"azure_resource_id": AI_RESOURCE_ID})
    )
    government = await openai._overwrite(world, saved.id, azure_cloud="government")

    assert "takes a new key" in await _refused_key(world, government)


SYNC_WITH_A_KEY = {
    "OpenAI": (
        "MOSAIC doesn't add models from OpenAI's list, because a listed model isn't proof that "
        "the key can call it. Declare the model IDs to serve instead. Model discovery can show "
        "the list."
    ),
    "Anthropic": (
        "MOSAIC doesn't add models from Anthropic's list, because a listed model isn't proof that "
        "the key can call it. Declare the model IDs to serve instead. Model discovery can show "
        "the list."
    ),
}


async def test_an_endpoint_with_a_key_is_told_what_it_was_before(
    world: KeyWorld, provider: str
) -> None:
    endpoint = await _keyed(world, provider)

    with pytest.raises(ConflictError) as refused:
        await world.service.start_sync(ACTOR, endpoint.id)
    assert refused.value.message == SYNC_WITH_A_KEY[provider]
    assert await _refused_key(world, endpoint) == (
        "MOSAIC doesn't keep this endpoint's key: it's in a Key Vault secret you manage. Store "
        "the new key there, and MOSAIC and API Management read it from there."
    )

    government = await openai._overwrite(world, endpoint.id, azure_cloud="government")
    assert await _refused_key(world, government) == (
        "MOSAIC doesn't keep keys for Azure Government gateways, so it has none to replace. Store "
        "the new key as a new version of the secret in your Azure Government Key Vault, and API "
        "Management reads it from there."
    )
