"""Signing in to the OpenAI API without a key: registering it, its policy and its limits.

Confirming the runtime proof here only opens the path behind the gate. No OpenAI organization,
token or gateway is involved, and nothing is sent to OpenAI.
"""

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
    ApiShape,
    DeclaredDeployment,
    EndpointAuthMode,
    EntitlementCreate,
    EntitlementResource,
    EntitlementSubject,
    ModelAccessSnapshot,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointUpdate,
    ModelListSettings,
    ModelProvider,
    OpenAiSettings,
    OpenAiSignIn,
    PrincipalCreate,
    PublicationStatus,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.entra_audiences import FEDERATION_AUDIENCE_REFUSED
from mosaic_api.integrations.generative_protocols import publication_blockers, runtime_proofs
from mosaic_api.integrations.openai_api import KEY_NOT_CHECKED_MESSAGE
from mosaic_api.integrations.openai_federation import (
    GOVERNMENT_NOTICE,
    KEYLESS_ENDPOINT_NOTES,
    MAPPING_NOT_CHECKED_NOTICE,
    REGIONAL_NOTICE,
    SETTINGS_COMPLETE_MESSAGE,
    SHARED_ACCOUNT_NOTICE,
    TOKEN_BREADTH_NOTICE,
    TOKEN_URL,
    openai_token_exchange,
    with_sign_in,
)
from mosaic_api.integrations.policy import PublicationPolicy
from mosaic_api.integrations.token_exchange import NO_CACHE_MESSAGE
from mosaic_api.services.directory import DirectoryService
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.model_access import denied_access_snapshot, safe_access_snapshot
from pydantic import SecretStr
from pydantic import ValidationError as SchemaError
from test_external_chat_publishing import _publication, _snapshot
from test_key_endpoints import ACTOR, KEY, KeyWorld
from test_key_publishing import TOKENS, KeyHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import Estate, _gpt4o, _member, _model
from test_openai_api import EUROPE, GLOBAL, GOVERNED, MODEL
from test_openai_api import _request as _openai_request
from test_provider_model_lists import ListWorld

PROVIDER_ID = "wip_fictional"
ACCOUNT = "svc_acct_fictional"
OTHER_ACCOUNT = "svc_acct_another"
AUDIENCE = "api://00000000-1111-2222-3333-666666666666"
OTHER_IDENTITY = "99999999-8888-7777-6666-555555555555"
NOT_PROVEN = "Not proven on a real gateway: keyless sign-in to OpenAI."
SIGN_IN = OpenAiSignIn(
    identity_provider_id=PROVIDER_ID, service_account_id=ACCOUNT, entra_audience=AUDIENCE
)


def _ticked(gateway_id: str, identity: str, account: str = ACCOUNT) -> dict[str, str]:
    return {"gatewayId": gateway_id, "objectId": identity, "serviceAccountId": account}


def _federation(*gateways: dict[str, str], **overrides: object) -> dict[str, object]:
    return {
        "identityProviderId": PROVIDER_ID,
        "entraAudience": AUDIENCE,
        "gateways": list(gateways),
        **overrides,
    }


def _create(
    federation: dict[str, object] | None = None, **overrides: object
) -> ModelEndpointCreate:
    return ModelEndpointCreate.model_validate(
        _openai_request(
            **{
                "name": "GPT without a key",
                "credential_secret_uri": None,
                "openAi": {"federation": federation if federation is not None else _federation()},
                **overrides,
            }
        )
    )


def _gateways(*ticked: dict[str, str]) -> ModelEndpointUpdate:
    return ModelEndpointUpdate.model_validate({"openAi": {"gateways": list(ticked)}})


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
    *, ticked: str | None = APIM_PRINCIPAL_ID, sku: str | None = None, endpoint: str = EUROPE
) -> KeyHarness:
    """A gateway, and a keyless endpoint that lists it with the object ID in ``ticked``."""

    harness = KeyHarness(governed=True)
    if sku is not None:
        harness.apim.sku_name = sku
    await harness.setup()
    _overwrite_gateway(harness, environment="development")
    # Reading the harness's own keyed endpoint isn't what these tests count.
    harness.world.secret_reads.clear()
    harness.world.probes.clear()
    seen = [_ticked(harness.gateway_id, APIM_PRINCIPAL_ID)] if ticked is not None else []
    saved = await harness.world.service.register(
        ACTOR, _create(_federation(*seen), endpoint=endpoint)
    )
    if ticked not in {None, APIM_PRINCIPAL_ID}:
        # As if the gateway's identity was replaced after it was ticked.
        settings = OpenAiSettings.model_validate(
            {"federation": _federation(_ticked(harness.gateway_id, str(ticked)))}
        )
        await _overwrite(harness.world, saved.id, open_ai=settings)
    harness.endpoint_id = saved.id
    return harness


def _overwrite_gateway(harness: KeyHarness, **changes: object) -> None:
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(update=changes)


async def _overwrite(world: KeyWorld, endpoint_id: str, **changes: object) -> ModelEndpoint:
    repository = world.endpoint_repository
    saved = await repository.get_endpoint(ACTOR.tenant_id, endpoint_id)
    assert saved is not None
    changed = saved.model_copy(update=changes)
    repository.endpoints[endpoint_id] = changed
    return changed


