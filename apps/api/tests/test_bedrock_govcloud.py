"""AWS Bedrock behind an Azure Government gateway (ADR 0041).

The first kind of backend a Government gateway reached with a key. These register it, check its key
without reading it, publish and govern a GovCloud Claude model, and pool one, against the Key Vault
and API Management doubles reached through Azure Government's Resource Manager. Nothing here calls
Azure or AWS. ``test_government_providers.py`` covers the other providers outside Azure, and
``test_government_key_refusals.py`` holds everything that stays refused.
"""

import json
import re
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from apim_double import APIM_PRINCIPAL_ID, policy_expression_error
from conftest import build_endpoint_service
from key_vault_double import (
    KEY_VAULT_READER_ROLE_ID,
    KEY_VAULT_SECRETS_USER_ROLE_ID,
    SECRET_NAME,
    SECRET_URI,
    VAULT_ID,
    VAULT_NAME,
    FakeKeyStore,
    vault_role_assignment,
)
from mosaic_api import main
from mosaic_api.clouds import AzureResourceContext
from mosaic_api.config import Settings
from mosaic_api.domain import (
    AccessEvaluation,
    ApiShape,
    BedrockEndpointUrl,
    DeclaredDeploymentCreate,
    EntitlementCreate,
    EntitlementEnforcement,
    EntitlementResource,
    EntitlementSubject,
    ModelAccessSettings,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelProvider,
    PrincipalCreate,
    PublicationStatus,
    PublishRunStatus,
    RequestEnforcement,
    RuntimeAccessReason,
    deterministic_id,
    model_access_subscription_name,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.aoai.backend_key_access import KeyVaultLocator
from mosaic_api.integrations.aoai.client import SubscriptionScanner
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.integrations.bedrock_govcloud import (
    CALL_LIMITS_ONLY,
    GOVCLOUD_SONNET_5_5,
    SONNET_5,
    government_key_backends,
    leaves_government_notice,
    pool_keys_refused,
)
from mosaic_api.services.bedrock_keys import BedrockKeyService
from mosaic_api.services.directory import DirectoryService
from mosaic_api.services.entitlements import EntitlementService
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_access_policy import _anthropic
from test_bedrock_endpoints import BEDROCK_ID, _add_bedrock
from test_government_key_refusals import (
    CONNECTION,
    GOVERNMENT,
    KEYS_ONLY,
    _government_snapshot,
    use_government_arm,
)
from test_government_runtime import _government_arm
from test_key_endpoints import ACTOR, KEY, KeyWorld
from test_key_publishing import TOKENS, KeyHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import Estate, _member, _model
from test_pool_backend_keys import _api_policy, _fragment, _key_secret, _placements, _route
from test_pool_governed import GovernedEstate, _apply_failing

GOV_REGION = "us-gov-west-1"
GOV_MANTLE = f"https://bedrock-mantle.{GOV_REGION}.api.aws"
GOV_RUNTIME = f"https://bedrock-runtime.{GOV_REGION}.amazonaws.com"
US_MANTLE = "https://bedrock-mantle.us-east-1.api.aws"
GOV_SECRET_URI = f"https://{VAULT_NAME}.vault.usgovcloudapi.net/secrets/{SECRET_NAME}"
SONNET_55 = "anthropic.claude-sonnet-5-5"
# Published on its own, a model runs in the one region its contract names.
GOVCLOUD_NOTICE = (
    "Requests leave Azure Government. AWS processes prompts and responses in AWS GovCloud (US), in "
    "us-gov-west-1. Check that both authorizations cover your data."
)
COMMERCIAL_NOTICE = (
    "Requests leave Azure Government for a commercial AWS region (us-east-1), which is not AWS "
    "GovCloud. AWS processes prompts and responses there. Check that this is allowed for your data."
)
# An endpoint or a pool can serve cross-region model IDs, so only the region they enter is certain.
GOVCLOUD_ENTRY = (
    "Requests leave Azure Government for AWS GovCloud (US), entering it in us-gov-west-1. With a "
    "cross-region model ID, such as one that starts with us-gov., AWS may process prompts and "
    "responses in other regions too. Check that both authorizations cover your data."
)
COMMERCIAL_ENTRY = (
    "Requests leave Azure Government for a commercial AWS region (us-east-1), which is not AWS "
    "GovCloud. With a cross-region model ID, such as one that starts with us. or global., AWS may "
    "process prompts and responses in other regions too. Check that this is allowed for your data."
)
USER = "11111111-1111-1111-1111-111111111111"
CALLS = RequestEnforcement(
    counter_key_expression="@(context.Subscription.Id)", calls=20, renewal_period_seconds=60
)


def _claude(model: str = SONNET_55) -> DeclaredDeploymentCreate:
    return DeclaredDeploymentCreate(
        deployment_name=model,
        model_name=model.removeprefix("anthropic."),
        api_shape=ApiShape.ANTHROPIC_MESSAGES,
    )


def _request(**overrides: Any) -> dict[str, Any]:
    return {
        "endpoint": GOV_MANTLE,
        "provider": "awsBedrock",
        "name": "Bedrock GovCloud",
        "credential_secret_uri": GOV_SECRET_URI,
        "deployments": [_claude()],
        **GOVERNMENT,
        **overrides,
    }


async def _accept(_tenant: str, connection: str | None, _cloud: str) -> None:
    assert connection in {None, CONNECTION}


class GovernmentWorld(KeyWorld):
    """MOSAIC with a Government connection that can see the vault a Bedrock key is in.

    MOSAIC's own identity, locator and vault stay Commercial, and none of them may be used.
    """

    def __init__(self, *, connected: bool = True) -> None:
        super().__init__(known_vault=False, key_store=FakeKeyStore())
        self.vault.secrets[SECRET_NAME] = True
        self.contexts: list[AzureResourceContext] = []
        self.government_arm = _government_arm(self.vault.handler)
        self.service = build_endpoint_service(
            self.aoai,
            repository=self.endpoint_repository,
            gateway_repository=self.gateway_repository,
            secret_resolver=self.read_secret,
            key_probe=self.check_key,
            vault_locator=self.locator,
            vault_locator_factory=self.locate_through if connected else None,
            key_store=self.key_store,
            connection_validator=_accept,
        )

    def locate_through(self, context: AzureResourceContext) -> KeyVaultLocator:
        self.contexts.append(context)
        return KeyVaultLocator(
            self.government_arm, scanner=SubscriptionScanner(self.government_arm)
        )

    async def register(self, **overrides: object) -> ModelEndpoint:
        return await self.service.register(
            ACTOR, ModelEndpointCreate.model_validate(_request(**overrides))
        )

    async def add_government_gateway(self, **kwargs: Any) -> str:
        gateway = await self.add_gateway(**kwargs)
        self.gateway_repository.gateways[gateway.id] = gateway.model_copy(update=GOVERNMENT)
        return gateway.id

    def untouched(self) -> None:
        """No key was read, checked or stored, by anything."""

        assert self.secret_reads == []
        assert self.probes == []
        assert self.key_store is not None and self.key_store.calls == []


@pytest.fixture
def world() -> GovernmentWorld:
    return GovernmentWorld()


# -- registering one ------------------------------------------------------------------------------


class TestRegistration:
    async def test_registers_with_its_key_in_a_government_vault_and_never_reads_it(
        self, world: GovernmentWorld
    ) -> None:
        gateway_id = await world.add_government_gateway()
        world.grant()

        endpoint = await world.register()

        assert (endpoint.azure_cloud, endpoint.azure_connection_id) == ("government", CONNECTION)
        assert endpoint.provider == ModelProvider.AWS_BEDROCK
        assert endpoint.capabilities.location == GOV_REGION
        assert endpoint.key_stored_by_mosaic is False
        credential = world.endpoint_repository.credentials[endpoint.credential_reference_id or ""]
        assert str(credential.secret_uri) == GOV_SECRET_URI
        world.untouched()
        # Everything it knows, it asked Azure Government's Resource Manager through the connection.
        assert set(world.contexts) == {AzureResourceContext("government", CONNECTION)}
        assert endpoint.status == ModelEndpointStatus.PENDING
        assert endpoint.access.can_read is False
        assert endpoint.access.evaluation == AccessEvaluation.NOT_EVALUATED
        assert endpoint.access.message == (
            f"The secret is in Key Vault {VAULT_NAME}. MOSAIC doesn't read keys kept in Azure "
            "Government, or send keys to AWS, so an authorized gateway request is what tells "
            "whether AWS accepts it."
        )
        [runtime] = endpoint.runtime_access
        assert (runtime.gateway_id, runtime.can_invoke) == (gateway_id, True)
        assert endpoint.capabilities.notes[0] == GOVCLOUD_ENTRY
        assert any("never reads the key" in note for note in endpoint.capabilities.notes)

    async def test_a_commercial_region_registers_with_a_plain_warning(
        self, world: GovernmentWorld
    ) -> None:
        endpoint = await world.register(
            endpoint=US_MANTLE, deployments=[_claude(SONNET_5.model)], name="Bedrock US East"
        )
        assert endpoint.azure_cloud == "government"
        assert endpoint.capabilities.notes[0] == COMMERCIAL_ENTRY

    async def test_each_azure_cloud_registers_a_host_once(self, world: GovernmentWorld) -> None:
        government = await world.register()
        commercial = await world.register(
            azure_cloud="commercial", azure_connection_id=None, credential_secret_uri=SECRET_URI,
            name="Bedrock GovCloud, commercial",
        )

        host = GOV_MANTLE.removeprefix("https://")
        # The Commercial ID is what it always was, so nothing already registered moves.
        assert commercial.id == deterministic_id("endpoint", ACTOR.tenant_id, "bedrock", host)
        assert government.id != commercial.id
        assert government.credential_reference_id != commercial.credential_reference_id
        with pytest.raises(ConflictError, match="new version of that endpoint's Key Vault secret"):
            await world.register(name="Again")
        with pytest.raises(ConflictError, match="replace that endpoint's key"):
            await world.register(
                azure_cloud="commercial", azure_connection_id=None,
                credential_secret_uri=SECRET_URI, name="Again",
            )

    async def test_a_pasted_key_is_refused_before_it_goes_anywhere(
        self, world: GovernmentWorld
    ) -> None:
        with pytest.raises(ValidationError, match="own Key Vault is in commercial Azure") as error:
            await world.register(credential_secret_uri=None, api_key=KEY)
        assert KEY not in str(error.value)
        assert world.endpoint_repository.endpoints == {}
        world.untouched()

    @pytest.mark.parametrize(
        ("overrides", "suffix"),
        [
            pytest.param(
                {"credential_secret_uri": SECRET_URI}, ".vault.usgovcloudapi.net",
                id="commercial-vault",
            ),
            pytest.param(
                {"azure_cloud": "commercial", "azure_connection_id": None}, ".vault.azure.net",
                id="government-vault",
            ),
            pytest.param(
                {"credential_secret_uri": f"https://{VAULT_NAME}.vault.azure.cn/secrets/key"},
                ".vault.usgovcloudapi.net",
                id="china-vault",
            ),
        ],
    )
    async def test_the_key_has_to_be_in_the_gateways_cloud(
        self, world: GovernmentWorld, overrides: dict[str, Any], suffix: str
    ) -> None:
        with pytest.raises(ValidationError, match=re.escape(suffix)):
            await world.register(**overrides)
        assert world.endpoint_repository.endpoints == {}
        world.untouched()

    async def test_it_needs_an_azure_government_connection(self, world: GovernmentWorld) -> None:
        with pytest.raises(ValidationError, match="require an Azure management connection"):
            await world.register(azure_connection_id=None)

    @pytest.mark.parametrize("cloud", ["commercial", "government"])
    @pytest.mark.parametrize(
        "url",
        [
            "https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com",
            "https://bedrock-runtime-fips.us-gov-east-1.amazonaws.com",
            "https://bedrock-runtime-fips.us-east-1.amazonaws.com/anthropic",
            "https://bedrock-mantle-fips.us-gov-west-1.api.aws",
        ],
    )
    def test_a_fips_host_is_refused_with_the_reason(self, url: str, cloud: str) -> None:
        reason = "AWS documents the Anthropic Messages API only on .* whether a FIPS host serves it"
        with pytest.raises(ValueError, match=reason):
            BedrockEndpointUrl.parse(url)
        with pytest.raises(SchemaError, match=reason):
            ModelEndpointCreate.model_validate(_request(endpoint=url, azure_cloud=cloud))


# -- checking its key without reading it ----------------------------------------------------------


class TestKeyChecks:
    @pytest.mark.parametrize(
        ("change", "status", "evaluation", "message"),
        [
            pytest.param(
                {"secrets": {}}, ModelEndpointStatus.DEGRADED, AccessEvaluation.PROBE,
                f"has no secret named {SECRET_NAME}", id="missing",
            ),
            pytest.param(
                {"secrets": {SECRET_NAME: False}}, ModelEndpointStatus.DEGRADED,
                AccessEvaluation.PROBE, "is disabled", id="disabled",
            ),
            pytest.param(
                {"secrets_readable": False}, ModelEndpointStatus.PENDING,
                AccessEvaluation.NOT_EVALUATED, "This isn't a denial", id="unreadable",
            ),
            pytest.param(
                {"searchable": False}, ModelEndpointStatus.PENDING,
                AccessEvaluation.NOT_EVALUATED, "can't find Key Vault", id="vault-not-found",
            ),
        ],
    )
    async def test_says_what_it_found_and_never_calls_not_knowing_a_denial(
        self,
        world: GovernmentWorld,
        change: dict[str, Any],
        status: ModelEndpointStatus,
        evaluation: AccessEvaluation,
        message: str,
    ) -> None:
        for name, value in change.items():
            setattr(world.vault, name, value)
        endpoint = await world.register()
        assert (endpoint.status, endpoint.access.evaluation) == (status, evaluation)
        assert message in (endpoint.access.message or "")
        assert endpoint.access.can_read is False
        world.untouched()

    async def test_without_a_connection_to_look_through_it_says_it_couldnt_check(self) -> None:
        world = GovernmentWorld(connected=False)
        gateway_id = await world.add_government_gateway()
        endpoint = await world.register()
        assert "This isn't a denial" in (endpoint.access.message or "")
        # MOSAIC's own locator could answer about a Commercial vault of the same name. It's never
        # asked.
        assert world.vault.requests == []
        [runtime] = endpoint.runtime_access
        assert (runtime.gateway_id, runtime.can_invoke) == (gateway_id, False)
        assert runtime.reason == RuntimeAccessReason.ASSIGNMENTS_UNREADABLE

    async def test_a_gateway_that_cant_read_the_vault_gets_a_government_command(
        self, world: GovernmentWorld
    ) -> None:
        await world.add_government_gateway()
        world.vault.assignments.append(
            vault_role_assignment(KEY_VAULT_READER_ROLE_ID, VAULT_ID, APIM_PRINCIPAL_ID)
        )
        endpoint = await world.register()
        [runtime] = endpoint.runtime_access
        assert (runtime.can_invoke, runtime.reason) == (False, RuntimeAccessReason.MISSING_ROLE)
        assert runtime.remediation is not None
        assert runtime.remediation.role_definition_id == KEY_VAULT_SECRETS_USER_ROLE_ID
        assert runtime.remediation.command.startswith(
            "az cloud set --name AzureUSGovernment && az role assignment create"
        )

        world.grant()
        checked = await world.service.preflight(ACTOR, endpoint.id)
        assert [item.can_invoke for item in checked.runtime_access] == [True]
        world.untouched()

    async def test_each_clouds_endpoint_checks_only_its_own_gateways(
        self, world: GovernmentWorld
    ) -> None:
        commercial_gateway = await world.add_gateway(name="commercial")
        government_gateway = await world.add_government_gateway(name="government")
        government = await world.register()
        commercial = await world.register(
            azure_cloud="commercial", azure_connection_id=None, credential_secret_uri=SECRET_URI
        )
        assert [item.gateway_id for item in government.runtime_access] == [government_gateway]
        assert [item.gateway_id for item in commercial.runtime_access] == [commercial_gateway.id]
        [remediation] = [item.remediation for item in commercial.runtime_access]
        assert remediation is not None and "az cloud set" not in remediation.command

    async def test_its_key_is_rotated_in_the_vault_and_not_through_mosaic(
        self, world: GovernmentWorld
    ) -> None:
        endpoint = await world.register()
        with pytest.raises(ValidationError, match="Store the new key as a new version"):
            await world.service.update(
                ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr("fictional-new-key"))
            )
        with pytest.raises(ValidationError, match=re.escape(".vault.usgovcloudapi.net")):
            await world.service.update(
                ACTOR,
                endpoint.id,
                ModelEndpointUpdate.model_validate({"credential_secret_uri": SECRET_URI}),
            )
        world.vault.secrets["bedrock-key-2"] = True
        moved = GOV_SECRET_URI.replace(SECRET_NAME, "bedrock-key-2")
        updated = await world.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate.model_validate({"credential_secret_uri": moved})
        )
        credential = world.endpoint_repository.credentials[updated.credential_reference_id or ""]
        assert str(credential.secret_uri) == moved
        assert "The secret is in Key Vault" in (updated.access.message or "")
        world.untouched()


