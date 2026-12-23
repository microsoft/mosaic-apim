"""The OpenAI API as a named provider: its hosts, registering it, checking its key, reviewing it.

Applying rests on the gateway runs recorded in docs/verification.md, so these use the records as
they ship. No test sends a request to OpenAI.
"""

import re
from dataclasses import replace
from datetime import date

import pytest
from aoai_double import AI_RESOURCE_ID
from key_vault_double import SECRET_URI, FakeKeyStore
from mosaic_api.domain import (
    AiBackendKind,
    ApiShape,
    DeclaredDeployment,
    DeclaredDeploymentCreate,
    ModelAccessSettings,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelProvider,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.apim.ai_detection import classify_url
from mosaic_api.integrations.key_vault import STORED_KEY_PREFIX
from mosaic_api.integrations.openai_api import (
    ADMIN_KEY_MESSAGE,
    KEY_NOT_CHECKED_MESSAGE,
    OPENAI_ENDPOINT_NOTES,
    OPENAI_HOSTS,
    REGISTER_AS_OPENAI_MESSAGE,
    OpenAiEndpointUrl,
    is_openai_domain,
    is_openai_host,
    region_notice,
)
from mosaic_api.integrations.openai_key_check import OPENAI_KEY_CHECK
from mosaic_api.integrations.stream_usage import STREAM_USAGE_NOTE
from mosaic_api.pricing import (
    BUILT_IN_CLOUDS,
    Unpriced,
    build_book,
    cloud_label,
    deployment_facts,
    detect_cloud,
)
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_key_endpoints import ACTOR, KEY, KeyWorld
from test_key_publishing import GATEWAY_KEY, TOKENS, KeyHarness, forwarded
from test_provider_key_check import FakeProvider

GLOBAL = "https://api.openai.com"
EUROPE = "https://eu.api.openai.com"
MODEL = "gpt-fictional-1"
DECLARED = DeclaredDeploymentCreate(
    deployment_name=MODEL, model_name=MODEL, api_shape=ApiShape.OPENAI_CHAT
)
GOVERNED = ModelAccessSettings(keys_enabled=True, entra_enabled=False)
# Not a key: only the prefix is real.
ADMIN_KEY = "sk-admin-not-a-real-key"


def _request(**overrides: object) -> dict[str, object]:
    return {
        "provider": "openAi",
        "endpoint": EUROPE,
        "name": "Support assistant",
        "environment": "development",
        "credential_secret_uri": SECRET_URI,
        "deployments": [DECLARED],
        **overrides,
    }


def _create(**overrides: object) -> ModelEndpointCreate:
    return ModelEndpointCreate.model_validate(_request(**overrides))


async def _register(world: KeyWorld, **overrides: object) -> ModelEndpoint:
    return await world.service.register(ACTOR, _create(**overrides))


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def world(provider: FakeProvider) -> KeyWorld:
    built = KeyWorld(key_store=FakeKeyStore())
    built.service._provider_key_probe = provider.probe.check
    return built


# -- the hosts -----------------------------------------------------------------------------------


@pytest.mark.parametrize("host", sorted(OPENAI_HOSTS))
def test_every_openai_host_is_known_to_each_part_that_reads_one(host: str) -> None:
    for url in (f"https://{host}", f"https://{host}/", f"https://{host}/v1", f"https://{host}:443"):
        assert OpenAiEndpointUrl.parse(url).origin == f"https://{host}"
    assert OpenAiEndpointUrl.parse(f"HTTPS://{host.upper()}./v1/").host == host
    assert host in OPENAI_KEY_CHECK.hosts
    assert detect_cloud(f"https://{host}") == "openai"
    assert classify_url(f"https://{host}/v1") == AiBackendKind.OPEN_AI


@pytest.mark.parametrize(
    "url",
    [
        "",
        "api.openai.com",
        "http://api.openai.com",
        "https://api.openai.com:8443",
        "https://api.openai.com:port",
        "https://user:pass@api.openai.com",
        "https://api.openai.com@evil.example",
        "https://api.openai.com.evil.example",
        "https://api-openai.com",
        "https://xapi.openai.com",
        "https://api.openai.co",
        "https://fr.api.openai.com",
        "https://eu.us.api.openai.com",
        "https://openai.com",
        "https://contoso.openai.azure.com",
        # A Cyrillic letter, and what a browser turns it into.
        "https://\u0430pi.openai.com",
        "https://xn--pi-7kc.openai.com",
        "https://api.openai.com/v1/chat/completions",
        "https://api.openai.com/v1/../admin",
        "https://api.openai.com/v1?key=x",
        "https://api.openai.com/v1#x",
    ],
)
def test_no_other_address_is_taken(url: str) -> None:
    with pytest.raises(ValueError, match="The OpenAI API's address is"):
        OpenAiEndpointUrl.parse(url)


def test_a_lookalike_is_neither_openais_host_nor_its_domain() -> None:
    for host in ("api.openai.com.evil.example", "notopenai.com", "openai.azure.com", None):
        assert not is_openai_host(host)
        assert not is_openai_domain(host)
    assert is_openai_domain("beta.openai.com")
    assert not is_openai_host("beta.openai.com")


def test_each_address_says_where_requests_are_stored_and_processed() -> None:
    assert "doesn't promise a country" in region_notice("api.openai.com")
    assert "stores and processes these requests in this region: Europe" in region_notice(
        "eu.api.openai.com"
    )
    assert "may process requests in other countries" in region_notice("gb.api.openai.com")


# -- the request ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret", [{"api_key": KEY, "credential_secret_uri": None}, {}]
)
def test_the_host_names_the_provider(secret: dict[str, object]) -> None:
    request = _create(provider=None, endpoint=f"{EUROPE}/v1", **secret)
    assert request.provider == ModelProvider.OPENAI
    assert str(request.endpoint) == f"{EUROPE}/"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"credential_secret_uri": None}, "Give the OpenAI project key"),
        ({"api_key": KEY}, "not both"),
        ({"endpoint": None}, "The OpenAI API's address is"),
        ({"endpoint": "https://models.example.com"}, "The OpenAI API's address is"),
        ({"environment": None}, "Choose the endpoint's environment"),
        ({"azure_resource_id": AI_RESOURCE_ID}, "takes no Azure resource"),
        ({"credential_secret_uri": "https://evil.example/secrets/x"}, "Key Vault"),
        ({"credential_secret_uri": None, "api_key": ADMIN_KEY}, "a gateway must never hold it"),
        (
            {
                "deployments": [
                    DeclaredDeploymentCreate(
                        deployment_name=MODEL, model_name=MODEL, api_shape=ApiShape.AZURE_OPENAI
                    )
                ]
            },
            "only through Chat Completions",
        ),
    ],
)
def test_refuses_what_it_cant_reach(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(SchemaError, match=message) as refused:
        _create(**overrides)
    # A refused request never repeats the key it carried.
    assert KEY not in str(refused.value)
    assert ADMIN_KEY not in str(refused.value)


def test_a_model_is_declared_under_its_own_id() -> None:
    fine_tuned = "ft:gpt-fictional-1:contoso::abc123"
    request = _create(
        deployments=[
            DeclaredDeploymentCreate(
                deployment_name=fine_tuned, model_name=fine_tuned, api_shape=ApiShape.OPENAI_CHAT
            )
        ]
    )
    assert request.deployments is not None
    assert request.deployments[0].deployment_name == fine_tuned
    with pytest.raises(SchemaError):
        _create(
            deployments=[
                DeclaredDeploymentCreate(
                    deployment_name="chat", model_name=MODEL, api_shape=ApiShape.OPENAI_CHAT
                )
            ]
        )


@pytest.mark.parametrize("host", ["api.openai.com", "eu.api.openai.com", "beta.openai.com"])
@pytest.mark.parametrize("compatible_chat", [True, False])
def test_openais_hosts_arent_registered_as_a_compatible_endpoint(
    host: str, compatible_chat: bool
) -> None:
    with pytest.raises(SchemaError, match=re.escape(REGISTER_AS_OPENAI_MESSAGE)):
        ModelEndpointCreate.model_validate(
            {
                "provider": "openAiCompatible",
                "endpoint": f"https://{host}/v1",
                "environment": "development",
                "credential_secret_uri": SECRET_URI,
                **(
                    {"compatible_chat": True, "deployments": [DECLARED]} if compatible_chat else {}
                ),
            }
        )


# -- registering it, and its key -----------------------------------------------------------------


async def test_registers_without_sending_the_key_to_openai(
    world: KeyWorld, provider: FakeProvider
) -> None:
    endpoint = await _register(world)

    assert endpoint.is_openai_api() and endpoint.is_governed_external()
    assert str(endpoint.endpoint).rstrip("/") == EUROPE
    assert endpoint.capabilities.location == "Europe"
    assert endpoint.capabilities.notes == list(OPENAI_ENDPOINT_NOTES)
    assert endpoint.status == ModelEndpointStatus.PENDING
    assert endpoint.access.message == OPENAI_KEY_CHECK.not_checked_message
    # Whether the key works and whether a gateway may use it are separate questions.
    assert endpoint.access.unproven_checks == []
    assert world.secret_reads == [SECRET_URI]
    assert (world.probes, provider.requests) == ([], [])


async def test_projects_on_one_host_are_told_apart_by_name(world: KeyWorld) -> None:
    first = await _register(world)
    second = await _register(world, name="Batch jobs")
    unnamed = await _register(world, name=None)

    assert len({first.id, second.id, unnamed.id}) == 3
    assert len({item.credential_reference_id for item in (first, second, unnamed)}) == 3
    assert unnamed.name == "OpenAI API (Europe)"
    with pytest.raises(ConflictError, match="An OpenAI API endpoint named Support assistant"):
        await _register(world, name=" support ASSISTANT ", endpoint=GLOBAL)


async def test_a_pasted_key_is_kept_in_mosaics_key_vault(world: KeyWorld) -> None:
    endpoint = await _register(world, credential_secret_uri=None, api_key=KEY)

    assert world.key_store is not None
    [name] = world.key_store.versions
    assert re.fullmatch(rf"{STORED_KEY_PREFIX}openai-[0-9a-f]{{8}}", name)
    assert endpoint.key_stored_by_mosaic is True
    assert KEY not in endpoint.model_dump_json()
    with pytest.raises(ValidationError, match="a gateway must never hold it"):
        await world.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr(ADMIN_KEY))
        )
    assert list(world.key_store.versions.values()) == [[KEY]]