async def _publish(harness: KeyHarness) -> str:
    return await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)


async def _cover(harness: KeyHarness, *ticked: dict[str, str]) -> None:
    await harness.world.service.update(ACTOR, harness.endpoint_id, _gateways(*ticked))


# -- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"identityProviderId": ""},
        {"identityProviderId": "wip_x\n"},
        {"identityProviderId": 'wip_x", "y'},
        {"identityProviderId": "wip_@(context)"},
        {"identityProviderId": "{{named-value}}"},
        {"identityProviderId": "w" * 129},
        # It belongs to a gateway, never to the whole endpoint.
        {"serviceAccountId": ACCOUNT},
        {"entraAudience": "https://management.azure.com"},
        {"entraAudience": 'api://x" />'},
        {"gateways": [{"gatewayId": "gateway", "objectId": OTHER_IDENTITY}]},
        {"gateways": [_ticked("gateway", OTHER_IDENTITY, "")]},
        {"gateways": [_ticked("gateway", OTHER_IDENTITY, "svc acct")]},
        {"gateways": [_ticked("gateway", "not-an-object-id")]},
        {"gateways": [_ticked("gateway", OTHER_IDENTITY)] * 2},
        {"apiKey": KEY},
    ],
)
def test_every_setting_is_checked_before_it_is_saved(change: dict[str, object]) -> None:
    with pytest.raises(SchemaError):
        _create(_federation(**change))


@pytest.mark.parametrize("identifier", ["wip_01Fictional", "a", "A.b:c-d_e", "9" * 128])
def test_an_openai_id_needs_no_prefix_because_openai_documents_none(identifier: str) -> None:
    request = _create(
        _federation(
            _ticked("gateway", OTHER_IDENTITY, identifier), identityProviderId=identifier
        )
    )
    assert request.open_ai is not None
    federation = request.open_ai.federation
    assert federation.identity_provider_id == identifier
    assert federation.gateways[0].service_account_id == identifier


def test_an_endpoint_has_a_key_or_the_sign_in_settings_and_never_both_or_neither() -> None:
    for key in ({"api_key": KEY}, {"credential_secret_uri": SECRET_URI}):
        with pytest.raises(SchemaError, match="not both") as refused:
            _create(**key)
        assert KEY not in str(refused.value)
    with pytest.raises(SchemaError, match="sign in without a key"):
        _create(openAi=None)
    with pytest.raises(SchemaError, match=FEDERATION_AUDIENCE_REFUSED[:40]):
        _create(_federation(entraAudience="api://AzureADTokenExchange"))
    # The rest of what the provider asks for still applies.
    with pytest.raises(SchemaError, match="Choose the endpoint's environment"):
        _create(environment=None)
    with pytest.raises(SchemaError, match="The OpenAI API's address is"):
        _create(endpoint="https://api.openai.com.evil.example")


@pytest.mark.parametrize(
    "other",
    [
        {"provider": "anthropic", "endpoint": None},
        {"provider": "openAiCompatible", "endpoint": "https://models.example.com"},
        {"provider": None, "endpoint": "https://models.example.com", "deployments": None},
        {"provider": None, "endpoint": "https://models.example.com", "compatible_chat": True},
        {
            "provider": None,
            "endpoint": "https://vllm.plant.internal:8443",
            "self_hosted": {
                "runtime_id": "runtime", "server": "vllm", "protection": "apiKey",
                "approved_address": "vllm.plant.internal:8443",
            },
        },
    ],
)
def test_no_other_provider_takes_the_settings(other: dict[str, object]) -> None:
    with pytest.raises(SchemaError, match=r"openAi settings|takes only its address"):
        _create(**{"credential_secret_uri": SECRET_URI, **other})


async def test_registering_stores_no_key_and_calls_nobody(world: KeyWorld) -> None:
    gateway = await world.add_gateway()
    saved = await world.service.register(
        ACTOR, _create(_federation(_ticked(gateway.id, APIM_PRINCIPAL_ID)))
    )

    assert saved.auth_mode == EndpointAuthMode.MANAGED_IDENTITY
    assert saved.credential_reference_id is None and saved.key_stored_by_mosaic is False
    assert str(saved.endpoint).rstrip("/") == EUROPE
    assert saved.environment == "development"
    # Prices can depend on the region, with a key or without one.
    assert saved.capabilities.location == "Europe"
    assert [item.deployment_name for item in saved.declared_deployments] == [MODEL]
    assert saved.is_keyless_openai() and saved.sign_in() == "workloadIdentityFederation"
    assert not saved.is_keyless_anthropic()
    assert saved.status == ModelEndpointStatus.PENDING
    assert saved.access.message == NOT_PROVEN
    assert saved.access.unproven_checks == ["Keyless sign-in to OpenAI"]
    # Even when an administrator asks for a check, there's no key to send.
    checked = await world.service.preflight(ACTOR, saved.id, check_provider_key=True)
    assert checked.access.message == NOT_PROVEN
    assert world.secret_reads == [] and world.probes == []
    assert world.endpoint_repository.credentials == {}


