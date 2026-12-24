"""The Anthropic API as a named provider: registering it, and publishing a model on its own.

MOSAIC registers ``api.anthropic.com`` with the Key Vault secret that holds a workspace's API key,
reads the key only to confirm it's there, and doesn't send it to Anthropic. Only **Check key** does,
which ``test_provider_key_check`` covers. It publishes a declared
Claude model at the same path as Foundry and AWS Bedrock, and maps that path to Anthropic's own.

These drive the real endpoint and publishing services against the Key Vault, Cognitive Services
and API Management doubles.
"""

import json
import re
import xml.etree.ElementTree as ET

import pytest
from aoai_double import AI_RESOURCE_ID
from key_vault_double import SECRET_URI, FakeKeyStore
from mosaic_api.domain import (
    AccessEvaluation,
    AiBackendKind,
    ApiShape,
    DeclaredDeploymentCreate,
    EndpointAuthMode,
    ModelAccessSettings,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelProvider,
    Publication,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.anthropic import (
    ADMIN_KEY_MESSAGE,
    ANTHROPIC_ENDPOINT_NOTES,
    ANTHROPIC_ORIGIN,
    KEY_NOT_CHECKED_MESSAGE,
    PREFIXED_ROUTES,
    PUBLISHED_PREFIX,
    WORKSPACE_HEADER,
    AnthropicEndpointUrl,
    is_anthropic_host,
    prefixed_backend_url,
)
from mosaic_api.integrations.anthropic_key_check import ANTHROPIC_KEY_CHECK
from mosaic_api.integrations.apim.model_apis import shape_operations
from mosaic_api.integrations.body_fields import SCAN_VARIABLE
from mosaic_api.integrations.key_vault import STORED_KEY_PREFIX
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_key_endpoints import ACTOR, KEY, KeyWorld, keyed
from test_key_publishing import CLAUDE_API, GATEWAY_KEY, TOKENS, KeyHarness, forwarded

SONNET = "claude-sonnet-4-6"
SONNET_DECL = DeclaredDeploymentCreate(
    deployment_name=SONNET,
    model_name=SONNET,
    api_shape=ApiShape.ANTHROPIC_MESSAGES,
)
US_ONLY = {"usProcessingOnly": True}
# Not a key: only the prefix is real.
ADMIN_KEY = "sk-ant-admin01-not-a-real-key"


def _create(**payload: object) -> ModelEndpointCreate:
    return ModelEndpointCreate.model_validate(payload)


def _overrides(**overrides: object) -> dict[str, object]:
    """What ``KeyWorld.register`` needs to register the Anthropic API."""

    return {
        "endpoint": ANTHROPIC_ORIGIN,
        "deployments": [SONNET_DECL],
        "name": "Claude production",
        **overrides,
    }


@pytest.fixture
async def world() -> KeyWorld:
    built = KeyWorld()
    return built


# -- the address ---------------------------------------------------------------------------------


class TestEndpointUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://api.anthropic.com",
            "https://api.anthropic.com/",
            "https://api.anthropic.com/v1",
            "  HTTPS://API.Anthropic.com/V1/  ",
            "https://api.anthropic.com:443",
        ],
    )
    def test_accepts_the_one_address(self, url: str) -> None:
        assert AnthropicEndpointUrl.parse(url).origin == ANTHROPIC_ORIGIN

    @pytest.mark.parametrize(
        "url",
        [
            "http://api.anthropic.com",
            "https://api.anthropic.com:8443",
            "https://api.anthropic.com:abc",
            "https://api.anthropic.com?beta=true",
            "https://api.anthropic.com#messages",
            "https://admin@api.anthropic.com",
            "https://api.anthropic.com@evil.example",
            "https://api.anthropic.com.evil.example",
            "https://evil-api.anthropic.com",
            "https://console.anthropic.com",
            "https://api.anthropic.com/v1/messages",
            "https://api.anthropic.com/v1/../admin",
            "api.anthropic.com",
        ],
    )
    def test_refuses_anywhere_else_because_it_would_be_sent_a_key(self, url: str) -> None:
        with pytest.raises(ValueError, match=re.escape(f"address is {ANTHROPIC_ORIGIN}")):
            AnthropicEndpointUrl.parse(url)

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("api.anthropic.com", True),
            ("API.ANTHROPIC.COM.", True),
            ("anthropic.com", False),
            ("api.anthropic.com.evil.example", False),
            (None, False),
        ],
    )
    def test_knows_the_host(self, host: str | None, expected: bool) -> None:
        assert is_anthropic_host(host) is expected