async def test_check_key_sends_one_request_to_the_endpoints_own_region(
    world: KeyWorld, provider: FakeProvider
) -> None:
    endpoint = await _register(world)

    checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

    [request] = provider.requests
    assert (request.method, str(request.url)) == ("GET", f"{EUROPE}/v1/models")
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.content == b""
    assert checked.status == ModelEndpointStatus.CONNECTED
    assert checked.access.can_read is True
    assert checked.access.unproven_checks == endpoint.access.unproven_checks

    # A new name keeps what the check found, and sends nothing more.
    renamed = await world.service.update(ACTOR, endpoint.id, ModelEndpointUpdate(name="Renamed"))
    assert renamed.access.can_read is True
    assert len(provider.requests) == 1


async def test_a_check_that_isnt_asked_for_sends_nothing(
    world: KeyWorld, provider: FakeProvider
) -> None:
    endpoint = await _register(world)
    unchecked = await world.service.preflight(ACTOR, endpoint.id)
    assert unchecked.access.message == OPENAI_KEY_CHECK.not_checked_message
    assert provider.requests == []


@pytest.mark.parametrize(
    ("status", "words"), [(401, "belong to another region"), (403, "can't list models")]
)
async def test_a_refusal_says_what_to_look_at(
    world: KeyWorld, provider: FakeProvider, status: int, words: str
) -> None:
    provider.status = status
    endpoint = await _register(world)
    checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)
    assert checked.access.can_read is False
    assert words in (checked.access.message or "")
    assert KEY not in checked.model_dump_json()