async def test_an_endpoint_with_a_key_is_saved_as_it_was_before(world: KeyWorld) -> None:
    saved = await world.service.register(
        ACTOR, ModelEndpointCreate.model_validate(_openai_request())
    )
    assert saved.is_keyless_openai() is False and saved.sign_in() is None
    assert "openAi" not in saved.model_dump(mode="json", by_alias=True)
    assert "openAiSignIn" not in _publication().model_dump(mode="json", by_alias=True)
    assert saved.access.unproven_checks == []


async def test_a_check_says_only_that_the_settings_are_complete(
    world: KeyWorld, confirmed: None
) -> None:
    saved = await world.service.register(ACTOR, _create())
    checked = await world.service.preflight(ACTOR, saved.id, check_provider_key=True)
    for endpoint in (saved, checked):
        assert endpoint.access.message == SETTINGS_COMPLETE_MESSAGE
        assert endpoint.access.can_read is False
        assert endpoint.capabilities.notes == list(KEYLESS_ENDPOINT_NOTES)
        assert endpoint.capabilities.location == "Europe"
    assert world.secret_reads == [] and world.probes == []


async def test_a_message_saved_before_the_proof_is_gone_once_it_is_recorded(
    world: KeyWorld, request: pytest.FixtureRequest
) -> None:
    saved = await world.service.register(ACTOR, _create())
    assert saved.access.message == NOT_PROVEN
    request.getfixturevalue("confirmed")
    shown = await world.service.get_endpoint(ACTOR, saved.id)
    assert shown.access.message is None and shown.access.unproven_checks == []
    assert not any("Not proven" in note for note in shown.capabilities.notes)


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
    with pytest.raises(ConflictError, match="Declare the model IDs to serve"):
        await lists.keys.service.start_sync(ACTOR, saved.id)
    assert lists.provider.requests == [] and lists.keys.secret_reads == []


async def test_a_gateway_is_ticked_only_with_the_identity_mosaic_has_read(
    world: KeyWorld,
) -> None:
    known = await world.add_gateway()
    unread = await world.add_gateway(principal_id=None, observed=False, name="unread")

    async def register(gateway_id: str, identity: str, **overrides: object) -> ModelEndpoint:
        return await world.service.register(
            ACTOR, _create(_federation(_ticked(gateway_id, identity)), **overrides)
        )

    with pytest.raises(ConflictError, match=f"now {APIM_PRINCIPAL_ID}.*mapping at OpenAI") as moved:
        await register(known.id, OTHER_IDENTITY)
    with pytest.raises(ValidationError, match="hasn't read unread's identity") as unknown:
        await register(unread.id, OTHER_IDENTITY)
    for refused in (moved, unknown):
        assert "Claude" not in refused.value.message and "Anthropic" not in refused.value.message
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
    # With a key, it still does.
    with pytest.raises(ValidationError):
        await world.service.register(
            ACTOR, ModelEndpointCreate.model_validate(_openai_request(azure_cloud="government"))
        )


async def test_only_the_ticked_gateways_can_change_later(world: KeyWorld) -> None:
    gateway = await world.add_gateway()
    saved = await world.service.register(ACTOR, _create())

    async def update(change: dict[str, object] | None) -> list[tuple[str, str]]:
        endpoint = await world.service.update(
            ACTOR, saved.id, ModelEndpointUpdate.model_validate({"openAi": change})
        )
        assert endpoint.open_ai is not None
        federation = endpoint.open_ai.federation
        assert (federation.identity_provider_id, federation.entra_audience) == (
            PROVIDER_ID, AUDIENCE,
        )
        assert endpoint.capabilities.location == "Europe"
        return [(item.gateway_id, item.service_account_id) for item in federation.gateways]

    here = _ticked(gateway.id, APIM_PRINCIPAL_ID)
    assert await update({"gateways": [here]}) == [(gateway.id, ACCOUNT)]
    # Only a change that names the gateways changes them.
    for unsaid in ({}, {"gateways": None}, None):
        assert await update(unsaid) == [(gateway.id, ACCOUNT)]
    moved = {**here, "serviceAccountId": OTHER_ACCOUNT}
    assert await update({"gateways": [moved]}) == [(gateway.id, OTHER_ACCOUNT)]
    with pytest.raises(ConflictError, match="identity has changed"):
        await update({"gateways": [_ticked(gateway.id, OTHER_IDENTITY)]})
    assert await update({"gateways": []}) == []
    for fixed in ("federation", "identityProviderId", "entraAudience"):
        with pytest.raises(SchemaError):
            await update({fixed: PROVIDER_ID})
    for key in ({"credential_secret_uri": SECRET_URI}, {"api_key": SecretStr(KEY)}):
        with pytest.raises(ValidationError):
            await world.service.update(ACTOR, saved.id, ModelEndpointUpdate.model_validate(key))


async def test_an_endpoint_with_a_key_has_no_gateways_to_tick(world: KeyWorld) -> None:
    gateway = await world.add_gateway()
    saved = await world.service.register(
        ACTOR, ModelEndpointCreate.model_validate(_openai_request())
    )
    ticked = _gateways(_ticked(gateway.id, APIM_PRINCIPAL_ID))
    with pytest.raises(ValidationError, match="signs in to OpenAI with a key"):
        await world.service.update(ACTOR, saved.id, ticked)
    other = await world.register()
    with pytest.raises(ValidationError, match="Only an endpoint on the OpenAI API"):
        await world.service.update(ACTOR, other.id, ticked)