def test_the_mapped_routes_are_the_ones_mosaic_publishes() -> None:
    # A route published without a mapping would reach Anthropic at a path it doesn't serve.
    published = {
        operation.name: operation.url_template
        for operation in shape_operations(ApiShape.ANTHROPIC_MESSAGES, SONNET)
    }
    assert published == {
        operation: f"{PUBLISHED_PREFIX}{route}" for operation, route in PREFIXED_ROUTES.items()
    }


# -- registering it ------------------------------------------------------------------------------


class TestRequest:
    @pytest.mark.parametrize(
        "payload",
        [
            {"endpoint": ANTHROPIC_ORIGIN, "api_key": KEY},
            {"endpoint": ANTHROPIC_ORIGIN, "credential_secret_uri": SECRET_URI,
             "deployments": [SONNET_DECL]},
            {"provider": "anthropic", "api_key": KEY},
            {"provider": "anthropic", "credential_secret_uri": SECRET_URI},
        ],
    )
    def test_the_host_or_the_provider_names_it(self, payload: dict[str, object]) -> None:
        assert _create(**payload).provider == ModelProvider.ANTHROPIC

    @pytest.mark.parametrize(
        ("payload", "message"),
        [
            ({"provider": "anthropic"}, "Key Vault secret URI that holds it"),
            (
                {"provider": "anthropic", "api_key": KEY, "credential_secret_uri": SECRET_URI},
                "not both",
            ),
            (
                {"provider": "anthropic", "endpoint": "https://models.example.com",
                 "api_key": KEY},
                "address is https://api.anthropic.com",
            ),
            (
                {"provider": "anthropic", "azure_resource_id": AI_RESOURCE_ID, "api_key": KEY},
                "Anthropic API",
            ),
            (
                {
                    "provider": "anthropic",
                    "api_key": KEY,
                    "deployments": [
                        DeclaredDeploymentCreate(
                            deployment_name="gpt-4o",
                            model_name="gpt-4o",
                            api_shape=ApiShape.AZURE_OPENAI,
                        )
                    ],
                },
                "gpt-4o",
            ),
        ],
    )
    def test_refuses_what_it_cant_reach(self, payload: dict[str, object], message: str) -> None:
        with pytest.raises(SchemaError, match=message) as refused:
            _create(**payload)
        # A refused request never repeats the key it carried.
        assert KEY not in str(refused.value)

    def test_us_processing_is_only_for_the_anthropic_api(self) -> None:
        with pytest.raises(SchemaError, match="require provider anthropic"):
            keyed(anthropic=US_ONLY)


