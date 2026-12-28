"""Approving a private model server for one self-hosted gateway, and publishing it there.

As shipped, Apply stays off for these servers until a live gateway proves them. Tests that go past
that gate confirm the proofs themselves, so they show MOSAIC's side of the path against the API
Management double. They are not evidence about a real gateway.
"""

import asyncio
import html
import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import timedelta

import pytest
from apim_double import RESOURCE_ID
from key_vault_double import SECRET_URI
from mosaic_api.domain import (
    EndpointAuthMode,
    Gateway,
    GatewayCreate,
    GatewayRuntimeChoice,
    GatewayUpdate,
    ModelAccessSettings,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointUpdate,
    PublicationCreate,
    PublicationUpdate,
    SelfHostedGateway,
    SelfHostedGatewayCreate,
    utc_now,
)
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.integrations import generative_protocols
from mosaic_api.integrations.chat_policy import PRIVATE_USAGE_NOTE
from mosaic_api.integrations.generative_protocols import publication_blockers
from mosaic_api.integrations.stream_usage import (
    STREAM_BODY_VARIABLE,
    STREAM_USAGE_NOTE,
    STREAM_USAGE_REFUSED,
)
from mosaic_api.repositories.observation_writes import (
    MODEL_ENDPOINT_AUTHORED_FIELDS,
    merge_observation,
)
from mosaic_api.services.model_access import (
    ENVIRONMENTS_SCOPE,
    endpoint_mutation_scope,
    gateway_mutation_scope,
)
from mosaic_api.services.self_hosted import (
    CERTIFICATE_WARNING,
    PRIVATE_CHAT_BOUNDARY_RULES,
    PRIVATE_CHAT_CHECKS,
    PRIVATE_CHAT_RULES,
    recorded_evidence,
)
from mosaic_api.services.telemetry import published_apis
from pydantic import ValidationError as SchemaError
from test_governed_lifecycle import ACTOR, PUBLICATION_ENFORCEMENT, USER, Harness
from test_key_publishing import GATEWAY_KEY, forwarded
from test_self_hosted_evidence import CLOSED, Runtime
from test_self_hosted_publishing import LOCAL, SERVICE_POLICY

MODEL = "fictional/Model-1"
HOST = "vllm.plant.internal:8443"
API = "mosaic-private-chat"
CERTIFICATE = "edge-client"
ENTRA_ONLY = ModelAccessSettings(keys_enabled=False, entra_enabled=True)
EVERYTHING = dict.fromkeys(PRIVATE_CHAT_CHECKS, "confirmed")
VLLM = {"server": "vllm", "protection": "apiKey"}
NIM_MTLS = {"server": "nim", "protection": "mutualTls", "clientCertificateId": CERTIFICATE}
NIM_NETWORK = {"server": "nim", "protection": "networkBoundary"}


def _confirm(monkeypatch: pytest.MonkeyPatch, record: str | None = "offline-test") -> None:
    monkeypatch.setattr(
        generative_protocols,
        "SELF_HOSTED_PROOFS",
        tuple(replace(proof, record=record) for proof in generative_protocols.SELF_HOSTED_PROOFS),
    )


@pytest.fixture
def confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    _confirm(monkeypatch)