# -- the policy -----------------------------------------------------------------------------------


def _render(**overrides: object) -> PublicationPolicy:
    return render_governed_policy(
        _publication(
            **{
                "deployment_name": MODEL,
                "provider": ModelProvider.OPENAI,
                "backend_key_name": None,
                "open_ai_sign_in": SIGN_IN,
                **overrides,
            }
        ),
        _snapshot(),
    )


def test_the_gateway_signs_in_after_every_check_and_sends_only_openais_token() -> None:
    policy = _render()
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
    assert {"authorization", "x-api-key", "api-key", "ocp-apim-subscription-key"} <= deleted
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
    assert call.findtext("set-url") == TOKEN_URL == "https://auth.openai.com/oauth/token"
    assert call.findtext("set-method") == "POST"
    [content_type] = call.findall("set-header")
    assert (content_type.get("name"), content_type.findtext("value")) == (
        "Content-Type", "application/json",
    )
    readers = [
        element for element in api.iter()
        if "mosaic-exchange-subject" in (element.text or "") + str(element.get("condition"))
    ]
    assert [element.tag for element in readers] == ["when", "set-body"]
    assert "mosaic-exchange-token" in (inbound[-1].findtext("value") or "")

    assert policy.unrecognized_elements == []
    summaries = " ".join(facet.summary for facet in policy.facets)
    assert summaries.count("Signs in to OpenAI with the gateway's own identity") == 1
    assert summaries.count("which sign-in step failed") == 1


def test_only_the_sign_in_differs_from_a_model_reached_with_a_key() -> None:
    keyless, keyed = _render(), _render(open_ai_sign_in=None, backend_key_name="fictional-key")
    key, fragment = ET.fromstring(keyed.fragment_xml), ET.fromstring(keyless.fragment_xml)
    [header] = [
        element for element in key.findall("set-header[@name='Authorization']")
        if element.get("exists-action") == "override"
    ]
    key.remove(header)
    assert [ET.tostring(item).strip() for item in fragment] == [
        ET.tostring(item).strip() for item in key
    ]
    # What comes after the model answers is the same, and a key needs no exchange.
    ours, theirs = ET.fromstring(keyless.api_policy_xml), ET.fromstring(keyed.api_policy_xml)
    for section in ("backend", "outbound", "on-error"):
        assert ET.tostring(ours.find(section)) == ET.tostring(theirs.find(section))  # type: ignore[arg-type]
    assert theirs.find(".//send-request") is None
    assert theirs.find(".//cache-lookup-value") is None


def test_the_request_to_openai_holds_the_ids_and_the_entra_token(tmp_path: Path) -> None:
    """The five fields OpenAI's reference requires, and nothing else."""

    exchange = openai_token_exchange(SIGN_IN)
    [[body]] = run_expressions(
        tmp_path,
        [
            Steps(
                "{}",
                [("body", exchange.steps[0].body)],
                given={"mosaic-exchange-subject": 'entra."token"'},
            )
        ],
    )
    assert json.loads(body) == {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "subject_token": 'entra."token"',
        "identity_provider_id": PROVIDER_ID,
        "service_account_id": ACCOUNT,
    }
    [step] = exchange.steps
    assert (step.token_field, step.sends_previous_token) == ("access_token", False)
    assert (exchange.lifetime_field, exchange.lifetime_seconds) == ("expires_in", 3_600)


def test_a_token_is_never_kept_as_long_as_openai_says_it_lasts(tmp_path: Path) -> None:
    """An OpenAI token can end early, with the Entra token it was traded for."""

    miss = ET.fromstring(_render().api_policy_xml).find("inbound/choose/when")
    call = miss.find("send-request") if miss is not None else None
    assert miss is not None and call is not None
    steps = [
        *((str(item.get("name")), str(item.get("value"))) for item in miss.findall("set-variable")),
        ("duration", str(miss.findall("cache-store-value")[0].get("duration"))),
    ]
    reply = str(call.get("response-variable-name"))
    # An hour is the most OpenAI gives, so a longer answer is held to that.
    lifetimes = {'"expires_in":3600': 3_300, '"expires_in":86400': 3_300, '"expires_in":900': 600,
                 '"expires_in":60': 30, '"expires_at":1': 30}
    given = run_expressions(
        tmp_path,
        [
            Steps("{}", steps, replies={reply: (200, f'{{"access_token":"fictional",{said}}}')})
            for said in lifetimes
        ],
    )
    assert [item[-1] for item in given] == [str(kept) for kept in lifetimes.values()]
    assert {item[1] for item in given} == {"fictional"}


