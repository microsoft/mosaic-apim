"""Signing in to the Anthropic API without a key: registering it, its policy and its limits.

Confirming the runtime proof here only opens the path behind the gate. No Anthropic organization,
token or gateway is involved, and nothing is sent to Anthropic.
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

import pytest
from apim_double import APIM_PRINCIPAL_ID
from json_net import Steps, run_expressions
from key_vault_double import SECRET_URI
from mosaic_api.domain import (
    AnthropicSettings,
    AnthropicSignIn,
    ApiShape,
    EndpointAuthMode,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelListSettings,
    ModelProvider,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN, requires_us_processing
from mosaic_api.integrations.anthropic_federation import (
    GOVERNMENT_NOTICE,
    KEYLESS_ENDPOINT_NOTES,
    RULE_NOT_CHECKED_NOTICE,
    SETTINGS_COMPLETE_MESSAGE,
    TOKEN_URL,
    anthropic_token_exchange,
)
from mosaic_api.integrations.entra_audiences import FEDERATION_AUDIENCE_REFUSED
from mosaic_api.integrations.generative_protocols import publication_blockers, runtime_proofs
from mosaic_api.integrations.policy import PublicationPolicy, render_publication_policy
from mosaic_api.integrations.token_exchange import NO_CACHE_MESSAGE, append_token_exchange
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_anthropic_api import SONNET, SONNET_DECL
from test_anthropic_pools import ANTHROPIC_ID, DIRECT, FOUNDRY, OPUS, _add_anthropic, _pool
from test_external_chat_publishing import _publication, _snapshot
from test_key_endpoints import ACTOR, KEY, KeyWorld
from test_key_publishing import KeyHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import TENANT, Estate, _candidate, _endpoint_id, _group
from test_provider_model_lists import ListWorld

ORGANIZATION = "00000000-1111-2222-3333-444444444444"
AUDIENCE = "api://00000000-1111-2222-3333-555555555555"
OTHER_IDENTITY = "99999999-8888-7777-6666-555555555555"
NOT_PROVEN = "Not proven on a real gateway: keyless sign-in to Anthropic."
# Of the sign-in below, on ``development`` at 8f6b7ae5.
POLICY_SHA256 = "e6581c2b7a41ae200d179e5dc1c24619458d4b20f27e4bc59e4b3830c910deb8"
SIGN_IN = AnthropicSignIn(
    organization_id=ORGANIZATION, rule_id="fdrl_01Fictional", entra_audience=AUDIENCE
)


def _federation(*gateways: tuple[str, str], **overrides: object) -> dict[str, object]:
    return {
        "organizationId": ORGANIZATION,
        "ruleId": "fdrl_01Fictional",
        "entraAudience": AUDIENCE,
        "gateways": [{"gatewayId": item, "objectId": identity} for item, identity in gateways],
        **overrides,
    }


def _create(
    federation: dict[str, object] | None = None, **overrides: object
) -> ModelEndpointCreate:
    return ModelEndpointCreate.model_validate(
        {
            "provider": "anthropic",
            "name": "Claude without a key",
            "deployments": [SONNET_DECL],
            "anthropic": {"federation": federation if federation is not None else _federation()},
            **overrides,
        }
    )


@pytest.fixture
def confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record="offline-test") for p in generative_protocols.RUNTIME_PROOFS),
    )


@pytest.fixture
def world() -> KeyWorld:
    return KeyWorld()


async def _harness(
    *,
    ticked: str | None = APIM_PRINCIPAL_ID,
    governed: bool = False,
    sku: str | None = None,
    world: KeyWorld | None = None,
) -> KeyHarness:
    """A gateway, and a keyless endpoint that lists it with the object ID in ``ticked``."""

    harness = KeyHarness(governed=governed, world=world)
    if sku is not None:
        harness.apim.sku_name = sku
    await harness.setup()
    # Reading the harness's own keyed endpoint isn't what these tests count.
    harness.world.secret_reads.clear()
    harness.world.probes.clear()
    seen = [(harness.gateway_id, APIM_PRINCIPAL_ID)] if ticked is not None else []
    saved = await harness.world.service.register(ACTOR, _create(_federation(*seen)))
    if ticked not in {None, APIM_PRINCIPAL_ID}:
        # As if the gateway's identity was replaced after it was ticked.
        settings = AnthropicSettings.model_validate(
            {"federation": _federation((harness.gateway_id, str(ticked)))}
        )
        await _overwrite(harness.world, saved.id, anthropic=settings)
    harness.endpoint_id = saved.id
    return harness


async def _overwrite(world: KeyWorld, endpoint_id: str, **changes: object) -> ModelEndpoint:
    repository = world.endpoint_repository
    saved = await repository.get_endpoint(ACTOR.tenant_id, endpoint_id)
    assert saved is not None
    changed = saved.model_copy(update=changes)
    repository.endpoints[endpoint_id] = changed
    return changed


def _capabilities(harness: KeyHarness, **changes: object) -> None:
    """What MOSAIC has saved about the gateway, whatever the gateway says now."""

    gateways = harness.world.gateway_repository.gateways
    gateway = gateways[harness.gateway_id]
    gateways[harness.gateway_id] = gateway.model_copy(
        update={"capabilities": gateway.capabilities.model_copy(update=changes)}
    )


async def _cover(harness: KeyHarness, *object_ids: str) -> None:
    ticked = [{"gatewayId": harness.gateway_id, "objectId": item} for item in object_ids]
    await harness.world.service.update(
        ACTOR,
        harness.endpoint_id,
        ModelEndpointUpdate.model_validate({"anthropic": {"gateways": ticked}}),
    )


# -- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"organizationId": "contoso"},
        {"organizationId": f"{ORGANIZATION}\n"},
        {"ruleId": "rule_01"},
        {"ruleId": "fdrl_"},
        {"ruleId": 'fdrl_x", "y'},
        {"workspaceId": "default"},
        {"workspaceId": "wrkspc_@(context)"},
        {"entraAudience": "https://management.azure.com"},
        {"entraAudience": 'api://x" />'},
        {"gateways": [{"gatewayId": "gateway", "objectId": "not-an-object-id"}]},
        {"gateways": [{"gatewayId": "gateway", "objectId": ORGANIZATION}] * 2},
        {"apiKey": KEY},
    ],
)
def test_every_setting_is_checked_before_it_is_saved(change: dict[str, object]) -> None:
    with pytest.raises(SchemaError):
        _create(_federation(**change))


def test_an_endpoint_has_a_key_or_the_sign_in_settings_and_never_both_or_neither() -> None:
    assert _create(_federation(workspaceId="wrkspc_01Fictional")).anthropic is not None
    for key in ({"api_key": KEY}, {"credential_secret_uri": SECRET_URI}):
        with pytest.raises(SchemaError, match="not both"):
            _create(**key)
    with pytest.raises(SchemaError, match="sign in without a key"):
        ModelEndpointCreate.model_validate({"provider": "anthropic"})
    with pytest.raises(SchemaError, match=FEDERATION_AUDIENCE_REFUSED[:40]):
        _create(_federation(entraAudience="api://AzureADTokenExchange"))
    with pytest.raises(SchemaError, match="require provider anthropic"):
        ModelEndpointCreate.model_validate(
            {
                "endpoint": "https://models.example.com",
                "credential_secret_uri": SECRET_URI,
                "anthropic": {"federation": _federation()},
            }
        )


async def test_registering_stores_no_key_and_calls_nobody(world: KeyWorld) -> None:
    gateway = await world.add_gateway()
    saved = await world.service.register(
        ACTOR, _create(_federation((gateway.id, APIM_PRINCIPAL_ID)))
    )

    assert saved.auth_mode == EndpointAuthMode.MANAGED_IDENTITY
    assert saved.credential_reference_id is None and saved.key_stored_by_mosaic is False
    assert str(saved.endpoint).rstrip("/") == ANTHROPIC_ORIGIN
    assert [item.deployment_name for item in saved.declared_deployments] == [SONNET]
    assert saved.is_keyless_anthropic() and saved.sign_in() == "workloadIdentityFederation"
    assert saved.status == ModelEndpointStatus.PENDING
    assert saved.access.message == NOT_PROVEN
    assert saved.access.unproven_checks == ["Keyless sign-in to Anthropic"]
    # Even when an administrator asks for a check, there's no key to send.
    checked = await world.service.preflight(ACTOR, saved.id, check_provider_key=True)
    assert checked.access.message == NOT_PROVEN
    assert world.secret_reads == [] and world.probes == []
    assert world.endpoint_repository.credentials == {}


async def test_a_check_says_only_that_the_settings_are_complete(
    world: KeyWorld, confirmed: None
) -> None:
    saved = await world.service.register(ACTOR, _create())
    checked = await world.service.preflight(ACTOR, saved.id, check_provider_key=True)
    for endpoint in (saved, checked):
        assert endpoint.access.message == SETTINGS_COMPLETE_MESSAGE
        assert endpoint.access.can_read is False
        assert endpoint.capabilities.notes == list(KEYLESS_ENDPOINT_NOTES)
    assert world.secret_reads == [] and world.probes == []


async def test_without_a_key_theres_no_model_list_to_read() -> None:
    """Even on a record that says reading is on, which only a hand edit can leave behind."""

    lists = ListWorld()
    saved = await lists.keys.service.register(ACTOR, _create())
    with pytest.raises(ValidationError, match="has a model list MOSAIC can read"):
        await lists.turn(saved, on=True)
    edited = await _overwrite(
        lists.keys,
        saved.id,
        model_list=ModelListSettings(
            enabled=True, changed_by=ACTOR.object_id, changed_at=saved.created_at
        ),
    )
    assert edited.reads_model_list() and lists.lifecycle.path(edited) is None
    with pytest.raises(ValidationError, match="can't read this endpoint's model catalog"):
        await lists.read(edited)
    assert lists.provider.requests == [] and lists.keys.secret_reads == []


async def test_a_gateway_is_ticked_only_with_the_identity_mosaic_has_read(
    world: KeyWorld,
) -> None:
    known = await world.add_gateway()
    unread = await world.add_gateway(principal_id=None, observed=False, name="unread")

    async def register(gateway_id: str, identity: str, **overrides: object) -> ModelEndpoint:
        return await world.service.register(
            ACTOR, _create(_federation((gateway_id, identity)), **overrides)
        )

    with pytest.raises(ConflictError, match=f"now {APIM_PRINCIPAL_ID}"):
        await register(known.id, OTHER_IDENTITY)
    with pytest.raises(ValidationError, match="hasn't read unread's identity"):
        await register(unread.id, OTHER_IDENTITY)
    with pytest.raises(NotFoundError):
        await register("gateway-that-never-was", OTHER_IDENTITY)
    with pytest.raises(ValidationError, match="another Azure cloud"):
        await register(known.id, APIM_PRINCIPAL_ID, azure_cloud="government")
    assert await world.endpoint_repository.list_endpoints(ACTOR.tenant_id) == []
    # An object ID is the same one in either case.
    assert (await register(known.id, APIM_PRINCIPAL_ID.upper())).id


async def test_an_azure_government_endpoint_needs_no_azure_connection(world: KeyWorld) -> None:
    """Nothing of it is in Azure, so there's nothing a connection would read."""

    saved = await world.service.register(ACTOR, _create(azure_cloud="government"))
    assert saved.azure_cloud == "government" and saved.azure_connection_id is None
    # Nor does it have a key, so nothing it says about itself is about one.
    checked = await world.service.preflight(ACTOR, saved.id)
    for endpoint in (saved, checked):
        assert endpoint.capabilities.notes and NOT_PROVEN in endpoint.capabilities.notes
        assert not any("Key Vault" in note for note in endpoint.capabilities.notes)
    with pytest.raises(ValidationError):
        await world.service.register(
            ACTOR,
            ModelEndpointCreate.model_validate(
                {"provider": "anthropic", "azure_cloud": "government", "api_key": KEY}
            ),
        )