class TestRegistration:
    async def test_registers_without_sending_the_key_to_anthropic(self, world: KeyWorld) -> None:
        endpoint = await world.register(**_overrides())

        assert endpoint.provider == ModelProvider.ANTHROPIC
        assert endpoint.is_anthropic_api()
        assert endpoint.auth_mode == EndpointAuthMode.API_KEY
        assert str(endpoint.endpoint).rstrip("/") == ANTHROPIC_ORIGIN
        assert endpoint.capabilities.notes == list(ANTHROPIC_ENDPOINT_NOTES)
        assert endpoint.anthropic is None
        assert world.secret_reads == [SECRET_URI]
        assert world.probes == []
        assert endpoint.status == ModelEndpointStatus.PENDING
        assert endpoint.access.can_read is False
        assert endpoint.access.evaluation == AccessEvaluation.NOT_EVALUATED
        assert endpoint.access.message == ANTHROPIC_KEY_CHECK.not_checked_message

    async def test_the_address_and_name_are_optional(self, world: KeyWorld) -> None:
        endpoint = await world.service.register(
            ACTOR, _create(provider="anthropic", credential_secret_uri=SECRET_URI)
        )
        assert endpoint.name == "Anthropic API"
        assert str(endpoint.endpoint).rstrip("/") == ANTHROPIC_ORIGIN

    async def test_each_workspace_is_an_endpoint_told_apart_by_name(self, world: KeyWorld) -> None:
        first = await world.register(**_overrides())
        second = await world.register(**_overrides(name="Claude development"))

        assert first.id != second.id
        assert first.credential_reference_id != second.credential_reference_id
        with pytest.raises(ConflictError, match="named Claude production is already") as refused:
            await world.register(**_overrides(name="  claude PRODUCTION "))
        assert refused.value.details == {"id": first.id, "name": "Claude production"}

    async def test_a_name_freed_by_a_rename_can_be_used_again(self, world: KeyWorld) -> None:
        first = await world.register(**_overrides())
        await world.service.update(ACTOR, first.id, ModelEndpointUpdate(name="Claude retired"))

        again = await world.register(**_overrides())

        assert again.id != first.id
        assert again.credential_reference_id != first.credential_reference_id
        kept = await world.service.get_endpoint(ACTOR, first.id)
        assert kept.name == "Claude retired"

    async def test_a_pasted_key_is_kept_in_mosaics_key_vault(self) -> None:
        world = KeyWorld(key_store=FakeKeyStore())
        endpoint = await world.register(**_overrides(credential_secret_uri=None, api_key=KEY))

        assert world.key_store is not None
        [name] = world.key_store.versions
        assert re.fullmatch(rf"{STORED_KEY_PREFIX}anthropic-[0-9a-f]{{8}}", name)
        assert endpoint.key_stored_by_mosaic is True
        assert world.probes == []
        assert KEY not in endpoint.model_dump_json()

    def test_a_pasted_administrator_key_is_refused(self) -> None:
        with pytest.raises(SchemaError, match="a gateway must never hold it") as refused:
            _create(provider="anthropic", api_key=ADMIN_KEY)
        assert ADMIN_KEY not in str(refused.value)

    async def test_a_key_cant_be_replaced_with_an_administrator_key(self) -> None:
        world = KeyWorld(key_store=FakeKeyStore())
        endpoint = await world.register(**_overrides(credential_secret_uri=None, api_key=KEY))

        with pytest.raises(ValidationError, match="a gateway must never hold it"):
            await world.service.update(
                ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr(ADMIN_KEY))
            )

        assert world.key_store is not None
        assert list(world.key_store.versions.values()) == [[KEY]]

    async def test_an_administrator_key_in_key_vault_is_flagged(self, world: KeyWorld) -> None:
        world.secret_value = ADMIN_KEY

        endpoint = await world.register(**_overrides())

        assert endpoint.status == ModelEndpointStatus.DEGRADED
        assert endpoint.access.message == ADMIN_KEY_MESSAGE
        assert ADMIN_KEY not in endpoint.model_dump_json()

    async def test_models_are_declared_not_discovered(self, world: KeyWorld) -> None:
        endpoint = await world.register(**_overrides())

        with pytest.raises(ConflictError, match="Declare the model IDs to serve instead"):
            await world.service.start_sync(ACTOR, endpoint.id)
        with pytest.raises(ValidationError, match="gpt-4o"):
            await world.service.declare_deployment(
                ACTOR,
                endpoint.id,
                DeclaredDeploymentCreate(
                    deployment_name="gpt-4o", model_name="gpt-4o", api_shape=ApiShape.AZURE_OPENAI
                ),
            )
        assert world.probes == []

    async def test_us_processing_can_be_turned_on_and_off(self, world: KeyWorld) -> None:
        endpoint = await world.register(**_overrides(anthropic=US_ONLY))
        assert endpoint.anthropic is not None and endpoint.anthropic.us_processing_only

        # An update that doesn't mention it leaves it alone.
        renamed = await world.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(name="Claude US")
        )
        assert renamed.anthropic is not None and renamed.anthropic.us_processing_only

        off = await world.service.update(
            ACTOR,
            endpoint.id,
            ModelEndpointUpdate.model_validate({"anthropic": {"usProcessingOnly": False}}),
        )
        assert off.anthropic is None

    async def test_another_provider_cant_require_us_processing(self, world: KeyWorld) -> None:
        foundry = await world.register()
        with pytest.raises(ValidationError, match="Only an endpoint on the Anthropic API"):
            await world.service.update(
                ACTOR, foundry.id, ModelEndpointUpdate.model_validate({"anthropic": US_ONLY})
            )


# -- publishing a model on its own ---------------------------------------------------------------


async def _harness(*, governed: bool = False, sku: str | None = None, **register: object) -> (
    KeyHarness
):
    harness = KeyHarness(governed=governed)
    if sku is not None:
        harness.apim.sku_name = sku
    await harness.setup(**_overrides(**register))
    return harness


