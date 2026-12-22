"""Publishing Gemini on Vertex AI, with its runtime proofs confirmed for the test.

As with the OpenAI-compatible tests, confirming the proofs here only opens the path behind the
gate. No Google account, token or gateway is involved.
"""

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest
from mosaic_api.domain import (
    ApiShape,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelProvider,
    PublishRunStatus,
    VertexConfiguration,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.generative_protocols import (
    NATIVE_PART_OBJECTS,
    NATIVE_REQUEST_FIELDS,
    VERTEX_MODEL,
    VERTEX_ORIGIN,
    publication_blockers,
)
from test_external_chat_publishing import GOVERNED, _publication, _snapshot
from test_generative_contracts import vertex_payload
from test_key_endpoints import ACTOR
from test_key_publishing import TOKENS, KeyHarness

VERTEX = VertexConfiguration.model_validate(vertex_payload()["vertex"])
ROUTE = (
    "/v1/projects/fictional-project/locations/us/publishers/google/models/gemini-3.8-flash:"
)


@pytest.fixture
def confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record="offline-test") for p in generative_protocols.RUNTIME_PROOFS),
    )


def _vertex_publication(**overrides: object):  # type: ignore[no-untyped-def]
    return _publication(
        **{
            "deployment_name": VERTEX_MODEL,
            "provider": ModelProvider.GOOGLE_VERTEX,
            "api_shape": ApiShape.VERTEX_GEMINI,
            "backend_key_name": None,
            "vertex": VERTEX,
            **overrides,
        }
    )


async def _harness() -> KeyHarness:
    harness = KeyHarness(governed=True)
    await harness.setup()
    gateways = harness.world.gateway_repository.gateways
    gateways[harness.gateway_id] = gateways[harness.gateway_id].model_copy(
        update={"environment": "development"}
    )
    saved = await harness.world.service.register(
        ACTOR, ModelEndpointCreate.model_validate(vertex_payload())
    )
    harness.endpoint_id = saved.id
    return harness


def test_the_policy_writes_googles_address_and_signs_in_after_every_check() -> None:
    policy = render_governed_policy(_vertex_publication(), _snapshot())
    fragment = ET.fromstring(policy.fragment_xml)

    routes = {
        str(when.get("condition")): when.find("rewrite-uri").attrib  # type: ignore[union-attr]
        for when in fragment.findall("choose/when")
        if when.find("rewrite-uri") is not None
    }
    assert routes == {
        '@(context.Operation.Id == "generate-content")': {
            "template": ROUTE + "generateContent",
            "copy-unmatched-params": "false",
        },
        '@(context.Operation.Id == "stream-generate-content")': {
            "template": ROUTE + "streamGenerateContent?alt=sse",
            "copy-unmatched-params": "false",
        },
    }
    # The fragment authorizes, limits and strips credentials. Only then does the API policy sign in.
    assert "llm-token-limit" in [element.tag for element in fragment]
    api = ET.fromstring(policy.api_policy_xml)
    inbound = api.find("inbound")
    assert inbound is not None
    assert [element.tag for element in inbound] == [
        "base",
        "include-fragment",
        "cache-lookup-value",
        "choose",
        "set-header",
    ]
    assert inbound[-1].attrib == {"name": "Authorization", "exists-action": "override"}
    deleted = {
        str(element.get("name")).casefold()
        for element in fragment
        if element.tag == "set-header" and element.get("exists-action") == "delete"
    }
    assert {
        "authorization",
        "api-key",
        "x-api-key",
        "x-goog-api-key",
        "x-goog-user-project",
        "cookie",
        "ocp-apim-subscription-key",
    } <= deleted
    # The gateway's Azure token is only ever written to a variable, never sent to the model.
    assert fragment.find(".//authentication-managed-identity") is None
    [identity] = api.iter("authentication-managed-identity")
    assert identity.get("output-token-variable-name") == "mosaic-exchange-subject"
    assert policy.unrecognized_elements == []
    summaries = " ".join(facet.summary for facet in policy.facets)
    assert "Signs in to Google with the gateway's own identity" in summaries
    assert summaries.count("which sign-in step failed") == 1
    backend = api.find("backend")
    assert backend is not None and backend[0].attrib == {
        "buffer-response": "false",
        "follow-redirects": "false",
    }