async def test_only_the_covered_gateways_and_us_processing_can_change_later(
    world: KeyWorld,
) -> None:
    gateway = await world.add_gateway()
    saved = await world.service.register(ACTOR, _create())

    async def update(**anthropic: object) -> ModelEndpoint:
        return await world.service.update(
            ACTOR, saved.id, ModelEndpointUpdate.model_validate({"anthropic": anthropic})
        )

    def settings(endpoint: ModelEndpoint) -> tuple[bool, list[str], str]:
        found = endpoint.anthropic
        assert found is not None and found.federation is not None
        return (
            found.us_processing_only,
            [item.gateway_id for item in found.federation.gateways],
            found.federation.rule_id,
        )

    rule = "fdrl_01Fictional"
    assert settings(await update(usProcessingOnly=True)) == (True, [], rule)
    ticked = [{"gatewayId": gateway.id, "objectId": APIM_PRINCIPAL_ID}]
    # Only a change that says so turns US-only processing off.
    for unsaid in ({}, {"gateways": None}, {"usProcessingOnly": None}):
        assert settings(await update(**unsaid)) == (True, [], rule)
    assert settings(await update(gateways=ticked)) == (True, [gateway.id], rule)
    assert settings(await update(usProcessingOnly=False)) == (False, [gateway.id], rule)
    with pytest.raises(ConflictError, match="identity has changed"):
        await update(gateways=[{"gatewayId": gateway.id, "objectId": OTHER_IDENTITY}])
    assert settings(await update(gateways=[])) == (False, [], rule)
    with pytest.raises(SchemaError):
        await update(federation=_federation())
    cleared = await world.service.update(
        ACTOR, saved.id, ModelEndpointUpdate.model_validate({"anthropic": None})
    )
    assert settings(cleared) == (False, [], rule)
    for key in ({"credential_secret_uri": SECRET_URI}, {"api_key": SecretStr(KEY)}):
        with pytest.raises(ValidationError):
            await world.service.update(ACTOR, saved.id, ModelEndpointUpdate.model_validate(key))