def test_a_failed_sign_in_ends_the_call_and_repeats_nothing_openai_said() -> None:
    api = ET.fromstring(_render().api_policy_xml)
    stops = api.findall("inbound/choose/when/choose/when")
    assert [stop.findtext("trace/message") for stop in stops] == [
        "mosaic-exchange v=1 p=openai step=0", "mosaic-exchange v=1 p=openai step=1",
    ]
    for stop in stops:
        status = stop.find("return-response/set-status")
        assert status is not None and status.get("code") == "502"
        body = stop.findtext("return-response/set-body") or ""
        assert "@" not in body
        # The shape OpenAI's own clients read an error from.
        error = json.loads(body)["error"]
        assert "couldn't sign in" in error["message"] and error["type"] == "api_error"


def test_endpoints_share_a_cached_token_only_with_the_same_settings() -> None:
    key = openai_token_exchange(SIGN_IN).cache_key
    assert openai_token_exchange(SIGN_IN.model_copy()).cache_key == key
    for change in (
        {"identity_provider_id": "wip_another"},
        {"service_account_id": OTHER_ACCOUNT},
        {"entra_audience": "api://another"},
    ):
        assert openai_token_exchange(SIGN_IN.model_copy(update=change)).cache_key != key


def test_a_record_that_could_not_be_served_safely_is_never_rendered() -> None:
    with pytest.raises(ValidationError, match="both an OpenAI project key and a sign-in"):
        _render(backend_key_name="fictional-key")
    with pytest.raises(ValidationError, match="own token-exchange audience"):
        _render(
            open_ai_sign_in=SIGN_IN.model_copy(
                update={"entra_audience": "api://AzureADTokenExchange"}
            ),
        )
    # With neither a key nor settings, the Azure identity would be the only thing left to send.
    with pytest.raises(ValidationError, match="never sends the gateway's Azure identity"):
        _render(open_ai_sign_in=None)
    # A sign-in meant for OpenAI is never used for a server that isn't OpenAI's.
    with pytest.raises(ValidationError, match="never sends the gateway's Azure identity"):
        _render(provider=ModelProvider.OPENAI_COMPATIBLE)


# -- the gate -------------------------------------------------------------------------------------


def test_apply_stays_off_until_a_real_gateway_has_signed_in_to_openai() -> None:
    """Reads the records as they ship. Only a dated run in docs/verification.md may change this."""

    [proof] = [
        item for item in runtime_proofs("openAi", None, "workloadIdentityFederation")
        if item.key == "tokenExchange"
    ]
    assert proof.record is None
    assert publication_blockers("openAi", "workloadIdentityFederation") == (NOT_PROVEN,)


def test_only_an_openai_endpoint_without_a_key_waits_for_that_proof() -> None:
    keyed = [proof.key for proof in runtime_proofs("openAi")]
    assert keyed == ["forwarding", "egress", "tokenPolicies", "streamUsage"]
    assert publication_blockers("openAi") == ()
    # What a gateway has already shown for every chat endpoint counts here too.
    keyless = [proof.key for proof in runtime_proofs("openAi", None, "refusedAudience")]
    assert sorted(keyless) == sorted([*keyed, "tokenExchange"])
    assert "tokenExchange" not in {
        proof.key for proof in runtime_proofs("openAiCompatible", None, "refusedAudience")
    }
    # Confirming the proof never opens the way for a record that can't use what was proven.
    for sign_in, reason in (
        ("incompleteFederation", "neither an OpenAI project key"),
        ("refusedAudience", "own token-exchange audience"),
    ):
        assert reason in publication_blockers("openAi", sign_in)[0]


async def test_until_it_is_proven_a_model_can_be_reviewed_but_not_applied() -> None:
    harness = await _harness()
    [offered] = [
        item for item in await harness.service.publishable_models(ACTOR, harness.gateway_id)
        if item.model_endpoint_id == harness.endpoint_id
    ]
    assert offered.publishable is False and offered.reviewable is True
    assert offered.unpublishable_reason == NOT_PROVEN

    publication_id = await _publish(harness)
    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is False and plan.steps == []
    assert plan.execution_blocked_reasons == [NOT_PROVEN]
    states = {item.label: item.state for item in plan.execution_checks}
    assert states.pop("Keyless sign-in to OpenAI") == "unproven"
    assert set(states.values()) == {"confirmed"}
    assert plan.review is not None
    shown = {field.label: field.value for field in plan.review.target.fields}
    assert shown["How the gateway signs in"] == "Keyless sign-in to OpenAI"
    assert shown["OpenAI identity provider ID"] == PROVIDER_ID
    assert shown["OpenAI service account ID"] == ACCOUNT
    assert shown["Microsoft Entra application ID URI"] == AUDIENCE
    assert shown["Credential record"] == "None: no key is stored"
    assert shown["Calls go to"] == f"POST {EUROPE}/v1/chat/completions"
    assert MAPPING_NOT_CHECKED_NOTICE in plan.warnings
    assert TOKEN_BREADTH_NOTICE in plan.warnings
    assert REGIONAL_NOTICE in plan.warnings
    assert GOVERNMENT_NOTICE not in plan.warnings
    assert SHARED_ACCOUNT_NOTICE not in plan.warnings
    assert KEY_NOT_CHECKED_MESSAGE not in plan.warnings
    warnings = " ".join(plan.warnings)
    assert "leave Azure for OpenAI." in warnings
    # There's no key, so what has to be set up for the region is the service account's project.
    assert "this region: Europe. The service account's project has to be set up" in warnings
    assert "The key's project" not in warnings
    with pytest.raises(ValidationError, match="Not proven"):
        await harness.service.apply(ACTOR, publication_id, plan.id)
    assert harness.apim.written == {}


