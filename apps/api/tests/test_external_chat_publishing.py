"""Publishing an OpenAI-compatible endpoint, with its runtime proofs confirmed for the test.

What a real deployment may apply follows the evidence in docs/verification.md. These tests confirm
the proofs themselves, so they don't depend on it, and exercise the path behind the gate against
the API Management double. They are not evidence about a real gateway.
"""

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest
from key_vault_double import SECRET_URI
from mosaic_api.domain import (
    ApiShape,
    CapabilitySupport,
    EntitlementSubject,
    GatewayTier,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelEndpointCreate,
    ModelProvider,
    Publication,
    PublicationStatus,
    PublishedResourceKind,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.apim.policy_capabilities import policy_support_on_tier
from mosaic_api.integrations.generative_protocols import CHAT_REQUEST_FIELDS, publication_blockers
from test_key_endpoints import ACTOR, KEY
from test_key_publishing import GATEWAY_KEY, TOKENS, KeyHarness, forwarded

MODEL = "fictional/Model-1"
BASE = "https://models.example.com/openai/v1"
API = "mosaic-fictional-chat-fictional-model-1"
GOVERNED = ModelAccessSettings(keys_enabled=True, entra_enabled=False)


@pytest.fixture
def confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(
            replace(proof, record="offline-test") if proof.shape == "openAiChat" else proof
            for proof in generative_protocols.RUNTIME_PROOFS
        ),
    )


async def _harness(endpoint: str = BASE, *, environment: str = "development") -> KeyHarness:
    harness = KeyHarness(governed=True)
    await harness.setup()
    gateway = harness.world.gateway_repository.gateways[harness.gateway_id]
    harness.world.gateway_repository.gateways[harness.gateway_id] = gateway.model_copy(
        update={"environment": environment}
    )
    saved = await harness.world.service.register(
        ACTOR,
        ModelEndpointCreate.model_validate(
            {
                "provider": "openAiCompatible",
                "compatibleChat": True,
                "name": "Fictional chat",
                "endpoint": endpoint,
                "environment": "development",
                "credentialSecretUri": SECRET_URI,
                "deployments": [
                    {"deploymentName": MODEL, "modelName": MODEL, "apiShape": "openAiChat"}
                ],
            }
        ),
    )
    harness.endpoint_id = saved.id
    return harness


def _publication(**overrides: object) -> Publication:
    return Publication.model_validate(
        {
            "id": "publication",
            "tenant_id": "tenant-test",
            "gateway_id": "gateway",
            "model_endpoint_id": "endpoint",
            "deployment_name": MODEL,
            "provider": ModelProvider.OPENAI_COMPATIBLE,
            "api_shape": ApiShape.OPENAI_CHAT,
            "shape_version": "1.0",
            "display_name": "Fictional",
            "api_name": API,
            "api_path": "mosaic/fictional",
            "backend_name": API,
            "backend_key_name": f"{API}-key",
            "fragment_name": API,
            "product_name": API,
            "subscription_name": API,
            **overrides,
        }
    )


def _snapshot() -> ModelAccessSnapshot:
    return ModelAccessSnapshot(
        version=1,
        settings=GOVERNED,
        publication_enforcement=TOKENS,
        grants=[
            ModelAccessGrant(
                entitlement_id="grant",
                enabled=True,
                intent_digest="digest",
                subject=EntitlementSubject(kind="user", id="person"),
                object_id="11111111-1111-1111-1111-111111111111",
                display_name="Fictional person",
                subscription_name="mosaic-grant",
                cost_center_id="costcenter",
                cost_center_code="CC-1",
            )
        ],
    )