async def test_us_processing_stays_on_an_endpoint_with_a_key_unless_a_change_says_so(
    world: KeyWorld,
) -> None:
    saved = await world.register(
        endpoint=ANTHROPIC_ORIGIN,
        deployments=[SONNET_DECL],
        anthropic=AnthropicSettings(us_processing_only=True),
    )

    async def update(change: dict[str, object] | None) -> bool:
        endpoint = await world.service.update(
            ACTOR, saved.id, ModelEndpointUpdate.model_validate({"anthropic": change})
        )
        return requires_us_processing(endpoint)

    assert await update({}) is True
    assert await update({"gateways": None}) is True
    assert await update({"usProcessingOnly": False}) is False


async def test_an_endpoint_with_a_key_has_no_rule_to_cover_a_gateway(world: KeyWorld) -> None:
    gateway = await world.add_gateway()
    saved = await world.register(endpoint=ANTHROPIC_ORIGIN, deployments=[SONNET_DECL])
    assert saved.is_keyless_anthropic() is False and saved.sign_in() is None
    ticked = [{"gatewayId": gateway.id, "objectId": APIM_PRINCIPAL_ID}]
    with pytest.raises(ValidationError, match="signs in to Anthropic with a key"):
        await world.service.update(
            ACTOR,
            saved.id,
            ModelEndpointUpdate.model_validate({"anthropic": {"gateways": ticked}}),
        )