async def test_the_global_address_has_no_warning_about_regions() -> None:
    harness = await _harness(endpoint=GLOBAL)
    plan = await harness.service.plan(ACTOR, await _publish(harness))
    assert REGIONAL_NOTICE not in plan.warnings
    assert MAPPING_NOT_CHECKED_NOTICE in plan.warnings


async def test_apply_publishes_without_a_key(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is True
    for notice in (MAPPING_NOT_CHECKED_NOTICE, TOKEN_BREADTH_NOTICE, REGIONAL_NOTICE):
        assert plan.warnings.count(notice) == 1
    assert not any("has not evaluated" in warning for warning in plan.warnings)
    run = await harness.service.apply(ACTOR, publication_id, plan.id)
    await harness.service.wait_for_idle()

    result = await harness.service.get_run(ACTOR, run.id)
    assert result.status == PublishRunStatus.SUCCEEDED, result.errors
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert not [
        name for name in harness.apim.written
        if name.startswith("namedValues/") and not name.startswith("namedValues/mosaic-blocked-")
    ]
    backend = harness.apim.written[f"backends/{publication.backend_name}"]["properties"]
    assert str(backend["url"]).startswith(f"{EUROPE}/v1")
    written = json.dumps(harness.apim.written)
    assert TOKEN_URL in written and "mosaic-exchange-subject" in written and ACCOUNT in written
    assert harness.world.secret_reads == [] and harness.world.probes == []


# -- which gateways OpenAI accepts, and as which service account ----------------------------------


def _with_gateways(*ticked: dict[str, str]) -> ModelEndpoint:
    return ModelEndpoint.model_validate(
        {
            "id": "endpoint",
            "tenant_id": "tenant-test",
            "name": "GPT without a key",
            "provider": "openAi",
            "endpoint": GLOBAL,
            "open_ai": {"federation": _federation(*ticked)},
        }
    )


def test_each_gateway_signs_in_as_its_own_service_account() -> None:
    endpoint = _with_gateways(
        _ticked("one", OTHER_IDENTITY), _ticked("two", APIM_PRINCIPAL_ID, OTHER_ACCOUNT)
    )
    keyless = {"provider": ModelProvider.OPENAI, "backend_key_name": None}
    signed = {
        gateway: with_sign_in(_publication(gateway_id=gateway, **keyless), endpoint).open_ai_sign_in
        for gateway in ("one", "two", "three")
    }
    assert signed["one"] == SIGN_IN
    assert signed["two"] == SIGN_IN.model_copy(update={"service_account_id": OTHER_ACCOUNT})
    # A gateway nobody ticked has no service account, so there's nothing to sign in as.
    assert signed["three"] is None
    # A sign-in saved before its gateway was unticked isn't kept.
    stale = _publication(gateway_id="three", open_ai_sign_in=SIGN_IN, **keyless)
    assert with_sign_in(stale, endpoint).open_ai_sign_in is None


async def test_gateways_can_share_a_service_account_and_the_review_says_to_check_it(
    confirmed: None,
) -> None:
    """OpenAI's guide reads as one mapping for each account, but doesn't say so outright."""

    harness = await _harness()
    second = await harness.world.add_gateway(name="second")
    here = _ticked(harness.gateway_id, APIM_PRINCIPAL_ID)
    publication_id = await _publish(harness)

    await _cover(harness, here, _ticked(second.id, APIM_PRINCIPAL_ID, OTHER_ACCOUNT))
    apart = await harness.service.plan(ACTOR, publication_id)
    assert SHARED_ACCOUNT_NOTICE not in apart.warnings

    await _cover(harness, here, _ticked(second.id, APIM_PRINCIPAL_ID))
    shared = await harness.service.plan(ACTOR, publication_id)
    assert SHARED_ACCOUNT_NOTICE in shared.warnings
    assert shared.executable is True


@pytest.mark.parametrize("proven", [False, True])
async def test_a_gateway_that_is_not_ticked_is_refused_at_review(
    proven: bool, request: pytest.FixtureRequest
) -> None:
    if proven:
        request.getfixturevalue("confirmed")
    harness = await _harness(ticked=None)
    publication_id = await _publish(harness)
    with pytest.raises(ConflictError, match=f"object ID {APIM_PRINCIPAL_ID}") as refused:
        await harness.service.plan(ACTOR, publication_id)
    assert refused.value.details["reason"] == "gatewayNotCovered"
    assert refused.value.details["objectId"] == APIM_PRINCIPAL_ID
    assert "service account" in refused.value.message and "Claude" not in refused.value.message

    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID))
    assert (await harness.service.plan(ACTOR, publication_id)).executable is proven