async def _published(harness: KeyHarness, publication_id: str) -> tuple[Publication, ET.Element]:
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert harness.apim.dangling_references == []
    publication = await harness.service.get_publication(ACTOR, publication_id)
    return publication, ET.fromstring(harness.fragment(publication.fragment_name))


def _condition(operation: str) -> str:
    return f'@(context.Operation.Id == "{operation}")'


def reached(fragment: ET.Element, backend_url: str) -> dict[str, str]:
    """The address each published route is sent to, once the fragment has rewritten it."""

    templates = {
        operation: when.find("rewrite-uri")
        for operation in PREFIXED_ROUTES
        for when in fragment.iter("when")
        if when.get("condition") == _condition(operation) and when.find("rewrite-uri") is not None
    }
    return {
        operation: f"{backend_url}{rewrite.get('template')}"
        for operation, rewrite in templates.items()
        if rewrite is not None
    }


US_FIELD = r'\"inference_geo\":\"us\"'


def _us_bodies(parent: ET.Element) -> list[str]:
    return [
        when.findtext("set-body") or ""
        for when in parent.iter("when")
        if when.get("condition") == _condition("messages")
        and US_FIELD in (when.findtext("set-body") or "")
    ]


async def test_a_published_model_reaches_anthropic_at_its_own_paths() -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)

    publication, fragment = await _published(harness, publication_id)

    assert publication.provider == ModelProvider.ANTHROPIC
    backend = harness.apim.written[f"backends/{publication.api_name}"]["properties"]
    assert backend["url"] == f"{ANTHROPIC_ORIGIN}/v1"
    assert reached(fragment, backend["url"]) == {
        "messages": "https://api.anthropic.com/v1/messages",
        "count-tokens": "https://api.anthropic.com/v1/messages/count_tokens",
    }
    # Rewriting a path in the outbound or backend section isn't something API Management does.
    statements = [element.tag for element in fragment]
    assert statements.index("choose") < statements.index("set-backend-service")
    assert _us_bodies(fragment) == []


async def test_anthropic_gets_the_gateways_key_and_no_caller_credential() -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    publication, fragment = await _published(harness, publication_id)

    headers, removed_query = forwarded(
        ET.tostring(fragment, encoding="unicode"), {f"{publication.api_name}-key": GATEWAY_KEY}
    )

    assert headers["x-api-key"] == GATEWAY_KEY
    assert not any(value.startswith("caller") for value in headers.values())
    assert removed_query == {"subscription-key", "api-key"}
    assert fragment.find("authentication-managed-identity") is None
    # MOSAIC hands API Management the secret's identifier, never the key.
    assert KEY not in json.dumps(harness.apim.http_calls)
    assert harness.apim.list_value_calls == []


async def test_a_key_cant_be_used_for_a_model_that_isnt_published() -> None:
    harness = await _harness()
    _, fragment = await _published(harness, await harness.publish(SONNET))

    # First the check that the body names each field once, and the step with its three refusals.
    scan, refusals, guard = fragment[:3]
    assert (scan.get("name"), len(refusals.findall("when"))) == (SCAN_VARIABLE, 3)
    assert guard.tag == "choose"
    [when] = guard
    condition = when.get("condition") or ""
    assert f'(string)body["model"] != "{SONNET}"' in condition
    # A body that can't be read is refused, not waved through.
    assert condition.endswith("catch { return true; } }")
    status = when.find("return-response/set-status")
    assert status is not None and status.get("code") == "400"
    body = json.loads(when.findtext("return-response/set-body") or "")
    assert body["error"]["type"] == "invalid_request_error"


async def test_requiring_us_processing_overrides_the_caller_and_says_so() -> None:
    harness = await _harness(anthropic=US_ONLY)
    publication_id = await harness.publish(SONNET)

    plan = await harness.service.plan(ACTOR, publication_id)

    assert any("US-only processing, which costs 10% more" in item for item in plan.warnings)
    assert not any("outside the United States" in item for item in plan.warnings)
    assert any("process every message in the United States" in item.summary for item in plan.facets)
    _, fragment = await _published(harness, publication_id)
    assert len(_us_bodies(fragment)) == 1
    # Counting tokens takes no processing location, and Anthropic refuses fields it doesn't know.
    for when in fragment.iter("when"):
        if when.get("condition") == _condition("count-tokens"):
            assert when.find("set-body") is None