class Plant:
    """A fictional site: one gateway service with two self-hosted gateways."""

    def __init__(self) -> None:
        self.harness = Harness()
        self.gateway: Gateway
        self.runtime: SelfHostedGateway
        self.other: SelfHostedGateway

    async def setup(self) -> "Plant":
        harness = self.harness
        harness.gateway_service._endpoints = harness.endpoints
        harness.apim.seed("policies/policy", {"properties": {"value": SERVICE_POLICY}})
        gateway = await harness.gateway_service.register(
            ACTOR, GatewayCreate(azure_resource_id=RESOURCE_ID)
        )
        await harness.gateway_service.sync_now(ACTOR, gateway.id)
        await harness.gateway_service.update(
            ACTOR, gateway.id, GatewayUpdate(management_mode="manage")
        )
        self.runtime = await self.add_runtime(gateway.id, "plant-edge", LOCAL)
        self.other = await self.add_runtime(
            gateway.id, "other-edge", "https://other.edge.example.test"
        )
        stored = harness.gateways.gateways[gateway.id]
        self.gateway = stored.model_copy(update={"environment": "development"})
        harness.gateways.gateways[gateway.id] = self.gateway
        self.certificate()
        harness.service._self_hosted_evidence = recorded_evidence(harness.gateways)
        return self

    async def add_runtime(self, gateway_id: str, name: str, ingress: str) -> SelfHostedGateway:
        self.harness.apim.seed_self_hosted(name)
        return await self.harness.gateway_service.register_self_hosted(
            ACTOR,
            gateway_id,
            SelfHostedGatewayCreate(
                gateway_name=name,
                image_version="2.13.2",
                image_digest=f"sha256:{'a' * 64}",
                ingress_origin=ingress,
            ),
        )

    def certificate(self, *, days: int = 200, status: str = "Success") -> None:
        self.harness.apim.seed(
            f"certificates/{CERTIFICATE}",
            {
                "properties": {
                    "subject": "CN=plant-edge",
                    "thumbprint": "0" * 40,
                    "expirationDate": (utc_now() + timedelta(days=days)).isoformat(),
                    "keyVault": {"lastStatus": {"code": status}},
                }
            },
        )

    def request(self, server: dict[str, str], **changes: object) -> ModelEndpointCreate:
        settings = {"runtimeId": self.runtime.id, "approvedAddress": HOST, **server}
        values: dict[str, object] = {
            "name": "Plant models",
            "endpoint": f"https://{HOST}",
            "environment": "development",
            "deployments": [
                {"deploymentName": MODEL, "modelName": MODEL, "apiShape": "openAiChat"}
            ],
        }
        if settings["protection"] == "apiKey":
            values["credentialSecretUri"] = SECRET_URI
        nested = changes.pop("selfHosted", {})
        return ModelEndpointCreate.model_validate(
            {**values, "selfHosted": {**settings, **nested}, **changes}  # type: ignore[dict-item]
        )

    async def register(self, server: dict[str, str], **changes: object) -> ModelEndpoint:
        return await self.harness.endpoint_service.register(ACTOR, self.request(server, **changes))

    async def publish(self, endpoint: ModelEndpoint, **changes: object) -> Runtime:
        values: dict[str, object] = {
            "gateway_id": self.gateway.id,
            "model_endpoint_id": endpoint.id,
            "deployment_name": MODEL,
            "api_name": API,
            "api_path": "private-chat",
            "enforcement": PUBLICATION_ENFORCEMENT,
            "governed_access": ENTRA_ONLY,
            "runtime_target": GatewayRuntimeChoice(kind="selfHosted", runtime_id=self.runtime.id),
        }
        publication = await self.harness.service.create(
            ACTOR, PublicationCreate.model_validate(values | changes)
        )
        self.harness.publication_id = publication.id
        return Runtime(self.harness, self.gateway.id, self.runtime, publication.id)

    def alter(self, endpoint_id: str, changes: dict[str, object]) -> None:
        """Change the stored record behind MOSAIC's back."""

        stored = self.harness.endpoints.endpoints
        stored[endpoint_id] = stored[endpoint_id].model_copy(update=changes)

    def fragment(self) -> str:
        written = self.harness.apim.written
        name = next(key for key in written if key.startswith("policyFragments/"))
        return str(written[name]["properties"]["value"])


@pytest.fixture
async def plant() -> Plant:
    return await Plant().setup()


# -- registering, which is approving ------------------------------------------------------------


