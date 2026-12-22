"""Model endpoint onboarding: access verification, discovery, and runtime readiness."""

import asyncio
from datetime import timedelta

import pytest
from aoai_double import (
    AI_ENDPOINT,
    AI_PROJECT_ID,
    AI_RESOURCE_ID,
    AI_SUBSCRIPTION_ID,
    AZURE_OPENAI_USER_ROLE_ID,
    COGNITIVE_SERVICES_USER_ROLE_ID,
    FOUNDRY_USER_ROLE_ID,
    PARTIAL_PERMISSIONS,
    READER_PERMISSIONS,
    FakeCognitiveServices,
    role_assignment,
)
from apim_double import APIM_PRINCIPAL_ID, APIM_PUBLIC_IP, RESOURCE_ID, SERVICE_NAME
from conftest import build_endpoint_service
from mosaic_api.deployment_capacity import CapacityType, ProcessingScope
from mosaic_api.domain import (
    AZURE_AI_DEVELOPER_ROLE_ID,
    FOUNDRY_USER_ROLE_NAME,
    READER_ROLE_ID,
    READER_ROLE_NAME,
    AccessEvaluation,
    AuditEvent,
    CognitiveServicesResourceId,
    EndpointAuthMode,
    EndpointDetailEvidence,
    EntitlementSubject,
    EntitlementSubjectKind,
    Gateway,
    GatewayCapabilities,
    GatewayRuntimeAccess,
    GatewaySyncStatus,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointSyncRun,
    ModelEndpointUpdate,
    ModelProvider,
    NetworkReachability,
    Publication,
    PublicationStatus,
    PublishedResource,
    PublishedResourceKind,
    RuntimeAccessEvaluation,
    RuntimeAccessReason,
    RuntimeRoleFindingKind,
    SubscriptionScanStatus,
    SuggestionSource,
    new_id,
    utc_now,
)
from mosaic_api.endpoint_readiness import ENDPOINT_READINESS_RULES_REVISION
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.integrations.aoai.client import SubscriptionScanner
from mosaic_api.observed import AiBackendKind, ObservedBackend
from mosaic_api.pricing import deployment_facts
from mosaic_api.repositories import InMemoryGatewayRepository, InMemoryModelEndpointRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_endpoints import (
    IDENTITY_PLACEHOLDER,
    SUBSCRIPTION_PLACEHOLDER,
    UNEXPECTED_LIST_FAILURE,
)

ACTOR = Actor(object_id="admin-object-id", tenant_id="tenant-test")
# Subscriptions that exist only as candidate scopes: MOSAIC cannot list them.
BOOTSTRAP_SUBSCRIPTION_ID = "11111111-2222-3333-4444-555555555555"
OTHER_SUBSCRIPTION_ID = "66666666-7777-8888-9999-000000000000"


def _create(**kwargs: object) -> ModelEndpointCreate:
    payload: dict[str, object] = {"azure_resource_id": AI_RESOURCE_ID}
    payload.update(kwargs)
    return ModelEndpointCreate.model_validate(payload)


def _gateway(
    *,
    principal_id: str | None = APIM_PRINCIPAL_ID,
    subscription_id: str = AI_SUBSCRIPTION_ID,
    name: str = SERVICE_NAME,
    virtual_network_type: str | None = None,
    egress_ip_addresses: tuple[str, ...] = (),
) -> Gateway:
    return Gateway(
        id=new_id("gateway"),
        tenant_id=ACTOR.tenant_id,
        name=name,
        azure_resource_id=RESOURCE_ID,
        subscription_id=subscription_id,
        resource_group="rg-contoso-dev",
        service_name=SERVICE_NAME,
        capabilities=GatewayCapabilities(
            principal_id=principal_id,
            identity_observed=True,
            virtual_network_type=virtual_network_type,
            egress_ip_addresses=list(egress_ip_addresses),
        ),
    )


def _reader_command(assignee: str, scope: str) -> str:
    return (
        "az role assignment create"
        f' --assignee-object-id "{assignee}"'
        " --assignee-principal-type ServicePrincipal"
        ' --role "Reader"'
        f' --scope "{scope}"'
    )


class TestResourceId:
    def test_canonicalises_account(self) -> None:
        parsed = CognitiveServicesResourceId.parse(AI_RESOURCE_ID.upper())
        assert parsed.canonical.endswith("/accounts/CONTOSO-AOAI")
        assert parsed.subscription_id == AI_SUBSCRIPTION_ID

    def test_project_resolves_up_to_account(self) -> None:
        parsed = CognitiveServicesResourceId.parse(f"{AI_RESOURCE_ID}/projects/team-a")
        assert parsed.project_name == "team-a"
        # Deployments are never children of a project.
        assert parsed.account_scope == AI_RESOURCE_ID
        assert parsed.canonical == f"{AI_RESOURCE_ID}/projects/team-a"

    def test_rejects_other_providers(self) -> None:
        with pytest.raises(ValueError, match=r"Microsoft\.CognitiveServices"):
            CognitiveServicesResourceId.parse(RESOURCE_ID)


class TestRegistration:
    async def test_unreadable_registration_records_placeholder_provenance(self) -> None:
        fake = FakeCognitiveServices(account_status=403)
        endpoint = await build_endpoint_service(fake).register(ACTOR, _create())

        assert endpoint.detail_evidence == EndpointDetailEvidence(
            endpoint_source="resourceIdPlaceholder", provider_source="default"
        )
        assert endpoint.access.rules_revision == ENDPOINT_READINESS_RULES_REVISION
        assert endpoint.detail_evidence.account_read_at is None

    async def test_failed_check_preserves_confirmed_facts_and_pricing(self) -> None:
        fake = FakeCognitiveServices()
        service = build_endpoint_service(fake)
        endpoint = await service.register(ACTOR, _create())
        assert endpoint.detail_evidence is not None
        assert endpoint.detail_evidence.provider_source == "accountKind"
        assert endpoint.detail_evidence.endpoint_source == "account"
        assert endpoint.detail_evidence.account_read_at is not None
        before = deployment_facts(endpoint)
        fake.account_status = 403

        checked = await service.preflight(ACTOR, endpoint.id)

        assert checked.access.can_read is False
        assert checked.provider == ModelProvider.AZURE_OPENAI
        assert checked.endpoint == endpoint.endpoint
        assert checked.detail_evidence == endpoint.detail_evidence
        assert checked.capabilities == endpoint.capabilities
        assert deployment_facts(checked) == before

    async def test_account_read_confirms_facts_without_model_list_permission(self) -> None:
        service = build_endpoint_service(FakeCognitiveServices(permissions=PARTIAL_PERMISSIONS))
        endpoint = await service.register(ACTOR, _create())

        assert endpoint.access.can_read is False
        assert endpoint.detail_evidence is not None
        assert endpoint.detail_evidence.provider_confirmed_at is not None
        assert endpoint.detail_evidence.endpoint_confirmed_at is not None

    async def test_host_inference_is_not_account_kind_confirmation(self) -> None:
        endpoint = await build_endpoint_service(
            FakeCognitiveServices(kind="Unrecognized")
        ).register(ACTOR, _create())

        assert endpoint.detail_evidence is not None
        assert endpoint.detail_evidence.account_read_at is not None
        assert endpoint.detail_evidence.endpoint_confirmed_at is not None
        assert endpoint.detail_evidence.provider_source == "urlInference"
        assert endpoint.detail_evidence.provider_confirmed_at is None

    @pytest.mark.parametrize("unreadable", [False, True])
    async def test_runtime_does_not_promote_inferred_or_historical_kind_to_fresh_evidence(
        self, gateway_repository: InMemoryGatewayRepository, unreadable: bool
    ) -> None:
        gateway = _gateway()
        gateway_repository.gateways[gateway.id] = gateway
        fake = FakeCognitiveServices()
        fake.role_assignments.append(role_assignment(
            COGNITIVE_SERVICES_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID
        ))
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)
        endpoint = await service.register(ACTOR, _create())
        assert endpoint.runtime_access[0].can_invoke is True
        if unreadable:
            fake.account_status = 403
        else:
            fake.kind = "Unrecognized"

        checked = await service.preflight(ACTOR, endpoint.id)

        assert checked.runtime_access[0].can_invoke is False
        assert checked.runtime_access[0].evaluation == RuntimeAccessEvaluation.NOT_EVALUATED
        assert checked.runtime_access[0].rules_revision == ENDPOINT_READINESS_RULES_REVISION
        if unreadable:
            assert checked.capabilities.kind == "OpenAI"

    @pytest.mark.asyncio
    async def test_registers_and_preflights(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())

        assert endpoint.status == ModelEndpointStatus.CONNECTED
        assert endpoint.access.can_read is True
        assert endpoint.access.evaluation == AccessEvaluation.EFFECTIVE_PERMISSIONS
        assert endpoint.provider == ModelProvider.AZURE_OPENAI
        assert str(endpoint.endpoint) == AI_ENDPOINT
        assert endpoint.capabilities.kind == "OpenAI"

    @pytest.mark.asyncio
    async def test_duplicate_registration_conflicts(self, endpoint_service) -> None:
        await endpoint_service.register(ACTOR, _create())
        with pytest.raises(ConflictError):
            await endpoint_service.register(ACTOR, _create())

    @pytest.mark.asyncio
    async def test_exact_duplicate_keeps_its_message(self, endpoint_service) -> None:
        first = await endpoint_service.register(ACTOR, _create(azure_resource_id=AI_PROJECT_ID))

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.register(
                ACTOR, _create(azure_resource_id=AI_PROJECT_ID.upper())
            )

        assert refused.value.message == "This Azure AI resource is already registered with MOSAIC"
        assert refused.value.details == {"id": first.id, "name": first.name}