@pytest.mark.parametrize("proven", [False, True])
async def test_a_gateway_whose_identity_changed_is_refused_at_review(
    proven: bool, request: pytest.FixtureRequest
) -> None:
    if proven:
        request.getfixturevalue("confirmed")
    harness = await _harness(ticked=OTHER_IDENTITY)
    publication_id = await _publish(harness)
    with pytest.raises(ConflictError, match=f"new object ID {APIM_PRINCIPAL_ID}") as refused:
        await harness.service.plan(ACTOR, publication_id)
    assert refused.value.details["reason"] == "gatewayIdentityChanged"
    assert "OpenAI" in refused.value.message and "Claude" not in refused.value.message


async def test_a_gateway_with_only_a_user_assigned_identity_cant_sign_in(
    confirmed: None,
) -> None:
    """The policy names no identity, so the gateway would have none to show OpenAI."""

    harness = await _harness()
    publication_id = await _publish(harness)
    harness.apim.identity = {
        "type": "UserAssigned",
        "userAssignedIdentities": {"/fictional/apim-mi": {"principalId": OTHER_IDENTITY}},
    }
    with pytest.raises(ValidationError, match="signs in to OpenAI with its system-assigned"):
        await harness.service.plan(ACTOR, publication_id)


async def test_an_identity_replaced_in_azure_is_noticed_without_an_access_check(
    confirmed: None,
) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    plan = await harness.service.plan(ACTOR, publication_id)

    harness.apim.identity = {"type": "SystemAssigned", "principalId": OTHER_IDENTITY}

    for attempt in (
        harness.service.apply(ACTOR, publication_id, plan.id),
        harness.service.plan(ACTOR, publication_id),
    ):
        with pytest.raises(ConflictError, match=f"new object ID {OTHER_IDENTITY}"):
            await attempt
    assert harness.apim.written == {}


@pytest.mark.parametrize(
    ("meanwhile", "message"),
    [([], "doesn't list"), ([OTHER_ACCOUNT], "service account changed")],
)
async def test_a_gateway_changed_while_apply_runs_its_checks_is_refused(
    meanwhile: list[str], message: str, confirmed: None
) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    plan = await harness.service.plan(ACTOR, publication_id)

    async def change() -> None:
        await _cover(
            harness,
            *(_ticked(harness.gateway_id, APIM_PRINCIPAL_ID, account) for account in meanwhile),
        )

    with pytest.raises(ConflictError, match=message):
        await harness.service.apply(ACTOR, publication_id, plan.id, authorize=change)
    assert harness.apim.written == {}
    # Nothing was started, so a later Apply isn't held up.
    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID))
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors


async def test_a_new_service_account_needs_a_new_review(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    plan = await harness.service.plan(ACTOR, publication_id)
    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID, OTHER_ACCOUNT))
    with pytest.raises(ConflictError, match="changed after the plan was produced"):
        await harness.service.apply(ACTOR, publication_id, plan.id)
    assert harness.apim.written == {}


def _signed_in_as(harness: KeyHarness, api_name: str) -> str:
    """The service account in the policy the gateway runs."""

    policy = str(harness.apim.written[f"apis/{api_name}/policies/policy"]["properties"]["value"])
    [account] = re.findall(r'"service_account_id", "([^"]+)"', policy)
    return account


async def _let_someone_call(harness: KeyHarness, model_api_id: str) -> None:
    directory, entitlements = harness.service._directory, harness.service._entitlements
    assert directory is not None and entitlements is not None
    gateways = harness.world.gateway_repository
    person = await DirectoryService(
        directory, gateway_repository=gateways, entitlement_repository=entitlements
    ).create_principal(
        ACTOR, PrincipalCreate(object_id=OTHER_IDENTITY, kind="user", label="A fictional caller")
    )
    await EntitlementService(
        entitlements, directory_repository=directory, gateway_repository=gateways,
        endpoint_repository=harness.world.endpoint_repository,
    ).create_entitlement(ACTOR, EntitlementCreate(
        subject=EntitlementSubject(kind="user", id=person.id),
        resource=EntitlementResource(kind="modelApi", id=model_api_id),
    ))


async def test_a_live_models_service_account_can_be_changed(confirmed: None) -> None:
    """The gateway still runs the old one, which is MOSAIC's own policy and not someone's edit."""

    harness = await _harness()
    publication_id = await _publish(harness)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    live = await harness.service.get_publication(ACTOR, publication_id)
    assert _signed_in_as(harness, live.api_name) == ACCOUNT

    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID, OTHER_ACCOUNT))
    plan = await harness.service.plan(ACTOR, publication_id)

    assert plan.review is not None
    [change] = [item for item in plan.review.changes if item.category == "Authentication"]
    assert change.label == "OpenAI service account ID"
    assert (change.before, change.after) == (ACCOUNT, OTHER_ACCOUNT)
    # Until it's applied, the gateway signs in as before.
    assert _signed_in_as(harness, live.api_name) == ACCOUNT
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert _signed_in_as(harness, live.api_name) == OTHER_ACCOUNT
    # And the one after that starts from the new one.
    assert await harness.service.plan(ACTOR, publication_id)


async def test_a_policy_someone_else_changed_is_still_refused(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    live = await harness.service.get_publication(ACTOR, publication_id)
    policy = harness.apim.written[f"apis/{live.api_name}/policies/policy"]["properties"]
    policy["value"] = str(policy["value"]).replace(ACCOUNT, "svc_acct_typed_by_hand")
    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID, OTHER_ACCOUNT))
    with pytest.raises(ValidationError, match="custom or changed policy"):
        await harness.service.plan(ACTOR, publication_id)