# -- the policy -----------------------------------------------------------------------------------


def _keyless_publication(**overrides: object):  # type: ignore[no-untyped-def]
    return _publication(
        **{
            "deployment_name": SONNET,
            "provider": ModelProvider.ANTHROPIC,
            "api_shape": ApiShape.ANTHROPIC_MESSAGES,
            "backend_key_name": None,
            "anthropic_sign_in": SIGN_IN,
            **overrides,
        }
    )


def _render(kind: str, **overrides: object) -> PublicationPolicy:
    publication = _keyless_publication(**overrides)
    if kind == "governed":
        return render_governed_policy(publication, _snapshot())
    return render_publication_policy(publication)


@pytest.mark.parametrize("kind", ["plain", "governed"])
def test_the_gateway_signs_in_after_every_check_and_sends_only_anthropics_token(
    kind: str,
) -> None:
    policy = _render(kind)
    fragment, api = ET.fromstring(policy.fragment_xml), ET.fromstring(policy.api_policy_xml)

    inbound = api.find("inbound")
    assert inbound is not None
    assert [element.tag for element in inbound] == [
        "base",
        "include-fragment",
        "cache-lookup-value",
        "choose",
        "set-header",
    ]
    # Every credential a caller could bring is gone before the gateway signs in.
    deleted = {
        str(element.get("name")).casefold()
        for element in fragment.iter("set-header")
        if element.get("exists-action") == "delete"
    }
    assert {
        "authorization",
        "x-api-key",
        "api-key",
        "ocp-apim-subscription-key",
        "anthropic-workspace-id",
    } <= deleted
    # A key would come from a named value, and the only ones here are lists of who is blocked.
    named = set(re.findall(r"\{\{([^}]+)\}\}", policy.fragment_xml + policy.api_policy_xml))
    assert all(name.startswith("mosaic-blocked-") for name in named)
    # The gateway's Azure token is asked for once, for the customer's own audience, and only ever
    # written to a variable.
    assert fragment.find(".//authentication-managed-identity") is None
    [identity] = api.iter("authentication-managed-identity")
    assert identity.get("resource") == AUDIENCE
    assert identity.get("output-token-variable-name") == "mosaic-exchange-subject"
    # That variable is read in two places: to see whether there is a token, and to send it to the
    # one address that trades it.
    [call] = api.iter("send-request")
    assert call.findtext("set-url") == TOKEN_URL == "https://api.anthropic.com/v1/oauth/token"
    readers = [
        element for element in api.iter()
        if "mosaic-exchange-subject" in (element.text or "") + str(element.get("condition"))
    ]
    assert [element.tag for element in readers] == ["when", "set-body"]
    assert "mosaic-exchange-token" in (inbound[-1].findtext("value") or "")

    assert policy.unrecognized_elements == []
    summaries = " ".join(facet.summary for facet in policy.facets)
    assert summaries.count("Signs in to Anthropic with the gateway's own identity") == 1
    assert summaries.count("which sign-in step failed") == 1