class TestOverlappingRegistrations:
    """Every registration covers its account, because deployments live on the account."""

    @pytest.mark.asyncio
    async def test_account_after_its_project_is_refused(
        self, endpoint_service, endpoint_repository: InMemoryModelEndpointRepository
    ) -> None:
        project = await endpoint_service.register(
            ACTOR, _create(azure_resource_id=AI_PROJECT_ID, name="Team A project")
        )

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.register(ACTOR, _create())

        assert refused.value.message == (
            "MOSAIC already lists this resource's models through Team A project, a Foundry "
            "project on it. A Foundry project's models are deployed on its parent resource, so "
            "registering both would list every deployment twice."
        )
        assert refused.value.details == {"id": project.id, "name": "Team A project"}
        assert list(endpoint_repository.endpoints) == [project.id]

    @pytest.mark.asyncio
    async def test_project_after_its_account_is_refused(
        self, endpoint_service, endpoint_repository: InMemoryModelEndpointRepository
    ) -> None:
        account = await endpoint_service.register(ACTOR, _create(name="Contoso models"))

        # ARM IDs are case-insensitive, so a differently cased project is still on this account.
        with pytest.raises(ConflictError) as refused:
            await endpoint_service.register(
                ACTOR,
                _create(azure_resource_id=AI_PROJECT_ID.replace("contoso-aoai", "Contoso-AOAI")),
            )

        assert refused.value.message == (
            "MOSAIC already lists this project's models through Contoso models, its parent "
            "resource. A Foundry project's models are deployed on its parent resource, so "
            "registering both would list every deployment twice."
        )
        assert refused.value.details == {"id": account.id, "name": "Contoso models"}
        assert list(endpoint_repository.endpoints) == [account.id]

    @pytest.mark.asyncio
    async def test_second_project_on_the_same_account_is_refused(
        self, endpoint_service, endpoint_repository: InMemoryModelEndpointRepository
    ) -> None:
        project = await endpoint_service.register(
            ACTOR, _create(azure_resource_id=AI_PROJECT_ID, name="Team A project")
        )

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.register(
                ACTOR, _create(azure_resource_id=f"{AI_RESOURCE_ID}/projects/team-b")
            )

        assert refused.value.message == (
            "MOSAIC already lists this project's models through Team A project, another project "
            "on the same resource. Foundry projects share their parent resource's deployments, "
            "so registering both would list every deployment twice."
        )
        assert refused.value.details == {"id": project.id, "name": "Team A project"}
        assert list(endpoint_repository.endpoints) == [project.id]

    @pytest.mark.asyncio
    async def test_another_account_is_still_accepted(self, endpoint_service) -> None:
        await endpoint_service.register(ACTOR, _create(azure_resource_id=AI_PROJECT_ID))
        # Same resource group, and an account name that merely starts the same way.
        other = AI_RESOURCE_ID.replace("contoso-aoai", "contoso-aoai-2")

        endpoint = await endpoint_service.register(ACTOR, _create(azure_resource_id=other))

        assert endpoint.azure_resource_id == other

    @pytest.mark.asyncio
    async def test_missing_permissions_reports_reader_remediation(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(permissions=PARTIAL_PERMISSIONS)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())

        assert endpoint.status == ModelEndpointStatus.UNAUTHORIZED
        assert endpoint.access.can_read is False
        remediation = endpoint.access.remediation
        assert remediation is not None
        assert remediation.role_definition_id == READER_ROLE_ID
        assert remediation.scope == AI_RESOURCE_ID
        assert "az role assignment create" in remediation.command
        assert "Microsoft.CognitiveServices/accounts/deployments/read" in (
            endpoint.access.missing_actions
        )
        # A grant is rarely in effect by the time the administrator checks again.
        assert endpoint.access.message == (
            "MOSAIC's managed identity is missing permissions needed to enumerate models on this "
            "endpoint. Grant it the role shown below. Azure can take several minutes, and "
            "occasionally longer, to apply a new role. If Check access still fails right after "
            "the grant, wait a few minutes and try again."
        )

    @pytest.mark.asyncio
    async def test_unreadable_account_reports_reader_remediation(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(account_status=403)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())

        assert endpoint.status == ModelEndpointStatus.UNAUTHORIZED
        assert endpoint.access.can_read is False
        remediation = endpoint.access.remediation
        assert remediation is not None
        assert remediation.role_definition_id == READER_ROLE_ID
        assert remediation.scope == AI_RESOURCE_ID
        # Observed live: ARM kept refusing MOSAIC for many minutes after the grant was visible.
        assert endpoint.access.message == (
            "MOSAIC's managed identity cannot read this Azure AI resource. Grant it the role shown "
            "below. Azure can take several minutes, and occasionally longer, to apply a new role. "
            "If Check access still fails right after the grant, wait a few minutes and try again."
        )

        # Once the role applies, Check access clears the advice.
        fake.account_status = 200
        checked = await service.preflight(ACTOR, endpoint.id)

        assert checked.access.can_read is True
        assert checked.access.remediation is None
        assert checked.access.message == "MOSAIC can enumerate models on this endpoint."

    @pytest.mark.asyncio
    async def test_remediation_offers_least_privilege_custom_role(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(permissions=PARTIAL_PERMISSIONS)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        remediation = endpoint.access.remediation
        assert remediation is not None
        definition = remediation.custom_role_definition
        assert definition is not None
        permissions = definition["properties"]["permissions"][0]
        # The whole point of the custom role is that it grants no inference and no key access.
        assert permissions["dataActions"] == []
        assert "Microsoft.CognitiveServices/accounts/deployments/read" in permissions["actions"]
        assert not any("listkeys" in action.casefold() for action in permissions["actions"])

    @pytest.mark.asyncio
    async def test_unreachable_account_is_not_connected(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(account_status=404)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        assert endpoint.status == ModelEndpointStatus.UNREACHABLE
        assert endpoint.access.can_read is False

    @pytest.mark.asyncio
    async def test_unevaluable_permissions_degrade_to_probe(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(permissions_status=403)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        # The account read succeeded, so access is real but unconfirmed.
        assert endpoint.status == ModelEndpointStatus.CONNECTED
        assert endpoint.access.can_read is True
        assert endpoint.access.evaluation == AccessEvaluation.PROBE


class TestKeyBasedEndpoints:
    @pytest.mark.asyncio
    async def test_registers_with_secret_uri_only(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(
            ACTOR,
            ModelEndpointCreate(
                endpoint="https://models.example.com/v1",
                credential_secret_uri="https://kv-contoso.vault.azure.net/secrets/model-key",
            ),
        )
        assert endpoint.auth_mode == EndpointAuthMode.API_KEY
        assert endpoint.provider == ModelProvider.OPENAI_COMPATIBLE
        assert endpoint.credential_reference_id is not None
        assert endpoint.detail_evidence is not None
        assert endpoint.detail_evidence.provider_source == "urlInference"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("environment", [None, "development"])
    async def test_two_registrations_at_once_keep_the_accepted_ones_secret(
        self, fake_aoai: FakeCognitiveServices, environment: str | None
    ) -> None:
        class MeetingRepository(InMemoryModelEndpointRepository):
            """Holds each registration until both are past their duplicate check."""

            def __init__(self) -> None:
                super().__init__()
                self.checks = 0
                self.both = asyncio.Event()

            async def find_endpoint_by_url(
                self, tenant_id: str, endpoint: str, *, azure_cloud: str = "commercial"
            ) -> ModelEndpoint | None:
                found = await super().find_endpoint_by_url(
                    tenant_id, endpoint, azure_cloud=azure_cloud
                )
                self.checks += 1
                if self.checks == 2:
                    self.both.set()
                await self.both.wait()
                return found

        repository = MeetingRepository()
        service = build_endpoint_service(fake_aoai, repository=repository)
        requests = [
            ModelEndpointCreate(
                name=f"Request {number}",
                endpoint="https://models.example.com/v1",
                credential_secret_uri=f"https://kv-contoso.vault.azure.net/secrets/key-{number}",
                environment=environment,
            )
            for number in (1, 2)
        ]

        results = await asyncio.gather(
            *(service.register(ACTOR, request) for request in requests), return_exceptions=True
        )

        assert repository.checks == 2
        [(endpoint, request)] = [
            (result, request)
            for result, request in zip(results, requests, strict=True)
            if isinstance(result, ModelEndpoint)
        ]
        # Only the accepted request left anything behind, and its secret is the one in use.
        assert list(repository.endpoints) == [endpoint.id]
        assert endpoint.name == request.name
        assert endpoint.credential_reference_id is not None
        assert {
            credential.id: credential.secret_uri for credential in repository.credentials.values()
        } == {endpoint.credential_reference_id: request.credential_secret_uri}
        [refused] = [result for result in results if isinstance(result, BaseException)]
        assert isinstance(refused, ConflictError) and "already registered" in str(refused)
        assert refused.details == {"id": endpoint.id, "name": endpoint.name}

    @pytest.mark.asyncio
    async def test_serialised_endpoint_never_carries_a_secret(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(
            ACTOR,
            ModelEndpointCreate(
                endpoint="https://models.example.com/v1",
                credential_secret_uri="https://kv-contoso.vault.azure.net/secrets/model-key",
            ),
        )
        payload = endpoint.model_dump_json()
        assert "vault.azure.net" not in payload
        assert "secretUri" not in payload

    def test_rejects_key_endpoint_without_secret(self) -> None:
        with pytest.raises(ValueError, match="Key Vault secret URI"):
            ModelEndpointCreate(endpoint="https://models.example.com/v1")

    def test_azure_url_without_a_secret_is_steered_to_its_resource_id(self) -> None:
        # An Azure resource is registered by URL only as the explicit key alternative (ADR 0018).
        with pytest.raises(ValueError, match="by its resource ID"):
            ModelEndpointCreate(
                endpoint="https://contoso.openai.azure.com",
                provider=ModelProvider.AZURE_OPENAI,
            )

    def test_rejects_endpoint_with_neither_identifier(self) -> None:
        with pytest.raises(ValueError, match="Azure resource ID"):
            ModelEndpointCreate()

    @pytest.mark.asyncio
    async def test_key_endpoint_cannot_be_synced_yet(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(
            ACTOR,
            ModelEndpointCreate(
                endpoint="https://models.example.com/v1",
                credential_secret_uri="https://kv-contoso.vault.azure.net/secrets/model-key",
            ),
        )
        run = await endpoint_service.sync_now(ACTOR, endpoint.id)
        assert run.status == GatewaySyncStatus.FAILED

    @pytest.mark.asyncio
    async def test_rotating_a_key_on_a_managed_identity_endpoint_is_rejected(
        self, endpoint_service
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        with pytest.raises(ValidationError):
            await endpoint_service.update(
                ACTOR,
                endpoint.id,
                ModelEndpointUpdate(
                    credential_secret_uri="https://kv.vault.azure.net/secrets/k"
                ),
            )


class TestDiscovery:
    @pytest.mark.asyncio
    async def test_discovers_deployments_and_models(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        run = await endpoint_service.sync_now(ACTOR, endpoint.id)

        assert run.status == GatewaySyncStatus.SUCCEEDED
        assert run.counts.deployments == 2
        assert run.counts.available_models == 2

        deployments = await endpoint_service.list_deployments(ACTOR, endpoint.id)
        names = [item.deployment_name for item in deployments]
        assert names == ["gpt-4o-prod", "text-embedding-3-large"]
        chat = deployments[0]
        assert chat.model_name == "gpt-4o"
        assert chat.model_version == "2024-11-20"
        assert chat.sku_capacity == 50
        assert chat.capacity_type == CapacityType.PAY_AS_YOU_GO
        assert chat.processing_scope == ProcessingScope.REGIONAL
        assert chat.spillover_deployment_name is None
        assert chat.request_paths == ["/chat/completions"]

    @pytest.mark.asyncio
    async def test_reads_capacity_type_and_azure_spillover(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        fake_aoai.deployments = [
            {
                "name": "gpt-4o-ptu",
                "sku": {"name": "GlobalProvisionedManaged", "capacity": 100},
                "properties": {
                    "model": {"format": "OpenAI", "name": "gpt-4o", "version": "2024-11-20"},
                    "provisioningState": "Succeeded",
                    "spilloverDeploymentName": "gpt-4o-standard",
                },
            },
            {
                "name": "gpt-4o-standard",
                "sku": {"name": "DataZoneStandard", "capacity": 20},
                "properties": {
                    "model": {"format": "OpenAI", "name": "gpt-4o", "version": "2024-11-20"},
                    "provisioningState": "Succeeded",
                },
            },
            {
                "name": "gpt-4o-batch",
                "sku": {"name": "GlobalBatch", "capacity": 10},
                "properties": {
                    "model": {"format": "OpenAI", "name": "gpt-4o", "version": "2024-11-20"},
                    "provisioningState": "Succeeded",
                },
            },
        ]
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)

        deployments = {
            item.deployment_name: item
            for item in await endpoint_service.list_deployments(ACTOR, endpoint.id)
        }
        provisioned = deployments["gpt-4o-ptu"]
        assert provisioned.capacity_type == CapacityType.PROVISIONED
        assert provisioned.processing_scope == ProcessingScope.GLOBAL
        assert provisioned.spillover_deployment_name == "gpt-4o-standard"
        standard = deployments["gpt-4o-standard"]
        assert standard.capacity_type == CapacityType.PAY_AS_YOU_GO
        assert standard.processing_scope == ProcessingScope.DATA_ZONE
        assert standard.spillover_deployment_name is None
        batch = deployments["gpt-4o-batch"]
        assert batch.capacity_type == CapacityType.BATCH
        assert batch.processing_scope == ProcessingScope.GLOBAL

    @pytest.mark.asyncio
    async def test_available_models_carry_lifecycle(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)

        models = await endpoint_service.list_available_models(ACTOR, endpoint.id)
        deprecated = [m for m in models if m.lifecycle_status == "Deprecated"]
        assert [m.model_name for m in deprecated] == ["gpt-35-turbo"]

    @pytest.mark.asyncio
    async def test_resync_is_idempotent(self, endpoint_service) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)
        first = await endpoint_service.list_deployments(ACTOR, endpoint.id)
        second_run = await endpoint_service.sync_now(ACTOR, endpoint.id)
        second = await endpoint_service.list_deployments(ACTOR, endpoint.id)

        assert second_run.removed == 0
        assert [item.id for item in first] == [item.id for item in second]

    @pytest.mark.asyncio
    async def test_removed_deployment_is_swept(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)

        fake_aoai.deployments = fake_aoai.deployments[:1]
        run = await endpoint_service.sync_now(ACTOR, endpoint.id)

        assert run.removed == 1
        remaining = await endpoint_service.list_deployments(ACTOR, endpoint.id)
        assert [item.deployment_name for item in remaining] == ["gpt-4o-prod"]

    @pytest.mark.asyncio
    async def test_failed_read_is_not_mistaken_for_deletion(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)

        fake_aoai.fail_always("deployments", 429)
        run = await endpoint_service.sync_now(ACTOR, endpoint.id)

        assert run.status == GatewaySyncStatus.PARTIAL
        # The deployments MOSAIC could not re-read must survive.
        survivors = await endpoint_service.list_deployments(ACTOR, endpoint.id)
        assert len(survivors) == 2

    @pytest.mark.asyncio
    async def test_sync_blocked_without_read_access(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        fake = FakeCognitiveServices(permissions=PARTIAL_PERMISSIONS)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)
        endpoint = await service.register(ACTOR, _create())

        with pytest.raises(ConflictError):
            await service.start_sync(ACTOR, endpoint.id)

    @pytest.mark.asyncio
    async def test_sync_now_does_not_wait_for_another_tenants_sync(
        self, endpoint_service, endpoint_repository, monkeypatch
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        other_actor = Actor(object_id="other-admin", tenant_id="other-tenant")
        other = await endpoint_service.register(other_actor, _create())
        started, release = asyncio.Event(), asyncio.Event()
        original_sync = endpoint_service._run_sync

        async def blocked_sync(target, run):
            if run.tenant_id == other_actor.tenant_id:
                started.set()
                await release.wait()
            await original_sync(target, run)

        monkeypatch.setattr(endpoint_service, "_run_sync", blocked_sync)
        other_run = await endpoint_service.start_sync(other_actor, other.id)
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            completed = await asyncio.wait_for(
                endpoint_service.sync_now(ACTOR, endpoint.id), timeout=5
            )
            assert completed.status == GatewaySyncStatus.SUCCEEDED
            assert (
                await endpoint_repository.get_endpoint_sync_run(
                    other_actor.tenant_id, other_run.id
                )
            ).status == GatewaySyncStatus.RUNNING
        finally:
            release.set()
            await asyncio.gather(*tuple(endpoint_service._tasks))

    @pytest.mark.asyncio
    async def test_endpoint_removed_mid_sync_discards_snapshot(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        run = ModelEndpointSyncRun(
            id=new_id("syncrun"), tenant_id=ACTOR.tenant_id, endpoint_id=endpoint.id
        )
        # The administrator removes the endpoint while ARM is being read. Writing back the copy
        # captured when the sync started would resurrect it.
        endpoint_repository.endpoints.pop(endpoint.id)

        await endpoint_service._collect_and_persist(endpoint, run, utc_now())

        assert endpoint_repository.observed == {}
        assert endpoint.id not in endpoint_repository.endpoints

    @pytest.mark.asyncio
    async def test_unknown_endpoint_is_not_found(self, endpoint_service) -> None:
        with pytest.raises(NotFoundError):
            await endpoint_service.get_endpoint(ACTOR, "endpoint_missing")


class TestGatewayRuntimeAccess:
    async def test_explicit_preflight_clears_removed_gateway_results(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        gateway = _gateway()
        await gateway_repository.record_gateway_state(gateway)
        endpoint = await endpoint_service.register(ACTOR, _create())
        assert len(endpoint.runtime_access) == 1
        previous_check = endpoint.runtime_access[0].checked_at
        assert previous_check is not None
        await gateway_repository.delete_gateway(
            gateway,
            AuditEvent(
                id=new_id("audit"), tenant_id=ACTOR.tenant_id,
                action="gateway.removed", resource_type="gateway", resource_id=gateway.id,
                actor_object_id=ACTOR.object_id,
            ),
        )
        assert await gateway_repository.list_gateways(ACTOR.tenant_id) == []
        next_check = previous_check + timedelta(seconds=1)
        monkeypatch.setattr(
            "mosaic_api.integrations.aoai.preflight.utc_now", lambda: next_check
        )

        checked = await endpoint_service.preflight(ACTOR, endpoint.id)

        assert checked.access.checked_at is not None
        assert checked.access.checked_at > previous_check
        assert checked.runtime_access == []
        assert await endpoint_service.runtime_access(ACTOR, endpoint.id) == []
        assert (await endpoint_service.get_endpoint(ACTOR, endpoint.id)).runtime_access == []

    @pytest.mark.asyncio
    async def test_reports_missing_role_with_remediation(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        gateway = _gateway()
        await gateway_repository.record_gateway_state(gateway)

        endpoint = await endpoint_service.register(ACTOR, _create())

        assert len(endpoint.runtime_access) == 1
        access = endpoint.runtime_access[0]
        assert access.can_invoke is False
        assert access.evaluation == RuntimeAccessEvaluation.ROLE_ASSIGNMENTS
        # kind is OpenAI, so the runtime role is Cognitive Services OpenAI User.
        assert access.required_role_definition_id == AZURE_OPENAI_USER_ROLE_ID
        assert access.remediation is not None
        assert APIM_PRINCIPAL_ID in access.remediation.command

    @pytest.mark.asyncio
    async def test_reports_granted_role(
        self,
        endpoint_service,
        gateway_repository: InMemoryGatewayRepository,
        fake_aoai: FakeCognitiveServices,
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        fake_aoai.role_assignments = [
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.can_invoke is True
        assert access.inherited is False
        assert access.remediation is None

    @pytest.mark.asyncio
    async def test_inherited_assignment_is_labelled(
        self,
        endpoint_service,
        gateway_repository: InMemoryGatewayRepository,
        fake_aoai: FakeCognitiveServices,
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        # `$filter=principalId eq` returns assignments above the scope too. A subscription-wide
        # grant does confer access, but must not be shown as a direct assignment.
        fake_aoai.role_assignments = [
            role_assignment(
                AZURE_OPENAI_USER_ROLE_ID,
                f"/subscriptions/{AI_SUBSCRIPTION_ID}",
                APIM_PRINCIPAL_ID,
            )
        ]

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.can_invoke is True
        assert access.inherited is True
        assert access.assignment_scope == f"/subscriptions/{AI_SUBSCRIPTION_ID}"
        assert "inherited" in (access.message or "")

    @pytest.mark.asyncio
    async def test_direct_assignment_wins_over_an_inherited_one(
        self,
        endpoint_service,
        gateway_repository: InMemoryGatewayRepository,
        fake_aoai: FakeCognitiveServices,
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        # The broader subscription grant is returned first. The direct assignment on the endpoint
        # must still win, or a correctly-assigned endpoint reads as merely inheriting the role.
        fake_aoai.role_assignments = [
            role_assignment(
                AZURE_OPENAI_USER_ROLE_ID,
                f"/subscriptions/{AI_SUBSCRIPTION_ID}",
                APIM_PRINCIPAL_ID,
            ),
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID),
        ]

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.can_invoke is True
        assert access.inherited is False
        assert access.assignment_scope == AI_RESOURCE_ID

    @pytest.mark.asyncio
    async def test_assignment_below_the_endpoint_does_not_grant_access(
        self,
        endpoint_service,
        gateway_repository: InMemoryGatewayRepository,
        fake_aoai: FakeCognitiveServices,
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        # RBAC inherits downward only. A grant on one project confers nothing at the account, so
        # reporting it as access would claim the gateway can call every model on the account.
        fake_aoai.role_assignments = [
            role_assignment(
                AZURE_OPENAI_USER_ROLE_ID,
                f"{AI_RESOURCE_ID}/projects/team-a",
                APIM_PRINCIPAL_ID,
            )
        ]

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.can_invoke is False
        assert access.remediation is not None
        assert "narrower" in (access.message or "")
        assert "projects/team-a" in (access.message or "")

    @pytest.mark.asyncio
    async def test_unobserved_gateway_identity_is_not_a_denial(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # A gateway registered before MOSAIC recorded identities has no principal ID, which is not
        # evidence that it lacks one.
        gateway = _gateway(principal_id=None)
        await gateway_repository.record_gateway_state(
            gateway.model_copy(
                update={
                    "capabilities": gateway.capabilities.model_copy(
                        update={"identity_observed": False}
                    )
                }
            )
        )

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.evaluation == RuntimeAccessEvaluation.NOT_EVALUATED
        assert access.can_invoke is False
        assert "has not read" in (access.message or "")

    @pytest.mark.asyncio
    async def test_wrong_role_does_not_count(
        self,
        endpoint_service,
        gateway_repository: InMemoryGatewayRepository,
        fake_aoai: FakeCognitiveServices,
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        # Reader lets the gateway *see* the account but never call a model.
        fake_aoai.role_assignments = [
            role_assignment(READER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]

        endpoint = await endpoint_service.register(ACTOR, _create())
        assert endpoint.runtime_access[0].can_invoke is False

    @pytest.mark.asyncio
    async def test_gateway_without_identity_is_distinct_from_missing_role(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway(principal_id=None))

        endpoint = await endpoint_service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.evaluation == RuntimeAccessEvaluation.NO_GATEWAY_IDENTITY
        # The fix is to enable an identity, not to assign a role, so no command is offered.
        assert access.remediation is None
        assert "no managed identity" in (access.message or "")

    @pytest.mark.asyncio
    async def test_unreadable_assignments_are_not_evaluated(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(role_assignments_status=403)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        # Not knowing must never be reported as a denial.
        assert access.evaluation == RuntimeAccessEvaluation.NOT_EVALUATED
        assert access.can_invoke is False
        assert "cannot confirm" in (access.message or "")

    @pytest.mark.asyncio
    async def test_ai_services_account_recommends_foundry_user(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(kind="AIServices")
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        # Microsoft's Foundry RBAC guidance: Foundry User on the Foundry resource.
        assert access.required_role_definition_id == FOUNDRY_USER_ROLE_ID
        assert access.required_role_name == FOUNDRY_USER_ROLE_NAME
        assert access.remediation is not None
        assert access.remediation.scope == AI_RESOURCE_ID
        assert f'--role "{FOUNDRY_USER_ROLE_NAME}"' in access.remediation.command
        assert endpoint.provider == ModelProvider.AZURE_AI_FOUNDRY

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["OpenAI", "AIServices"])
    async def test_a_sufficient_role_other_than_the_recommended_one_is_accepted(
        self, kind: str, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # Cognitive Services User is recommended for neither kind, but it grants every data action
        # MOSAIC publishes. Matching one role definition ID reported this as "cannot invoke".
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(kind=kind)
        fake.role_assignments = [
            role_assignment(COGNITIVE_SERVICES_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        access = (await service.register(ACTOR, _create())).runtime_access[0]

        assert access.can_invoke is True
        assert access.reason == RuntimeAccessReason.GRANTED
        assert access.granted_role_definition_id == COGNITIVE_SERVICES_USER_ROLE_ID
        assert access.granted_role_name == "Cognitive Services User"
        assert access.required_role_definition_id != COGNITIVE_SERVICES_USER_ROLE_ID
        assert access.assignment_scope == AI_RESOURCE_ID

    @pytest.mark.asyncio
    async def test_readiness_covers_claude_alongside_other_models_on_ai_services(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # One AI Services account serves Llama through the Foundry Models API and Claude through
        # the Anthropic Messages API. Azure AI Developer covers the first and not the second, so
        # "can invoke" would precede a 401 or 403 on the first Claude call.
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(kind="AIServices")
        fake.deployments = [
            {
                "name": "llama-prod",
                "sku": {"name": "GlobalStandard", "capacity": 1},
                "properties": {
                    "model": {"format": "Meta", "name": "Llama-3.3-70B-Instruct", "version": "1"},
                    "provisioningState": "Succeeded",
                    "capabilities": {"chatCompletion": "true"},
                },
            },
            {
                "name": "claude-prod",
                "sku": {"name": "GlobalStandard", "capacity": 1},
                "properties": {
                    "model": {"format": "Anthropic", "name": "claude-sonnet-4-5", "version": "1"},
                    "provisioningState": "Succeeded",
                    "capabilities": {"chatCompletion": "true"},
                },
            },
        ]
        fake.role_assignments = [
            role_assignment(AZURE_AI_DEVELOPER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        provider_model = "Microsoft.CognitiveServices/accounts/AIServices/providers/action"
        assert endpoint.provider == ModelProvider.AZURE_AI_FOUNDRY
        assert provider_model in access.required_data_actions
        assert access.can_invoke is False
        assert access.reason == RuntimeAccessReason.MISSING_ROLE
        assert access.role_findings[0].missing_data_actions == [provider_model]
        assert "Anthropic Messages API" in (access.message or "")
        assert access.remediation is not None
        assert access.remediation.role_definition_id == FOUNDRY_USER_ROLE_ID

        # The administrator runs the recommended command.
        fake.role_assignments.append(
            role_assignment(FOUNDRY_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        )
        granted = (await service.preflight(ACTOR, endpoint.id)).runtime_access[0]

        assert granted.can_invoke is True
        assert granted.granted_role_definition_id == FOUNDRY_USER_ROLE_ID
        assert granted.remediation is None

    @pytest.mark.asyncio
    async def test_advice_given_before_the_kind_is_known_is_accepted_once_it_is(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # Observed live: before MOSAIC could read an Azure OpenAI account it recommended one role,
        # then rejected that same role once it learned the account's kind.
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(account_status=403)
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        before = endpoint.runtime_access[0]

        assert endpoint.capabilities.kind is None
        assert before.can_invoke is False
        assert before.remediation is not None
        assert before.remediation.role_definition_id == FOUNDRY_USER_ROLE_ID
        assert "does not know whether it is Azure OpenAI or Foundry" in (before.message or "")
        assert "Grant MOSAIC Reader" in (before.message or "")

        # The administrator runs the recommended command and grants MOSAIC Reader, so MOSAIC now
        # learns that the account is Azure OpenAI.
        fake.role_assignments = [
            role_assignment(
                before.remediation.role_definition_id,
                before.remediation.scope,
                APIM_PRINCIPAL_ID,
            )
        ]
        fake.account_status = 200
        checked = await service.preflight(ACTOR, endpoint.id)
        after = checked.runtime_access[0]

        assert checked.capabilities.kind == "OpenAI"
        assert after.can_invoke is True
        assert after.reason == RuntimeAccessReason.GRANTED
        assert after.granted_role_definition_id == FOUNDRY_USER_ROLE_ID
        assert after.required_role_definition_id == AZURE_OPENAI_USER_ROLE_ID

    @pytest.mark.asyncio
    async def test_project_registration_is_evaluated_at_the_parent_account(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # The published API calls the account, where the project's models are deployed. A grant on
        # the project confers nothing there, so reporting it as access would be a false positive.
        await gateway_repository.record_gateway_state(_gateway())
        fake = FakeCognitiveServices(kind="AIServices")
        fake.role_assignments = [
            role_assignment(FOUNDRY_USER_ROLE_ID, AI_PROJECT_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create(azure_resource_id=AI_PROJECT_ID))
        access = endpoint.runtime_access[0]

        assert endpoint.azure_resource_id == AI_PROJECT_ID
        assert access.can_invoke is False
        assert access.reason == RuntimeAccessReason.NARROWER_SCOPE
        assert access.evaluation == RuntimeAccessEvaluation.ROLE_ASSIGNMENTS
        assert access.evaluated_scope == AI_RESOURCE_ID
        assert [finding.kind for finding in access.role_findings] == [
            RuntimeRoleFindingKind.NARROWER_SCOPE
        ]
        assert access.role_findings[0].scope == AI_PROJECT_ID
        assert "Models are deployed on the parent resource" in (access.message or "")
        assert access.remediation is not None
        assert access.remediation.scope == AI_RESOURCE_ID
        assert access.remediation.role_definition_id == FOUNDRY_USER_ROLE_ID

        fake.role_assignments.append(
            role_assignment(FOUNDRY_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        )
        granted = (await service.preflight(ACTOR, endpoint.id)).runtime_access[0]

        assert granted.can_invoke is True
        assert granted.assignment_scope == AI_RESOURCE_ID
        assert granted.inherited is False
        assert "the parent resource" in (granted.message or "")

    @pytest.mark.asyncio
    async def test_private_account_is_unreachable_from_a_gateway_outside_any_network(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        # A gateway with no virtual network calling an account with public network access
        # disabled: the role is right, but no call can arrive, so "can invoke" would be false.
        await gateway_repository.record_gateway_state(
            _gateway(virtual_network_type="None", egress_ip_addresses=(APIM_PUBLIC_IP,))
        )
        fake = FakeCognitiveServices(public_network_access="Disabled")
        fake.role_assignments = [
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())
        access = endpoint.runtime_access[0]

        assert access.can_invoke is False
        assert access.reason == RuntimeAccessReason.NETWORK_UNREACHABLE
        assert access.evaluation == RuntimeAccessEvaluation.ROLE_ASSIGNMENTS
        assert access.network_reachability == NetworkReachability.UNREACHABLE
        # The role is still reported, so the network is visibly the only thing to fix.
        assert access.granted_role_definition_id == AZURE_OPENAI_USER_ROLE_ID
        assert (access.message or "").startswith(
            "Public network access to this resource is disabled"
        )
        assert access.remediation is None
        assert any("Public network access is disabled" in n for n in endpoint.capabilities.notes)

    @pytest.mark.asyncio
    async def test_endpoint_firewall_is_recorded(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        await gateway_repository.record_gateway_state(
            _gateway(virtual_network_type="None", egress_ip_addresses=(APIM_PUBLIC_IP,))
        )
        fake = FakeCognitiveServices(
            network_acls={
                "defaultAction": "Deny",
                "ipRules": [{"value": "203.0.113.0/24"}],
                "virtualNetworkRules": [{"id": f"{RESOURCE_ID}-vnet/subnets/apim"}],
            }
        )
        fake.role_assignments = [
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())

        capabilities = endpoint.capabilities
        assert capabilities.network_default_action == "Deny"
        assert capabilities.network_ip_rules == ["203.0.113.0/24"]
        assert capabilities.network_virtual_network_rule_count == 1
        assert any(
            "firewall admits only" in note
            and "(1 address rule, 1 virtual network rule)" in note
            for note in capabilities.notes
        )
        # The gateway's published address falls inside the admitted range.
        access = endpoint.runtime_access[0]
        assert access.network_reachability == NetworkReachability.REACHABLE
        assert access.can_invoke is True

    @pytest.mark.asyncio
    async def test_role_definitions_are_read_once_per_check(
        self, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        await gateway_repository.record_gateway_state(_gateway(name="apim-east"))
        await gateway_repository.record_gateway_state(_gateway(name="apim-west"))
        fake = FakeCognitiveServices()
        fake.role_assignments = [
            role_assignment(AZURE_OPENAI_USER_ROLE_ID, AI_RESOURCE_ID, APIM_PRINCIPAL_ID)
        ]
        service = build_endpoint_service(fake, gateway_repository=gateway_repository)

        endpoint = await service.register(ACTOR, _create())

        assert [access.can_invoke for access in endpoint.runtime_access] == [True, True]
        assert fake.role_definition_reads() == 1
        # Nothing outlives a check: a role an administrator edits is read afresh next time.
        await service.preflight(ACTOR, endpoint.id)
        assert fake.role_definition_reads() == 2

    @pytest.mark.asyncio
    async def test_results_recorded_before_the_reason_existed_still_load(self) -> None:
        # Stored endpoints predate ``reason`` and the other fields this check now reports.
        legacy = {
            "gatewayId": "gateway-1",
            "gatewayName": SERVICE_NAME,
            "apimPrincipalId": APIM_PRINCIPAL_ID,
            "canInvoke": False,
            "evaluation": "roleAssignments",
            "requiredRoleName": "Cognitive Services OpenAI User",
            "requiredRoleDefinitionId": AZURE_OPENAI_USER_ROLE_ID,
            "inherited": False,
            "message": "The gateway's managed identity does not hold the role.",
        }

        access = GatewayRuntimeAccess.model_validate(legacy)

        assert access.reason is None
        assert access.required_role_definition_id == AZURE_OPENAI_USER_ROLE_ID
        assert access.role_findings == []
        assert access.network_reachability == NetworkReachability.UNKNOWN
        serialized = access.model_dump(mode="json")
        assert serialized["requiredRoleName"] == "Cognitive Services OpenAI User"
        assert serialized["requiredRoleDefinitionId"] == AZURE_OPENAI_USER_ROLE_ID


class TestSuggestions:
    @pytest.mark.asyncio
    async def test_subscription_scan_skips_non_model_kinds(self, endpoint_service) -> None:
        view = await endpoint_service.suggestions(ACTOR)

        scanned = [s for s in view.suggestions if s.source == SuggestionSource.SUBSCRIPTION_SCAN]
        assert [s.account_name for s in scanned] == ["contoso-aoai"]
        assert view.subscriptions_scanned == 1
        assert view.scan_status == SubscriptionScanStatus.SCANNED
        assert view.scan_message is None
        assert view.scan_remediation == []

    @pytest.mark.asyncio
    async def test_forbidden_subscription_degrades_with_remediation(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        fake_aoai.forbidden_subscriptions = {AI_SUBSCRIPTION_ID}

        view = await endpoint_service.suggestions(ACTOR)

        assert view.subscriptions_scanned == 0
        # The subscription was visible, so the fix belongs to it rather than to the whole scan.
        assert view.scan_status == SubscriptionScanStatus.SCANNED
        assert view.scan_remediation == []
        assert len(view.scan_issues) == 1
        issue = view.scan_issues[0]
        assert issue.subscription_id == AI_SUBSCRIPTION_ID
        assert issue.remediation is not None
        assert issue.remediation.scope == f"/subscriptions/{AI_SUBSCRIPTION_ID}"
        assert issue.remediation.role_definition_id == READER_ROLE_ID
        assert issue.remediation.command == _reader_command(
            "mosaic-managed-identity", f"/subscriptions/{AI_SUBSCRIPTION_ID}"
        )
        # It could not be listed at all, which is a different finding from a partial read.
        assert view.partial_scans == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "permissions",
        [
            READER_PERMISSIONS,
            # A narrower role still reads every account when it is held at the subscription.
            [{"actions": ["Microsoft.CognitiveServices/accounts/read"], "notActions": []}],
        ],
        ids=["reader", "account-read-role"],
    )
    async def test_subscription_readable_in_full_is_not_partial(
        self,
        endpoint_service,
        fake_aoai: FakeCognitiveServices,
        permissions: list[dict[str, object]],
    ) -> None:
        fake_aoai.subscription_permissions[AI_SUBSCRIPTION_ID] = permissions

        view = await endpoint_service.suggestions(ACTOR)

        assert (
            f"/subscriptions/{AI_SUBSCRIPTION_ID}/providers/Microsoft.Authorization/permissions"
            in fake_aoai.requests
        )
        assert view.partial_scans == []
        assert view.scan_issues == []
        assert view.subscriptions_scanned == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "permissions",
        [
            # Every role MOSAIC holds sits on a resource group or a resource, so nothing is granted
            # at the subscription itself even though its account list still answers 200.
            [],
            [{"actions": ["*/read"], "notActions": ["Microsoft.CognitiveServices/*"]}],
        ],
        ids=["roles-below-the-subscription", "reader-except-azure-ai"],
    )
    async def test_partly_readable_subscription_is_reported_and_still_suggests(
        self,
        endpoint_service,
        fake_aoai: FakeCognitiveServices,
        permissions: list[dict[str, object]],
    ) -> None:
        fake_aoai.subscription_permissions[AI_SUBSCRIPTION_ID] = permissions

        view = await endpoint_service.suggestions(ACTOR)

        # What MOSAIC could read is still offered, and the subscription still counts as scanned.
        scanned = [s for s in view.suggestions if s.source == SuggestionSource.SUBSCRIPTION_SCAN]
        assert [s.account_name for s in scanned] == ["contoso-aoai"]
        assert view.subscriptions_scanned == 1
        assert view.scan_status == SubscriptionScanStatus.SCANNED
        assert view.scan_issues == []
        assert view.scan_remediation == []
        [partial] = view.partial_scans
        assert partial.subscription_id == AI_SUBSCRIPTION_ID
        assert partial.display_name == "Contoso dev"
        assert partial.message == (
            "MOSAIC can read only some resources in this subscription, so any Azure AI resources "
            "it cannot read are not suggested here. Endpoints can still be registered by "
            "resource ID."
        )
        scope = f"/subscriptions/{AI_SUBSCRIPTION_ID}"
        assert partial.remediation is not None
        assert partial.remediation.role_name == READER_ROLE_NAME
        assert partial.remediation.role_definition_id == READER_ROLE_ID
        assert partial.remediation.scope == scope
        assert partial.remediation.command == _reader_command("mosaic-managed-identity", scope)

    @pytest.mark.asyncio
    async def test_empty_list_from_a_partly_readable_subscription_is_not_a_clean_result(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        # Observed live: ARM answered 200 with no accounts because it had filtered out every
        # account MOSAIC could not read. A subscription MOSAIC reads in full is unaffected.
        fake_aoai.subscriptions.append(
            {"subscriptionId": OTHER_SUBSCRIPTION_ID, "displayName": "Contoso prod"}
        )
        fake_aoai.accounts_by_subscription[AI_SUBSCRIPTION_ID] = []
        fake_aoai.subscription_permissions[AI_SUBSCRIPTION_ID] = []

        view = await endpoint_service.suggestions(ACTOR)

        assert view.suggestions == []
        assert view.subscriptions_scanned == 2
        assert view.scan_issues == []
        assert [item.subscription_id for item in view.partial_scans] == [AI_SUBSCRIPTION_ID]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [403, 404, 503])
    async def test_unreadable_subscription_permissions_claim_nothing(
        self, endpoint_service, fake_aoai: FakeCognitiveServices, status_code: int
    ) -> None:
        # Whether the list was complete is unknown, so the scan is reported as it always was.
        fake_aoai.subscription_permissions_status = status_code

        view = await endpoint_service.suggestions(ACTOR)

        assert view.partial_scans == []
        assert view.scan_issues == []
        assert view.subscriptions_scanned == 1
        scanned = [s for s in view.suggestions if s.source == SuggestionSource.SUBSCRIPTION_SCAN]
        assert [s.account_name for s in scanned] == ["contoso-aoai"]

    @pytest.mark.asyncio
    async def test_unexpected_permissions_failure_claims_nothing(
        self, endpoint_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fail(self: SubscriptionScanner, subscription_id: str) -> None:
            raise RuntimeError("Bearer secret-token")

        monkeypatch.setattr(SubscriptionScanner, "subscription_permissions", fail)

        view = await endpoint_service.suggestions(ACTOR)

        assert view.partial_scans == []
        assert view.scan_issues == []
        assert view.subscriptions_scanned == 1
        assert "secret-token" not in view.model_dump_json()

    @pytest.mark.asyncio
    async def test_a_subscription_that_fails_to_list_is_explained_in_mosaics_words(
        self, endpoint_service, fake_aoai: FakeCognitiveServices
    ) -> None:
        fake_aoai.failing_subscriptions = {AI_SUBSCRIPTION_ID: 503}

        view = await endpoint_service.suggestions(ACTOR)

        assert view.scan_status == SubscriptionScanStatus.SCANNED
        [issue] = view.scan_issues
        assert issue.message.endswith(
            "(Azure Resource Manager did not return a usable response)"
        )
        # An upstream error's message says what Azure said. A scan still never returns it.
        assert "denied" not in view.model_dump_json()
        assert "ServiceUnavailable" not in view.model_dump_json()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "listed",
        [[], [{"displayName": "Listed without an ID"}]],
        ids=["empty", "unusable-entry"],
    )
    async def test_no_visible_subscription_offers_reader_on_each_candidate_scope(
        self,
        fake_aoai: FakeCognitiveServices,
        gateway_repository: InMemoryGatewayRepository,
        listed: list[dict[str, object]],
    ) -> None:
        fake_aoai.subscriptions = listed
        for gateway in (
            # The deployment subscription again, in the lowercase ARM returns it in.
            _gateway(subscription_id=BOOTSTRAP_SUBSCRIPTION_ID, name="apim-a"),
            _gateway(subscription_id=OTHER_SUBSCRIPTION_ID, name="apim-b"),
            _gateway(subscription_id=OTHER_SUBSCRIPTION_ID.upper(), name="apim-c"),
        ):
            await gateway_repository.record_gateway_state(gateway)
        service = build_endpoint_service(
            fake_aoai,
            gateway_repository=gateway_repository,
            bootstrap_subscription_id=BOOTSTRAP_SUBSCRIPTION_ID.upper(),
        )

        view = await service.suggestions(ACTOR)

        assert view.scan_status == SubscriptionScanStatus.NO_VISIBLE_SUBSCRIPTIONS
        assert view.subscriptions_scanned == 0
        assert view.scan_issues == []
        assert view.scan_message is None
        # Case-insensitively unique, deployment subscription first, then gateways by name.
        scopes = [
            f"/subscriptions/{BOOTSTRAP_SUBSCRIPTION_ID.upper()}",
            f"/subscriptions/{OTHER_SUBSCRIPTION_ID}",
        ]
        assert [item.scope for item in view.scan_remediation] == scopes
        for item, scope in zip(view.scan_remediation, scopes, strict=True):
            assert item.role_name == READER_ROLE_NAME
            assert item.role_definition_id == READER_ROLE_ID
            assert item.principal_id == "mosaic-managed-identity"
            assert item.command == _reader_command("mosaic-managed-identity", scope)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bootstrap_subscription_id",
        [None, "   ", '0" --role "Owner'],
        ids=["unset", "blank", "not-a-subscription-id"],
    )
    async def test_no_known_subscription_falls_back_to_a_placeholder_scope(
        self,
        fake_aoai: FakeCognitiveServices,
        gateway_repository: InMemoryGatewayRepository,
        bootstrap_subscription_id: str | None,
    ) -> None:
        fake_aoai.subscriptions = []
        service = build_endpoint_service(
            fake_aoai,
            gateway_repository=gateway_repository,
            principal_id=None,
            bootstrap_subscription_id=bootstrap_subscription_id,
        )

        view = await service.suggestions(ACTOR)

        assert view.scan_status == SubscriptionScanStatus.NO_VISIBLE_SUBSCRIPTIONS
        placeholder_scope = f"/subscriptions/{SUBSCRIPTION_PLACEHOLDER}"
        assert len(view.scan_remediation) == 1
        remediation = view.scan_remediation[0]
        assert remediation.scope == "/subscriptions/<subscription-id>"
        assert remediation.principal_id is None
        assert remediation.command == _reader_command(IDENTITY_PLACEHOLDER, placeholder_scope)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "message"),
        [
            (403, "MOSAIC's identity is not authorized for this Azure resource."),
            (503, "Azure Resource Manager did not return a usable response."),
        ],
    )
    async def test_list_failure_is_explained_and_other_sources_still_suggest(
        self,
        fake_aoai: FakeCognitiveServices,
        gateway_repository: InMemoryGatewayRepository,
        status_code: int,
        message: str,
    ) -> None:
        fake_aoai.subscriptions_status = status_code
        gateway = _gateway()
        await gateway_repository.record_gateway_state(gateway)
        await gateway_repository.replace_observed(
            ACTOR.tenant_id,
            gateway.id,
            [
                ObservedBackend(
                    id=new_id("obsBackend"),
                    tenant_id=ACTOR.tenant_id,
                    gateway_id=gateway.id,
                    snapshot_id="snap-1",
                    name="aoai-backend",
                    url="https://other-account.openai.azure.com/openai",
                    ai_kind=AiBackendKind.AZURE_OPENAI,
                )
            ],
            "snap-1",
        )
        service = build_endpoint_service(
            fake_aoai,
            gateway_repository=gateway_repository,
            bootstrap_subscription_id=BOOTSTRAP_SUBSCRIPTION_ID,
        )

        view = await service.suggestions(ACTOR)

        assert view.scan_status == SubscriptionScanStatus.LIST_FAILED
        assert view.scan_message == message
        # The upstream error body never reaches the response.
        assert "denied" not in view.model_dump_json()
        assert view.subscriptions_scanned == 0
        assert view.scan_issues == []
        assert [item.scope for item in view.scan_remediation] == [
            f"/subscriptions/{BOOTSTRAP_SUBSCRIPTION_ID}",
            f"/subscriptions/{AI_SUBSCRIPTION_ID}",
        ]
        assert [s.source for s in view.suggestions] == [SuggestionSource.GATEWAY_BACKEND]

    @pytest.mark.asyncio
    async def test_unexpected_list_failure_never_returns_exception_text(
        self,
        fake_aoai: FakeCognitiveServices,
        gateway_repository: InMemoryGatewayRepository,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fail(self: SubscriptionScanner) -> list[dict[str, object]]:
            raise RuntimeError("Authorization: Bearer secret-token")

        monkeypatch.setattr(SubscriptionScanner, "list_subscriptions", fail)
        service = build_endpoint_service(fake_aoai, gateway_repository=gateway_repository)

        view = await service.suggestions(ACTOR)

        assert view.scan_status == SubscriptionScanStatus.LIST_FAILED
        assert view.scan_message == UNEXPECTED_LIST_FAILURE
        assert "secret-token" not in view.model_dump_json()
        assert [item.scope for item in view.scan_remediation] == [
            f"/subscriptions/{SUBSCRIPTION_PLACEHOLDER}"
        ]

    @pytest.mark.asyncio
    async def test_registered_endpoints_are_marked(self, endpoint_service) -> None:
        await endpoint_service.register(ACTOR, _create())

        view = await endpoint_service.suggestions(ACTOR)
        scanned = [s for s in view.suggestions if s.source == SuggestionSource.SUBSCRIPTION_SCAN]
        assert scanned[0].already_registered is True
        assert scanned[0].model_endpoint_id is not None

    @pytest.mark.asyncio
    async def test_account_counts_as_registered_through_its_project(
        self, endpoint_service
    ) -> None:
        project = await endpoint_service.register(
            ACTOR, _create(azure_resource_id=AI_PROJECT_ID.replace("contoso-aoai", "CONTOSO-AOAI"))
        )

        view = await endpoint_service.suggestions(ACTOR)

        scanned = [s for s in view.suggestions if s.source == SuggestionSource.SUBSCRIPTION_SCAN]
        # The project's models are the account's, so the account is not offered again.
        assert [s.account_name for s in scanned] == ["contoso-aoai"]
        assert scanned[0].already_registered is True
        assert scanned[0].model_endpoint_id == project.id

    @pytest.mark.asyncio
    async def test_suggests_ai_backends_observed_in_a_gateway(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        gateway = _gateway()
        await gateway_repository.record_gateway_state(gateway)
        await gateway_repository.replace_observed(
            ACTOR.tenant_id,
            gateway.id,
            [
                ObservedBackend(
                    id=new_id("obsBackend"),
                    tenant_id=ACTOR.tenant_id,
                    gateway_id=gateway.id,
                    snapshot_id="snap-1",
                    name="aoai-backend",
                    url="https://other-account.openai.azure.com/openai",
                    ai_kind=AiBackendKind.AZURE_OPENAI,
                ),
                ObservedBackend(
                    id=new_id("obsBackend"),
                    tenant_id=ACTOR.tenant_id,
                    gateway_id=gateway.id,
                    snapshot_id="snap-1",
                    name="plain-backend",
                    url="https://contoso-fn.azurewebsites.net/api",
                ),
            ],
            "snap-1",
        )

        view = await endpoint_service.suggestions(ACTOR)
        from_gateway = [
            s for s in view.suggestions if s.source == SuggestionSource.GATEWAY_BACKEND
        ]

        # Only the AI host is offered; the Functions backend is not a model endpoint.
        assert len(from_gateway) == 1
        assert str(from_gateway[0].endpoint) == "https://other-account.openai.azure.com/"
        assert from_gateway[0].provider == ModelProvider.AZURE_OPENAI
        assert SERVICE_NAME in from_gateway[0].reason

    @pytest.mark.asyncio
    async def test_scan_absent_when_no_scanner(
        self, fake_aoai: FakeCognitiveServices, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        service = build_endpoint_service(
            fake_aoai, gateway_repository=gateway_repository, scanner=False
        )
        view = await service.suggestions(ACTOR)
        assert view.suggestions == []
        assert view.subscriptions_scanned == 0
        # A deployment that never enabled the scan has nothing to explain or remediate.
        assert view.scan_status == SubscriptionScanStatus.NOT_CONFIGURED
        assert view.scan_message is None
        assert view.scan_remediation == []


def _snapshot(*, enabled: bool) -> ModelAccessSnapshot:
    return ModelAccessSnapshot(
        version=2,
        settings=ModelAccessSettings(),
        grants=[
            ModelAccessGrant(
                entitlement_id="entitlement_1",
                subject=EntitlementSubject(kind=EntitlementSubjectKind.USER, id="user_1"),
                object_id="user-object-id",
                display_name="User",
                subscription_name="mosaic-grant-1",
                enabled=enabled,
                intent_digest="fixture",
            )
        ],
    )


class TestRemoval:
    """An endpoint can't be removed while a publication from it may own anything in APIM."""

    @staticmethod
    def _publication(endpoint_id: str, deployment: str, **overrides: object) -> Publication:
        payload: dict[str, object] = {
            "id": new_id("publication"),
            "tenant_id": ACTOR.tenant_id,
            "gateway_id": "gateway_1",
            "model_endpoint_id": endpoint_id,
            "deployment_name": deployment,
            "provider": ModelProvider.AZURE_OPENAI,
            "display_name": f"Contoso {deployment}",
            "api_name": deployment,
            "api_path": deployment,
            "backend_name": deployment,
            "fragment_name": deployment,
            "product_name": deployment,
            "subscription_name": deployment,
            "shape_version": "1",
        }
        payload.update(overrides)
        return Publication.model_validate(payload)

    @staticmethod
    def _owned_api(name: str) -> PublishedResource:
        return PublishedResource(
            kind=PublishedResourceKind.API,
            name=name,
            resource_id=f"{RESOURCE_ID}/apis/{name}",
            created_by_mosaic=True,
        )

    async def _endpoint_with(
        self,
        service,
        gateway_repository: InMemoryGatewayRepository,
        *publications: dict[str, object],
    ) -> tuple[str, list[Publication]]:
        endpoint = await service.register(ACTOR, _create(name="Contoso models"))
        await service.sync_now(ACTOR, endpoint.id)
        saved = []
        for index, overrides in enumerate(publications):
            publication = self._publication(endpoint.id, f"deployment-{index}", **overrides)
            saved.append(await gateway_repository.record_publication_state(publication))
        return endpoint.id, saved

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"status": PublicationStatus.PUBLISHED}, id="published"),
            pytest.param({"status": PublicationStatus.APPLYING}, id="applying"),
            # Rollback left something behind, so the run failed with a resource still owned.
            pytest.param({"status": PublicationStatus.FAILED}, id="failed-with-orphans"),
            pytest.param({"status": PublicationStatus.DRAFT}, id="draft-still-owning"),
        ],
    )
    async def test_publication_owning_resources_blocks_removal(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
        gateway_repository: InMemoryGatewayRepository,
        overrides: dict[str, object],
    ) -> None:
        endpoint_id, (publication,) = await self._endpoint_with(
            endpoint_service,
            gateway_repository,
            {**overrides, "resources": [self._owned_api("deployment-0")]},
        )

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.delete(ACTOR, endpoint_id)

        assert refused.value.message == (
            "Unpublish the model published from Contoso models before removing it. Its API "
            "would keep serving traffic in API Management with nothing in MOSAIC to change or "
            "remove it."
        )
        assert refused.value.details == {
            "id": endpoint_id,
            "name": "Contoso models",
            "publications": [
                {
                    "id": publication.id,
                    "displayName": "Contoso deployment-0",
                    "status": str(publication.status),
                    "gatewayId": "gateway_1",
                }
            ],
        }
        assert endpoint_id in endpoint_repository.endpoints
        assert endpoint_repository.observed
        assert publication.id in gateway_repository.publications

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            # An apply was interrupted: MOSAIC can't know what reached APIM.
            pytest.param(
                {"status": PublicationStatus.FAILED, "access_state": "unknown"},
                id="interrupted-access-unknown",
            ),
            pytest.param({"access_state": "applying"}, id="access-applying"),
            pytest.param({"status": PublicationStatus.APPLYING}, id="applying-no-resources-yet"),
            pytest.param(
                {"applied_access": _snapshot(enabled=True), "access_state": "applied"},
                id="enabled-grant",
            ),
        ],
    )
    async def test_publication_that_may_own_resources_blocks_removal(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
        gateway_repository: InMemoryGatewayRepository,
        overrides: dict[str, object],
    ) -> None:
        endpoint_id, (publication,) = await self._endpoint_with(
            endpoint_service, gateway_repository, overrides
        )

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.delete(ACTOR, endpoint_id)

        assert [item["id"] for item in refused.value.details["publications"]] == [
            publication.id
        ]
        assert endpoint_id in endpoint_repository.endpoints

    @pytest.mark.asyncio
    async def test_lists_every_blocking_publication_and_says_so_in_the_plural(
        self, endpoint_service, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        endpoint_id, (first, _, third) = await self._endpoint_with(
            endpoint_service,
            gateway_repository,
            {"status": PublicationStatus.PUBLISHED, "resources": [self._owned_api("a")]},
            {},
            {"status": PublicationStatus.FAILED, "access_state": "unknown"},
        )

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.delete(ACTOR, endpoint_id)

        assert refused.value.message.startswith(
            "Unpublish the models published from Contoso models before removing it. Their APIs"
        )
        assert [item["id"] for item in refused.value.details["publications"]] == [
            first.id,
            third.id,
        ]
        # A refusal removes nothing, not even the draft that would otherwise go with it.
        assert len(gateway_repository.publications) == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({}, id="never-applied-draft"),
            pytest.param({"status": PublicationStatus.PLANNED}, id="planned"),
            pytest.param({"status": PublicationStatus.ROLLED_BACK}, id="rolled-back"),
            # What a successful unpublish leaves: a draft, nothing owned, every grant disabled.
            pytest.param(
                {
                    "status": PublicationStatus.DRAFT,
                    "access_state": "applied",
                    "applied_access": _snapshot(enabled=False),
                    "last_applied_at": utc_now(),
                },
                id="unpublished",
            ),
            # A governed apply that failed closed: nothing is owned and access was denied.
            pytest.param(
                {"status": PublicationStatus.FAILED, "access_state": "failed"},
                id="failed-closed",
            ),
        ],
    )
    async def test_publication_owning_nothing_is_removed_with_the_endpoint(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
        gateway_repository: InMemoryGatewayRepository,
        overrides: dict[str, object],
    ) -> None:
        endpoint_id, (publication,) = await self._endpoint_with(
            endpoint_service, gateway_repository, overrides
        )
        other = await gateway_repository.record_publication_state(
            self._publication("endpoint_other", "unrelated")
        )

        await endpoint_service.delete(ACTOR, endpoint_id)

        assert endpoint_id not in endpoint_repository.endpoints
        assert endpoint_repository.observed == {}
        # It could never be planned again without its endpoint, so it is not left behind.
        assert list(gateway_repository.publications) == [other.id]
        audit = [
            event
            for event in gateway_repository.audit_events.values()
            if event.resource_id == publication.id
        ]
        assert [event.action for event in audit] == ["publication.removed"]
        assert audit[0].details == {
            "reason": "modelEndpoint.removed",
            "modelEndpointId": endpoint_id,
        }
        assert gateway_repository.publication_locks == {}

    @pytest.mark.asyncio
    async def test_publication_locked_by_a_run_blocks_removal(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
        gateway_repository: InMemoryGatewayRepository,
    ) -> None:
        endpoint_id, (draft, locked) = await self._endpoint_with(
            endpoint_service, gateway_repository, {}, {}
        )
        # An apply has just claimed this draft and may be about to create resources for it.
        await gateway_repository.acquire_publication_lock(ACTOR.tenant_id, locked.id, "run_1")

        with pytest.raises(ConflictError) as refused:
            await endpoint_service.delete(ACTOR, endpoint_id)

        assert [item["id"] for item in refused.value.details["publications"]] == [locked.id]
        assert endpoint_id in endpoint_repository.endpoints
        assert {draft.id, locked.id} <= set(gateway_repository.publications)
        # The locks this removal took are released; the run's own lock is untouched.
        assert gateway_repository.publication_locks == {
            (ACTOR.tenant_id, locked.id): "run_1"
        }

    @pytest.mark.asyncio
    async def test_endpoint_without_publications_is_removed(
        self,
        endpoint_service,
        endpoint_repository: InMemoryModelEndpointRepository,
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)

        await endpoint_service.delete(ACTOR, endpoint.id)

        assert endpoint_repository.endpoints == {}
        assert endpoint_repository.observed == {}


class TestStaleRuns:
    @pytest.mark.asyncio
    async def test_orphaned_runs_are_reaped(
        self, endpoint_service, endpoint_repository: InMemoryModelEndpointRepository
    ) -> None:
        endpoint = await endpoint_service.register(ACTOR, _create())
        await endpoint_service.sync_now(ACTOR, endpoint.id)
        run = (await endpoint_service.list_sync_runs(ACTOR, endpoint.id))[0]
        endpoint_repository.sync_runs[run.id] = run.model_copy(
            update={"status": GatewaySyncStatus.RUNNING}
        )

        reaped = await endpoint_service.reap_stale_sync_runs(ACTOR.tenant_id)

        assert reaped == 1
        reaped_run = await endpoint_service.get_sync_run(ACTOR, run.id)
        assert reaped_run.status == GatewaySyncStatus.FAILED
        assert "restarted" in reaped_run.errors[-1]
