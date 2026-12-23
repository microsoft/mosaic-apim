"""The gateway's Azure identity signs in only to Azure OpenAI and Foundry (ADR 0018).

Every other model backend has a sign-in of its own. A record that reaches a renderer without one
gets a refusal that names the endpoint, never the gateway's Azure token.
"""

import ast
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import mosaic_api
import pytest
from mosaic_api.domain import (
    ApiShape,
    EndpointAuthMode,
    GatewayRuntimeChoice,
    ModelAccessSettings,
    ModelEndpoint,
    ModelProvider,
    Publication,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations import access_policy
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.policy import (
    AZURE_IDENTITY_PROVIDERS,
    IdentityBackend,
    append_azure_identity,
    render_publication_policy,
)
from mosaic_api.integrations.pool_policy import PoolRoute, PoolTarget, render_pool_policy
from mosaic_api.model_pools import BreakerPreset, ModelPoolType
from pydantic import AnyHttpUrl
from test_access_policy import _publication, _snapshot
from test_anthropic_api import SONNET, _harness
from test_bedrock_endpoints import _standalone
from test_external_chat_publishing import _publication as _chat_publication
from test_external_chat_publishing import _snapshot as _chat_snapshot
from test_government_key_refusals import GOVERNMENT
from test_key_endpoints import ACTOR, _audit
from test_key_publishing import KeyHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import Estate, _gpt4o
from test_publishing import Harness

NEVER = "never sends the gateway's Azure identity to"
# Read from the enum, so a provider added later is refused until someone decides otherwise.
OUTSIDE_AZURE = [item for item in ModelProvider if item not in AZURE_IDENTITY_PROVIDERS]
ELEMENT = "authentication-managed-identity"
ELSEWHERE = AnyHttpUrl("https://models.contoso.example")
PLANT = GatewayRuntimeChoice(kind="selfHosted", runtime_id="runtime-plant")


def _signs_in(fragment_xml: str) -> list[dict[str, str]]:
    return [item.attrib for item in ET.fromstring(fragment_xml).iter(ELEMENT)]


# -- the rule itself -----------------------------------------------------------------------------


def _append(*backends: IdentityBackend, **options: Any) -> ET.Element:
    parent = ET.Element("fragment")
    append_azure_identity(
        parent, backends, **{"shape": ApiShape.AZURE_OPENAI, "azure_cloud": "commercial", **options}
    )
    return parent


def test_only_azure_openai_and_foundry_take_the_gateways_identity() -> None:
    assert {ModelProvider.AZURE_OPENAI, ModelProvider.AZURE_AI_FOUNDRY} == AZURE_IDENTITY_PROVIDERS
    for provider in AZURE_IDENTITY_PROVIDERS:
        [identity] = _append(IdentityBackend("aoai-east", provider))
        assert identity.tag == ELEMENT
        assert identity.attrib == {"resource": "https://cognitiveservices.azure.com"}


@pytest.mark.parametrize("provider", [*OUTSIDE_AZURE, None, "", "aProviderAddedLater"])
def test_any_other_provider_is_refused_by_name(provider: str | None) -> None:
    parent = ET.Element("fragment")
    with pytest.raises(ValidationError, match=f"{NEVER} Claude production"):
        append_azure_identity(
            parent,
            [
                IdentityBackend("aoai-east", ModelProvider.AZURE_OPENAI),
                IdentityBackend("Claude production", provider),
            ],
            shape=ApiShape.ANTHROPIC_MESSAGES,
            azure_cloud="commercial",
        )
    assert list(parent) == []


def test_no_endpoint_at_all_is_refused() -> None:
    with pytest.raises(ValidationError, match="can't name"):
        _append()


@pytest.mark.parametrize(
    "url",
    [
        ANTHROPIC_ORIGIN,
        "https://aoai-east.openai.azure.com.attacker.invalid",
        # Azure, but not the cloud this gateway is in.
        "https://aoai-east.openai.azure.us",
        # The token would be sent in the clear.
        "http://aoai-east.openai.azure.com",
        # Not where the service listens.
        "https://aoai-east.openai.azure.com:8443",
        "https://aoai-east.openai.azure.com:99999",
        "https://user:password@aoai-east.openai.azure.com",
        # Python reads the last host here, and .NET the first.
        "https://attacker.invalid\\@aoai-east.openai.azure.com",
        "not an address",
    ],
)
def test_an_azure_record_with_an_address_elsewhere_is_refused(url: str) -> None:
    with pytest.raises(ValidationError, match=f"{NEVER} aoai-east: its address"):
        _append(IdentityBackend("aoai-east", ModelProvider.AZURE_OPENAI, url))


def test_an_azure_address_may_name_the_usual_port() -> None:
    url = "https://aoai-east.openai.azure.com:443/openai/deployments/gpt-4o"
    [identity] = _append(IdentityBackend("aoai-east", ModelProvider.AZURE_OPENAI, url))
    assert identity.get("resource") == "https://cognitiveservices.azure.com"


def test_an_azure_address_in_the_gateways_cloud_is_taken() -> None:
    url = "https://aoai-east.openai.azure.us/openai/deployments/gpt-4o"
    [identity] = _append(
        IdentityBackend("aoai-east", ModelProvider.AZURE_OPENAI, url), azure_cloud="government"
    )
    assert identity.get("resource") == "https://cognitiveservices.azure.us"


# -- each writer ---------------------------------------------------------------------------------


@pytest.mark.parametrize("provider", OUTSIDE_AZURE)
def test_a_publication_outside_azure_without_a_key_is_refused(provider: ModelProvider) -> None:
    # The shape is one Azure has too, so nothing but the provider says where the token would go.
    publication = _publication(provider=provider, api_shape=ApiShape.ANTHROPIC_MESSAGES)
    with pytest.raises(ValidationError, match=f"{NEVER} the endpoint behind Example model"):
        render_publication_policy(publication)
    with pytest.raises(ValidationError, match=f"{NEVER} Claude production"):
        render_publication_policy(publication, endpoint_name="Claude production")


@pytest.mark.parametrize("provider", OUTSIDE_AZURE)
def test_a_governed_publication_outside_azure_without_a_key_is_refused(
    provider: ModelProvider,
) -> None:
    publication = _publication(
        provider=provider,
        api_shape=ApiShape.ANTHROPIC_MESSAGES,
        # The only model Bedrock serves on its own.
        deployment_name="anthropic.claude-sonnet-5",
    )
    with pytest.raises(ValidationError, match=f"{NEVER} Claude production"):
        render_governed_policy(publication, _snapshot(), endpoint_name="Claude production")


@pytest.mark.parametrize("provider", [ModelProvider.OPENAI, ModelProvider.OPENAI_COMPATIBLE])
def test_an_openai_shaped_publication_without_a_key_is_refused(provider: ModelProvider) -> None:
    publication = _publication(provider=provider, api_shape=ApiShape.OPENAI_CHAT)
    with pytest.raises(ValidationError, match=f"{NEVER} Models"):
        render_governed_policy(publication, _snapshot(), endpoint_name="Models")


PRIVATE_SIGN_INS: dict[str, dict[str, Any]] = {
    "apiKey": {"backend_key_name": "mosaic-private-chat-key"},
    "mutualTls": {"backend_key_name": None},
    "networkBoundary": {"backend_key_name": None},
}


@pytest.mark.parametrize("protection", PRIVATE_SIGN_INS)
def test_a_private_model_server_never_reaches_the_azure_identity(
    monkeypatch: pytest.MonkeyPatch, protection: str
) -> None:
    def reached(*_args: object, **_options: object) -> None:
        raise AssertionError("A private server's own sign-in comes before the Azure identity.")

    monkeypatch.setattr(access_policy, "append_azure_identity", reached)
    certificate = {"client_certificate_id": "edge-client"} if protection == "mutualTls" else {}
    policy = render_governed_policy(
        _chat_publication(
            private_backend={
                "server": "nim",
                "address": "nim.plant.internal:8443",
                "protection": protection,
                **certificate,
            },
            runtime_target=PLANT,
            **PRIVATE_SIGN_INS[protection],
        ),
        _chat_snapshot(),
        self_hosted_gateway="plant-edge",
    )

    assert _signs_in(policy.fragment_xml) == []
    presented = ET.fromstring(policy.fragment_xml).findall(".//authentication-certificate")
    assert [item.get("certificate-id") for item in presented] == list(certificate.values())


def test_a_private_model_server_that_lost_its_settings_is_refused() -> None:
    publication = _chat_publication(
        backend_key_name=None, private_backend=None, runtime_target=PLANT
    )
    with pytest.raises(ValidationError, match=f"{NEVER} Plant server"):
        render_governed_policy(
            publication,
            _chat_snapshot(),
            self_hosted_gateway="plant-edge",
            endpoint_name="Plant server",
        )


def _pool_xml(*targets: PoolTarget) -> str:
    return render_pool_policy(
        pool_id="pool",
        fragment_name="mosaic-pool",
        shape=ApiShape.ANTHROPIC_MESSAGES,
        routes=[PoolRoute("model-a", "claude", targets, sum(item.attempts for item in targets))],
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    ).fragment_xml


@pytest.mark.parametrize("provider", OUTSIDE_AZURE)
def test_a_pool_member_outside_azure_without_a_key_is_refused(provider: ModelProvider) -> None:
    foundry = IdentityBackend("foundry-east", ModelProvider.AZURE_AI_FOUNDRY)
    direct = IdentityBackend("Claude production", provider)
    assert _signs_in(_pool_xml(PoolTarget("a", "claude", identity=(foundry,)))) == [
        {"resource": "https://ai.azure.com"}
    ]
    for targets in (
        # A target of its own, and one of a backend pool's members.
        [PoolTarget("a", "claude", identity=(foundry,)), PoolTarget("b", "c", identity=(direct,))],
        [PoolTarget("pool", "claude", attempts=2, balanced=True, identity=(foundry, direct))],
        # Beside a member with a key, the token would go into a variable.
        [PoolTarget("b", "c", identity=(direct,)), PoolTarget("k", "c", key_named_value="k-key")],
    ):
        with pytest.raises(ValidationError, match=f"{NEVER} Claude production"):
            _pool_xml(*targets)


def test_a_pool_target_that_doesnt_say_which_endpoint_it_is_is_refused() -> None:
    with pytest.raises(ValidationError, match=f"{NEVER} mosaic-backend"):
        _pool_xml(PoolTarget("mosaic-backend", "claude"))


# -- stored records ------------------------------------------------------------------------------


async def _forget_keys(harness: KeyHarness, publication_id: str) -> ModelEndpoint:
    """Store both records as they would be had neither ever named a key.

    MOSAIC's API can't make either one: registration refuses these endpoints without a key. They
    are read back as the database would return them, so the records' own validation has run.
    """

    repository = harness.world.endpoint_repository
    keyed = await repository.get_endpoint(ACTOR.tenant_id, harness.endpoint_id)
    assert keyed is not None
    keyless = {"auth_mode": EndpointAuthMode.MANAGED_IDENTITY, "credential_reference_id": None}
    endpoint = ModelEndpoint.model_validate(
        keyed.model_copy(update=keyless).model_dump(mode="json")
    )
    assert not endpoint.uses_backend_key()
    await repository.save_endpoint(endpoint, _audit(endpoint.id))
    publication = await harness.service.get_publication(ACTOR, publication_id)
    # Bedrock's token limits can't be checked without a declared deployment, which would refuse
    # the plan before anything asked how the gateway signs in.
    changes = {"backend_key_name": None, "enforcement": None}
    await harness.world.gateway_repository.save_publication(
        Publication.model_validate(publication.model_copy(update=changes).model_dump(mode="json")),
        _audit(publication.id),
    )
    return endpoint


async def _published(kind: str) -> tuple[KeyHarness, str]:
    if kind == "bedrock":
        return await _standalone()
    harness = await _harness(governed=kind == "anthropicGoverned")
    access = ModelAccessSettings(keys_enabled=True, entra_enabled=False)
    governed = {"governed_access": access} if kind == "anthropicGoverned" else {}
    return harness, await harness.publish(SONNET, **governed)


@pytest.mark.parametrize("kind", ["anthropic", "anthropicGoverned", "bedrock"])
async def test_regression_a_provider_outside_azure_is_never_sent_the_azure_token(kind: str) -> None:
    """Before the rule, the Anthropic records planned and applied with the gateway's Azure token.

    Whoever changes a renderer: a publication without a key has to go through
    ``append_azure_identity``, which refuses it unless its endpoint is Azure's.
    """

    harness, publication_id = await _published(kind)
    endpoint = await _forget_keys(harness, publication_id)

    with pytest.raises(ValidationError, match=f"{NEVER} {endpoint.name}"):
        await harness.service.plan(ACTOR, publication_id)

    assert harness.apim.write_paths("PUT") == []


async def test_regression_a_plan_isnt_applied_once_its_records_have_no_key() -> None:
    harness, publication_id = await _published("anthropic")
    plan = await harness.service.plan(ACTOR, publication_id)
    endpoint = await _forget_keys(harness, publication_id)

    with pytest.raises(ValidationError, match=f"{NEVER} {endpoint.name}"):
        await harness.service.apply(ACTOR, publication_id, plan.id)

    assert harness.apim.write_paths("PUT") == []


async def test_an_azure_model_signs_in_only_at_an_azure_address() -> None:
    harness = Harness()
    await harness.setup()
    publication_id = await harness.publish()
    plan = await harness.service.plan(ACTOR, publication_id)
    [identity] = [facet for facet in plan.facets if facet.element == ELEMENT]
    assert identity.attributes["resource"] == "https://cognitiveservices.azure.com"

    endpoint = await harness.endpoint_repository.get_endpoint(
        ACTOR.tenant_id, harness.endpoint_id
    )
    assert endpoint is not None
    await harness.endpoint_repository.save_endpoint(
        endpoint.model_copy(update={"endpoint": ELSEWHERE}), _audit(endpoint.id)
    )

    with pytest.raises(ValidationError, match=f"{NEVER} {endpoint.name}: its address"):
        await harness.service.plan(ACTOR, publication_id)


@pytest.mark.parametrize("pool_type", [ModelPoolType.BREAKER, ModelPoolType.LINEAR])
async def test_a_pool_signs_in_only_at_azure_addresses(pool_type: ModelPoolType) -> None:
    estate = Estate()
    await estate.setup()
    pool = await estate.create("OpenAI", _gpt4o("aoai-east", "aoai-sweden"), pool_type=pool_type)
    plan = await estate.service.plan(POOL_ACTOR, pool.id)
    assert [facet.element for facet in plan.facets].count(ELEMENT) == 1

    await estate.update_endpoint("aoai-sweden", endpoint=ELSEWHERE)

    with pytest.raises(ValidationError, match=f"{NEVER} aoai-sweden: its address"):
        await estate.service.plan(POOL_ACTOR, pool.id)
    assert estate.apim.write_paths("PUT") == []
    # The pool can still be opened, to see what's wrong and remove the member.
    detail = await estate.service.detail(POOL_ACTOR, pool.id)
    assert detail.facets == []
    [problem] = detail.problems
    assert problem.startswith("MOSAIC never sends the gateway's Azure identity to aoai-sweden:")


async def test_a_government_pools_page_shows_the_government_sign_in() -> None:
    estate = Estate()
    await estate.setup()
    await estate.update_gateway(**GOVERNMENT)
    await estate.update_endpoint(
        "aoai-east", endpoint=AnyHttpUrl("https://aoai-east.openai.azure.us"), **GOVERNMENT
    )
    pool = await estate.create("OpenAI", _gpt4o("aoai-east"))

    detail = await estate.service.detail(POOL_ACTOR, pool.id)

    [identity] = [facet for facet in detail.facets if facet.element == ELEMENT]
    assert identity.attributes["resource"] == "https://cognitiveservices.azure.us"


# -- one writer ----------------------------------------------------------------------------------


# Everywhere MOSAIC's source names the element, and why each place may.
MENTIONS = {
    # The rule.
    ("integrations/policy.py", "append_azure_identity"),
    # Shows an administrator what a policy would look like. Nothing applies it.
    ("integrations/policy.py", "render_policy_preview"),
    # Asks for a token of a separate audience, and sends it only to the provider's token address.
    ("integrations/token_exchange.py", "append_token_exchange"),
    # The MCP policy, a separate feature (ADR 0017).
    ("integrations/mcp_access_policy.py", "render_mcp_policy"),
    ("integrations/mcp_access_policy.py", "_facets"),
    # Reads policies.
    ("integrations/apim/policy_semantics.py", ""),
}


def _mentions(path: Path) -> set[str]:
    """The top-level functions of a module with the element's name in a string, "" for none."""

    found: set[str] = set()
    for statement in ast.parse(path.read_text(encoding="utf-8")).body:
        documented = {
            id(node.body[0].value)
            for node in ast.walk(statement)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and isinstance(node.body[0], ast.Expr)
        }
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and ELEMENT in node.value
            and id(node) not in documented
            for node in ast.walk(statement)
        ):
            found.add(getattr(statement, "name", ""))
    return found


def test_nothing_else_in_mosaic_writes_the_gateways_identity() -> None:
    root = Path(mosaic_api.__file__).parent
    found = {
        (path.relative_to(root).as_posix(), name)
        for path in root.rglob("*.py")
        for name in _mentions(path)
    }
    assert found == MENTIONS