@pytest.mark.parametrize("kind", ["plain", "governed"])
def test_only_the_sign_in_differs_from_a_model_reached_with_a_key(kind: str) -> None:
    keyless = _render(kind, us_processing_only=True)
    keyed = _render(
        kind, us_processing_only=True, anthropic_sign_in=None, backend_key_name="fictional-key"
    )
    assert "inference_geo" in keyless.fragment_xml
    key, fragment = ET.fromstring(keyed.fragment_xml), ET.fromstring(keyless.fragment_xml)
    [header] = [
        element for element in key.findall("set-header[@name='x-api-key']")
        if element.get("exists-action") == "override"
    ]
    key.remove(header)
    assert [ET.tostring(item).strip() for item in fragment] == [
        ET.tostring(item).strip() for item in key
    ]


def test_the_request_to_anthropic_holds_the_ids_and_the_entra_token(tmp_path: Path) -> None:
    exchanges = [
        anthropic_token_exchange(sign_in)
        for sign_in in (SIGN_IN, SIGN_IN.model_copy(update={"workspace_id": "wrkspc_01"}))
    ]
    sent = run_expressions(
        tmp_path,
        [
            Steps(
                "{}",
                [("body", exchange.steps[0].body)],
                given={"mosaic-exchange-subject": 'entra."token"'},
            )
            for exchange in exchanges
        ],
    )
    expected = {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "federation_rule_id": "fdrl_01Fictional",
        "organization_id": ORGANIZATION,
        "assertion": 'entra."token"',
    }
    assert [json.loads(body) for [body] in sent] == [
        expected, {**expected, "workspace_id": "wrkspc_01"},
    ]
    assert [exchange.lifetime_field for exchange in exchanges] == ["expires_in"] * 2


@pytest.mark.parametrize("kind", ["plain", "governed"])
def test_a_failed_sign_in_ends_the_call_and_repeats_nothing_anthropic_said(kind: str) -> None:
    api = ET.fromstring(_render(kind).api_policy_xml)
    stops = api.findall("inbound/choose/when/choose/when")
    assert [stop.findtext("trace/message") for stop in stops] == [
        "mosaic-exchange v=1 p=anthropic step=0", "mosaic-exchange v=1 p=anthropic step=1",
    ]
    for stop in stops:
        status = stop.find("return-response/set-status")
        assert status is not None and status.get("code") == "502"
        body = stop.findtext("return-response/set-body") or ""
        assert "@" not in body
        answer = json.loads(body)
        # The shape Anthropic's own clients read an error from.
        assert answer["type"] == "error" and "couldn't sign in" in answer["error"]["message"]


def test_the_sign_in_is_byte_for_byte_what_it_was_before_openai_had_one() -> None:
    inbound = ET.Element("inbound")
    ET.SubElement(inbound, "base")
    ET.SubElement(inbound, "include-fragment", {"fragment-id": "fictional"})
    append_token_exchange(inbound, anthropic_token_exchange(SIGN_IN))
    rendered = ET.tostring(inbound, encoding="unicode")
    assert hashlib.sha256(rendered.encode()).hexdigest() == POLICY_SHA256


def test_endpoints_share_a_cached_token_only_with_the_same_settings() -> None:
    key = anthropic_token_exchange(SIGN_IN).cache_key
    assert anthropic_token_exchange(SIGN_IN.model_copy()).cache_key == key
    for change in (
        {"organization_id": OTHER_IDENTITY},
        {"rule_id": "fdrl_02"},
        {"workspace_id": "wrkspc_01"},
        {"entra_audience": "api://another"},
    ):
        assert anthropic_token_exchange(SIGN_IN.model_copy(update=change)).cache_key != key