def test_the_policy_sends_only_the_gateways_key_to_the_one_route() -> None:
    policy = render_governed_policy(_publication(), _snapshot())
    fragment = ET.fromstring(policy.fragment_xml)

    headers, removed_query = forwarded(policy.fragment_xml, {f"{API}-key": GATEWAY_KEY})

    assert headers["authorization"] == f"Bearer {GATEWAY_KEY}"
    assert not any(value.startswith("caller") for value in headers.values())
    assert "Bearer caller-token" not in headers.values()
    assert removed_query == {"subscription-key", "api-key"}
    deleted = [
        str(element.get("name")).casefold()
        for element in fragment.findall("set-header")
        if element.get("exists-action") == "delete"
    ]
    assert len(deleted) == len(set(deleted))
    assert {
        "x-goog-api-key",
        "openai-organization",
        "openai-project",
        "cookie",
        "proxy-authorization",
    } <= set(deleted)
    rewrite = fragment.find("rewrite-uri")
    assert rewrite is not None and rewrite.attrib == {
        "template": "/chat/completions",
        "copy-unmatched-params": "false",
    }
    statements = [element.tag for element in fragment]
    key_at = next(
        index
        for index, element in enumerate(fragment)
        if element.tag == "set-header" and element.get("exists-action") == "override"
    )
    # The key is attached after every check and limit, and nothing later touches a header.
    assert "choose" not in statements[key_at:] and "llm-token-limit" not in statements[key_at:]
    assert "set-header" not in statements[key_at + 1 :]
    assert fragment.find("authentication-managed-identity") is None
    assert fragment.find("llm-token-limit") is not None
    assert fragment.find("llm-emit-token-metric") is not None
    assert policy.unrecognized_elements == []


def test_the_gateway_forwards_once_unbuffered_and_never_follows_a_redirect() -> None:
    policy = render_governed_policy(_publication(), _snapshot())
    root = ET.fromstring(policy.api_policy_xml)
    backend = root.find("backend")
    assert backend is not None and [element.tag for element in backend] == ["forward-request"]
    assert backend[0].attrib == {"buffer-response": "false", "follow-redirects": "false"}
    outbound = root.find("outbound")
    assert outbound is not None
    assert {element.get("name") for element in outbound.findall("set-header")} >= {
        "Location",
        "Set-Cookie",
    }
    status = outbound.find("choose/when/return-response/set-status")
    assert status is not None and status.get("code") == "502"
    body = outbound.findtext("choose/when/return-response/set-body") or ""
    assert json.loads(body)["error"]["type"] == "api_error"
    summary = " ".join(facet.summary for facet in policy.facets)
    assert "Redirects are refused" in summary
    assert "only chat completions within the declared contract" in summary


def test_the_gateway_guard_holds_requests_to_the_offline_contract() -> None:
    policy = html.unescape(render_governed_policy(_publication(), _snapshot()).fragment_xml)
    allowed = re.search(r"var allowed = new \[\] \{ ([^}]+) \};", policy)
    assert allowed is not None
    assert tuple(json.loads(f"[{allowed[1]}]")) == CHAT_REQUEST_FIELDS
    assert 'url.StartsWith("data:image/png;base64,", StringComparison.Ordinal)' in policy
    assert '(string)tool["type"] != "function"' in policy
    assert f'"{MODEL}", StringComparison.Ordinal' in policy
    # A provider's own search and tool switches are not Chat Completions fields.
    assert not {"web_search_options", "search_parameters", "plugins"} & set(CHAT_REQUEST_FIELDS)


def test_a_chat_publication_without_a_vault_key_is_never_rendered() -> None:
    with pytest.raises(ValidationError, match="never sends the gateway's Azure identity"):
        render_governed_policy(_publication(backend_key_name=None), _snapshot())