async def test_registering_records_who_approved_which_address_for_which_gateway(
    plant: Plant,
) -> None:
    writes = len(plant.harness.apim.writes)
    endpoint = await plant.register(VLLM)

    settings = endpoint.self_hosted
    assert settings is not None
    assert (settings.runtime_id, settings.gateway_id) == (plant.runtime.id, plant.gateway.id)
    assert settings.approval.address == HOST
    assert settings.approval.runtime_id == plant.runtime.id
    assert settings.approval.approved_by == ACTOR.object_id
    assert str(endpoint.endpoint) == f"https://{HOST}/v1"
    assert endpoint.auth_mode == EndpointAuthMode.API_KEY and endpoint.compatible_chat
    event = next(
        item for item in plant.harness.endpoints.audit_events.values()
        if item.action == "modelEndpoint.registered"
    )
    assert event.actor_object_id == ACTOR.object_id
    assert event.details["approvedAddress"] == HOST
    assert event.details["selfHostedGateway"] == "plant-edge"
    # Saving an approval changes nothing in Azure.
    assert len(plant.harness.apim.writes) == writes


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"selfHosted": {"approvedAddress": None}}, f"Approve {HOST}"),
        ({"selfHosted": {"approvedAddress": "vllm.plant.internal"}}, "different address"),
        ({"selfHosted": {"approvedAddress": "vllm.plant.internal:443"}}, "different address"),
        ({"selfHosted": {"approvedAddress": "*.plant.internal:8443"}}, "different address"),
        ({"endpoint": "https://other.plant.internal:8443"}, "different address"),
        ({"endpoint": f"http://{HOST}"}, "HTTPS address"),
        ({"credentialSecretUri": None}, "Key Vault secret URI"),
        ({"apiKey": "k" * 32}, "Key Vault"),
        ({"selfHosted": {"protection": "networkBoundary"}}, "vLLM checks an API key"),
        ({"selfHosted": {"clientCertificateId": CERTIFICATE}}, "leave it out"),
        ({"provider": "azureOpenAi"}, "takes only its address"),
        ({"environment": None}, "environment"),
    ],
)
async def test_a_registration_that_leaves_something_out_is_refused(
    plant: Plant, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(SchemaError, match=message):
        plant.request(VLLM, **changes)


@pytest.mark.parametrize(
    "server",
    [
        {"server": "nim", "protection": "mutualTls"},
        {"server": "nim"},
        {"server": "nim", "protection": "none"},
        {"server": "other", "protection": "networkBoundary"},
        {**NIM_MTLS, "clientCertificateId": "../namedValues/x"},
    ],
)
async def test_a_server_without_a_key_must_say_what_protects_it(
    plant: Plant, server: dict[str, str]
) -> None:
    with pytest.raises((SchemaError, KeyError)):
        plant.request(server)


@pytest.mark.parametrize(
    "spelled",
    ["127.1", "2130706433", "0x7f000001", "10.1", "010.0.0.5", "10.0.0.5.", "１０.0.0.5"],  # noqa: RUF001
)
async def test_an_address_is_checked_as_it_was_typed(plant: Plant, spelled: str) -> None:
    """A URL parser would rewrite each of these to a plain address before anything looked."""

    with pytest.raises(SchemaError):
        plant.request(
            VLLM, endpoint=f"https://{spelled}:8443",
            selfHosted={"approvedAddress": "10.0.0.5:8443"},
        )


async def test_only_a_gateway_that_could_call_the_server_can_be_approved(plant: Plant) -> None:
    register = plant.harness.endpoint_service.register
    with pytest.raises(NotFoundError):
        await register(ACTOR, plant.request(VLLM, selfHosted={"runtimeId": "runtime-unknown"}))
    with pytest.raises(ValidationError, match="same environment"):
        await register(ACTOR, plant.request(VLLM, environment="production"))
    # A gateway sent to itself, or to its neighbour or parent, would call itself until it ran out.
    parent = str(plant.gateway.capabilities.gateway_url).rstrip("/")
    # So would one sent to any other gateway MOSAIC knows, whatever its domain is.
    elsewhere = "https://ai.contoso.com"
    plant.harness.gateways.gateways["gateway-elsewhere"] = plant.gateway.model_copy(update={
        "id": "gateway-elsewhere",
        "capabilities": plant.gateway.capabilities.model_copy(update={"gateway_url": elsewhere}),
    })
    for own in (LOCAL, plant.other.ingress_origin, parent, elsewhere):
        host = own.removeprefix("https://")
        # Azure's own names are refused as the request is read, the others once it's looked up.
        with pytest.raises((ValidationError, ValueError), match="gateway's own address"):
            await register(
                ACTOR,
                plant.request(VLLM, endpoint=own, selfHosted={"approvedAddress": f"{host}:443"}),
            )
    with pytest.raises(ValidationError, match="Azure AI address"):
        await register(
            ACTOR,
            plant.request(
                VLLM, endpoint="https://fictional.openai.azure.com",
                selfHosted={"approvedAddress": "fictional.openai.azure.com:443"},
            ),
        )
    assert plant.harness.endpoints.endpoints == {}


async def test_each_gateway_needs_its_own_approval(plant: Plant) -> None:
    first = await plant.register(VLLM)
    with pytest.raises(ConflictError, match="already registered"):
        await plant.register(VLLM)
    second = await plant.register(VLLM, selfHosted={"runtimeId": plant.other.id})
    assert second.id != first.id
    with pytest.raises(ValidationError, match="approved only for the self-hosted gateway plant"):
        await plant.publish(
            first,
            runtime_target=GatewayRuntimeChoice(kind="selfHosted", runtime_id=plant.other.id),
        )


async def test_a_gateway_with_an_approved_server_cannot_be_forgotten(plant: Plant) -> None:
    endpoint = await plant.register(VLLM)
    remove = plant.harness.gateway_service.remove_self_hosted
    with pytest.raises(ConflictError, match="Plant models is approved for this gateway only"):
        await remove(ACTOR, plant.gateway.id, plant.runtime.id)
    await remove(ACTOR, plant.gateway.id, plant.other.id)

    await plant.harness.endpoint_service.delete(ACTOR, endpoint.id)
    # Registering the server again is how its address or gateway changes, so it has to work.
    again = await plant.register(VLLM)
    assert again.credential_reference_id != endpoint.credential_reference_id
    await plant.harness.endpoint_service.delete(ACTOR, again.id)
    await remove(ACTOR, plant.gateway.id, plant.runtime.id)
    returned = await plant.add_runtime(plant.gateway.id, "plant-edge", LOCAL)
    assert returned.id == plant.runtime.id
    assert plant.harness.endpoints.endpoints == {}


async def test_protection_can_change_but_an_approval_cannot(plant: Plant) -> None:
    update = plant.harness.endpoint_service.update
    keyed = await plant.register(VLLM)
    network = ModelEndpointUpdate.model_validate({"selfHosted": {"protection": "networkBoundary"}})
    with pytest.raises(ValidationError, match="without a key"):
        await update(ACTOR, keyed.id, network)
    with pytest.raises(ValidationError, match="already uses this format"):
        await update(ACTOR, keyed.id, ModelEndpointUpdate(compatible_chat=True))
    await plant.harness.endpoint_service.delete(ACTOR, keyed.id)

    endpoint = await plant.register(NIM_MTLS)
    assert endpoint.auth_mode == EndpointAuthMode.NONE
    assert endpoint.credential_reference_id is None
    with pytest.raises(ValidationError, match="takes no key"):
        await update(
            ACTOR, endpoint.id,
            ModelEndpointUpdate.model_validate({"credentialSecretUri": SECRET_URI}),
        )
    with pytest.raises(ValidationError):
        await update(ACTOR, endpoint.id, ModelEndpointUpdate.model_validate({"selfHosted": None}))
    with pytest.raises(SchemaError):
        ModelEndpointUpdate.model_validate(
            {"selfHosted": {"protection": "networkBoundary", "approvedAddress": "10.0.0.9:443"}}
        )
    changed = await update(ACTOR, endpoint.id, network)
    assert changed.self_hosted is not None and endpoint.self_hosted is not None
    assert changed.self_hosted.protection == "networkBoundary"
    assert changed.self_hosted.client_certificate_id is None
    assert changed.self_hosted.approval == endpoint.self_hosted.approval
    event = list(plant.harness.endpoints.audit_events.values())[-1]
    assert event.action == "modelEndpoint.updated"
    assert event.details["protection"] == "networkBoundary"


async def test_a_late_check_cannot_bring_back_earlier_settings(plant: Plant) -> None:
    before = await plant.register(NIM_MTLS)
    after = await plant.harness.endpoint_service.update(
        ACTOR, before.id,
        ModelEndpointUpdate.model_validate({"selfHosted": {"protection": "networkBoundary"}}),
    )
    merged = merge_observation(after, before, MODEL_ENDPOINT_AUTHORED_FIELDS)
    assert merged.self_hosted == after.self_hosted


async def test_checking_access_never_contacts_the_server(
    plant: Plant, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await plant.register(NIM_NETWORK)
    for record in (None, "offline-test"):
        _confirm(monkeypatch, record)
        checked = await plant.harness.endpoint_service.preflight(ACTOR, endpoint.id)
        assert checked.access.checked_at is None and checked.runtime_access == []
        assert "MOSAIC can't reach this server" in checked.capabilities.notes[0]
    with pytest.raises(ConflictError, match="Declare exact model IDs"):
        await plant.harness.endpoint_service.start_sync(ACTOR, endpoint.id)


# -- as shipped ---------------------------------------------------------------------------------


def test_public_evidence_opens_nothing_private() -> None:
    """The gate as shipped, with no fixture. It opens only when a live proof is recorded."""

    # Every check for these two is recorded, including the one for streamed calls to the OpenAI API.
    assert publication_blockers("openAiCompatible") == publication_blockers("openAi") == ()
    for protection, expected in (("apiKey", 4), ("mutualTls", 4), ("networkBoundary", 3)):
        blockers = publication_blockers("openAiCompatible", None, protection)
        assert len(blockers) == expected
        assert all("Not proven on a self-hosted gateway" in reason for reason in blockers)
        # The same step has to be shown again here, whatever a gateway in Azure did.
        assert any("streamed calls report their tokens" in reason for reason in blockers)


@pytest.mark.parametrize("server", [VLLM, NIM_MTLS, NIM_NETWORK])
async def test_a_review_says_what_would_happen_and_apply_is_refused(
    plant: Plant, server: dict[str, str]
) -> None:
    endpoint = await plant.register(server)
    offered = next(
        item
        for item in await plant.harness.service.publishable_models(ACTOR, plant.gateway.id)
        if item.deployment_name == MODEL
    )
    assert offered.reviewable and not offered.publishable
    assert offered.self_hosted_runtime_id == plant.runtime.id
    runtime = await plant.publish(endpoint)
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)

    assert plan.executable is False and plan.steps == []
    assert plan.review is not None
    fields = {item.label: item.value for item in plan.review.target.fields}
    assert fields["Calls go to"] == f"POST https://{HOST}/v1/chat/completions"
    assert fields["Approved address"] == HOST
    assert fields["Self-hosted gateway"] == "plant-edge"
    assert fields["Model server"] == ("vLLM" if server is VLLM else "NVIDIA NIM")
    assert ("Client certificate in API Management" in fields) == (server is NIM_MTLS)
    assert plan.warnings[0].startswith("The self-hosted gateway plant-edge sends prompts")
    assert "leave Azure" not in " ".join(plan.warnings)
    # The gateway asks for a stream's token counts, so callers aren't told to.
    assert STREAM_USAGE_NOTE in plan.warnings and PRIVATE_USAGE_NOTE in plan.warnings
    assert "Ask for usage when you stream" not in " ".join(plan.warnings)
    with pytest.raises(ValidationError, match="Not proven on a self-hosted gateway"):
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert plant.harness.apim.write_paths("PUT") == []


async def test_only_the_approved_gateway_can_publish_the_model(plant: Plant) -> None:
    endpoint = await plant.register(VLLM)
    for target in (None, GatewayRuntimeChoice(kind="azureManaged")):
        with pytest.raises(ValidationError, match="only the self-hosted gateway plant-edge"):
            await plant.publish(endpoint, runtime_target=target)
    for access in (None, ModelAccessSettings(keys_enabled=True, entra_enabled=True)):
        with pytest.raises(ValidationError, match="Microsoft Entra only"):
            await plant.publish(endpoint, governed_access=access)


async def test_registering_takes_its_locks_in_the_order_every_change_does(
    plant: Plant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So two changes never each hold what the other needs."""

    gateways = plant.harness.gateways
    taken: list[str] = []
    lease, lock = gateways.acquire_scope_lease, gateways.acquire_publication_lock

    async def leased(tenant_id: str, scope: str, owner_id: str, *, lease_seconds: float) -> None:
        taken.append(scope)
        await lease(tenant_id, scope, owner_id, lease_seconds=lease_seconds)

    async def locked(tenant_id: str, publication_id: str, owner_id: str) -> None:
        taken.append(publication_id)
        await lock(tenant_id, publication_id, owner_id)

    monkeypatch.setattr(gateways, "acquire_scope_lease", leased)
    monkeypatch.setattr(gateways, "acquire_publication_lock", locked)
    endpoint = await plant.register(VLLM)

    assert taken == [
        ENVIRONMENTS_SCOPE,
        gateway_mutation_scope(plant.gateway.id),
        endpoint_mutation_scope(endpoint.id),
    ]
    assert not gateways.scope_leases and not gateways.publication_locks


async def test_two_registrations_at_once_leave_only_the_accepted_ones_key(
    plant: Plant, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoints = plant.harness.endpoints
    listed = endpoints.list_endpoints

    async def slowly(tenant_id: str) -> list[ModelEndpoint]:
        """Leaves time for the other registration to start its own check."""

        found = await listed(tenant_id)
        await asyncio.sleep(0.02)
        return found

    monkeypatch.setattr(endpoints, "list_endpoints", slowly)
    secrets = [f"{SECRET_URI}-{number}" for number in (1, 2)]
    results = await asyncio.gather(
        *(plant.register(VLLM, credentialSecretUri=secret) for secret in secrets),
        return_exceptions=True,
    )

    [(endpoint, secret)] = [
        (result, secret)
        for result, secret in zip(results, secrets, strict=True)
        if isinstance(result, ModelEndpoint)
    ]
    [refused] = [result for result in results if isinstance(result, BaseException)]
    assert isinstance(refused, ConflictError) and refused.details["id"] == endpoint.id
    assert list(endpoints.endpoints) == [endpoint.id]
    assert {item.id: str(item.secret_uri) for item in endpoints.credentials.values()} == {
        endpoint.credential_reference_id: secret
    }


# -- past the gate, offline ---------------------------------------------------------------------


async def _open(runtime: Runtime, rules: str, results: dict[str, str]) -> None:
    """Attach closed, prove the runtime, serve the administrator, prove the rest, then open."""

    await runtime.apply()
    await runtime.record(CLOSED, rules_revision=rules)
    await runtime.harness.grant(ACTOR.object_id)
    await runtime.apply()
    await runtime.record(results, rules_revision=rules)


def _asks_for_stream_usage(fragment: str) -> None:
    """One edit to the body, and a refusal for a stream it can't be made to."""

    root = ET.fromstring(fragment)
    [worked_out] = [
        step.get("value", "")
        for step in root.iter("set-variable")
        if step.get("name") == STREAM_BODY_VARIABLE
    ]
    assert "include_usage" in worked_out
    branches = root.findall("choose/when")
    edits = [
        when.findtext("set-body") or ""
        for when in branches
        if when.find("set-body") is not None and when.find("return-response") is None
    ]
    assert edits == [f'@((string)context.Variables["{STREAM_BODY_VARIABLE}"])']
    refusals = [when.findtext("return-response/set-body") for when in branches]
    assert refusals.count(STREAM_USAGE_REFUSED) == 1


async def test_a_private_vllm_server_is_published_through_its_gateway(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(VLLM))
    await _open(runtime, PRIVATE_CHAT_RULES, EVERYTHING)
    grant = await plant.harness.grant(USER)
    review = await runtime.review()
    assert review.stage == "open" and not review.blockers
    assert review.api_version is None
    assert review.private_backend is not None and review.private_backend.address == HOST
    await runtime.apply()

    publication = await runtime.publication()
    written = plant.harness.apim.written
    backend = written[f"backends/{publication.backend_name}"]["properties"]
    assert backend["url"] == f"https://{HOST}/v1"
    assert backend["tls"] == {"validateCertificateChain": True, "validateCertificateName": True}
    key_name = publication.backend_key_name
    assert key_name is not None
    vault = written[f"namedValues/{key_name}"]["properties"]["keyVault"]
    assert vault["secretIdentifier"] == SECRET_URI
    headers, _ = forwarded(plant.fragment(), {key_name: GATEWAY_KEY})
    assert headers["authorization"] == f"Bearer {GATEWAY_KEY}"
    assert not any(value.startswith("caller") for value in headers.values())
    assert "authentication-managed-identity" not in plant.fragment()
    _asks_for_stream_usage(plant.fragment())

    api_xml = written[f"apis/{API}/policies/policy"]["properties"]["value"]
    api = html.unescape(api_xml)
    # The gateway check comes first, and no api-version is asked of an OpenAI client.
    assert '|| context.Deployment.Gateway.Id != "plant-edge"' in api
    assert api.index("context.Deployment.Gateway.IsManaged") < api.index("<base")
    assert "api-version" not in api
    forward = ET.fromstring(api_xml).find("backend/forward-request")
    assert forward is not None
    assert forward.attrib == {"buffer-response": "false", "follow-redirects": "false"}
    assert not any(path.startswith("products/") for path in plant.harness.apim.write_paths("PUT"))

    # Its calls are counted under the gateway that serves them, with their tokens.
    apis = await published_apis(plant.harness.gateways, ACTOR.tenant_id)
    assert not any(api.api_name == API for found in apis.managed.values() for api in found)
    [counted] = apis.self_hosted[plant.runtime.id]
    assert (counted.api_name, counted.is_llm) == (API, True)
    assert counted.deployment_key == f"{publication.model_endpoint_id}/{MODEL}"
    outcome = ET.fromstring(api_xml).findtext("outbound/trace/message")
    assert outcome is not None and f" n={API} f=" in outcome
    [metric] = ET.fromstring(plant.fragment()).iter("llm-emit-token-metric")
    assert [item.attrib["name"] for item in metric][-3:] == ["Grant", "Api", "Runtime"]

    portal = plant.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(plant.harness.gateways)
    info = await portal.connection(ACTOR, grant.id, administrator=True)
    assert info.endpoint == f"{LOCAL}/private-chat"
    assert info.api_version is None and not info.keys_available
    assert HOST.split(":")[0] not in info.model_dump_json()


async def test_a_model_cant_leave_its_server_while_its_record_holds_a_wait(
    plant: Plant, confirmed: None
) -> None:
    """Its record says when callers were turned off, which the gateway's other models wait for."""

    endpoint = await plant.register(VLLM)
    runtime = await plant.publish(endpoint)
    await runtime.apply()
    gateways = plant.harness.gateways
    stored = await plant.harness.service.get_publication(ACTOR, runtime.publication_id)
    await gateways.record_publication_state(stored.model_copy(update={
        "resources": [
            item.model_copy(update={"created_by_mosaic": False}) for item in stored.resources
        ],
    }))
    with pytest.raises(ConflictError, match="Remove the record of") as refusal:
        await plant.harness.endpoint_service.remove_declared_deployment(ACTOR, endpoint.id, MODEL)
    assert refusal.value.details["reason"] == "recordHoldsAWait"
    assert await gateways.get_publication(ACTOR.tenant_id, runtime.publication_id)


async def test_a_nim_server_is_called_with_the_gateways_certificate(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(NIM_MTLS))
    await _open(runtime, PRIVATE_CHAT_RULES, EVERYTHING)
    await plant.harness.grant(USER)
    await runtime.apply()

    fragment = ET.fromstring(plant.fragment())
    presented = fragment.findall("authentication-certificate")
    assert [item.attrib for item in presented] == [{"certificate-id": CERTIFICATE}]
    assert fragment.find("authentication-managed-identity") is None
    _asks_for_stream_usage(plant.fragment())
    # Nothing the caller sent goes on, though no key replaces it.
    headers, removed_query = forwarded(plant.fragment(), {})
    assert not any("caller" in value for value in headers.values())
    assert "authorization" not in headers and removed_query == {"subscription-key", "api-key"}
    assert not any("namedValues/" in path and path.endswith("-key")
                   for path in plant.harness.apim.write_paths("PUT"))
    applied = (await runtime.publication()).applied_runtime
    assert applied is not None and applied.protection == "mutualTls"


async def test_a_certificate_that_would_stop_calls_stops_the_apply_first(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(NIM_MTLS))
    assert not (await runtime.review()).blockers
    for change, problem in (
        ({"days": -1}, "expired on"),
        ({"status": "Forbidden"}, "from Key Vault"),
    ):
        plant.certificate(**change)  # type: ignore[arg-type]
        review = await runtime.review()
        assert any(problem in reason for reason in review.blockers)
        assert review.client_certificate is not None
    plant.certificate(days=CERTIFICATE_WARNING.days - 1)
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert any("Calls stop then unless" in warning for warning in plan.warnings)
    del plant.harness.apim.written[f"certificates/{CERTIFICATE}"]
    with pytest.raises(ConflictError) as caught:
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert "no client certificate named" in json.dumps(caught.value.details)


async def test_a_server_only_its_network_protects_needs_that_measured(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(NIM_NETWORK))
    rules = PRIVATE_CHAT_BOUNDARY_RULES
    await _open(runtime, rules, EVERYTHING)
    await plant.harness.grant(USER)
    review = await runtime.review()
    assert [item.check for item in review.checks if item.state == "unproven"] == ["boundary"]
    assert any("reach the model server directly" in reason for reason in review.blockers)

    # A server that was down is unreachable too, which proves nothing about who could reach it.
    with pytest.raises(ValidationError, match="not that the gateway could"):
        await runtime.record({"boundary": "confirmed"}, rules_revision=rules)
    await runtime.record({"backend": "confirmed", "boundary": "failed"}, rules_revision=rules)
    assert (await runtime.review()).blockers
    await runtime.record({"backend": "confirmed", "boundary": "confirmed"}, rules_revision=rules)
    assert not (await runtime.review()).blockers
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert any("anyone who can reach it can use the model" in item for item in plan.warnings)
    assert any("without a key or a certificate" in facet.summary for facet in plan.facets)
    await runtime.apply()
    assert "authentication-" not in plant.fragment()


async def test_evidence_for_one_kind_of_protection_says_nothing_about_another(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(NIM_MTLS))
    with pytest.raises(ValidationError, match="different version of the checks"):
        await runtime.apply()
        await runtime.record(CLOSED, rules_revision=PRIVATE_CHAT_BOUNDARY_RULES)
    with pytest.raises(ValidationError, match="a check this publication doesn't have"):
        await runtime.record({"boundary": "confirmed", "backend": "confirmed"},
                             rules_revision=PRIVATE_CHAT_RULES)
    await runtime.record(CLOSED, rules_revision=PRIVATE_CHAT_RULES)
    await plant.harness.grant(ACTOR.object_id)
    assert not (await runtime.review()).blockers

    endpoint_id = (await runtime.publication()).model_endpoint_id
    await plant.harness.endpoint_service.update(
        ACTOR, endpoint_id,
        ModelEndpointUpdate.model_validate({"selfHosted": {"protection": "networkBoundary"}}),
    )
    changed = await runtime.review()
    assert len(changed.blockers) == 2 and {item.state for item in changed.checks} == {"unproven"}


# -- changes after approval ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "https://vllm.plant.internal/v1"},
        {"endpoint": "https://other.plant.internal:8443/v1"},
        {"endpoint": "https://169.254.169.254/v1"},
        {"endpoint": "http://vllm.plant.internal:8443/v1"},
        {"endpoint": "https://127.0.0.1:8443/v1"},
        "approval",
        "runtime",
        "gateway",
        "settings",
    ],
)
async def test_an_address_that_no_longer_matches_its_approval_is_never_called(
    plant: Plant, confirmed: None, change: dict[str, str] | str
) -> None:
    endpoint = await plant.register(VLLM)
    runtime = await plant.publish(endpoint)
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    settings = endpoint.self_hosted
    assert settings is not None
    altered: dict[str, object]
    if isinstance(change, dict):
        altered = dict(change)
    elif change == "approval":
        approval = settings.approval.model_copy(update={"address": "10.0.0.5:443"})
        altered = {"self_hosted": settings.model_copy(update={"approval": approval})}
    elif change == "runtime":
        altered = {"self_hosted": settings.model_copy(update={"runtime_id": plant.other.id})}
    elif change == "gateway":
        altered = {"self_hosted": settings.model_copy(update={"gateway_id": "gateway-other"})}
    else:
        altered = {"self_hosted": None}
    plant.alter(endpoint.id, altered)

    with pytest.raises(DomainError):
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    with pytest.raises(DomainError):
        await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert plant.harness.apim.write_paths("PUT") == []