async def test_an_administrator_key_in_key_vault_is_never_sent(
    world: KeyWorld, provider: FakeProvider
) -> None:
    world.secret_value = ADMIN_KEY
    endpoint = await _register(world)
    checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)
    assert checked.status == ModelEndpointStatus.DEGRADED
    assert checked.access.message == ADMIN_KEY_MESSAGE
    assert provider.requests == []
    assert ADMIN_KEY not in checked.model_dump_json()


async def test_models_are_declared_not_discovered(world: KeyWorld) -> None:
    endpoint = await _register(world)
    with pytest.raises(ConflictError, match="Declare the model IDs"):
        await world.service.start_sync(ACTOR, endpoint.id)
    with pytest.raises(ValidationError, match="only through Chat Completions"):
        await world.service.declare_deployment(
            ACTOR,
            endpoint.id,
            DeclaredDeploymentCreate(
                deployment_name="other", model_name="other", api_shape=ApiShape.ANTHROPIC_MESSAGES
            ),
        )


async def test_a_compatible_endpoint_already_on_openais_host_cant_turn_on_chat(
    world: KeyWorld,
) -> None:
    compatible = await world.service.register(
        ACTOR,
        ModelEndpointCreate.model_validate(
            {
                "provider": "openAiCompatible",
                "endpoint": "https://models.example.com/v1",
                "environment": "development",
                "credential_secret_uri": SECRET_URI,
            }
        ),
    )
    # As a version of MOSAIC from before the OpenAI API had a name would have left it.
    stored = world.endpoint_repository.endpoints[compatible.id]
    world.endpoint_repository.endpoints[compatible.id] = stored.model_copy(
        update={"endpoint": f"{GLOBAL}/v1"}
    )
    with pytest.raises(ValidationError, match=re.escape(REGISTER_AS_OPENAI_MESSAGE)):
        await world.service.update(
            ACTOR,
            compatible.id,
            ModelEndpointUpdate.model_validate({"compatibleChat": True}),
        )