async def test_apply_writes_a_verified_backend_and_never_sees_the_key(confirmed: None) -> None:
    assert publication_blockers("openAiCompatible") == ()
    harness = await _harness()
    publication_id = await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)

    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is True and plan.execution_blocked_reasons == []
    assert [check.state for check in plan.execution_checks] == ["confirmed"] * 3
    assert any("doesn't send the key to the provider" in warning for warning in plan.warnings)
    assert "never follows a redirect" in str(plan.facets)
    assert plan.warnings[0].startswith(
        "Prompts, images and function messages leave Azure for models.example.com."
    )
    run = await harness.service.apply(ACTOR, publication_id, plan.id)
    await harness.service.wait_for_idle()

    result = await harness.service.get_run(ACTOR, run.id)
    assert result.status == PublishRunStatus.SUCCEEDED, result.errors
    publication = await harness.service.get_publication(ACTOR, publication_id)
    assert publication.status == PublicationStatus.PUBLISHED
    backend = harness.apim.written[f"backends/{publication.backend_name}"]["properties"]
    assert backend["url"] == BASE
    assert backend["tls"] == {"validateCertificateChain": True, "validateCertificateName": True}
    operations = [
        item for item in publication.resources if item.kind == PublishedResourceKind.API_OPERATION
    ]
    assert [item.name for item in operations] == ["chat-completions"]
    assert KEY not in json.dumps(harness.apim.http_calls)


async def test_a_backend_the_gateway_changes_fails_the_apply(
    confirmed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _harness()
    publication_id = await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)
    publication = await harness.service.get_publication(ACTOR, publication_id)
    segment = f"backends/{publication.backend_name}"
    resource = harness.apim._written_resource

    def without_tls(suffix: str) -> dict[str, object]:
        found = resource(suffix)
        if suffix == segment:
            return {**found, "properties": {**found["properties"], "tls": None}}
        return found

    monkeypatch.setattr(harness.apim, "_written_resource", without_tls)

    run = await harness.apply(publication_id)

    assert run.status != PublishRunStatus.SUCCEEDED
    assert any("won't send a key through it" in (step.error or "") for step in run.steps)
    assert f"policyFragments/{publication.fragment_name}" not in harness.apim.written


async def test_limits_are_required_once_the_format_can_be_applied(
    confirmed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _harness()
    with pytest.raises(ValidationError, match="Token enforcement is required"):
        await harness.publish(MODEL, governed_access=GOVERNED)
    # A draft saved without limits while the format was blocked can't slip past the review.
    with monkeypatch.context() as blocked:
        blocked.setattr(
            generative_protocols,
            "RUNTIME_PROOFS",
            tuple(replace(p, record=None) for p in generative_protocols.RUNTIME_PROOFS),
        )
        publication_id = await harness.publish(MODEL, governed_access=GOVERNED)
        assert (await harness.service.plan(ACTOR, publication_id)).executable is False
    with pytest.raises(ValidationError, match="Token enforcement is required"):
        await harness.service.plan(ACTOR, publication_id)


def test_recorded_evidence_opens_compatible_chat_and_nothing_else() -> None:
    """As shipped, with no test fixture: the gate follows the verification record."""

    assert publication_blockers("openAiCompatible") == ()
    assert len(publication_blockers("googleVertex", "workloadIdentityFederation")) == 3


async def test_a_blocked_review_cannot_be_applied_after_the_proofs_are_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = await _harness()
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record=None) for p in generative_protocols.RUNTIME_PROOFS),
    )
    publication_id = await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)
    plan = await harness.service.plan(ACTOR, publication_id)
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record="offline-test") for p in generative_protocols.RUNTIME_PROOFS),
    )
    with pytest.raises(ValidationError, match="offline review cannot be applied"):
        await harness.service.apply(ACTOR, publication_id, plan.id)
    assert harness.apim.write_paths("PUT") == []


async def test_the_gateway_must_stay_in_the_endpoints_environment(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"environment": "test"}
    )
    with pytest.raises(ConflictError):
        await harness.service.plan(ACTOR, publication_id)
    offered = {
        item.deployment_name: item
        for item in await harness.service.publishable_models(ACTOR, harness.gateway_id)
    }
    assert offered[MODEL].publishable is False and offered[MODEL].reviewable is False
    assert "same environment" in (offered[MODEL].unpublishable_reason or "")