async def test_a_change_that_fails_leaves_the_old_account_and_can_be_tried_again(
    confirmed: None,
) -> None:
    harness = await _harness()
    publication_id = await _publish(harness)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    live = await harness.service.get_publication(ACTOR, publication_id)
    assert live.model_api_id is not None
    await _let_someone_call(harness, live.model_api_id)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED

    await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID, OTHER_ACCOUNT))
    path = f"apis/{live.api_name}/policies/policy"
    harness.apim.refuse_policy_containing(path, OTHER_ACCOUNT)
    run = await harness.apply(publication_id)

    assert run.status == PublishRunStatus.ROLLED_BACK
    kept = await harness.service.get_publication(ACTOR, publication_id)
    assert kept.status == PublicationStatus.ROLLED_BACK
    assert _signed_in_as(harness, live.api_name) == ACCOUNT
    harness.apim.refused_text.clear()
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert _signed_in_as(harness, live.api_name) == OTHER_ACCOUNT


def test_what_a_failed_apply_falls_back_to_records_the_account_it_signs_in_as() -> None:
    """A restricted policy is rendered with today's settings, and a denied one with its own."""

    before = _snapshot().model_copy(update={"open_ai_sign_in": SIGN_IN})
    moved = SIGN_IN.model_copy(update={"service_account_id": OTHER_ACCOUNT})
    target = before.model_copy(update={"version": 2, "open_ai_sign_in": moved})
    publication = _publication().model_copy(
        update={"applied_access": before, "access_state": "applied"}
    )
    assert safe_access_snapshot(publication, target).open_ai_sign_in == moved
    assert denied_access_snapshot(before).open_ai_sign_in == SIGN_IN


def test_what_was_applied_for_an_endpoint_with_a_key_is_stored_as_before() -> None:
    stored = _snapshot().model_dump(mode="json", by_alias=True)
    assert "openAiSignIn" not in stored
    assert ModelAccessSnapshot.model_validate(stored).open_ai_sign_in is None


async def test_a_consumption_gateway_cant_keep_the_token_so_it_is_refused(
    confirmed: None,
) -> None:
    harness = await _harness(ticked=None, sku="Consumption")
    [refused] = [
        item for item in await harness.service.publishable_models(ACTOR, harness.gateway_id)
        if item.model_endpoint_id == harness.endpoint_id
    ]
    assert (refused.publishable, refused.reviewable) == (False, False)
    assert refused.unpublishable_reason == NO_CACHE_MESSAGE
    with pytest.raises(ValidationError, match="no built-in cache"):
        await _publish(harness)
    with pytest.raises(ValidationError, match="no built-in cache"):
        await _cover(harness, _ticked(harness.gateway_id, APIM_PRINCIPAL_ID))
    assert harness.apim.written == {}


@pytest.mark.parametrize("proven", [False, True])
async def test_a_record_with_neither_a_key_nor_settings_never_gets_the_azure_token(
    proven: bool, request: pytest.FixtureRequest
) -> None:
    if proven:
        request.getfixturevalue("confirmed")
    harness = await _harness()
    publication_id = await _publish(harness)
    emptied = await _overwrite(harness.world, harness.endpoint_id, open_ai=None)
    assert emptied.sign_in() == "incompleteFederation"
    with pytest.raises(ValidationError, match="never sends the gateway's Azure identity"):
        await harness.service.plan(ACTOR, publication_id)


async def test_an_azure_government_gateway_is_warned_and_not_refused() -> None:
    harness = await _harness()
    _overwrite_gateway(harness, azure_cloud="government")
    await _overwrite(harness.world, harness.endpoint_id, azure_cloud="government")
    plan = await harness.service.plan(ACTOR, await _publish(harness))
    assert GOVERNMENT_NOTICE in plan.warnings
    assert len([item for item in plan.warnings if "leave Azure Government" in item]) == 1
    assert "hasn't been tested from an Azure Government gateway" in GOVERNMENT_NOTICE


# -- pools ----------------------------------------------------------------------------------------


async def test_a_pool_neither_offers_nor_takes_a_keyless_endpoint() -> None:
    estate = Estate()
    await estate.setup()
    member = _member("openai-keyless", "gpt-4o")
    endpoint = _with_gateways().model_copy(
        update={
            "id": member["model_endpoint_id"],
            "tenant_id": POOL_ACTOR.tenant_id,
            "environment": "development",
            "declared_deployments": [
                DeclaredDeployment(
                    deployment_name="gpt-4o", model_name="gpt-4o", api_shape=ApiShape.OPENAI_CHAT
                )
            ],
        }
    )
    estate.endpoint_repository.endpoints[endpoint.id] = endpoint
    candidates = await estate.service.candidates(POOL_ACTOR, estate.gateway_id)
    assert candidates.models and endpoint.id not in candidates.model_dump_json()
    azure = _gpt4o("foundry-east")["members"]
    with pytest.raises(ValidationError, match="can't use Gemini, OpenAI"):
        await estate.create("Chat", _model(*azure, member))