@pytest.mark.parametrize("kind", ["plain", "governed"])
def test_a_record_that_could_not_be_served_safely_is_never_rendered(kind: str) -> None:
    with pytest.raises(ValidationError, match="both an Anthropic API key and a sign-in"):
        _render(kind, backend_key_name="fictional-key")
    with pytest.raises(ValidationError, match="own token-exchange audience"):
        _render(
            kind,
            anthropic_sign_in=SIGN_IN.model_copy(
                update={"entra_audience": "api://AzureADTokenExchange"}
            ),
        )
    # With neither a key nor settings, the Azure identity would be the only thing left to send.
    with pytest.raises(ValidationError, match="never sends the gateway's Azure identity"):
        _render(kind, anthropic_sign_in=None)
    with pytest.raises(ValidationError, match="self-hosted gateway"):
        _render(kind, runtime_target={"kind": "selfHosted", "runtime_id": "runtime"})


# -- the gate -------------------------------------------------------------------------------------


def test_only_an_endpoint_without_a_key_waits_for_a_proof() -> None:
    assert runtime_proofs("anthropic") == () and publication_blockers("anthropic") == ()
    assert [proof.label for proof in runtime_proofs("anthropic", None, "refusedAudience")] == [
        "Keyless sign-in to Anthropic"
    ]
    assert publication_blockers("anthropic", "workloadIdentityFederation") == (NOT_PROVEN,)
    # Confirming the proof never opens the way for a record that can't use what was proven.
    for sign_in, reason in (
        ("incompleteFederation", "neither an Anthropic API key"),
        ("refusedAudience", "own token-exchange audience"),
    ):
        assert reason in publication_blockers("anthropic", sign_in)[0]


async def test_until_it_is_proven_a_model_can_be_reviewed_but_not_applied() -> None:
    harness = await _harness()
    [offered] = [
        item for item in await harness.service.publishable_models(ACTOR, harness.gateway_id)
        if item.model_endpoint_id == harness.endpoint_id
    ]
    assert offered.publishable is False and offered.reviewable is True
    assert offered.unpublishable_reason == NOT_PROVEN

    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is False and plan.steps == []
    assert plan.execution_blocked_reasons == [NOT_PROVEN]
    assert [(item.label, item.state) for item in plan.execution_checks] == [
        ("Keyless sign-in to Anthropic", "unproven")
    ]
    assert plan.review is not None
    shown = {field.label: field.value for field in plan.review.target.fields}
    assert shown["How the gateway signs in"] == "Keyless sign-in to Anthropic"
    assert shown["Anthropic organization ID"] == ORGANIZATION
    assert shown["Sign-in rule ID"] == "fdrl_01Fictional"
    assert shown["Microsoft Entra application ID URI"] == AUDIENCE
    assert shown["Calls go to"] == "POST https://api.anthropic.com/v1/messages"
    assert shown["Token counting goes to"] == (
        "POST https://api.anthropic.com/v1/messages/count_tokens"
    )
    assert "Streamed calls go to" not in shown
    assert RULE_NOT_CHECKED_NOTICE in plan.warnings
    assert GOVERNMENT_NOTICE not in plan.warnings
    assert not any("key hasn't been checked" in warning for warning in plan.warnings)
    with pytest.raises(ValidationError, match="Not proven"):
        await harness.service.apply(ACTOR, publication_id, plan.id)
    assert harness.apim.written == {}