async def test_a_custom_inherited_policy_is_not_bypassed(confirmed: None) -> None:
    harness = await _harness()
    harness.apim.written["policies/policy"] = {
        "properties": {
            "value": "<policies><inbound /><backend><retry condition='@(true)' count='3' "
            "interval='1'><forward-request /></retry></backend><outbound /><on-error /></policies>"
        }
    }
    publication_id = await harness.publish(MODEL, enforcement=TOKENS, governed_access=GOVERNED)
    with pytest.raises(ValidationError, match="before publishing OpenAI-compatible"):
        await harness.service.plan(ACTOR, publication_id)


async def test_a_proven_endpoint_checks_the_vault_and_never_the_provider(confirmed: None) -> None:
    harness = await _harness()
    saved = await harness.world.service.get_endpoint(ACTOR, harness.endpoint_id)
    assert saved.access.message is None and saved.access.checked_at is None
    harness.world.probes.clear()

    checked = await harness.world.service.preflight(ACTOR, harness.endpoint_id)

    assert "doesn't send the key to the provider" in (checked.access.message or "")
    assert checked.access.can_read is False
    assert harness.world.probes == []
    [runtime] = checked.runtime_access
    assert runtime.gateway_id == harness.gateway_id and runtime.can_invoke is True


async def test_an_upgrade_replaces_a_saved_blocker(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = await _harness()
    records = generative_protocols.RUNTIME_PROOFS
    monkeypatch.setattr(
        generative_protocols, "RUNTIME_PROOFS", tuple(replace(p, record=None) for p in records)
    )
    before = await harness.world.service.get_endpoint(ACTOR, harness.endpoint_id)
    assert "Not proven" in (before.access.message or "")
    monkeypatch.setattr(
        generative_protocols, "RUNTIME_PROOFS", tuple(replace(p, record="x") for p in records)
    )
    [after] = [
        item
        for item in await harness.world.service.list_endpoints(ACTOR)
        if item.id == harness.endpoint_id
    ]
    assert "Not proven" not in (after.access.message or "")


async def test_one_address_is_registered_once_whatever_its_spelling() -> None:
    harness = await _harness("https://models.example.com")
    for spelling in ("https://models.example.com/v1", "https://MODELS.example.com/v1/"):
        with pytest.raises(ConflictError, match="exact environment"):
            await harness.world.service.register(
                ACTOR,
                ModelEndpointCreate.model_validate(
                    {
                        "provider": "openAiCompatible",
                        "compatibleChat": True,
                        "endpoint": spelling,
                        "environment": "development",
                        "credentialSecretUri": SECRET_URI,
                    }
                ),
            )


def test_token_policies_follow_the_tier_only_when_a_gateway_has_counted(confirmed: None) -> None:
    for policy in ("llm-token-limit", "llm-emit-token-metric"):
        assert (
            policy_support_on_tier(policy, ApiShape.OPENAI_CHAT, GatewayTier.CLASSIC)
            == CapabilitySupport.AVAILABLE
        )
        assert (
            policy_support_on_tier(policy, ApiShape.VERTEX_GEMINI, GatewayTier.V2)
            == CapabilitySupport.UNKNOWN
        )
    assert (
        policy_support_on_tier("llm-token-limit", ApiShape.OPENAI_CHAT, GatewayTier.CONSUMPTION)
        == CapabilitySupport.UNAVAILABLE
    )


def test_unsupported_vertex_sign_in_stays_blocked_whatever_is_proven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record="x") for p in generative_protocols.RUNTIME_PROOFS),
    )
    assert publication_blockers("googleVertex", "workloadIdentityFederation") == ()
    for mode in ("serviceAccountKey", "apiKey"):
        assert "can't be published" in " ".join(publication_blockers("googleVertex", mode))