@pytest.mark.parametrize("kind", ["runtime", "service"])
async def test_a_gateway_registered_later_at_an_approved_address_stops_the_next_call(
    plant: Plant, confirmed: None, kind: str
) -> None:
    runtime = await plant.publish(await plant.register(VLLM))
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert not plan.execution_blocked_reasons
    # Another service's gateway, so checking only the selected one and its parent would miss it.
    capabilities = plant.gateway.capabilities.model_copy(update={
        "gateway_url": f"https://{HOST}" if kind == "service" else "https://ai.contoso.com",
    })
    elsewhere = plant.gateway.model_copy(
        update={"id": "gateway-elsewhere", "capabilities": capabilities}
    )
    plant.harness.gateways.gateways[elsewhere.id] = elsewhere
    if kind == "runtime":
        later = plant.other.model_copy(update={
            "id": "runtime-elsewhere", "parent_gateway_id": elsewhere.id,
            "gateway_name": "later-edge", "ingress_origin": f"https://{HOST.split(':')[0]}",
        })
        plant.harness.gateways.self_hosted_gateways[later.id] = later

    with pytest.raises(ValidationError, match="gateway's own address"):
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    with pytest.raises(ValidationError, match="gateway's own address"):
        await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert plant.harness.apim.write_paths("PUT") == []