async def test_a_caller_cant_choose_the_workspace() -> None:
    harness = await _harness()
    _, fragment = await _published(harness, await harness.publish(SONNET))

    removed = [
        header.get("exists-action")
        for header in fragment.iter("set-header")
        if header.get("name") == WORKSPACE_HEADER
    ]
    assert removed == ["delete"]


async def test_the_review_drops_the_key_notice_once_anthropic_accepted_it() -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    [endpoint] = await harness.world.endpoint_repository.list_endpoints(ACTOR.tenant_id)
    access = endpoint.access.model_copy(update={"can_read": True})
    await harness.world.endpoint_repository.record_endpoint_state(
        endpoint.model_copy(update={"access": access, "status": ModelEndpointStatus.CONNECTED})
    )

    plan = await harness.service.plan(ACTOR, publication_id)

    assert KEY_NOT_CHECKED_MESSAGE not in plan.warnings
    assert any("outside Azure" in item for item in plan.warnings)


async def test_the_review_says_where_requests_go_without_blocking() -> None:
    harness = await _harness()
    plan = await harness.service.plan(ACTOR, await harness.publish(SONNET))

    [notice] = [item for item in plan.warnings if "outside Azure" in item]
    assert "may be processed outside the United States" in notice
    assert KEY_NOT_CHECKED_MESSAGE in plan.warnings
    assert not any("FedRAMP" in item for item in plan.warnings)


async def test_changing_us_processing_needs_a_new_review() -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)
    await harness.world.service.update(
        ACTOR, harness.endpoint_id, ModelEndpointUpdate.model_validate({"anthropic": US_ONLY})
    )

    # The plan was reviewed without it, so applying that plan can't quietly add or omit it.
    with pytest.raises(ConflictError):
        await harness.service.apply(ACTOR, publication_id, plan.id)

    _, fragment = await _published(harness, publication_id)
    assert len(_us_bodies(fragment)) == 1


async def test_token_limits_need_a_v2_gateway() -> None:
    classic = await _harness()
    [offered] = await classic.service.publishable_models(ACTOR, classic.gateway_id)
    assert (offered.publishable, offered.token_limits_supported) == (True, False)

    v2 = await _harness(sku="StandardV2")
    [offered] = await v2.service.publishable_models(ACTOR, v2.gateway_id)
    assert (offered.publishable, offered.token_limits_supported) == (True, True)


async def test_governed_access_maps_the_route_and_requires_us_processing_too() -> None:
    harness = await _harness(governed=True, sku="StandardV2", anthropic=US_ONLY)
    publication_id = await harness.publish(
        SONNET,
        enforcement=TOKENS,
        governed_access=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
    )

    publication, fragment = await _published(harness, publication_id)

    backend = harness.apim.written[f"backends/{publication.api_name}"]["properties"]
    assert reached(fragment, backend["url"])["messages"] == "https://api.anthropic.com/v1/messages"
    assert len(_us_bodies(fragment)) == 1
    headers, _ = forwarded(
        ET.tostring(fragment, encoding="unicode"), {f"{publication.api_name}-key": GATEWAY_KEY}
    )
    assert headers["x-api-key"] == GATEWAY_KEY
    assert not any(value.startswith("caller") for value in headers.values())


async def test_the_published_api_records_anthropic_as_its_backend() -> None:
    harness = await _harness()
    publication, _ = await _published(harness, await harness.publish(SONNET))

    recorded = [
        item
        for item in await harness.world.gateway_repository.list_model_apis(ACTOR.tenant_id)
        if item.api_name == publication.api_name
    ]
    assert [item.ai_kind for item in recorded] == [AiBackendKind.ANTHROPIC]


async def test_a_claude_model_on_foundry_is_published_as_before() -> None:
    harness = KeyHarness()
    await harness.setup()
    await harness.apply(await harness.publish())

    fragment = ET.fromstring(harness.fragment(CLAUDE_API))
    assert list(fragment.iter("rewrite-uri")) == []
    assert "inference_geo" not in harness.fragment(CLAUDE_API)
    assert WORKSPACE_HEADER not in harness.fragment(CLAUDE_API)
    url = harness.apim.written[f"backends/{CLAUDE_API}"]["properties"]["url"]
    assert not url.endswith("/v1")
    assert prefixed_backend_url(ANTHROPIC_ORIGIN) == f"{ANTHROPIC_ORIGIN}/v1"