async def test_the_app_looks_for_a_government_vault_through_its_own_connection(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected_arm = Mock()
    routed = Mock(return_value=selected_arm)
    monkeypatch.setattr(main.AzureClientRegistry, "arm_for", routed)
    context = AzureResourceContext("government", CONNECTION)
    app = main.create_app(settings)
    async with app.router.lifespan_context(app):
        factory = app.state.model_endpoint_service._vault_locator_factory
        locator = factory(context)
        assert locator.client(VAULT_ID)._arm is selected_arm
        assert {call.args for call in routed.call_args_list} == {(context,)}


# -- publishing one -------------------------------------------------------------------------------


class GovernmentHarness(KeyHarness):
    """A managed Government gateway, and a Bedrock endpoint whose key is in a Government vault."""

    def __init__(self, sku_name: str = "Developer") -> None:
        super().__init__(governed=True, world=GovernmentWorld())
        self.apim.sku_name = sku_name

    async def setup(self, *, commercial: bool = False, **register: object) -> None:
        await super().setup(**register)
        if commercial:
            return
        gateways = self.world.gateway_repository.gateways
        gateways[self.gateway_id] = gateways[self.gateway_id].model_copy(update=GOVERNMENT)
        use_government_arm(self.service, self.apim)
        await self.world.service.preflight(ACTOR, self.endpoint_id)

    async def grant(self, model_api_id: str) -> str:
        """Grant a person the published model, with a call limit, the way Entitlements does."""

        directory = self.service._directory
        entitlements = self.service._entitlements
        assert directory is not None and entitlements is not None
        gateways = self.world.gateway_repository
        principal = await DirectoryService(
            directory, gateway_repository=gateways, entitlement_repository=entitlements
        ).create_principal(ACTOR, PrincipalCreate(object_id=USER, kind="user", label="Pat"))
        entitlement = await EntitlementService(
            entitlements,
            directory_repository=directory,
            gateway_repository=gateways,
            endpoint_repository=self.world.endpoint_repository,
        ).create_entitlement(
            ACTOR,
            EntitlementCreate(
                subject=EntitlementSubject(kind="user", id=principal.id),
                resource=EntitlementResource(kind="modelApi", id=model_api_id),
                enforcement=EntitlementEnforcement(requests=CALLS),
            ),
        )
        return entitlement.id


async def test_a_government_gateway_publishes_and_governs_a_govcloud_model() -> None:
    harness = GovernmentHarness()
    await harness.setup()

    [offered] = await harness.service.publishable_models(ACTOR, harness.gateway_id)
    assert offered.publishable, offered.unpublishable_reason
    # Azure Government has no v2 tier, so Claude gets call limits and never token limits.
    assert offered.token_limits_supported is False
    assert offered.token_limits_note

    publication_id = await harness.publish(SONNET_55)
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert publication.azure_cloud == "government"
    assert publication.governed_access == KEYS_ONLY
    assert publication.enforcement is None

    plan = await harness.service.plan(ACTOR, publication_id)
    assert GOVCLOUD_NOTICE in plan.warnings
    assert CALL_LIMITS_ONLY in plan.warnings
    assert COMMERCIAL_NOTICE not in plan.warnings
    assert any(GOVCLOUD_NOTICE in facet.details for facet in plan.facets)

    first = await harness.apply(publication_id)
    assert first.status == PublishRunStatus.SUCCEEDED, first.errors
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert publication.status == PublicationStatus.PUBLISHED

    assert publication.model_api_id is not None
    entitlement_id = await harness.grant(publication.model_api_id)
    second = await harness.apply(publication_id)
    assert second.status == PublishRunStatus.SUCCEEDED, second.errors

    written = harness.apim.written
    named_value = written[f"namedValues/{publication.backend_key_name}"]["properties"]
    assert named_value["keyVault"]["secretIdentifier"] == GOV_SECRET_URI
    assert "value" not in named_value
    assert written[f"backends/{publication.backend_name}"]["properties"]["url"] == GOV_MANTLE
    assert KEY not in json.dumps(harness.apim.http_calls)

    xml = harness.fragment(publication.fragment_name)
    fragment = ET.fromstring(xml)
    assert policy_expression_error(xml) is None
    keys = fragment.findall("set-header[@name='x-api-key']")
    assert keys[-1].findtext("value") == f"{{{{{publication.backend_key_name}}}}}"
    assert fragment.find("rewrite-uri").get("template") == "/anthropic/v1/messages"
    # The grant's own subscription is what identifies the caller, and its call limit is enforced.
    subscription = model_access_subscription_name(
        ACTOR.tenant_id, publication_id, entitlement_id
    )
    assert subscription in xml
    [limit] = fragment.iter("rate-limit-by-key")
    assert (limit.get("calls"), limit.get("renewal-period")) == ("20", "60")
    for absent in (
        "llm-token-limit", "llm-emit-token-metric", "authentication-managed-identity",
        "validate-azure-ad-token",
    ):
        assert not list(fragment.iter(absent)), absent
    policy = ET.fromstring(
        written[f"apis/{publication.api_name}/policies/policy"]["properties"]["value"]
    )
    assert policy.find("backend/forward-request").attrib == {
        "buffer-response": "false", "follow-redirects": "false",
    }
    harness.world.untouched()  # type: ignore[attr-defined]


async def test_a_token_limit_is_refused_because_the_gateway_cant_apply_one() -> None:
    harness = GovernmentHarness()
    await harness.setup()
    with pytest.raises(ValidationError, match=r"(?i)token"):
        await harness.publish(SONNET_55, enforcement=TOKENS)


async def test_a_commercial_region_can_be_published_and_the_review_says_so() -> None:
    harness = GovernmentHarness()
    await harness.setup(endpoint=US_MANTLE, deployments=[_claude(SONNET_5.model)])

    publication_id = await harness.publish(SONNET_5.model)
    plan = await harness.service.plan(ACTOR, publication_id)
    assert COMMERCIAL_NOTICE in plan.warnings
    assert GOVCLOUD_NOTICE not in plan.warnings
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize(
    ("endpoint", "model"),
    [
        pytest.param(GOV_MANTLE, "anthropic.claude-opus-5", id="another-model"),
        pytest.param(GOV_MANTLE, SONNET_5.model, id="the-commercial-model"),
        pytest.param(US_MANTLE, SONNET_55, id="the-govcloud-model-elsewhere"),
        pytest.param(GOV_RUNTIME, SONNET_55, id="bedrock-runtime"),
        pytest.param(
            "https://bedrock-mantle.us-gov-east-1.api.aws", SONNET_55, id="us-gov-east-1"
        ),
    ],
)
async def test_other_models_and_hosts_are_only_pooled(endpoint: str, model: str) -> None:
    harness = GovernmentHarness()
    await harness.setup(endpoint=endpoint, deployments=[_claude(model)])
    [offered] = await harness.service.publishable_models(ACTOR, harness.gateway_id)
    assert not offered.publishable
    assert f"{SONNET_55} on {GOV_MANTLE}" in (offered.unpublishable_reason or "")
    assert "through a model pool" in (offered.unpublishable_reason or "")
    with pytest.raises(ValidationError, match="On an Azure Government gateway"):
        await harness.publish(model)


async def test_a_consumption_gateway_cant_publish_one() -> None:
    harness = GovernmentHarness("Consumption")
    await harness.setup()
    with pytest.raises(ValidationError, match="Developer, Basic, Standard or Premium"):
        await harness.publish(SONNET_55)


async def test_a_commercial_gateway_still_publishes_only_its_own_contract() -> None:
    harness = GovernmentHarness("StandardV2")
    await harness.setup(
        commercial=True, azure_cloud="commercial", azure_connection_id=None,
        credential_secret_uri=SECRET_URI,
    )
    with pytest.raises(ValidationError, match=r"currently supports only .*sonnet-5 on"):
        await harness.publish(
            SONNET_55, enforcement=TOKENS, governed_access=ModelAccessSettings(keys_enabled=True)
        )


async def test_a_key_that_moves_to_another_cloud_cant_be_planned() -> None:
    # The update refuses it. Written straight to the record, the plan refuses it too.
    harness = GovernmentHarness()
    await harness.setup()
    publication_id = await harness.publish(SONNET_55)
    records = harness.world.endpoint_repository
    reference = records.endpoints[harness.endpoint_id].credential_reference_id or ""
    records.credentials[reference] = records.credentials[reference].model_copy(
        update={"secret_uri": SECRET_URI}
    )
    with pytest.raises(ValidationError, match="is in another Azure cloud"):
        await harness.service.plan(ACTOR, publication_id)


# -- the policy -----------------------------------------------------------------------------------


@pytest.mark.parametrize("contract", [SONNET_5, GOVCLOUD_SONNET_5_5], ids=lambda item: item.model)
def test_the_request_guard_takes_the_thinking_types_the_model_takes(contract: Any) -> None:
    publication = _anthropic(
        azure_cloud="government", provider=ModelProvider.AWS_BEDROCK,
        deployment_name=contract.model, backend_key_name="fictional-key",
    )
    policy = render_governed_policy(publication, _government_snapshot(publication))
    assert policy_expression_error(policy.fragment_xml) is None
    guard = next(
        node.attrib["condition"]
        for node in ET.fromstring(policy.fragment_xml).iter("when")
        if 'var thinking = body["thinking"]' in node.attrib.get("condition", "")
    )
    allowed = set(re.findall(r'\(string\)thinking\["type"\] != "([a-z_]+)"', guard))
    assert allowed == set(contract.thinking)
    assert "(decimal)maximum > 128000" in guard
    assert f"{'/'.join(contract.thinking)} thinking" in policy.fragment_xml


def test_sonnet_5_5_doesnt_take_disabled_thinking() -> None:
    # AWS's model card: use between_tools instead. Sending "disabled" would fail at AWS.
    assert GOVCLOUD_SONNET_5_5.thinking == ("adaptive", "between_tools")
    assert (GOVCLOUD_SONNET_5_5.model, GOVCLOUD_SONNET_5_5.origin) == (SONNET_55, GOV_MANTLE)


def test_an_unknown_model_never_gets_a_standalone_policy() -> None:
    publication = _anthropic(
        azure_cloud="government", provider=ModelProvider.AWS_BEDROCK,
        deployment_name="anthropic.claude-opus-5", backend_key_name="fictional-key",
    )
    with pytest.raises(ValidationError, match="no standalone Bedrock contract"):
        render_governed_policy(publication, _government_snapshot(publication))


def test_the_notice_never_calls_an_unknown_region_govcloud() -> None:
    assert "is not AWS GovCloud" in leaves_government_notice(None)
    assert "commercial AWS region." not in leaves_government_notice("us-gov-east-1")
    assert "in us-gov-east-1" in leaves_government_notice("us-gov-east-1")


def test_a_government_pool_policy_may_send_a_key_only_to_claude_outside_azure() -> None:
    # The services refuse these members first. This is what's left if one ever gets past them.
    allowed = government_key_backends(
        [
            ("gov", GOV_RUNTIME),
            ("mantle", f"{GOV_MANTLE}/anthropic"),
            ("azure", "https://fabrikam.openai.azure.us"),
            ("foundry", "https://fabrikam.services.ai.azure.com"),
            ("fips", "https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com"),
            ("lookalike", "https://bedrock-runtime.us-gov-west-1.amazonaws.com.example.com"),
            ("anthropic", "https://api.anthropic.com/v1"),
            ("anthropic-lookalike", "https://api.anthropic.com.example.com/v1"),
            ("elsewhere", "https://models.example.com/v1"),
        ]
    )
    assert allowed == {"gov", "mantle", "anthropic"}
    assert not pool_keys_refused(ApiShape.ANTHROPIC_MESSAGES, ["gov", "mantle"], allowed)
    assert pool_keys_refused(ApiShape.ANTHROPIC_MESSAGES, ["gov", "azure"], allowed)
    assert pool_keys_refused(ApiShape.AZURE_OPENAI, ["gov"], allowed)


# -- pooling one ----------------------------------------------------------------------------------


@pytest.fixture
async def estate() -> GovernedEstate:
    """A Government gateway with two Bedrock endpoints, one in GovCloud and one that isn't."""

    built = GovernedEstate()
    await built.setup()
    await _add_bedrock(built, "bedrock-gov", url=GOV_RUNTIME, location=GOV_REGION)
    await _add_bedrock(built)
    for name in ("bedrock-gov", "bedrock-east"):
        await built.update_endpoint(name, **GOVERNMENT)
        await _key_secret(built, name, GOV_SECRET_URI)
    await built.update_gateway(**GOVERNMENT)
    use_government_arm(built.service, built.apim)
    return built


class TestPools:
    async def test_a_government_pool_serves_bedrock_with_its_key(self, estate: Estate) -> None:
        candidates = await estate.service.candidates(POOL_ACTOR, estate.gateway_id)
        offered = [item for group in candidates.models for item in group.deployments]
        assert {item.endpoint_name for item in offered} == {"bedrock-gov", "bedrock-east"}
        assert all(item.eligible for item in offered), [item.reason for item in offered]

        pool = await estate.create(
            "Claude",
            _model(
                _member("bedrock-gov", BEDROCK_ID),
                _member("bedrock-east", BEDROCK_ID),
                public_name="claude-opus-4-5",
            ),
        )
        plan = await estate.service.plan(POOL_ACTOR, pool.id)
        label = f"{BEDROCK_ID} on bedrock"
        assert f"{label}-gov: {GOVCLOUD_ENTRY}" in plan.warnings
        assert f"{label}-east: {COMMERCIAL_ENTRY}" in plan.warnings
        run = await estate.apply(pool.id, plan)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors

        [model] = pool.models
        gov, east = model.members
        for member, url in (
            (gov, GOV_RUNTIME), (east, "https://bedrock-runtime.us-east-1.amazonaws.com"),
        ):
            assert estate.apim.written[f"backends/{member.backend_name}"]["properties"][
                "url"
            ] == url
            key = estate.apim.written[f"namedValues/{backend_key_name(member.backend_name)}"]
            assert key["properties"]["keyVault"]["secretIdentifier"] == GOV_SECRET_URI
        placements = _placements(_route(_api_policy(estate, pool), model.id))
        assert [backend for _, backend, _ in placements] == [gov.backend_name, east.backend_name]
        fragment = _fragment(estate, pool)
        assert policy_expression_error(fragment) is None
        assert "authentication-managed-identity" not in fragment
        assert "llm-token-limit" not in fragment

    async def test_a_failed_apply_puts_back_a_policy_that_sends_the_key(
        self, estate: GovernedEstate
    ) -> None:
        pool = await estate.create(
            "Claude", _model(_member("bedrock-gov", BEDROCK_ID), public_name="claude-opus-4-5")
        )
        await estate.grant(pool, await estate.principal("Ada"))
        run = await estate.apply(pool.id, await estate.service.plan(POOL_ACTOR, pool.id))
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        estate.apim.fail_write(f"products/{pool.product_name}")

        failed = await _apply_failing(estate, pool, PublishRunStatus.ROLLED_BACK)

        assert not any(error.startswith("Putting back") for error in failed.errors), failed.errors
        member = pool.models[0].members[0]
        assert _placements(_route(_api_policy(estate, pool), pool.models[0].id)) == [
            (None, member.backend_name, [
                ("x-api-key", "override", f"{{{{{backend_key_name(member.backend_name)}}}}}")
            ])
        ]

    async def test_a_member_that_went_back_still_gets_its_renewed_key(
        self, estate: GovernedEstate
    ) -> None:
        both = _model(
            _member("bedrock-gov", BEDROCK_ID), _member("bedrock-east", BEDROCK_ID),
            public_name="claude-opus-4-5",
        )
        pool = await estate.create("Claude", both)
        await estate.grant(pool, await estate.principal("Ada"))
        await estate.publish(pool.id)
        removed = pool.models[0].members[1]
        # The saved pool no longer has it, and the apply that would have removed it fails.
        only = _model(_member("bedrock-gov", BEDROCK_ID), public_name="claude-opus-4-5")
        await estate.update(pool.id, models=[only])
        estate.apim.fail_write(f"products/{pool.product_name}")
        await _apply_failing(estate, pool, PublishRunStatus.ROLLED_BACK)

        keys = cast(Any, SimpleNamespace(_gateways=estate.gateway_repository))
        bindings = await BedrockKeyService._bindings(keys, pool.tenant_id)

        name = backend_key_name(removed.backend_name)
        assert (pool.gateway_id, name) in bindings.by_endpoint[removed.model_endpoint_id]

    async def test_claude_reached_with_managed_identity_is_refused_with_the_reason(
        self, estate: GovernedEstate
    ) -> None:
        await estate.update_endpoint("foundry-east", **GOVERNMENT)
        pool = await estate.create(
            "Claude",
            _model(
                _member("bedrock-gov", BEDROCK_ID),
                _member("foundry-east", "claude-opus-4-5"),
                public_name="claude-opus-4-5",
            ),
        )
        with pytest.raises(ValidationError, match="isn't verified in Azure Government"):
            await estate.service.plan(POOL_ACTOR, pool.id)

    async def test_its_key_has_to_be_in_a_government_vault(self, estate: Estate) -> None:
        pool = await estate.create(
            "Claude", _model(_member("bedrock-gov", BEDROCK_ID), public_name="claude-opus-4-5")
        )
        await _key_secret(estate, "bedrock-gov", SECRET_URI)
        detail = await estate.service.detail(POOL_ACTOR, pool.id)
        assert any("is in another Azure cloud" in problem for problem in detail.problems)
        with pytest.raises(ConflictError, match="can't be published until its problems"):
            await estate.service.plan(POOL_ACTOR, pool.id)

    async def test_a_commercial_pool_isnt_told_it_leaves_azure_government(self) -> None:
        built = Estate()
        await built.setup()
        await _add_bedrock(built, "bedrock-gov", url=GOV_RUNTIME, location=GOV_REGION)
        pool = await built.create(
            "Claude", _model(_member("bedrock-gov", BEDROCK_ID), public_name="claude-opus-4-5")
        )
        plan = await built.service.plan(POOL_ACTOR, pool.id)
        assert not any("Azure Government" in warning for warning in plan.warnings)