# -- reviewing and publishing a model ------------------------------------------------------------


async def _harness(*, environment: str = "development") -> KeyHarness:
    harness = KeyHarness(governed=True)
    await harness.setup()
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"environment": environment}
    )
    harness.endpoint_id = (await _register(harness.world)).id
    return harness


async def _publish(harness: KeyHarness) -> str:
    return await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)


async def test_apply_waits_for_a_gateway_run_that_covers_the_changed_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(
            replace(proof, record=None) if proof.key == "streamUsage" else proof
            for proof in generative_protocols.RUNTIME_PROOFS
        ),
    )
    harness = await _harness()
    publication_id = await _publish(harness)

    plan = await harness.service.plan(ACTOR, publication_id)

    assert plan.executable is False
    # Only the check for the body change is missing. The compatible provider's run covers the rest.
    assert [check.state for check in plan.execution_checks].count("confirmed") == 3
    assert len([check for check in plan.execution_checks if check.state != "confirmed"]) == 1
    warnings = " ".join(plan.warnings)
    assert "leave Azure for OpenAI." in warnings
    assert region_notice("eu.api.openai.com") in plan.warnings
    assert KEY_NOT_CHECKED_MESSAGE in plan.warnings
    assert harness.apim.write_paths("PUT") == []


async def test_with_every_check_recorded_it_forwards_to_the_endpoints_own_region() -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    publication = await harness.service.get_publication(ACTOR, publication_id)

    plan = await harness.service.plan(ACTOR, publication_id)
    run = await harness.apply(publication_id)

    assert [check.state for check in plan.execution_checks] == ["confirmed"] * 4
    assert region_notice("eu.api.openai.com") in plan.warnings
    assert STREAM_USAGE_NOTE in plan.warnings
    assert run.status == PublishRunStatus.SUCCEEDED
    backend = harness.apim.written[f"backends/{publication.backend_name}"]
    assert str(backend["properties"]["url"]).startswith(f"{EUROPE}/v1")
    fragment = harness.fragment(publication.api_name)
    assert "include_usage" in fragment
    headers, _ = forwarded(fragment, {f"{publication.backend_name}-key": GATEWAY_KEY})
    assert headers["authorization"] == f"Bearer {GATEWAY_KEY}"
    assert not any(value.startswith("caller") for value in headers.values())
    assert KEY not in str(harness.apim.http_calls)


async def test_a_gateway_in_another_environment_cant_publish_it() -> None:
    harness = await _harness(environment="production")
    with pytest.raises(ConflictError, match="can't front a Development endpoint"):
        await _publish(harness)


# -- pricing -------------------------------------------------------------------------------------


def test_the_provider_is_recognized_but_mosaic_ships_no_prices_for_it() -> None:
    assert detect_cloud("https://api.openai.com.evil.example") is None
    assert cloud_label("openai") == "OpenAI API"
    assert "openai" not in BUILT_IN_CLOUDS

    endpoint = ModelEndpoint(
        id="endpoint-1",
        tenant_id="tenant-test",
        name="Support assistant",
        provider=ModelProvider.OPENAI,
        endpoint=EUROPE,
    )
    declared = DeclaredDeployment(
        deployment_name=MODEL, model_name=MODEL, api_shape=ApiShape.OPENAI_CHAT
    )
    match = build_book().match(deployment_facts(endpoint, declared=declared), date(2026, 12, 1))
    assert isinstance(match, Unpriced)
    assert (match.reason, match.message) == ("noPrice", f"No price for {MODEL} in OpenAI API.")