async def test_apply_publishes_without_a_key(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is True
    assert RULE_NOT_CHECKED_NOTICE in plan.warnings
    assert not any("has not evaluated" in warning for warning in plan.warnings)
    run = await harness.service.apply(ACTOR, publication_id, plan.id)
    await harness.service.wait_for_idle()

    result = await harness.service.get_run(ACTOR, run.id)
    assert result.status == PublishRunStatus.SUCCEEDED, result.errors
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert not [name for name in harness.apim.written if name.startswith("namedValues/")]
    backend = harness.apim.written[f"backends/{publication.backend_name}"]["properties"]
    assert backend["url"] == f"{ANTHROPIC_ORIGIN}/v1"
    written = json.dumps(harness.apim.written)
    assert TOKEN_URL in written and "mosaic-exchange-subject" in written
    assert harness.world.secret_reads == [] and harness.world.probes == []


# -- which gateways the rule covers ---------------------------------------------------------------


@pytest.mark.parametrize("proven", [False, True])
async def test_a_gateway_that_is_not_ticked_is_refused_at_review(
    proven: bool, request: pytest.FixtureRequest
) -> None:
    if proven:
        request.getfixturevalue("confirmed")
    harness = await _harness(ticked=None)
    publication_id = await harness.publish(SONNET)
    with pytest.raises(ConflictError, match=f"Add object ID {APIM_PRINCIPAL_ID}") as refused:
        await harness.service.plan(ACTOR, publication_id)
    assert refused.value.details["reason"] == "gatewayNotCovered"
    assert refused.value.details["objectId"] == APIM_PRINCIPAL_ID

    ticked = [{"gatewayId": harness.gateway_id, "objectId": APIM_PRINCIPAL_ID}]
    await harness.world.service.update(
        ACTOR,
        harness.endpoint_id,
        ModelEndpointUpdate.model_validate({"anthropic": {"gateways": ticked}}),
    )
    assert (await harness.service.plan(ACTOR, publication_id)).executable is proven


@pytest.mark.parametrize("proven", [False, True])
async def test_a_gateway_whose_identity_changed_is_refused_at_review(
    proven: bool, request: pytest.FixtureRequest
) -> None:
    if proven:
        request.getfixturevalue("confirmed")
    harness = await _harness(ticked=OTHER_IDENTITY)
    publication_id = await harness.publish(SONNET)
    with pytest.raises(ConflictError, match=f"new object ID {APIM_PRINCIPAL_ID}") as refused:
        await harness.service.plan(ACTOR, publication_id)
    assert refused.value.details["reason"] == "gatewayIdentityChanged"


@pytest.mark.parametrize(
    ("observed", "message"), [(False, "hasn't read"), (True, "has none")]
)
async def test_a_gateway_without_a_known_identity_is_refused_at_review(
    observed: bool, message: str
) -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    _capabilities(
        harness, principal_id=None, principal_system_assigned=None, identity_observed=observed
    )
    with pytest.raises(ValidationError, match=message):
        await harness.service.plan(ACTOR, publication_id)


USER_ASSIGNED_ONLY = {
    "type": "UserAssigned",
    "userAssignedIdentities": {"/fictional/apim-mi": {"principalId": OTHER_IDENTITY}},
}


async def test_a_gateway_with_only_a_user_assigned_identity_cant_sign_in(
    confirmed: None,
) -> None:
    """The policy names no identity, so the gateway would have none to show Anthropic."""

    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    harness.apim.identity = USER_ASSIGNED_ONLY
    with pytest.raises(ValidationError, match=r"system-assigned managed identity, and .* has none"):
        await harness.service.plan(ACTOR, publication_id)

    # It can't be ticked either, with the identity MOSAIC did read.
    await harness.gateways.preflight(ACTOR, harness.gateway_id)
    with pytest.raises(ValidationError, match="has none") as refused:
        await _cover(harness, OTHER_IDENTITY)
    assert refused.value.details["reason"] == "gatewayIdentityUnknown"


async def test_an_identity_read_before_mosaic_recorded_its_kind_is_read_again(
    confirmed: None,
) -> None:
    harness = await _harness()
    _capabilities(harness, principal_system_assigned=None)
    with pytest.raises(ValidationError, match="Re-run the gateway's access check"):
        await _cover(harness, APIM_PRINCIPAL_ID)
    # A live review reads the gateway itself, so it doesn't need that.
    publication_id = await harness.publish(SONNET)
    assert (await harness.service.plan(ACTOR, publication_id)).executable is True


async def test_an_identity_replaced_in_azure_is_noticed_without_an_access_check(
    confirmed: None,
) -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)

    harness.apim.identity = {"type": "SystemAssigned", "principalId": OTHER_IDENTITY}

    for attempt in (
        harness.service.apply(ACTOR, publication_id, plan.id),
        harness.service.plan(ACTOR, publication_id),
    ):
        with pytest.raises(ConflictError, match=f"new object ID {OTHER_IDENTITY}"):
            await attempt
    assert harness.apim.written == {}


async def test_a_gateway_unticked_while_apply_runs_its_checks_is_refused(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)

    async def untick() -> None:
        await _cover(harness)

    with pytest.raises(ConflictError, match="doesn't list"):
        await harness.service.apply(ACTOR, publication_id, plan.id, authorize=untick)
    assert harness.apim.written == {}
    # Nothing was started, so a later Apply isn't held up.
    await _cover(harness, APIM_PRINCIPAL_ID)
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors


async def test_a_consumption_gateway_cant_keep_the_token_so_it_is_refused(
    confirmed: None,
) -> None:
    harness = await _harness(ticked=None, sku="Consumption")
    offered = {
        item.model_endpoint_id: item
        for item in await harness.service.publishable_models(ACTOR, harness.gateway_id)
        if item.deployment_name == SONNET
    }
    refused = offered[harness.endpoint_id]
    assert (refused.publishable, refused.reviewable) == (False, False)
    assert refused.unpublishable_reason == NO_CACHE_MESSAGE
    with pytest.raises(ValidationError, match="no built-in cache"):
        await harness.publish(SONNET)
    with pytest.raises(ValidationError, match="no built-in cache"):
        await _cover(harness, APIM_PRINCIPAL_ID)

    # With a key there is no token to keep, so the same gateway is fine.
    keyed = await harness.world.register(
        endpoint=ANTHROPIC_ORIGIN, deployments=[SONNET_DECL], name="Claude with a key"
    )
    models = await harness.service.publishable_models(ACTOR, harness.gateway_id)
    assert [item.publishable for item in models if item.model_endpoint_id == keyed.id] == [True]


async def test_a_draft_saved_before_the_proof_still_needs_its_token_limits(
    request: pytest.FixtureRequest,
) -> None:
    harness = await _harness(governed=True, sku="StandardV2")
    publication_id = await harness.publish(SONNET, governed_access={})
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert publication.enforcement is None
    assert (await harness.service.plan(ACTOR, publication_id)).executable is False

    request.getfixturevalue("confirmed")

    with pytest.raises(ValidationError, match="Token enforcement is required"):
        await harness.service.plan(ACTOR, publication_id)


async def test_a_reviewed_plan_is_not_applied_once_its_gateway_is_not_covered(
    confirmed: None,
) -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    plan = await harness.service.plan(ACTOR, publication_id)
    await harness.world.service.update(
        ACTOR,
        harness.endpoint_id,
        ModelEndpointUpdate.model_validate({"anthropic": {"gateways": []}}),
    )
    with pytest.raises(ConflictError, match="doesn't list"):
        await harness.service.apply(ACTOR, publication_id, plan.id)
    assert harness.apim.written == {}


async def test_an_azure_government_gateway_is_warned_and_not_refused() -> None:
    harness = await _harness()
    publication_id = await harness.publish(SONNET)
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"azure_cloud": "government"}
    )
    await _overwrite(harness.world, harness.endpoint_id, azure_cloud="government")
    plan = await harness.service.plan(ACTOR, publication_id)
    assert GOVERNMENT_NOTICE in plan.warnings
    # The notice for a key kept there says the same, so only one of the two is shown.
    assert len([item for item in plan.warnings if "leave Azure Government" in item]) == 1
    assert "hasn't been tested from an Azure Government gateway" in GOVERNMENT_NOTICE


async def test_a_model_is_published_on_an_azure_government_gateway_without_a_key() -> None:
    """A key kept there has rules of its own, and they don't refuse an endpoint that has none."""

    harness = await _harness()
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"azure_cloud": "government"}
    )
    await _overwrite(harness.world, harness.endpoint_id, azure_cloud="government")
    assert await harness.publish(SONNET)

    # A record with neither a key nor its sign-in settings is still refused.
    await _overwrite(harness.world, harness.endpoint_id, anthropic=None)
    with pytest.raises(ValidationError):
        await harness.publish(OPUS)


# -- pools ----------------------------------------------------------------------------------------


async def test_a_pool_refuses_a_keyless_endpoint_and_says_why() -> None:
    estate = Estate()
    await estate.setup()
    await _add_anthropic(estate)
    pool = await _pool(estate, FOUNDRY, DIRECT)
    assert (await estate.service.detail(POOL_ACTOR, pool.id)).problems == []

    endpoint = await estate.endpoint_repository.get_endpoint(TENANT, _endpoint_id("anthropic-api"))
    assert endpoint is not None
    settings = AnthropicSettings.model_validate({"federation": _federation()})
    estate.endpoint_repository.endpoints[endpoint.id] = endpoint.model_copy(
        update={"auth_mode": EndpointAuthMode.MANAGED_IDENTITY, "anthropic": settings}
    )
    reason = "Pools can't use an Anthropic endpoint that signs in without a key yet."

    group = _group(
        await estate.service.candidates(POOL_ACTOR, estate.gateway_id), OPUS,
        ApiShape.ANTHROPIC_MESSAGES,
    )
    offered = _candidate(group, "anthropic-api", ANTHROPIC_ID)
    assert offered.eligible is False and offered.reason.startswith(reason)
    with pytest.raises(ValidationError, match="signs in without a key yet"):
        await _pool(estate, FOUNDRY, DIRECT, name="Another")
    # A pool saved before is held to it too.
    [problem] = (await estate.service.detail(POOL_ACTOR, pool.id)).problems
    assert reason in problem and "anthropic-api" in problem