async def test_an_offline_review_checks_every_gateway_too(plant: Plant) -> None:
    runtime = await plant.publish(await plant.register(VLLM))
    blocked = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    assert blocked.execution_blocked_reasons
    capabilities = plant.gateway.capabilities.model_copy(update={"gateway_url": f"https://{HOST}"})
    plant.harness.gateways.gateways["gateway-elsewhere"] = plant.gateway.model_copy(
        update={"id": "gateway-elsewhere", "capabilities": capabilities}
    )
    with pytest.raises(ValidationError, match="gateway's own address"):
        await plant.harness.service.plan(ACTOR, runtime.publication_id)


async def test_a_sign_in_changed_after_review_needs_a_new_review(
    plant: Plant, confirmed: None
) -> None:
    endpoint = await plant.register(NIM_MTLS)
    runtime = await plant.publish(endpoint)
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    await plant.harness.endpoint_service.update(
        ACTOR, endpoint.id,
        ModelEndpointUpdate.model_validate({"selfHosted": {"protection": "networkBoundary"}}),
    )
    with pytest.raises(ConflictError):
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert plant.harness.apim.write_paths("PUT") == []


async def test_a_blocked_review_cannot_be_applied_once_the_proofs_are_in(
    plant: Plant, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = await plant.publish(await plant.register(VLLM))
    plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
    await plant.harness.service.update(
        ACTOR, runtime.publication_id, PublicationUpdate(display_name="Plant chat")
    )
    _confirm(monkeypatch)
    with pytest.raises(ValidationError, match="offline review cannot be applied"):
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert plant.harness.apim.write_paths("PUT") == []


async def test_an_inherited_policy_blocks_a_private_publication(
    plant: Plant, confirmed: None
) -> None:
    runtime = await plant.publish(await plant.register(VLLM))
    await runtime.apply()
    plant.harness.apim.seed(
        "policies/policy",
        {"properties": {"value": SERVICE_POLICY.replace("<inbound/>",
                                                        "<inbound><cors/></inbound>")}},
    )
    written = len(plant.harness.apim.writes)
    with pytest.raises(DomainError):
        plan = await plant.harness.service.plan(ACTOR, runtime.publication_id)
        await plant.harness.service.apply(ACTOR, runtime.publication_id, plan.id)
    assert len(plant.harness.apim.writes) == written