def test_the_gateway_guard_holds_requests_to_the_offline_contract() -> None:
    policy = html.unescape(render_governed_policy(_vertex_publication(), _snapshot()).fragment_xml)
    allowed = re.search(r"var allowed = new \[\] \{ ([^}]+) \};", policy)
    assert allowed is not None
    assert tuple(json.loads(f"[{allowed[1]}]")) == NATIVE_REQUEST_FIELDS
    assert 'item.Name != "functionDeclarations"' in policy
    assert 'mime != "image/png" && mime != "image/jpeg"' in policy
    for kind, fields in NATIVE_PART_OBJECTS.items():
        names = ", ".join(json.dumps(field) for field in fields)
        assert f'var {kind} = part["{kind}"];' in policy
        assert f"!new [] {{ {names} }}.Contains(item.Name)" in policy
    # Instructions are held to the same rules as the conversation.
    assert 'var system = body["systemInstruction"];' in policy
    assert "if (system != null) { turns.Add(system); }" in policy
    assert "foreach (var content in turns)" in policy


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"provider": ModelProvider.AZURE_OPENAI, "api_shape": ApiShape.AZURE_OPENAI},
        {"provider": ModelProvider.AZURE_AI_FOUNDRY, "api_shape": ApiShape.ANTHROPIC_MESSAGES},
        {
            "provider": ModelProvider.OPENAI_COMPATIBLE,
            "api_shape": ApiShape.OPENAI_CHAT,
            "backend_key_name": "fictional-key",
        },
    ],
)
def test_no_fragment_uses_a_cached_value(overrides: dict[str, object]) -> None:
    """API Management refuses a fragment that holds ``cache-lookup-value``."""

    vertex = {} if not overrides else {"vertex": None}
    policy = render_governed_policy(_vertex_publication(**vertex, **overrides), _snapshot())
    for name in ("cache-lookup-value", "cache-store-value", "send-request"):
        assert f"<{name}" not in policy.fragment_xml
        assert (f"<{name}" in policy.api_policy_xml) is (not overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"vertex": None}, "Publish the model again"),
        ({"backend_key_name": "a-key"}, "without a key"),
        ({"vertex": VERTEX.model_copy(update={"entra_audience": None})}, "ID URI"),
    ],
)
def test_a_publication_that_cannot_sign_in_is_never_rendered(
    overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        render_governed_policy(_vertex_publication(**overrides), _snapshot())


async def test_apply_publishes_without_a_key_and_never_calls_google(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(
        VERTEX_MODEL, enforcement=TOKENS, governed_access=GOVERNED
    )
    plan = await harness.service.plan(ACTOR, publication_id)
    assert plan.executable is True
    assert "leave Azure for Google Cloud." in plan.warnings[0]
    run = await harness.service.apply(ACTOR, publication_id, plan.id)
    await harness.service.wait_for_idle()

    result = await harness.service.get_run(ACTOR, run.id)
    assert result.status == PublishRunStatus.SUCCEEDED, result.errors
    publication = await harness.service.get_publication(ACTOR, publication_id)
    backend = harness.apim.written[f"backends/{publication.backend_name}"]["properties"]
    assert backend["url"] == VERTEX_ORIGIN
    assert backend["tls"]["validateCertificateName"] is True
    assert f"namedValues/{publication.backend_name}-key" not in harness.apim.written
    assert {item.name for item in publication.resources if item.kind == "apiOperation"} == {
        "generate-content",
        "stream-generate-content",
    }
    checked = await harness.world.service.preflight(ACTOR, harness.endpoint_id)
    assert "Only the gateway can sign in" in (checked.access.message or "")
    assert checked.access.checked_at is not None and checked.access.can_read is False


async def test_a_gateway_with_no_identity_cannot_sign_in(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(
        VERTEX_MODEL, enforcement=TOKENS, governed_access=GOVERNED
    )
    gateways = harness.world.gateway_repository.gateways
    gateway = gateways[harness.gateway_id]
    gateways[harness.gateway_id] = gateway.model_copy(
        update={
            "capabilities": gateway.capabilities.model_copy(
                update={"identity_observed": True, "principal_id": None}
            )
        }
    )
    with pytest.raises(ValidationError, match="signs in to Google with its managed identity"):
        await harness.service.plan(ACTOR, publication_id)


async def test_changed_google_settings_need_a_new_publication(confirmed: None) -> None:
    harness = await _harness()
    publication_id = await harness.publish(
        VERTEX_MODEL, enforcement=TOKENS, governed_access=GOVERNED
    )
    endpoints = harness.world.endpoint_repository.endpoints
    endpoint: ModelEndpoint = endpoints[harness.endpoint_id]
    endpoints[harness.endpoint_id] = endpoint.model_copy(
        update={"vertex": VERTEX.model_copy(update={"entra_audience": "api://another"})}
    )
    with pytest.raises(ConflictError, match="Google settings changed"):
        await harness.service.plan(ACTOR, publication_id)


def test_registration_needs_the_audience_but_older_records_still_load(confirmed: None) -> None:
    payload = vertex_payload()
    del payload["vertex"]["entraAudience"]
    with pytest.raises(ValueError, match="entraAudience"):
        ModelEndpointCreate.model_validate(payload)
    older = VertexConfiguration.model_validate(payload["vertex"])
    assert older.sign_in() == "incompleteFederation"
    assert "register it again" in " ".join(publication_blockers("googleVertex", older.sign_in()))
    with pytest.raises(ValueError):
        VertexConfiguration.model_validate(
            {**vertex_payload()["vertex"], "entraAudience": "https://management.azure.com"}
        )
