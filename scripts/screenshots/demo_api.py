"""Run the real MOSAIC API against a fictional Contoso estate, for README screenshots.

The API is the production FastAPI app with in-memory repositories. Its Azure-facing services are
rebuilt on the fakes in :mod:`scripts.screenshots.demo_fakes`, and the estate is seeded through
MOSAIC's own services (register, sync, import, publish, grant, request, approve), so every page
renders exactly what the product would show for that estate.

Nothing here reaches Azure, Entra, Key Vault, or an MCP server. Every name, address, identifier,
and key is invented. Run it on its own to browse the demo estate with ``npm run dev``::

    python -m uv run python -m scripts.screenshots.demo_api

Requests from a portal origin are answered as the demo end user; everything else is answered as
the demo administrator. Local authentication is refused outside local and test environments, so
this cannot be pointed at a deployed MOSAIC.
"""

import argparse
import copy
import csv
import hashlib
import json
import math
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import uvicorn
from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from mosaic_api.approvals import ApprovalPolicySaveInput
from mosaic_api.attribution import (
    AttributionExceptionUpdate,
    AttributionPolicyUpdate,
    AttributionPriorityUpdate,
)
from mosaic_api.auth import AuthContext
from mosaic_api.azure_connections import (
    AzureConnection,
    AzureConnectionCreate,
    AzureConnectionService,
)
from mosaic_api.billing_pricing import (
    AnthropicBillingConnectionCreate,
    AnthropicBillingSignIn,
    BillingCandidateMapping,
    BillingConnectionCreate,
    BillingMappingsUpdateRequest,
    BillingPublishRequest,
    previous_complete_month,
)
from mosaic_api.budgets import BudgetAction, BudgetUpdate, EmailSettingsUpdate, EmailTest
from mosaic_api.clouds import AzureCloud, azure_ai_cloud, cloud_profile
from mosaic_api.config import (
    AuthMode,
    Environment,
    RepositoryBackend,
    Settings,
    UsageSourceMode,
)
from mosaic_api.cost_center_change_requests import (
    ChangeApproval,
    ChangeRequestCreate,
    RoleBudgetChange,
    SharedBudgetChange,
)
from mosaic_api.cost_center_requests import (
    CostCenterRequestApproval,
    CostCenterRequestCreate,
    ProposedPocs,
)
from mosaic_api.cost_centers import (
    CostCenterCreate,
    CostCenterLimit,
    CostCenterLimitsUpdate,
    CostCenterResourceAccess,
    CostCenterResourceAccessMode,
    CostCenterUpdate,
    PersonLimits,
    PocAssignmentsUpdate,
    PocSelection,
    PooledQuota,
)
from mosaic_api.domain import (
    AccessRequestApproval,
    AccessRequestCreate,
    AccessRequestState,
    ApiShape,
    AuditEvent,
    CatalogEntryUpdate,
    CognitiveServicesResourceId,
    DeclaredDeploymentCreate,
    DirectoryObject,
    Entitlement,
    EntitlementCreate,
    EntitlementEnforcement,
    EntitlementResource,
    EntitlementResourceKind,
    EntitlementSubject,
    EntitlementSubjectKind,
    EntitlementUpdate,
    GatewayCreate,
    GatewayRuntimeChoice,
    GatewayUpdate,
    GroupCreate,
    ImportRequest,
    McpEndpoint,
    McpEndpointCreate,
    McpModelCallerUpdate,
    McpPublicationCreate,
    ModelAccessSettings,
    ModelApi,
    ModelApiCatalogUpdate,
    ModelCatalogSummaryUpdate,
    ModelEndpointCreate,
    ModelProvider,
    PrincipalCreate,
    PrincipalKind,
    Publication,
    PublicationCreate,
    PublicationStatus,
    PublishRunStatus,
    RequestEnforcement,
    RequestFormContextInput,
    RequestFormDefinition,
    RequestFormPublishInput,
    RequestFormSubmission,
    SelfHostedEvidenceCreate,
    TokenEnforcement,
    deterministic_id,
    entitlement_id,
    general_cost_center_id,
    mcp_server_id,
    model_api_id,
    publication_id,
    subject_kind_for,
    utc_now,
)
from mosaic_api.environments import EnvironmentColor, EnvironmentCreate
from mosaic_api.governed_apis import GovernedApiUpdate
from mosaic_api.integrations.aoai import CognitiveServicesClient
from mosaic_api.integrations.aoai.backend_key_access import KeyVaultLocator
from mosaic_api.integrations.aoai.client import SubscriptionScanner
from mosaic_api.integrations.aoai.key_check import KeyCheckOutcome, KeyCheckResult
from mosaic_api.integrations.aoai.lifecycle_source import AzureAccountLifecycleSource
from mosaic_api.integrations.aoai.writer import ModelDeploymentWriter
from mosaic_api.integrations.apim import ApimClient, ApimWriter, ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient, ApimKeyManager
from mosaic_api.integrations.apim.model_apis import CURATED_SHAPE_VERSION, default_names
from mosaic_api.integrations.bedrock_list_source import BedrockListSource
from mosaic_api.integrations.billing_anthropic import (
    Combination,
    Line,
    MonthFigures,
    template_csv,
)
from mosaic_api.integrations.email import EmailAccessResult, EmailMessage, EmailSendResult
from mosaic_api.integrations.graph import DirectoryPhoto, FakeGroupManagement
from mosaic_api.integrations.graph.fake import FakeDirectoryLookup
from mosaic_api.integrations.graph.notifications import AdministratorDiscovery, NotificationContact
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.integrations.price_updates import LATEST_URL, PriceUpdateFeed
from mosaic_api.integrations.provider_list_source import ProviderListSource
from mosaic_api.integrations.provider_model_list import ListedModel, ModelList, ProviderModelList
from mosaic_api.integrations.teams import (
    TeamsHttpTransport,
    TeamsLifecycleAuthenticator,
    WorkflowEndpointPolicy,
)
from mosaic_api.main import create_app
from mosaic_api.model_classes import ModelClass, ModelClassChoice, ModelClassSettingsUpdate
from mosaic_api.model_lifecycle import ProposalContextUpdate
from mosaic_api.model_pools import (
    ModelPoolCreate,
    ModelPoolType,
    ModelPoolUpdate,
    ModelPoolVisibility,
    PoolMemberSpec,
    PoolModelSpec,
    uses_backend_pools,
)
from mosaic_api.notifications import (
    CapabilityCheck,
    CategoryNotificationPreference,
    ChannelCadence,
    DigestSchedule,
    NotificationAudience,
    NotificationCategory,
    NotificationChannelSettingsInput,
    NotificationEventType,
    NotificationPreferencesInput,
    NotificationRouteInput,
    NotificationSubject,
    NotificationTemplateData,
    PersonalTeamsSettingsInput,
    TeamsDestinationInput,
)
from mosaic_api.pricing import (
    DeploymentPricingUpdate,
    EndpointPricingUpdate,
    ModelPrice,
    PriceCreate,
    PriceMatch,
    PriceSeed,
    PriceSource,
    RetailMeters,
)
from mosaic_api.pricing_catalog import (
    CatalogActivateRequest,
    CatalogDefinition,
    CatalogEvidence,
    CatalogPackage,
    canonical_json,
)
from mosaic_api.repositories import (
    GatewayRepository,
    InMemoryEntitlementRepository,
    ModelEndpointRepository,
)
from mosaic_api.role_budgets import (
    BudgetRole,
    RoleBudgetsUpdate,
    RoleLimit,
    RoleMember,
    RoleMemberKind,
)
from mosaic_api.services import (
    DirectoryService,
    EntitlementService,
    EnvironmentService,
    GatewayService,
    McpEndpointService,
    ModelEndpointService,
    PublishingService,
    UsageService,
)
from mosaic_api.services.analytics import AnalyticsService
from mosaic_api.services.approval_ai import APPROVAL_CONTRACT, AdvisoryContract
from mosaic_api.services.approval_events import GrantNotificationRecipientResolver
from mosaic_api.services.attribution import AttributionService
from mosaic_api.services.bedrock_keys import BedrockKeyService
from mosaic_api.services.budget_gate import BlockedListGate
from mosaic_api.services.budgets import BudgetService
from mosaic_api.services.cost_center_change_requests import CostCenterChangeRequestService
from mosaic_api.services.cost_center_contacts import CostCenterContactService
from mosaic_api.services.cost_center_requests import CostCenterRequestService
from mosaic_api.services.cost_centers import CostCenterService
from mosaic_api.services.directory import Actor
from mosaic_api.services.feature_readiness import gateway_usage_probe
from mosaic_api.services.governed_apis import GovernedApiService
from mosaic_api.services.mcp_endpoints import build_mcp_client_factory
from mosaic_api.services.mcp_publishing import McpPublishingService
from mosaic_api.services.model_classes import ModelClassService
from mosaic_api.services.model_deployments import ModelDeploymentService
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from mosaic_api.services.model_pools import ModelPoolService
from mosaic_api.services.notification_events import build_notification_event
from mosaic_api.services.notification_visibility import NotificationVisibility
from mosaic_api.services.notifications import NotificationDispatchResult
from mosaic_api.services.pool_health import PoolHealthService
from mosaic_api.services.portal_access import PortalAccessService
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.role_budgets import RoleBudgetService
from mosaic_api.services.runtime_usage import (
    RuntimeUsageService,
    calls_counted,
    counted_calls,
    usage_sources,
)
from mosaic_api.services.self_hosted import RUNTIME_RULES, recorded_evidence
from mosaic_api.services.tags import TagService
from mosaic_api.services.teams import TeamsChannelDispatcher, TeamsPersonalDispatcher, TeamsService
from mosaic_api.services.telemetry import TelemetryService, member_host
from mosaic_api.services.usage import RollupUsageSource
from mosaic_api.services.usage_rollup import UsageRollupService, summary_items
from mosaic_api.signed_prices import MIN_KEY_BITS, PriceRelease, key_id, packaged_release
from mosaic_api.tags import TagDefinition, TagSettingsUpdate
from mosaic_api.usage_telemetry import UsageMetrics, UsageSummaryEntry
from PIL import Image, ImageDraw
from pydantic import SecretStr

from scripts.price_publish import pointer, sign
from scripts.screenshots.demo_adoption import seed_new_model_rules
from scripts.screenshots.demo_fakes import (
    AI_RESOURCE_ID,
    DEV_GATEWAY_RESOURCE_ID,
    EDGE_GATEWAY_RESOURCE_ID,
    EDGE_INSIGHTS_RESOURCE_ID,
    FOUNDRY_NORTH_CENTRAL_RESOURCE_ID,
    FOUNDRY_RESOURCE_ID,
    FOUNDRY_WEST_RESOURCE_ID,
    GATEWAY_RESOURCE_ID,
    GOV_AI_RESOURCE_ID,
    GOV_GATEWAY_RESOURCE_ID,
    KEY_VAULT_ID,
    PARTNER_GATEWAY_RESOURCE_ID,
    UNCONFIRMED_AI_RESOURCE_ID,
    DemoApim,
    DemoAws,
    DemoBotTokens,
    DemoLogs,
    DemoTeamsProvider,
    DemoTeamsVault,
    FakeCredential,
    FakeKeyStore,
    FakeRuntimeLogs,
    PoolMemberTraffic,
    TrafficStream,
    build_cognitive_accounts,
    build_key_store,
    build_key_vault,
    build_mcp_servers,
    cognitive_handler,
    gateway_handler,
    log_every_call,
    mcp_handler,
    report_to_insights,
    send_logs_to_workspace,
)
from scripts.screenshots.demo_onboarding import NEW_MODEL_SUMMARY, seed_model_onboarding

TENANT_ID = "5f2d7c1e-8a3b-4c9d-b0e1-f2a3b4c5d6e7"
MOSAIC_PRINCIPAL_ID = "6e3f8d2a-9b4c-4d0e-a1f2-a3b4c5d6e7f8"
MODEL_RUNTIME_CLIENT_ID = "7f4a9e3b-0c5d-4e1f-b2a3-b4c5d6e7f809"
MODEL_CLIENT_ID = "8a5b0f4c-1d6e-4f2a-83b4-c5d6e7f8091a"
GOV_TENANT_ID = "9b6c1a5d-2e7f-4031-94c5-d6e7f8091a2b"
GOV_CLIENT_ID = "ac7d2b6e-3f80-4142-a5d6-e7f8091a2b3c"
SUBSCRIPTION_COUNTER = "@(context.Subscription.Id)"
PARTNER_FOUNDRY_URL = "https://fabrikam-foundry.services.ai.azure.com/api/projects/partner-models"
# Fictional. The console masks it, and MOSAIC keeps it only in the demo's Key Vault double.
PARTNER_FOUNDRY_DEMO_KEY = "demo-foundry-key-not-a-real-key-0000"

DEFAULT_API_PORT = 8000
DEFAULT_CONSOLE_PORT = 5173
DEFAULT_PORTAL_PORT = 5174


@dataclass(frozen=True)
class Person:
    label: str
    object_id: str
    kind: str = "user"


# Microsoft's long-standing fictional demo personas and invented workloads. None is a real person.
ADELE = Person("Adele Vance", "11a0f3c2-4b6d-4e8f-9a1b-2c3d4e5f6a7b")
ALEX = Person("Alex Wilber", "22b1e4d3-5c7e-4f90-8b2c-3d4e5f6a7b8c")
DIEGO = Person("Diego Siciliani", "33c2f5e4-6d8f-4a01-9c3d-4e5f6a7b8c9d")
MEGAN = Person("Megan Bowen", "44d3a6f5-7e90-4b12-8d4e-5f6a7b8c9d0e")
ISAIAH = Person("Isaiah Langer", "55e4b7a6-8fa1-4c23-9e5f-6a7b8c9d0e1f")
LIDIA = Person("Lidia Holloway", "66f5c8b7-90b2-4d34-8f6a-7b8c9d0e1f2a")
NESTOR = Person("Nestor Wilke", "77a6d9c8-a1c3-4e45-9a7b-8c9d0e1f2a3b")
PATTI = Person("Patti Fernandez", "88b7e0d9-b2d4-4f56-8b8c-9d0e1f2a3b4c")
PRADEEP = Person("Pradeep Gupta", "99c8f1ea-c3e5-4a67-9c9d-0e1f2a3b4c5d")
JOHANNA = Person("Johanna Lorenz", "a0d9a2fb-d4f6-4b78-8d0e-1f2a3b4c5d6e")
JORDAN = Person("Jordan Rowan", "00000000-0000-4000-8000-000000000045")
SUPPORT_COPILOT = Person(
    "Contoso Support Copilot", "b1eab30c-e5a7-4c89-9e1f-2a3b4c5d6e7f", "servicePrincipal"
)
CLAIMS_TRIAGE = Person(
    "Claims triage function", "c2fbc41d-f6b8-4d9a-8f2a-3b4c5d6e7f80", "managedIdentity"
)
DOCS_INDEXER = Person("Docs indexer", "d3acd52e-a7c9-4eab-9a3b-4c5d6e7f8091", "managedIdentity")
# The managed identity the Docs Search MCP server runs as. Its tools call GPT-4o mini, and Claude
# Sonnet through the Anthropic pool, as it, on its own grants, for the people who called the
# server. See ADR 0025.
DOCS_SEARCH_SERVICE = Person(
    "Docs Search service", "f6a7b8c9-d0e1-4f23-8a45-b6c7d8e9f0a1", "managedIdentity"
)
SALES_INSIGHTS = Person(
    "Sales insights bot", "e4bde63f-b8da-4fbc-8b4c-5d6e7f8091a2", "servicePrincipal"
)
MARKET_RESEARCH_AGENT = Person(
    "Market Research Agent", "1a2b3c4d-5e6f-4789-8abc-0d1e2f3a4b5c", "agentIdentity"
)
INVOICE_RECONCILIATION_AGENT = Person(
    "Invoice Reconciliation Agent", "3c4d5e6f-7081-49ab-8cde-2f3a4b5c6d7e", "agentIdentity"
)
SCHEDULING_ASSISTANT_AGENT = Person(
    "Scheduling Assistant Agent", "5e6f7081-92a3-4bcd-8ef0-4b5c6d7e8f90", "agentIdentity"
)
SCHEDULING_ASSISTANT = Person(
    "Scheduling Assistant", "708192a3-b4c5-4def-8012-6d7e8f901a2b", "agentUser"
)
AI_MODEL_USERS = Person("AI Model Users", "8192a3b4-c5d6-4ef0-9123-7e8f901a2b3c", "securityGroup")
FINANCE_AI_PILOT = Person(
    "Finance AI Pilot", "92a3b4c5-d6e7-4f01-8234-8f901a2b3c4d", "securityGroup"
)
AGENT_BUILDERS = Person("Agent Builders", "a3b4c5d6-e7f8-4012-9345-901a2b3c4d5e", "securityGroup")

AGENT_BLUEPRINTS = {
    MARKET_RESEARCH_AGENT.object_id: "2b3c4d5e-6f70-489a-9bcd-1e2f3a4b5c6d",
    INVOICE_RECONCILIATION_AGENT.object_id: "4d5e6f70-8192-4abc-9def-3a4b5c6d7e8f",
    SCHEDULING_ASSISTANT_AGENT.object_id: "6f708192-a3b4-4cde-9f01-5c6d7e8f901a",
}
AGENT_USER_PARENTS = {
    SCHEDULING_ASSISTANT.object_id: SCHEDULING_ASSISTANT_AGENT.object_id,
}

PEOPLE = [
    ADELE,
    ALEX,
    DIEGO,
    MEGAN,
    ISAIAH,
    LIDIA,
    NESTOR,
    PATTI,
    PRADEEP,
    JOHANNA,
    SUPPORT_COPILOT,
    CLAIMS_TRIAGE,
    DOCS_INDEXER,
    DOCS_SEARCH_SERVICE,
    SALES_INSIGHTS,
    MARKET_RESEARCH_AGENT,
    INVOICE_RECONCILIATION_AGENT,
    SCHEDULING_ASSISTANT_AGENT,
    SCHEDULING_ASSISTANT,
    AI_MODEL_USERS,
    FINANCE_AI_PILOT,
    AGENT_BUILDERS,
]

EXTRA_DIRECTORY_OBJECTS = [
    DirectoryObject(
        object_id=JORDAN.object_id,
        kind=PrincipalKind.USER,
        display_name=JORDAN.label,
        detail="jordan.rowan@contoso.com",
    ),
    DirectoryObject(
        object_id="b4c5d6e7-f809-4123-8456-0a1b2c3d4e5f",
        kind=PrincipalKind.USER,
        display_name="Henrietta Mueller",
        detail="henrietta.mueller@contoso.com",
    ),
    DirectoryObject(
        object_id="c5d6e7f8-091a-4234-9567-1b2c3d4e5f60",
        kind=PrincipalKind.AGENT_IDENTITY,
        display_name="Benefits Bot Agent",
        detail="c5d6e7f8-091a-4234-9567-1b2c3d4e5f60",
        app_id="c5d6e7f8-091a-4234-9567-1b2c3d4e5f60",
        blueprint_id="d6e7f809-1a2b-4345-8678-2c3d4e5f6071",
    ),
    DirectoryObject(
        object_id="e7f8091a-2b3c-4456-9789-3d4e5f607182",
        kind=PrincipalKind.SECURITY_GROUP,
        display_name="Retail AI Champions",
        detail="retail-ai-champions",
    ),
]

DIRECTORY_GROUP_MEMBERS = {
    AI_MODEL_USERS.object_id: [
        MEGAN.object_id,
        ISAIAH.object_id,
        LIDIA.object_id,
        MARKET_RESEARCH_AGENT.object_id,
    ],
    FINANCE_AI_PILOT.object_id: [
        DIEGO.object_id,
        LIDIA.object_id,
        INVOICE_RECONCILIATION_AGENT.object_id,
    ],
    AGENT_BUILDERS.object_id: [
        MARKET_RESEARCH_AGENT.object_id,
        INVOICE_RECONCILIATION_AGENT.object_id,
        SCHEDULING_ASSISTANT_AGENT.object_id,
    ],
}

# The administrator signed in to the console, and the end user signed in to the portal.
ADMIN = ADELE
PORTAL_USER = MEGAN

GROUPS: list[tuple[str, str, list[Person]]] = [
    (
        "AI Platform Engineers",
        "Run the shared AI gateway and review access requests.",
        [ADELE, ALEX, PRADEEP],
    ),
    (
        "Data Science",
        "Analysts and data scientists building on shared models.",
        [MEGAN, ISAIAH, LIDIA, JOHANNA],
    ),
    (
        "Customer Support Agents",
        "Frontline support staff using assisted replies.",
        [PATTI, NESTOR],
    ),
    ("Finance Analysts", "Forecasting and reporting.", [DIEGO, LIDIA]),
]

# The cost centers Contoso charges its AI use to, beside the built-in General, which stays the
# tenant's default: code, name, description, owners, and whether their grants may use keys.
COST_CENTERS: list[tuple[str, str, str, list[str], bool]] = [
    (
        "CI-204",
        "Customer Insights",
        "Churn analysis, research notebooks and the market research agent.",
        ["megan.bowen@contoso.com", "lidia.holloway@contoso.com"],
        True,
    ),
    (
        "CS-110",
        "Customer Support",
        "The support copilot and the frontline support team.",
        ["patti.fernandez@contoso.com"],
        True,
    ),
    (
        "FIN-310",
        "Finance",
        "Forecasting, invoices and the finance AI pilot. Microsoft Entra tokens only.",
        ["diego.siciliani@contoso.com"],
        False,
    ),
    (
        "CLM-520",
        "Claims Operations",
        "Claims triage automation.",
        ["johanna.lorenz@contoso.com"],
        True,
    ),
]
# Who an administrator charged to which cost center when onboarding them. Everyone else gets the
# tenant's default, General.
DEFAULT_COST_CENTERS = {
    MEGAN.object_id: "CI-204",
    ISAIAH.object_id: "CI-204",
    MARKET_RESEARCH_AGENT.object_id: "CI-204",
    PATTI.object_id: "CS-110",
    NESTOR.object_id: "CS-110",
    SUPPORT_COPILOT.object_id: "CS-110",
    DIEGO.object_id: "FIN-310",
    INVOICE_RECONCILIATION_AGENT.object_id: "FIN-310",
    CLAIMS_TRIAGE.object_id: "CLM-520",
}
# The direct Entra members explicitly seeded for each fictional cost center.
COST_CENTER_MEMBERS: dict[str, list[Person]] = {
    "CI-204": [MEGAN, ISAIAH, LIDIA, MARKET_RESEARCH_AGENT],
    "CS-110": [SUPPORT_COPILOT, PATTI, NESTOR],
    "FIN-310": [DIEGO, LIDIA, INVOICE_RECONCILIATION_AGENT],
    "CLM-520": [CLAIMS_TRIAGE],
}

DEMO_EMAIL_MAILBOX_ID = "bd8e3c7a-4f91-4253-b6e7-f8091a2b3c4d"
DEMO_EMAIL_SENDER = "notifications@contoso.com"
DEMO_TEAMS_APP_ID = "ce9f4d8b-50a2-4364-87f8-091a2b3c4d5e"
DEMO_BOT_APP_ID = "dfa05e9c-61b3-4475-9809-1a2b3c4d5e6f"


@dataclass(frozen=True)
class DemoBudget:
    """A monthly budget, by cost center code, or None for the organization's."""

    code: str | None
    # How much of the budget the month's spend so far uses when the demo starts. The amount is
    # worked out from that spend, so every capture shows the same levels whatever the date.
    used: float
    action: BudgetAction
    recipients: list[str]


# Customer Insights near its limit, which Megan's portal warns about; Customer Support past its own
# and blocked; Finance on track; and the organization's, which only warns. Claims Operations and
# General have none.
BUDGETS = [
    DemoBudget(None, 0.64, "continue", ["ai-platform@contoso.com"]),
    DemoBudget("CI-204", 0.87, "block", ["insights-leads@contoso.com"]),
    DemoBudget("CS-110", 1.06, "block", ["support-leads@contoso.com"]),
    DemoBudget("FIN-310", 0.42, "continue", []),
]


class DemoEmail:
    """Graph email double that accepts every message and delivers none."""

    def __init__(self) -> None:
        self.accepted: list[EmailMessage] = []

    async def send(
        self, sender_mailbox_id: str, message: EmailMessage, *, operation_id: str
    ) -> EmailSendResult:
        self.accepted.append(message)
        return EmailSendResult(accepted=True, operation_id=operation_id, status_code=202)

    async def check_access(self) -> EmailAccessResult:
        return EmailAccessResult(True, identity_object_id=MOSAIC_PRINCIPAL_ID)

    async def close(self) -> None:
        return None


# Every string that identifies a resource, endpoint, or account in the estate. Captures blur these
# wherever they render, alongside the generic patterns in capture.py.
SENSITIVE_LITERALS = [
    TENANT_ID,
    MOSAIC_PRINCIPAL_ID,
    MODEL_RUNTIME_CLIENT_ID,
    MODEL_CLIENT_ID,
    DEMO_EMAIL_MAILBOX_ID,
    DEMO_TEAMS_APP_ID,
    DEMO_BOT_APP_ID,
    "123456789012",
    "contoso-billing-cur",
    "contoso-billing-project",
    "billing_export",
    "gcp_billing_export_resource_v1_DEMO",
    "MosaicBillingReadRole",
    *(person.object_id for person in PEOPLE),
    *(blueprint for blueprint in AGENT_BLUEPRINTS.values()),
    *(item.object_id for item in EXTRA_DIRECTORY_OBJECTS),
    *(item.blueprint_id for item in EXTRA_DIRECTORY_OBJECTS if item.blueprint_id is not None),
]


def _directory_detail(person: Person) -> str | None:
    if person.kind in {"user", "agentUser"}:
        first, last = person.label.split(" ", 1)
        return f"{first.lower()}.{last.lower()}@contoso.com"
    if person.kind in {"agentIdentity", "servicePrincipal", "managedIdentity"}:
        return person.object_id
    if person.kind == "securityGroup":
        return person.label.lower().replace(" ", "-")
    return None


def _directory_object(person: Person) -> DirectoryObject:
    kind = PrincipalKind(person.kind)
    return DirectoryObject(
        object_id=person.object_id,
        kind=kind,
        display_name=person.label,
        detail=_directory_detail(person),
        app_id=person.object_id if kind == PrincipalKind.AGENT_IDENTITY else None,
        identity_parent_id=AGENT_USER_PARENTS.get(person.object_id),
        blueprint_id=AGENT_BLUEPRINTS.get(person.object_id),
    )


def build_directory_lookup() -> FakeDirectoryLookup:
    objects = [*(_directory_object(person) for person in PEOPLE), *EXTRA_DIRECTORY_OBJECTS]
    image = Image.new("RGB", (96, 96), "#e9f0f8")
    drawing = ImageDraw.Draw(image)
    drawing.ellipse((32, 16, 64, 48), fill="#5379a3")
    drawing.ellipse((16, 54, 80, 118), fill="#5379a3")
    content = BytesIO()
    image.save(content, format="PNG")
    photo = DirectoryPhoto(content=content.getvalue(), content_type="image/png")
    return FakeDirectoryLookup(
        objects,
        DIRECTORY_GROUP_MEMBERS,
        photos={item.object_id: photo for item in objects if item.kind == PrincipalKind.USER},
        tenant_id=TENANT_ID,
        application_permissions=(
            "User.ReadBasic.All",
            "Application.Read.All",
            "AgentIdentity.Read.All",
            "GroupMember.Read.All",
            "Group.Create",
            "GroupMember.ReadWrite.All",
            "Application.ReadWrite.All",
        ),
    )


class DemoAuthenticator:
    """Use distinct fictional administrator, requester and POC personas.

    The browser names the calling SPA in the ``Origin`` header of each cross-origin request, which
    is all a local demo needs to tell the two apart.
    """

    def __init__(
        self,
        tenant_id: str,
        portal_origins: Iterable[str],
        *,
        cost_center_group_id: str | None = None,
    ) -> None:
        self._portal_origins = {origin.rstrip("/").casefold() for origin in portal_origins}
        self._review_origins = {
            origin for origin in self._portal_origins if origin.startswith("http://localhost:")
        }
        self._admin = AuthContext(
            object_id=ADMIN.object_id,
            tenant_id=tenant_id,
            roles=frozenset({"Admin", "User"}),
            name=ADMIN.label,
            username=_directory_detail(ADMIN),
        )
        self._user = AuthContext(
            object_id=PORTAL_USER.object_id,
            tenant_id=tenant_id,
            roles=frozenset({"User"}),
            name=PORTAL_USER.label,
            username=_directory_detail(PORTAL_USER),
            group_ids=frozenset(
                item.casefold()
                for item in (AI_MODEL_USERS.object_id, cost_center_group_id)
                if item is not None
            ),
        )
        self._reviewer = AuthContext(
            object_id=LIDIA.object_id, tenant_id=tenant_id, roles=frozenset({"User"}),
            name=LIDIA.label, username=_directory_detail(LIDIA),
        )

    async def authenticate(self, request: Request) -> AuthContext:
        origin = (request.headers.get("origin") or "").rstrip("/").casefold()
        if origin in self._review_origins:
            return self._reviewer
        return self._user if origin in self._portal_origins else self._admin

    async def close(self) -> None:
        return None


async def _no_sleep(_seconds: float) -> None:
    return None


async def _demo_secret(_secret_uri: str) -> str:
    return "demo-mcp-token-not-a-real-secret"


async def _demo_model_key(_secret_uri: str) -> str:
    return "demo-foundry-key-not-a-real-key"


def _demo_key_versions(store: FakeKeyStore) -> Callable[[str], Awaitable[SecretVersion]]:
    async def read(secret_uri: str) -> SecretVersion:
        # A secret the estate only names holds the same made-up key, with no dates.
        return store.newest(secret_uri) or SecretVersion(SecretStr(await _demo_model_key("")))

    return read


async def _demo_key_check(_origin: str, _key: str) -> KeyCheckResult:
    # The partner's Foundry resource accepts the key, as its real counterpart would.
    return KeyCheckResult(KeyCheckOutcome.ACCEPTED, 200)


async def _demo_token(_audience: str) -> str:
    return "demo-entra-token-not-a-real-token"


class DemoNotificationDirectory:
    async def contact(self, tenant_id: str, object_id: str) -> NotificationContact:
        if tenant_id != TENANT_ID:
            raise SeedError("Notification lookup outside the fictional demo tenant")
        if object_id == DEMO_EMAIL_MAILBOX_ID:
            return NotificationContact(
                object_id=object_id,
                display_name="MOSAIC notification sender",
                mailbox=DEMO_EMAIL_SENDER,
                available=True,
            )
        person = next((person for person in PEOPLE if person.object_id == object_id), None)
        return NotificationContact(
            object_id=object_id,
            display_name=person.label if person else None,
            mailbox=_directory_detail(person) if person else None,
            available=person is not None,
        )

    async def discover_administrators(self, tenant_id: str) -> AdministratorDiscovery:
        return AdministratorDiscovery(
            administrators=[await self.contact(tenant_id, ADMIN.object_id)],
            complete=True,
            fresh_until=utc_now() + timedelta(minutes=5),
        )


class DemoApprovalModel:
    """A local schema-valid advisory response, never a real model invocation."""

    async def caller_claims(self, connection: Any) -> dict[str, Any]:
        return {
            "oid": MOSAIC_PRINCIPAL_ID,
            "tid": TENANT_ID,
            "aud": connection.entra_audience,
            "roles": ["Models.Invoke.Application"],
        }

    async def invoke(
        self,
        _connection: Any,
        _settings: Any,
        evidence: dict[str, Any],
        contract: AdvisoryContract = APPROVAL_CONTRACT,
    ) -> str:
        if contract is not APPROVAL_CONTRACT:
            return json.dumps(NEW_MODEL_SUMMARY)
        return json.dumps(
            {
                "suggestedOutcome": "needsReview",
                "reasons": [
                    {
                        "explanation": "Review the current environment and inherited limits.",
                        "evidenceIds": [next(iter(evidence))],
                    }
                ],
                "missingInformation": [],
                "riskFlags": [],
            }
        )


class DemoNotificationDispatcher:
    supports_idempotency = True

    async def send(self, _delivery: Any, _events: Any) -> NotificationDispatchResult:
        return NotificationDispatchResult(
            outcome="providerAccepted", provider_operation_id="demo-notification-operation"
        )


@dataclass
class DemoServices:
    """The fake-backed services that replace the Azure-facing ones in ``app.state``."""

    directory: DirectoryService
    connections: AzureConnectionService
    gateways: GatewayService
    endpoints: ModelEndpointService
    publishing: PublishingService
    mcp_publishing: McpPublishingService
    mcp_endpoints: McpEndpointService
    entitlements: EntitlementService
    environments: EnvironmentService
    # The seed dates its grants in the past, which only the in-memory store lets it do.
    entitlement_repository: InMemoryEntitlementRepository
    gateway_repository: GatewayRepository
    endpoint_repository: ModelEndpointRepository
    logs: DemoLogs
    telemetry: TelemetryService
    usage_rollups: UsageRollupService
    runtime_usage: RuntimeUsageService
    pricing: PricingService
    cost_centers: CostCenterService
    attribution: AttributionService
    tags: TagService
    portal_access: PortalAccessService
    analytics: AnalyticsService
    budgets: BudgetService
    role_budgets: RoleBudgetService
    teams_provider: DemoTeamsProvider
    teams_vault: DemoTeamsVault
    pools: ModelPoolService
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def aclose(self) -> None:
        await self.budgets.aclose()
        await self.usage_rollups.aclose()
        await self.gateways.aclose()
        await self.endpoints.aclose()
        await self.publishing.aclose()
        await self.mcp_publishing.aclose()
        await self.mcp_endpoints.aclose()
        await self.pools.aclose()
        for client in self.clients:
            await client.aclose()


def _arm(
    handler: Any,
    azure_cloud: AzureCloud = "commercial",
) -> tuple[ArmClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    profile = cloud_profile(azure_cloud)
    arm = ArmClient(
        cast(AsyncTokenCredential, FakeCredential()),
        client=http,
        sleep=_no_sleep,
        base_url=profile.arm_endpoint,
        scope=profile.arm_scope,
    )
    return arm, http


def install_demo_services(app: FastAPI, portal_origins: Iterable[str]) -> DemoServices:
    state = app.state
    settings: Settings = state.settings
    entitlement_repository = state.entitlement_repository
    if not isinstance(entitlement_repository, InMemoryEntitlementRepository):
        raise SeedError("The demo estate needs the in-memory entitlement repository")
    lookup = state.directory_lookup
    if not isinstance(lookup, FakeDirectoryLookup):
        raise SeedError("The screenshot estate requires the injected fictional Graph directory")
    apim = DemoApim()
    dev_apim = DemoApim(DEV_GATEWAY_RESOURCE_ID, public_ip="203.0.113.25")
    edge_apim = DemoApim(EDGE_GATEWAY_RESOURCE_ID, public_ip="203.0.113.27")
    edge_apim.sku_name = "Developer"
    edge_apim.seed_self_hosted("plant-edge", resource_id=EDGE_GATEWAY_RESOURCE_ID)
    report_to_insights(edge_apim, EDGE_INSIGHTS_RESOURCE_ID)
    gov_apim = DemoApim(GOV_GATEWAY_RESOURCE_ID, public_ip="203.0.113.26", azure_cloud="government")
    # Both gateways already send their resource logs to Contoso's workspace, and log every call.
    send_logs_to_workspace(apim)
    send_logs_to_workspace(dev_apim)
    log_every_call(apim)
    log_every_call(dev_apim)
    send_logs_to_workspace(gov_apim)
    log_every_call(gov_apim)
    gateway_arm, gateway_http = _arm(gateway_handler(apim, dev_apim, edge_apim))
    ai_accounts = build_cognitive_accounts()
    ai_arm, ai_http = _arm(cognitive_handler(ai_accounts))
    state.demo_discovery_account = next(
        account for account in ai_accounts if account.resource_id == AI_RESOURCE_ID
    )
    state.demo_foundry_account = next(
        account for account in ai_accounts if account.resource_id == FOUNDRY_RESOURCE_ID
    )
    gov_gateway_arm, gov_gateway_http = _arm(gateway_handler(gov_apim), "government")
    gov_accounts = [
        account
        for account in build_cognitive_accounts()
        if azure_ai_cloud(account.endpoint) == "government"
    ]
    for account in gov_accounts:
        account.accounts_by_subscription = {
            CognitiveServicesResourceId.parse(account.resource_id).subscription_id: [
                candidate._account() for candidate in gov_accounts
            ]
        }
    gov_ai_arm, gov_ai_http = _arm(cognitive_handler(gov_accounts), "government")
    state.demo_government_account = gov_accounts[0]
    vault_arm, vault_http = _arm(build_key_vault().handler)
    mcp_http = httpx.AsyncClient(transport=httpx.MockTransport(mcp_handler(build_mcp_servers())))
    management_store = FakeKeyStore(vault_name="kv-contoso-management")

    async def management_secret(uri: str) -> str:
        value = management_store.current(uri)
        if value is None:
            raise SeedError("The fictional management credential is missing")
        return value

    async def management_token(
        connection: AzureConnection,
        secret: str,
        scopes: tuple[str, ...],
    ) -> AccessToken:
        return AccessToken("demo-management-token-not-real", 9999999999)

    connections = AzureConnectionService(
        state.azure_connection_repository,
        tenant_id=settings.tenant_id,
        gateways=state.gateway_repository,
        endpoints=state.model_endpoint_repository,
        mcps=state.mcp_endpoint_repository,
        secret_reader=management_secret,
        secret_store=management_store,
        token_issuer=management_token,
    )
    state.azure_connection_service = connections

    async def connection_token(endpoint: McpEndpoint, audience: str) -> str:
        return (await connections.mcp_token(endpoint, audience)).token

    def gateway_client(resource: Any) -> ArmClient:
        return gov_gateway_arm if resource.azure_cloud == "government" else gateway_arm

    directory = DirectoryService(
        state.repository,
        gateway_repository=state.gateway_repository,
        entitlement_repository=state.entitlement_repository,
        directory_lookup=lookup,
        group_claims_enabled=settings.entra_group_claims,
        managed_identity_principal_id=settings.managed_identity_principal_id,
        api_client_id=settings.api_client_id,
        spa_client_id=settings.spa_client_id,
        model_runtime_client_id=settings.model_runtime_client_id,
        model_client_id=settings.model_client_id,
        cost_center_repository=state.cost_center_repository,
        cost_center_checks=state.entitlement_service,
    )

    # Built as create_app builds them, with only the Azure-facing clients swapped for fakes.
    gateways = GatewayService(
        state.gateway_repository,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        connection_validator=connections.validate_resource,
        principal_id=MOSAIC_PRINCIPAL_ID,
        environment_repository=state.environment_repository,
        endpoint_repository=state.model_endpoint_repository,
        entitlement_repository=state.entitlement_repository,
        counted_calls=counted_calls(state.usage_rollup_repository),
        calls_counted=calls_counted(state.usage_rollup_repository, running=True),
    )
    key_store = build_key_store()
    demo_aws = DemoAws()
    endpoints = ModelEndpointService(
        state.model_endpoint_repository,
        gateway_repository=state.gateway_repository,
        client_factory=lambda resource: CognitiveServicesClient(
            gov_ai_arm if resource.azure_cloud == "government" else ai_arm, resource
        ),
        connection_validator=connections.validate_resource,
        scanner=SubscriptionScanner(ai_arm),
        scanner_factory=lambda context: SubscriptionScanner(
            gov_ai_arm if context.azure_cloud == "government" else ai_arm
        ),
        principal_id=MOSAIC_PRINCIPAL_ID,
        environment_repository=state.environment_repository,
        secret_resolver=_demo_model_key,
        key_probe=_demo_key_check,
        vault_locator=KeyVaultLocator(vault_arm, known_vault_ids=[KEY_VAULT_ID]),
        key_store=key_store,
    )
    bedrock_keys = BedrockKeyService(
        state.model_endpoint_repository,
        state.gateway_repository,
        secret_reader=_demo_key_versions(key_store),
        key_store=key_store,
        sign_in=demo_aws,
        key_check=demo_aws,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        tenant_id=TENANT_ID,
    )
    # Every gateway MOSAIC manages holds the list of cost centers whose budgets block their calls.
    blocked_list = BlockedListGate(
        state.budget_repository, gateway_repository=state.gateway_repository
    )
    publishing = PublishingService(
        state.gateway_repository,
        self_hosted_evidence=recorded_evidence(state.gateway_repository),
        counted_calls=counted_calls(state.usage_rollup_repository),
        endpoint_repository=state.model_endpoint_repository,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        directory_repository=state.repository,
        entitlement_repository=state.entitlement_repository,
        model_runtime_client_id=settings.model_runtime_client_id,
        environment_repository=state.environment_repository,
        cost_center_repository=state.cost_center_repository,
        blocked_list=blocked_list,
    )
    mcp_publishing = McpPublishingService(
        state.gateway_repository,
        self_hosted_evidence=recorded_evidence(state.gateway_repository),
        counted_calls=counted_calls(state.usage_rollup_repository),
        mcp_endpoint_repository=state.mcp_endpoint_repository,
        entitlement_repository=state.entitlement_repository,
        directory_repository=state.repository,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        runtime_client_id=settings.model_runtime_client_id,
        security_group_claims=settings.entra_group_claims,
        environment_repository=state.environment_repository,
        cost_center_repository=state.cost_center_repository,
        blocked_list=blocked_list,
    )
    mcp_endpoints = McpEndpointService(
        state.mcp_endpoint_repository,
        gateway_repository=state.gateway_repository,
        entitlement_repository=state.entitlement_repository,
        client_factory=build_mcp_client_factory(mcp_http),
        connection_validator=connections.validate_resource,
        secret_resolver=_demo_secret,
        token_resolver=_demo_token,
        connection_token_resolver=connection_token,
        require_https=True,
        allow_private_endpoints=False,
        environment_repository=state.environment_repository,
    )
    state.directory_lookup = lookup
    state.directory_service = directory
    state.gateway_service = gateways
    state.model_endpoint_service = endpoints
    state.bedrock_key_service = bedrock_keys
    state.model_deployment_service = ModelDeploymentService(
        state.model_endpoint_repository,
        gateway_repository=state.gateway_repository,
        endpoint_service=endpoints,
        client_factory=lambda resource: CognitiveServicesClient(
            gov_ai_arm if resource.azure_cloud == "government" else ai_arm, resource
        ),
        writer_factory=lambda resource: ModelDeploymentWriter(
            gov_ai_arm if resource.azure_cloud == "government" else ai_arm, resource
        ),
        connection_validator=connections.validate_resource,
        sleep=_no_sleep,
    )
    state.model_lifecycle_service = ModelLifecycleService(
        state.model_endpoint_repository,
        gateways=state.gateway_repository,
        environments=state.environment_repository,
        cost_centers=state.cost_center_repository,
        sources=[
            AzureAccountLifecycleSource(
                lambda resource: CognitiveServicesClient(
                    gov_ai_arm if resource.azure_cloud == "government" else ai_arm, resource
                ),
                connections.validate_resource,
            ),
            # The demo has no client that could reach a provider, so its lists are invented here.
            ProviderListSource(
                DemoModelLists().read,
                endpoints.provider_key,
                endpoints.provider_secret,
                state.model_endpoint_repository.get_endpoint,
            ),
            BedrockListSource(
                demo_aws.session,
                demo_aws.read_catalog,
                endpoints.renewal_in_use,
                state.model_endpoint_repository.get_endpoint,
            ),
        ],
    )
    state.publishing_service = publishing
    state.mcp_publishing_service = mcp_publishing
    state.mcp_endpoint_service = mcp_endpoints
    pools = ModelPoolService(
        state.gateway_repository,
        endpoint_repository=state.model_endpoint_repository,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        environment_repository=state.environment_repository,
        directory_repository=state.repository,
        entitlement_repository=state.entitlement_repository,
        cost_center_repository=state.cost_center_repository,
        model_runtime_client_id=settings.model_runtime_client_id,
        security_group_claims=settings.entra_group_claims,
        blocked_list=blocked_list,
    )
    state.model_pool_service = pools
    portal_access = PortalAccessService(
        state.entitlement_service,
        repository=state.entitlement_repository,
        directory_repository=state.repository,
        gateway_repository=state.gateway_repository,
        credential_factory=lambda resource: ApimCredentialClient(
            gateway_client(resource), resource
        ),
        model_runtime_client_id=settings.model_runtime_client_id,
        model_client_id=settings.model_client_id,
        key_manager_factory=lambda resource: ApimKeyManager(gateway_client(resource), resource),
        self_hosted_evidence=recorded_evidence(state.gateway_repository),
    )
    state.portal_access_service = portal_access
    state.approval_ai_service._portal = portal_access
    state.approval_ai_service._model = DemoApprovalModel()
    # Usage and analytics read the demo's gateway logs through MOSAIC's own rollup job.
    logs = DemoLogs()
    telemetry = TelemetryService(
        gateway_repository=state.gateway_repository,
        rollup_repository=state.usage_rollup_repository,
        entitlement_repository=state.entitlement_repository,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        logs=logs,
        rollups_enabled=True,
        interval_seconds=settings.usage_rollup_interval_seconds,
        principal_id=MOSAIC_PRINCIPAL_ID,
    )
    usage_rollups = UsageRollupService(
        state.usage_rollup_repository,
        gateway_repository=state.gateway_repository,
        entitlement_repository=state.entitlement_repository,
        directory_repository=state.repository,
        logs=logs,
        telemetry=telemetry,
        tenant_id=settings.tenant_id,
        interval_seconds=settings.usage_rollup_interval_seconds,
        retention_days=settings.usage_rollup_retention_days,
        backfill_max_days=settings.usage_rollup_backfill_max_days,
        cost_center_repository=state.cost_center_repository,
        endpoint_repository=state.model_endpoint_repository,
        runtime_sources=usage_sources(state.gateway_repository),
    )
    state.telemetry_service = telemetry
    state.usage_rollup_service = usage_rollups
    state.runtime_usage_service = RuntimeUsageService(
        gateway_repository=state.gateway_repository,
        rollup_repository=state.usage_rollup_repository,
        telemetry=telemetry,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        logs=logs,
        rollups=usage_rollups,
        history_days=settings.usage_rollup_backfill_max_days,
    )
    # A pool's health reads the attempts its policy traced, from the same demo logs.
    state.pool_health_service = PoolHealthService(
        pools,
        gateway_repository=state.gateway_repository,
        endpoint_repository=state.model_endpoint_repository,
        logs=logs,
        principal_id=MOSAIC_PRINCIPAL_ID,
    )
    # Costs come from MOSAIC's own price list: the shipped seed, plus what the estate sets below.
    pricing: PricingService = state.pricing_service
    state.usage_service = UsageService(
        state.portal_service,
        source=RollupUsageSource(
            state.usage_rollup_repository,
            interval_seconds=settings.usage_rollup_interval_seconds,
            gateway_repository=state.gateway_repository,
        ),
        gateway_repository=state.gateway_repository,
        endpoint_repository=state.model_endpoint_repository,
        environment_repository=state.environment_repository,
        pricing=pricing,
        entitlement_repository=state.entitlement_repository,
        cost_center_repository=state.cost_center_repository,
    )
    state.analytics_service = AnalyticsService(
        state.usage_rollup_repository,
        gateway_repository=state.gateway_repository,
        entitlement_repository=state.entitlement_repository,
        directory_repository=state.repository,
        environment_repository=state.environment_repository,
        endpoint_repository=state.model_endpoint_repository,
        rollups=usage_rollups,
        directory_lookup=lookup,
        pricing=pricing,
        configured=True,
        interval_seconds=settings.usage_rollup_interval_seconds,
        retention_days=settings.usage_rollup_retention_days,
        cost_center_repository=state.cost_center_repository,
    )
    # Budgets are judged by the demo's own check, run once the usage is seeded, against the same
    # gateway doubles. The production loop stays off, so nothing reaches Azure.
    budgets = BudgetService(
        state.budget_repository,
        cost_center_repository=state.cost_center_repository,
        gateway_repository=state.gateway_repository,
        gate=blocked_list,
        client_factory=lambda resource: ApimClient(gateway_client(resource), resource),
        writer_factory=lambda resource: ApimWriter(gateway_client(resource), resource),
        analytics=state.analytics_service,
        email=DemoEmail(),
        portal=state.portal_service,
        tenant_id=settings.tenant_id,
        email_directory=DemoNotificationDirectory(),
    )
    # Each person's own budget, by role, is judged inside the same check.
    role_budgets = RoleBudgetService(
        state.budget_repository,
        cost_center_repository=state.cost_center_repository,
        gate=blocked_list,
        analytics=state.analytics_service,
        directory=lookup,
        portal=state.portal_service,
        tenant_id=settings.tenant_id,
    )
    budgets.use_roles(role_budgets)
    state.role_budget_service = role_budgets
    state.budget_service = budgets
    # A contact reads and asks through the same services, so they follow the demo's own.
    state.cost_center_contact_service = CostCenterContactService(
        state.cost_center_delegation_service,
        analytics=state.analytics_service,
        budgets=budgets,
        role_budgets=role_budgets,
        usage=state.usage_service,
        entitlements=state.entitlement_service,
    )
    state.cost_center_change_request_service = CostCenterChangeRequestService(
        state.entitlement_repository,
        state.cost_center_repository,
        state.cost_center_delegation_service,
        budgets=budgets,
        role_budgets=role_budgets,
    )
    teams_provider = DemoTeamsProvider()
    teams_vault = DemoTeamsVault()
    teams_http = httpx.AsyncClient(transport=httpx.MockTransport(teams_provider.handle))
    state.teams_service = TeamsService(
        state.notification_repository,
        tenant_id=TENANT_ID,
        secret_reader=teams_vault,
        secret_writer=teams_vault,
        transport=TeamsHttpTransport(
            teams_http, WorkflowEndpointPolicy(frozenset({teams_provider.host}))
        ),
        authenticator=TeamsLifecycleAuthenticator(teams_http),
        token_source=DemoBotTokens(DEMO_BOT_APP_ID),
        console_origin="https://console.contoso.com",
        portal_origin="https://portal.contoso.com",
    )
    state.authenticator = DemoAuthenticator(settings.tenant_id, portal_origins)
    return DemoServices(
        directory=directory,
        connections=connections,
        gateways=gateways,
        endpoints=endpoints,
        publishing=publishing,
        mcp_publishing=mcp_publishing,
        mcp_endpoints=mcp_endpoints,
        entitlements=state.entitlement_service,
        environments=state.environment_service,
        entitlement_repository=entitlement_repository,
        gateway_repository=state.gateway_repository,
        logs=logs,
        endpoint_repository=state.model_endpoint_repository,
        telemetry=telemetry,
        usage_rollups=usage_rollups,
        runtime_usage=state.runtime_usage_service,
        pricing=pricing,
        cost_centers=state.cost_center_service,
        attribution=state.attribution_service,
        tags=state.tag_service,
        portal_access=portal_access,
        analytics=state.analytics_service,
        budgets=budgets,
        role_budgets=role_budgets,
        teams_provider=teams_provider,
        teams_vault=teams_vault,
        pools=pools,
        clients=[
            gateway_http,
            ai_http,
            gov_gateway_http,
            gov_ai_http,
            vault_http,
            mcp_http,
            teams_http,
        ],
    )


async def seed_teams(app: FastAPI, services: DemoServices) -> None:
    teams: TeamsService = app.state.teams_service
    await teams.save_personal_settings(
        TENANT_ID,
        ADMIN.object_id,
        PersonalTeamsSettingsInput(
            enabled=True,
            app_id=DEMO_TEAMS_APP_ID,
            bot_app_id=DEMO_BOT_APP_ID,
        ),
    )
    for person, persona in ((ADMIN, "admin"), (PORTAL_USER, "portal")):
        authorization, activity = services.teams_provider.installation(
            TENANT_ID, person.object_id, DEMO_BOT_APP_ID
        )
        await teams.lifecycle(authorization, activity)
        await teams.test_personal(TENANT_ID, person.object_id, persona)
    for index, name in enumerate(("Platform operations", "Workflow requiring attention")):
        destination = await teams.save_destination(
            TENANT_ID,
            ADMIN.object_id,
            TeamsDestinationInput(
                name=name,
                enabled=True,
                allowed_categories=[NotificationCategory.OPERATIONAL_ISSUES],
                webhook_url=SecretStr(
                    f"https://{services.teams_provider.host}/workflows/demo-{index}/"
                    "triggers/manual/paths/invoke?sig=demo-secret-not-a-real-credential"
                ),
            ),
        )
        await app.state.notification_preference_service.save_route(
            TENANT_ID,
            ADMIN.object_id,
            NotificationRouteInput(
                name=name,
                enabled=True,
                audience="teamsDestination",
                channel="teamsChannel",
                teams_destination_id=destination.id,
                categories=[NotificationCategory.OPERATIONAL_ISSUES],
            ),
        )
        if index:
            services.teams_vault.denied.add(destination.credential_reference_id)
        await teams.test_shared(TENANT_ID, destination.id)


async def seed_approvals_and_notifications(
    app: FastAPI,
    estate: "Estate",
    services: DemoServices,
) -> None:
    """Exercise production persistence/routing with only fictional local integrations."""

    state = app.state
    preferences = state.notification_preference_service
    preferences._directory = DemoNotificationDirectory()
    recipients = GrantNotificationRecipientResolver(
        state.repository, directory_lookup=state.directory_lookup
    )
    visibility = NotificationVisibility(
        state.entitlement_repository, state.repository, grant_recipients=recipients.expand
    )
    preferences._expand_recipients = recipients.expand
    preferences._authorize_recipient = visibility.authorize
    state.notification_service._dispatchers = {
        "email": DemoNotificationDispatcher(),
        "teamsPersonal": TeamsPersonalDispatcher(state.teams_service),
        "teamsChannel": TeamsChannelDispatcher(state.teams_service),
    }
    await preferences.save_settings(
        TENANT_ID,
        ADMIN.object_id,
        NotificationChannelSettingsInput(
            in_app_enabled=True,
            email_enabled=True,
            teams_channel_enabled=True,
            teams_personal_enabled=True,
        ),
    )
    for person, persona in ((ADMIN, "admin"), (PORTAL_USER, "portal")):
        await preferences.save_preferences(
            TENANT_ID,
            person.object_id,
            persona,
            NotificationPreferencesInput(
                time_zone="America/New_York",
                categories=[
                    CategoryNotificationPreference(
                        category=category,
                        email=(
                            ChannelCadence(
                                mode="digest", digest_periods=["daily", "weekly", "monthly"]
                            )
                            if category is NotificationCategory.USAGE_AND_BUDGETS
                            else ChannelCadence(mode="immediate")
                        ),
                        teams=ChannelCadence(mode="immediate"),
                    )
                    for category in NotificationCategory
                ],
                digest_schedules=[
                    DigestSchedule(period=period) for period in ("daily", "weekly", "monthly")
                ],
            ),
        )
    await seed_teams(app, services)
    await state.approval_service.save_policy(
        Actor(ADMIN.object_id, TENANT_ID),
        ApprovalPolicySaveInput.model_validate(
            {
                "name": "Development office hours",
                "description": "Bounded development access after a one-hour review window.",
                "scope": {
                    "environments": ["development"],
                    "resourceKinds": ["modelApi", "poolModel"],
                },
                "schedule": {
                    "timeZone": "America/New_York",
                    "windows": [
                        {
                            "daysOfWeek": [0, 1, 2, 3, 4],
                            "startTime": "09:00",
                            "endTime": "17:00",
                        }
                    ],
                },
                "minimumRequestAgeSeconds": 3600,
                "grantTemplate": {
                    "enforcement": {
                        "tokens": {
                            "tokensPerMinute": 10000,
                            "counterKeyExpression": SUBSCRIPTION_COUNTER,
                        }
                    },
                    "note": "Development only. Apply the gateway plan separately.",
                },
            }
        ),
    )
    # Saved while form v3 is active, then left behind by v4, so the editor shows both the answers
    # recorded under v3 and the recheck warning. It stays off, and the evaluator never runs. Its
    # hours cover the whole day, so the preview doesn't depend on when a capture runs.
    forms = services.entitlements.request_forms
    await state.approval_service.save_policy(
        Actor(ADMIN.object_id, TENANT_ID),
        ApprovalPolicySaveInput.model_validate(
            {
                "name": "Synthetic data in production",
                "description": (
                    "Production models for work that uses only public or synthetic data."
                ),
                "scope": {"environments": ["production"], "resourceKinds": ["modelApi"]},
                "productionOptIn": True,
                "schedule": {
                    "timeZone": "UTC",
                    "windows": [
                        {"daysOfWeek": list(range(7)), "startTime": "00:00", "endTime": "12:00"},
                        {"daysOfWeek": list(range(7)), "startTime": "12:00", "endTime": "00:00"},
                    ],
                },
                "minimumRequestAgeSeconds": 0,
                "grantTemplate": {
                    "enforcement": {
                        "requests": {
                            "calls": 60,
                            "renewalPeriodSeconds": 60,
                            "counterKeyExpression": SUBSCRIPTION_COUNTER,
                        }
                    },
                },
                "answerRule": {
                    "formRevision": 3,
                    "conditions": [
                        {"questionId": "data-class", "operator": "oneOf",
                         "optionIds": ["synthetic"]},
                        {"questionId": "use-cases", "operator": "onlyFrom",
                         "optionIds": ["summarize", "classify"]},
                        {"questionId": "data-policy", "operator": "acknowledged"},
                    ],
                },
            }
        ),
    )
    _, recorded = await forms.current(TENANT_ID)
    revised_form = recorded.definition.model_copy(deep=True)
    revised_form.questions[0].label = "Intended usage"
    await services.entitlements.publish_request_form(
        Actor(ADMIN.object_id, TENANT_ID),
        RequestFormPublishInput(expected_revision=recorded.revision, definition=revised_form),
    )
    requests = list(state.entitlement_repository.access_requests.values())
    request = next(
        request
        for request in requests
        if request.requester_object_id == PORTAL_USER.object_id and request.state == "pending"
    )
    grant = next(
        grant
        for grant in state.entitlement_repository.entitlements.values()
        if grant.enabled
        and grant.subject.id == estate.principals[PORTAL_USER.label]
        and grant.enforcement.tokens
        and grant.enforcement.tokens.token_quota
    )
    now = utc_now()
    for index, (event_type, summary, severity) in enumerate(
        (
            (
                NotificationEventType.REQUEST_SUBMITTED,
                "Your production model request is waiting for administrator review.",
                "information",
            ),
            (
                NotificationEventType.QUOTA_APPROACHING,
                "Your attributed monthly token use has reached 80% of its grant quota.",
                "warning",
            ),
            (
                NotificationEventType.USAGE_SUMMARY,
                "Your completed daily usage summary is ready. Unpriced activity is shown separately.",
                "information",
            ),
        )
    ):
        subject = (
            NotificationSubject(
                request_id=request.id,
                resource=request.resource,
                cost_center_id=request.cost_center_id,
            )
            if event_type is NotificationEventType.REQUEST_SUBMITTED
            else NotificationSubject(
                entitlement_id=grant.id,
                resource=grant.resource,
                cost_center_id=grant.cost_center_id,
            )
        )
        await state.notification_service.publish(
            build_notification_event(
                tenant_id=TENANT_ID,
                event_type=event_type,
                source_id=subject.request_id or grant.id,
                source_revision=f"demo-screenshot-{index}",
                occurred_at=now - timedelta(seconds=index),
                origin="screenshotDemo",
                severity=severity,
                subject=subject,
                audience=NotificationAudience(
                    user_object_ids=[PORTAL_USER.object_id],
                    include_administrators=True,
                ),
                data=NotificationTemplateData(summary=summary),
            )
        )
    for _ in range(5):
        await state.notification_service.run_once(TENANT_ID)

    readiness = state.notification_readiness_service

    async def team_readiness(actor: Actor) -> list[CapabilityCheck]:
        return await state.teams_service.capability_checks(actor.tenant_id)

    async def personal_team_readiness(actor: Actor) -> list[CapabilityCheck]:
        return await state.teams_service.personal_checks(actor.tenant_id, actor.object_id, "portal")

    async def admin_personal_team_readiness(actor: Actor) -> list[CapabilityCheck]:
        return await state.teams_service.personal_checks(actor.tenant_id, actor.object_id, "admin")

    readiness._admin_probes = tuple(
        gateway_usage_probe(state.gateway_repository, state.telemetry_service, configured=True)
        if probe.__qualname__ == f"{gateway_usage_probe.__qualname__}.<locals>.check"
        else team_readiness
        if probe.__name__ == "team_readiness"
        else probe
        for probe in readiness._admin_probes
    )
    readiness._personal_probes = tuple(
        personal_team_readiness if probe.__name__ == "personal_team_readiness" else probe
        for probe in readiness._personal_probes
    )
    readiness._admin_self_probes = tuple(
        admin_personal_team_readiness
        if probe.__name__ == "admin_personal_team_readiness"
        else probe
        for probe in readiness._admin_self_probes
    )


def _tokens(
    per_minute: int | None = None, quota: int | None = None, period: str | None = None
) -> TokenEnforcement:
    return TokenEnforcement.model_validate(
        {
            "counter_key_expression": SUBSCRIPTION_COUNTER,
            "tokens_per_minute": per_minute,
            "token_quota": quota,
            "token_quota_period": period,
        }
    )


def _calls(
    per_window: int | None = None,
    window_seconds: int | None = None,
    quota: int | None = None,
    period: str | None = None,
) -> RequestEnforcement:
    return RequestEnforcement.model_validate(
        {
            "counter_key_expression": SUBSCRIPTION_COUNTER,
            "calls": per_window,
            "renewal_period_seconds": window_seconds,
            "call_quota": quota,
            "call_quota_period": period,
        }
    )


class SeedError(RuntimeError):
    pass


@dataclass
class Estate:
    """What the seed created, by the names the capture script and a reader care about."""

    gateway_id: str = ""
    dev_gateway_id: str = ""
    partner_gateway_id: str = ""
    gov_gateway_id: str = ""
    gov_endpoint_id: str = ""
    gov_model_api_id: str = ""
    gov_mcp_server_id: str = ""
    gov_mcp_api_name: str = ""
    aoai_endpoint_id: str = ""
    foundry_endpoint_id: str = ""
    foundry_north_central_endpoint_id: str = ""
    foundry_west_endpoint_id: str = ""
    partner_foundry_endpoint_id: str = ""
    publications: dict[str, str] = field(default_factory=dict)
    # Model pool IDs by display name.
    pools: dict[str, str] = field(default_factory=dict)
    model_apis: dict[str, str] = field(default_factory=dict)
    dev_model_apis: dict[str, str] = field(default_factory=dict)
    mcp_endpoints: dict[str, str] = field(default_factory=dict)
    mcp_servers: dict[str, str] = field(default_factory=dict)
    # The API name MOSAIC gave the Docs Search MCP server it published.
    docs_mcp_api: str = ""
    principals: dict[str, str] = field(default_factory=dict)
    groups: dict[str, str] = field(default_factory=dict)
    # Cost center IDs by code.
    cost_centers: dict[str, str] = field(default_factory=dict)
    cost_center_requests: dict[str, str] = field(default_factory=dict)
    cost_center_membership_requests: dict[str, str] = field(default_factory=dict)


def _require_synced(run: Any, label: str) -> None:
    # A partial sync means a fake is missing a surface the collector reads; fix the fake rather
    # than capturing a degraded estate.
    if str(run.status) != "succeeded":
        raise SeedError(f"Syncing {label} ended {run.status}: {run.errors}")


async def _publish(services: DemoServices, actor: Actor, publication_id: str, label: str) -> None:
    plan = await services.publishing.plan(actor, publication_id)
    run = await services.publishing.apply(actor, publication_id, plan.id)
    await services.publishing.wait_for_idle()
    finished = await services.publishing.get_run(actor, run.id)
    if finished.status != PublishRunStatus.SUCCEEDED:
        raise SeedError(f"Publishing {label} ended {finished.status}: {finished.model_dump()}")


SelfHostedDemoStage = Literal["qualifying", "opening", "open", "closed"]


async def advance_self_hosted(
    services: DemoServices, estate: Estate, gateway_id: str, runtime_id: str,
    stage: SelfHostedDemoStage,
) -> str:
    """Take gpt-4o-mini on the fictional runtime to ``stage`` through MOSAIC's own services.

    The proof runs are invented, like everything else here: no runtime exists to measure. They go
    through the same recording rules as a real report, so a capture can't show a state MOSAIC
    itself would refuse. ``opening`` leaves the colleague's grant unapplied, for its review.
    ``closed`` takes everyone's access away again, and comes last.
    """

    admin = Actor(ADMIN.object_id, TENANT_ID)
    choice = GatewayRuntimeChoice(kind="selfHosted", runtime_id=runtime_id)

    async def find() -> Publication | None:
        return next((
            item for item in await services.publishing.list_publications(admin)
            if item.runtime_target == choice and item.deployment_name == "gpt-4o-mini"
        ), None)

    draft = await find()
    if draft is None:
        draft = await services.publishing.create(admin, PublicationCreate(
            gateway_id=gateway_id, model_endpoint_id=estate.aoai_endpoint_id,
            deployment_name="gpt-4o-mini", display_name="Plant assistant (gpt-4o-mini)",
            enforcement=TokenEnforcement(
                counter_key_expression="@(context.Subscription.Id)", tokens_per_minute=12_000,
            ),
            governed_access=ModelAccessSettings(keys_enabled=False, entra_enabled=True),
            runtime_target=choice,
        ))
    publication_id, label = draft.id, draft.display_name

    async def current() -> Publication:
        return await services.publishing.get_publication(admin, publication_id)

    async def record(checks: tuple[str, ...]) -> None:
        applied = (await current()).applied_runtime
        if applied is None:
            raise SeedError("The fictional runtime has nothing applied to measure")
        await services.gateways.record_self_hosted_evidence(
            admin, gateway_id, runtime_id, SelfHostedEvidenceCreate.model_validate({
                "publication_id": publication_id, "rules_revision": RUNTIME_RULES,
                "evidence_scope": applied.evidence_scope, "checked_at": utc_now(),
                "results": dict.fromkeys(checks, "confirmed"), "observed_limits": applied.limits,
                "report_sha256": hashlib.sha256("|".join(checks).encode()).hexdigest(),
                "verifier_version": "1.0",
            }),
        )

    async def grant(person: Person) -> None:
        model_id = (await current()).model_api_id
        await services.entitlements.create_entitlement(admin, EntitlementCreate(
            subject=EntitlementSubject(
                kind=EntitlementSubjectKind.USER, id=estate.principals[person.label]
            ),
            resource=EntitlementResource(kind=EntitlementResourceKind.MODEL_API, id=model_id or ""),
            cost_center_id=general_cost_center_id(TENANT_ID),
        ))

    def granted() -> list[Entitlement]:
        return [
            item for item in services.entitlement_repository.entitlements.values()
            if draft.model_api_id and item.resource.id == draft.model_api_id
        ]

    applied = draft.applied_runtime
    if stage == "closed" and granted() and not any(item.enabled for item in granted()):
        return publication_id
    if applied is None:
        await _publish(services, admin, publication_id, label)
        await record(("ingress", "topology"))
        await grant(ADMIN)
    if stage == "qualifying":
        return publication_id
    if applied is None or applied.stage == "closed":
        await _publish(services, admin, publication_id, label)
        await record(("ingress", "topology", "backend", "policy", "telemetry"))
        await grant(PORTAL_USER)
    if stage in {"open", "closed"} and (applied is None or applied.stage != "open"):
        await _publish(services, admin, publication_id, label)
    if stage == "closed":
        draft = await current()
        for held in granted():
            await services.entitlements.update_entitlement(
                admin, held.id, EntitlementUpdate(enabled=False)
            )
        await _publish(services, admin, publication_id, label)
    return publication_id


async def report_self_hosted_usage(
    services: DemoServices, publication_id: str, gateway_id: str, runtime_id: str, *, count: bool,
) -> None:
    """Invent the calls the fictional runtime reported, and count them if ``count``.

    A run of the same day draws the same calls. Two in a hundred lose the trace that says how they
    ended, because a self-hosted gateway doesn't promise that everything it reports arrives.
    """

    admin = Actor(ADMIN.object_id, TENANT_ID)
    publication = await services.publishing.get_publication(admin, publication_id)
    grants = [
        item.binding.attribution_key
        for item in services.entitlement_repository.entitlements.values()
        if item.resource.id == publication.model_api_id
        and item.binding is not None
        and item.binding.attribution_key
    ]
    if not grants:
        raise SeedError("Nobody can call the fictional runtime yet")
    reported = FakeRuntimeLogs(service=gateway_id)
    rng = random.Random("plant-edge")
    # The newest calls are still on their way.
    newest = utc_now() - timedelta(minutes=4)
    for index in range(1_300):
        elapsed = max(180, round(rng.gauss(900, 260)))
        reported.serve(
            newest - timedelta(minutes=index * 33 + rng.uniform(0, 20)),
            f"{index:032x}",
            grant=grants[index % len(grants)],
            client_app=MODEL_CLIENT_ID,
            # Its calls record a tag, but its tokens are counted by grant and can't be split by one.
            tags="app:other,department:" + ("engineering" if index % 3 else "unknown"),
            api=publication.api_name,
            gateway="plant-edge",
            status=None if index % 50 == 7 else 200,
            elapsed_ms=elapsed,
            prompt=max(1, round(rng.gauss(640, 180))),
            completion=max(1, round(rng.gauss(150, 50))),
        )
    services.logs.insights[EDGE_INSIGHTS_RESOURCE_ID.casefold()] = reported
    if not count:
        return
    await services.runtime_usage.count(admin, gateway_id, runtime_id, EDGE_INSIGHTS_RESOURCE_ID)
    for _ in range(MAX_ROLLUP_CYCLES):
        states = await services.usage_rollups.run_cycle()
        failed = next((state for state in states if state.last_error), None)
        if failed is not None:
            raise SeedError(f"Counting the fictional runtime failed: {failed.last_error}")
        if not any(state.backfill_status == "running" for state in states):
            return
    raise SeedError(f"Counting the fictional runtime took over {MAX_ROLLUP_CYCLES} cycles")


async def _publish_mcp(
    services: DemoServices, actor: Actor, publication_id: str, label: str
) -> None:
    plan = await services.mcp_publishing.plan(actor, publication_id)
    run = await services.mcp_publishing.apply(actor, publication_id, plan.id)
    await services.mcp_publishing.wait_for_idle()
    finished = await services.mcp_publishing.get_run(actor, publication_id, run.id)
    if finished.status != PublishRunStatus.SUCCEEDED:
        raise SeedError(f"Publishing MCP {label} ended {finished.status}: {finished.model_dump()}")


async def _publish_pool(services: DemoServices, actor: Actor, pool_id: str, label: str) -> None:
    plan = await services.pools.plan(actor, pool_id)
    run = await services.pools.apply(actor, pool_id, plan.id)
    await services.pools.wait_for_idle()
    finished = await services.pools.get_run(actor, pool_id, run.id)
    if finished.status != PublishRunStatus.SUCCEEDED:
        raise SeedError(f"Publishing pool {label} ended {finished.status}: {finished.model_dump()}")


# How long ago the estate's grants were made, other than those that came from a request.
GRANT_AGE = timedelta(days=120)


def _held_grant(
    services: DemoServices,
    estate: Estate,
    subject: Person,
    resource_id: str,
    cost_center: str | None = None,
) -> Entitlement:
    """The subject's enabled grant on a resource, under one cost center when it holds several."""

    subject_id = estate.principals[subject.label]
    wanted = estate.cost_centers[cost_center] if cost_center else None
    found = [
        item
        for item in services.entitlement_repository.entitlements.values()
        if item.enabled
        and item.subject.id == subject_id
        and item.resource.id == resource_id
        and (wanted is None or item.cost_center_id == wanted)
    ]
    if len(found) != 1:
        raise SeedError(
            f"{subject.label} holds {len(found)} grants on {resource_id} under {cost_center}"
        )
    return found[0]


def _date_history(
    repository: InMemoryEntitlementRepository, decisions: dict[str, timedelta]
) -> None:
    """Move the grants and decisions seeded so far into the past.

    MOSAIC stamps each record with the time it's written, so an estate seeded a moment ago would
    show every grant as made today beside a quarter of gateway traffic. ``decisions`` says how long
    ago each decided request was decided; the grant it produced dates from then, and every other
    grant from ``GRANT_AGE`` ago. Pending requests keep today's date.
    """
    now = utc_now()
    granted: dict[str, datetime] = {}
    for request_id, age in decisions.items():
        request = repository.access_requests[request_id]
        decided_at = now - age
        repository.access_requests[request_id] = request.model_copy(
            update={
                "created_at": decided_at - timedelta(days=1),
                "updated_at": decided_at,
                "decided_at": decided_at,
            }
        )
        if request.granted_entitlement_id:
            granted[request.granted_entitlement_id] = decided_at
    for grant_id, entitlement in list(repository.entitlements.items()):
        repository.entitlements[grant_id] = entitlement.model_copy(
            update={"created_at": granted.get(grant_id, now - GRANT_AGE)}
        )


# What an administrator wrote about each ordinary API on record: summary, owning team, contact.
# Service status has no owner yet. Shipping rates isn't on record, so the import has one to offer.
APIS_ON_RECORD: dict[str, tuple[str, str | None, str | None]] = {
    "orders-api": (
        "Look up customer orders, start returns and track shipments.",
        "Order fulfilment",
        "mailto:orders-team@contoso.com",
    ),
    "hr-directory": (
        "Find employees and organizational units for internal tools.",
        "People systems",
        "https://intranet.contoso.com/people-systems",
    ),
    "status-page": ("Current status of Contoso's public services.", None, None),
}


async def _put_apis_on_record(services: DemoServices, admin: Actor, gateway_id: str) -> None:
    governed_apis = GovernedApiService(services.gateway_repository)
    adopted = await governed_apis.adopt(
        admin, gateway_id, ImportRequest(api_names=list(APIS_ON_RECORD))
    )
    for record in adopted:
        summary, owning_team, contact_url = APIS_ON_RECORD[record.api_name]
        await governed_apis.update(
            admin,
            record.id,
            GovernedApiUpdate(summary=summary, owning_team=owning_team, contact_url=contact_url),
        )


async def _add_tags(services: DemoServices, actor: Actor, *tags: dict[str, Any]) -> None:
    current = await services.tags.get(actor)
    definitions = [*current.definitions, *(TagDefinition.model_validate(tag) for tag in tags)]
    await services.tags.save(
        actor, TagSettingsUpdate(revision=current.revision, definitions=definitions)
    )


async def seed_estate(services: DemoServices, tenant_id: str) -> Estate:
    """Build the Contoso estate through MOSAIC's own services, in the order an operator would."""

    admin = Actor(ADMIN.object_id, tenant_id)
    estate = Estate()

    # Cost centers first, so onboarding can charge each person to theirs.
    estate.cost_centers["general"] = general_cost_center_id(tenant_id)
    for code, name, description, owners, keys_allowed in COST_CENTERS:
        cost_center = await services.cost_centers.create(
            admin,
            CostCenterCreate(
                name=name,
                code=code,
                description=description,
                owners=owners,
                keys_allowed=keys_allowed,
                group_setup={"mode": "create", "displayName": f"Contoso {code} access"},
            ),
            cost_center_id=deterministic_id("costCenter", tenant_id, "demo", code),
        )
        if cost_center.setup_state != "ready":
            raise SeedError(f"The fictional {code} Entra group was not verified")
        estate.cost_centers[code] = cost_center.id
    await services.cost_centers.update_cost_center(
        admin,
        estate.cost_centers["general"],
        CostCenterUpdate(owners=["adele.vance@contoso.com"]),
    )

    for code, members in COST_CENTER_MEMBERS.items():
        for member in members:
            operation = await services.cost_centers.add_directory_member(
                admin,
                estate.cost_centers[code],
                member.object_id,
                PrincipalKind(member.kind),
                idempotency_key=f"demo:{code}:{member.object_id}",
            )
            if operation.state != "succeeded":
                raise SeedError(f"The fictional {code} membership was not recorded")
    for person in PEOPLE:
        default = DEFAULT_COST_CENTERS.get(person.object_id)
        principal = await services.directory.create_principal(
            admin,
            PrincipalCreate.model_validate(
                {
                    "object_id": person.object_id,
                    "kind": person.kind,
                    "label": person.label,
                    "default_cost_center_id": estate.cost_centers[default] if default else None,
                }
            ),
        )
        estate.principals[person.label] = principal.id
    for name, description, members in GROUPS:
        group = await services.directory.create_group(
            admin, GroupCreate(name=name, description=description)
        )
        estate.groups[name] = group.id
        for member in members:
            await services.directory.add_membership(
                admin, group.id, estate.principals[member.label]
            )

    # A custom environment beside the built-in ones. It faces partners, so it is production-class,
    # and its gateways may front the production model endpoints.
    await services.environments.create_environment(
        admin,
        EnvironmentCreate(
            key="partner",
            display_name="Partner",
            description="Gateways that serve Contoso's external partners.",
            color=EnvironmentColor.SEVERE,
            production=True,
            accepts_endpoints_from=["production"],
        ),
    )

    gateway = await services.gateways.register(
        admin,
        GatewayCreate(
            azure_resource_id=GATEWAY_RESOURCE_ID,
            name="Contoso AI Gateway",
            environment="production",
        ),
    )
    estate.gateway_id = gateway.id
    _require_synced(await services.gateways.sync_now(admin, gateway.id), gateway.name)
    await services.gateways.update(admin, gateway.id, GatewayUpdate(management_mode="manage"))
    partner = await services.gateways.register(
        admin,
        GatewayCreate(
            azure_resource_id=PARTNER_GATEWAY_RESOURCE_ID,
            name="Partner Gateway",
            environment="partner",
        ),
    )
    estate.partner_gateway_id = partner.id

    for model in await services.gateways.import_model_apis(
        admin, gateway.id, ImportRequest(api_names=["azure-openai", "foundry-inference"])
    ):
        estate.model_apis[model.api_name] = model.id
    for server in await services.gateways.import_mcp_servers(
        admin,
        gateway.id,
        ImportRequest(api_names=["orders-mcp", "docs-search-mcp", "service-desk-mcp"]),
    ):
        estate.mcp_servers[server.api_name] = server.id
    await _put_apis_on_record(services, admin, gateway.id)
    catalog_summaries = {
        "azure-openai": "The shared Azure OpenAI surface, with semantic caching and safety.",
        "foundry-inference": "Open-weight and partner models from Azure AI Foundry.",
    }
    for api_name, summary in catalog_summaries.items():
        await services.gateways.update_model_api_catalog(
            admin,
            model_api_id(tenant_id, gateway.id, api_name),
            ModelApiCatalogUpdate(summary=summary),
        )
    mcp_summaries = {
        "orders-mcp": ("catalog", "Look up orders, start returns, and track shipments."),
        "docs-search-mcp": ("catalog", "Search Contoso product and policy documentation."),
        "service-desk-mcp": ("catalog", "Open and track IT service desk tickets."),
    }
    for api_name, (visibility, summary) in mcp_summaries.items():
        await services.gateways.update_mcp_server_catalog(
            admin,
            mcp_server_id(tenant_id, gateway.id, api_name),
            CatalogEntryUpdate.model_validate({"visibility": visibility, "summary": summary}),
        )

    # The development copy of the gateway, which MOSAIC only observes. Its model APIs share their
    # production twins' names, so the portal offers each environment's access separately.
    dev_gateway = await services.gateways.register(
        admin,
        GatewayCreate(
            azure_resource_id=DEV_GATEWAY_RESOURCE_ID,
            name="Contoso AI Dev Gateway",
            environment="development",
        ),
    )
    estate.dev_gateway_id = dev_gateway.id
    _require_synced(await services.gateways.sync_now(admin, dev_gateway.id), dev_gateway.name)
    for model in await services.gateways.import_model_apis(
        admin, dev_gateway.id, ImportRequest(api_names=["azure-openai", "foundry-inference"])
    ):
        estate.dev_model_apis[model.api_name] = model.id
    dev_summaries = {
        "azure-openai": "Azure OpenAI for building and testing, before you ask for production.",
        "foundry-inference": "Foundry models for building and testing, before production.",
    }
    for api_name, summary in dev_summaries.items():
        await services.gateways.update_model_api_catalog(
            admin,
            model_api_id(tenant_id, dev_gateway.id, api_name),
            ModelApiCatalogUpdate(summary=summary),
        )

    aoai = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=AI_RESOURCE_ID,
            name="Contoso Azure OpenAI",
            environment="production",
        ),
    )
    estate.aoai_endpoint_id = aoai.id
    foundry = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=FOUNDRY_RESOURCE_ID,
            name="Contoso AI Foundry",
            environment="production",
        ),
    )
    estate.foundry_endpoint_id = foundry.id
    # Contoso runs Claude in two more regions, so a pool can spread it across all three.
    foundry_north_central = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=FOUNDRY_NORTH_CENTRAL_RESOURCE_ID,
            name="Contoso AI Foundry North Central",
            environment="production",
        ),
    )
    estate.foundry_north_central_endpoint_id = foundry_north_central.id
    foundry_west = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=FOUNDRY_WEST_RESOURCE_ID,
            name="Contoso AI Foundry West",
            environment="production",
        ),
    )
    estate.foundry_west_endpoint_id = foundry_west.id
    for endpoint in (aoai, foundry, foundry_north_central, foundry_west):
        _require_synced(await services.endpoints.sync_now(admin, endpoint.id), endpoint.name)

    unconfirmed = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=UNCONFIRMED_AI_RESOURCE_ID,
            name="Contoso AI Lab",
            environment="development",
        ),
    )
    # A fictional persisted result from an earlier ruleset, not a current evaluator output.
    historical_stamp = {
        "rules_revision": "model-endpoint-readiness/0",
        "checked_at": utc_now() - timedelta(days=30),
    }
    await services.endpoint_repository.save_endpoint(
        unconfirmed.model_copy(update={
            "access": unconfirmed.access.model_copy(update=historical_stamp),
            "runtime_access": [
                row.model_copy(update=historical_stamp) for row in unconfirmed.runtime_access
            ],
        }),
        AuditEvent(
            id=deterministic_id("audit", tenant_id, "endpoint-evidence"), tenant_id=tenant_id,
            action="demo.historicalEndpointEvidence", resource_type="modelEndpoint",
            resource_id=unconfirmed.id, actor_object_id=admin.object_id,
        ),
    )

    # A partner's Foundry resource in its own Microsoft Entra tenant, which MOSAIC's managed
    # identity can't reach. It is registered by URL with its API key, which MOSAIC keeps in the
    # demo's Key Vault (ADR 0021), and its deployments are declared, because a key can't list them
    # (ADR 0018).
    partner_foundry = await services.endpoints.register(
        admin,
        ModelEndpointCreate.model_validate(
            {
                "endpoint": PARTNER_FOUNDRY_URL,
                "api_key": PARTNER_FOUNDRY_DEMO_KEY,
                "name": "Fabrikam partner Foundry",
                "environment": "production",
                "deployments": [
                    {
                        "deployment_name": "claude-sonnet-4-5",
                        "model_name": "claude-sonnet-4-5",
                        "api_shape": "anthropicMessages",
                    },
                    {
                        "deployment_name": "gpt-4-1-mini",
                        "model_name": "gpt-4.1-mini",
                        "api_shape": "azureOpenAi",
                    },
                ],
            }
        ),
    )
    if str(partner_foundry.status) != "connected":
        raise SeedError("The partner Foundry endpoint's key check didn't pass")
    estate.partner_foundry_endpoint_id = partner_foundry.id
    # A key can't read a declared deployment's type, so the administrator says what it is and
    # MOSAIC prices it. The partner's Claude deployment stays unpriced: nobody declared its type.
    await services.pricing.update_endpoint(
        admin,
        partner_foundry.id,
        EndpointPricingUpdate(
            deployments=[
                DeploymentPricingUpdate(
                    deployment_name="gpt-4-1-mini", deployment_type="GlobalStandard"
                )
            ]
        ),
    )
    # Contoso negotiated a lower GPT-4o rate from next month. A dated version changes nothing
    # before its date, so the Pricing page shows it as a scheduled change to the list price.
    month_start = utc_now().date().replace(day=1)
    await services.pricing.add_price(
        admin,
        PriceCreate(
            cloud="commercial",
            publisher="OpenAI",
            model="gpt-4o",
            version="2024-11-20",
            deployment_type="GlobalStandard",
            input_per_million=2.25,
            cached_input_per_million=1.125,
            output_per_million=9.0,
            effective_from=(month_start + timedelta(days=32)).replace(day=1),
            source_url="https://contoso.example/agreements/azure-enterprise-2026",
            note="Contoso's enterprise agreement: 10% off list price.",
            overrides="commercial.openai.gpt-4o.2024-11-20.globalstandard",
        ),
    )
    # The price list MOSAIC ships doesn't carry Claude, so Contoso records what it pays. Each
    # region a pool sends a call to is priced from its own deployment, like any other.
    for claude_model, input_price, output_price in (
        ("claude-opus-4-5", 5.0, 25.0),
        ("claude-sonnet-4-5", 3.0, 15.0),
        ("claude-haiku-4-5", 1.0, 5.0),
    ):
        await services.pricing.add_price(
            admin,
            PriceCreate(
                cloud="commercial",
                publisher="Anthropic",
                model=claude_model,
                deployment_type="GlobalStandard",
                input_per_million=input_price,
                cached_input_per_million=input_price / 10,
                output_per_million=output_price,
                effective_from=(month_start - timedelta(days=95)).replace(day=1),
                source_url="https://contoso.example/agreements/foundry-claude-2026",
                note="Claude in Microsoft Foundry, under Contoso's Marketplace agreement.",
            ),
        )

    # Sales CRM keeps only a legacy free-text label, so Settings has one resource to classify.
    mcp_endpoints = [
        McpEndpointCreate.model_validate(
            {
                "endpoint": "https://mcp.contoso.com/docs/mcp",
                "name": "Contoso Docs Search",
                "environment": "production",
            }
        ),
        McpEndpointCreate.model_validate(
            {
                "endpoint": "https://servicedesk.contoso.com/mcp",
                "name": "IT Service Desk",
                "environment": "production",
                "resource_audience": "api://contoso-servicedesk",
            }
        ),
        McpEndpointCreate.model_validate(
            {
                "endpoint": "https://crm.contoso.com/mcp",
                "name": "Sales CRM",
                "environment_label": "Pilot",
                "credential_secret_uri": (
                    "https://kv-contoso-ai.vault.azure.net/secrets/crm-mcp-token"
                ),
            }
        ),
    ]
    for request in mcp_endpoints:
        mcp_endpoint = await services.mcp_endpoints.register(admin, request)
        _require_synced(
            await services.mcp_endpoints.sync_now(admin, mcp_endpoint.id), mcp_endpoint.name
        )
        estate.mcp_endpoints[mcp_endpoint.name] = mcp_endpoint.id

    governed = ModelAccessSettings(keys_enabled=True, entra_enabled=True)
    publications: list[tuple[str, str, str, TokenEnforcement, ModelAccessSettings | None, str]] = [
        (
            aoai.id,
            "gpt-4o",
            "GPT-4o",
            _tokens(per_minute=50_000),
            governed,
            "General-purpose chat and reasoning for internal copilots.",
        ),
        (
            aoai.id,
            "gpt-4o-mini",
            "GPT-4o mini",
            _tokens(per_minute=100_000, quota=20_000_000, period="Monthly"),
            governed,
            "Fast, low-cost chat for high-volume workloads.",
        ),
        (
            aoai.id,
            "text-embedding-3-large",
            "Text embeddings (large)",
            _tokens(per_minute=200_000),
            governed,
            "Embeddings for search and retrieval-augmented generation.",
        ),
        (
            foundry.id,
            "Phi-4",
            "Phi-4",
            _tokens(per_minute=30_000),
            governed,
            "A small language model for classification and extraction.",
        ),
    ]
    for endpoint_id, deployment, display_name, limits, access, summary in publications:
        if deployment == "text-embedding-3-large":
            # Historical compatibility data only: no current save/apply is claimed to succeed.
            endpoint = await services.endpoints.get_endpoint(admin, endpoint_id)
            names = default_names(endpoint.name, deployment)
            model_id = model_api_id(tenant_id, gateway.id, names.api_name)
            historical = Publication(
                id=publication_id(tenant_id, gateway.id, endpoint_id, deployment),
                tenant_id=tenant_id, gateway_id=gateway.id, model_endpoint_id=endpoint_id,
                deployment_name=deployment, provider=endpoint.provider,
                display_name="Historical text embeddings (unverified)",
                api_name=names.api_name, api_path=names.api_path, backend_name=names.backend_name,
                fragment_name=names.fragment_name, product_name=names.product_name,
                subscription_name=names.subscription_name, enforcement=limits,
                governed_access=access, shape_version=CURATED_SHAPE_VERSION,
                status=PublicationStatus.DRAFT, model_api_id=model_id,
            )
            audit = AuditEvent(
                id=deterministic_id("audit", historical.id, "historicalFixture"),
                tenant_id=tenant_id, action="fixture.historicalIntent",
                resource_type="publication", resource_id=historical.id,
                actor_object_id=admin.object_id,
            )
            await services.gateway_repository.save_publication(historical, audit)
            await services.gateway_repository.save_model_api(ModelApi(
                id=model_id, tenant_id=tenant_id, gateway_id=gateway.id,
                api_name=names.api_name, display_name=historical.display_name,
                path=names.api_path, publication_id=historical.id,
                summary=(
                    "Historical fictional intent only. Token-schema support is unverified; "
                    "no access is currently enforced and new managed apply is ineligible."
                ),
            ), audit)
            estate.publications[display_name] = historical.id
            estate.model_apis[display_name] = model_id
            continue
        publication = await services.publishing.create(
            admin,
            PublicationCreate(
                gateway_id=gateway.id,
                model_endpoint_id=endpoint_id,
                deployment_name=deployment,
                display_name=display_name,
                enforcement=limits,
                governed_access=access,
            ),
        )
        await _publish(services, admin, publication.id, display_name)
        published = await services.publishing.get_publication(admin, publication.id)
        if not published.model_api_id:
            raise SeedError(f"{display_name} has no catalog model API after publishing")
        estate.publications[display_name] = publication.id
        estate.model_apis[display_name] = published.model_api_id
        await services.gateways.update_model_api_catalog(
            admin, published.model_api_id, ModelApiCatalogUpdate(summary=summary)
        )

    # Claude runs in three regions, and callers see one API with one name per model (ADR 0024).
    def claude_member(endpoint_id: str, deployment: str, weight: int = 1) -> PoolMemberSpec:
        return PoolMemberSpec(
            model_endpoint_id=endpoint_id, deployment_name=deployment, weight=weight
        )

    claude_pool = await services.pools.create(
        admin,
        ModelPoolCreate(
            gateway_id=gateway.id,
            display_name="Anthropic Claude",
            description=(
                "Claude for every team, across East US 2, North Central US, and West US 3. "
                "A region that throttles is skipped until it recovers."
            ),
            models=[
                PoolModelSpec(
                    display_name="Claude Opus 4.5",
                    members=[
                        claude_member(foundry.id, "claude-opus-4-5", weight=2),
                        claude_member(foundry_north_central.id, "claude-opus-4-5"),
                        claude_member(foundry_west.id, "claude-opus-4-5"),
                    ],
                ),
                PoolModelSpec(
                    display_name="Claude Sonnet 4.5",
                    members=[
                        claude_member(foundry.id, "claude-sonnet-4-5", weight=2),
                        claude_member(foundry_north_central.id, "claude-sonnet-4-5"),
                    ],
                ),
            ],
        ),
    )
    await _publish_pool(services, admin, claude_pool.id, claude_pool.display_name)
    estate.pools[claude_pool.display_name] = claude_pool.id
    # Then Contoso governs it: callers need a grant on each model they use, and the next apply
    # suspends the shared key the pool was first published with.
    claude_pool = await services.pools.update(
        admin,
        claude_pool.id,
        ModelPoolUpdate(governed_access=ModelAccessSettings(keys_enabled=True, entra_enabled=True)),
    )
    claude_models = {model.display_name: model.id for model in claude_pool.models}
    for model_name, summary in (
        ("Claude Opus 4.5", "Contoso's shared model offering for research and long-form drafts."),
        (
            "Claude Sonnet 4.5",
            "Contoso's shared model offering for day-to-day drafting and coding.",
        ),
    ):
        await services.pools.update_model_catalog(
            admin,
            claude_pool.id,
            claude_models[model_name],
            ModelCatalogSummaryUpdate(summary=summary),
        )
    # A second pool, saved but not yet published. Evaluation runs start in North Central US and
    # move to East US 2 only when it fails.
    evaluation_pool = await services.pools.create(
        admin,
        ModelPoolCreate(
            gateway_id=gateway.id,
            display_name="Claude evaluation",
            description="Offline evaluation runs, kept off the catalog.",
            visibility=ModelPoolVisibility.HIDDEN,
            pool_type=ModelPoolType.LINEAR,
            models=[
                PoolModelSpec(
                    display_name="Claude Sonnet 4.5",
                    members=[
                        claude_member(foundry_north_central.id, "claude-sonnet-4-5"),
                        claude_member(foundry.id, "claude-sonnet-4-5"),
                    ],
                )
            ],
        ),
    )
    estate.pools[evaluation_pool.display_name] = evaluation_pool.id

    async def grant(
        subject: Person | str,
        resource_kind: str,
        resource_id: str,
        enforcement: EntitlementEnforcement | None = None,
        notes: str | None = None,
        *,
        cost_center: str | None = None,
        scope_id: str | None = None,
    ) -> None:
        """Grant a resource, charged to ``cost_center`` by code, or to the subject's default.

        ``scope_id`` names the pool a pool model belongs to.
        """

        if isinstance(subject, Person):
            kind = subject_kind_for(PrincipalKind(subject.kind)).value
            subject_id = estate.principals[subject.label]
        else:
            kind = "group"
            subject_id = estate.groups[subject]
        if resource_id == estate.model_apis["Text embeddings (large)"]:
            resource = EntitlementResource.model_validate(
                {"kind": resource_kind, "id": resource_id, "scopeId": scope_id}
            )
            reference = EntitlementSubject.model_validate({"kind": kind, "id": subject_id})
            center_id = (
                estate.cost_centers[cost_center] if cost_center
                else general_cost_center_id(tenant_id)
            )
            record = Entitlement(
                id=entitlement_id(
                    tenant_id, reference, resource, center_id
                ),
                tenant_id=tenant_id, subject=reference,
                resource=resource, cost_center_id=center_id, enabled=False, enforcement=enforcement,
                notes="Historical fictional intent: unverified and not currently enforced.",
            )
            await services.entitlement_repository.create_entitlement(record, AuditEvent(
                id=deterministic_id("audit", record.id, "historicalFixture"),
                tenant_id=tenant_id, action="fixture.historicalIntent",
                resource_type="entitlement", resource_id=record.id,
                actor_object_id=admin.object_id,
            ))
            return
        await services.entitlements.create_entitlement(
            admin,
            EntitlementCreate(
                subject=EntitlementSubject.model_validate({"kind": kind, "id": subject_id}),
                resource=EntitlementResource.model_validate(
                    {"kind": resource_kind, "id": resource_id, "scopeId": scope_id}
                ),
                cost_center_id=estate.cost_centers[cost_center] if cost_center else None,
                enforcement=enforcement,
                notes=notes,
            ),
        )

    docs_publication = await services.mcp_publishing.create(
        admin,
        McpPublicationCreate(
            gateway_id=gateway.id,
            mcp_endpoint_id=estate.mcp_endpoints["Contoso Docs Search"],
        ),
    )
    await _publish_mcp(services, admin, docs_publication.id, docs_publication.display_name)
    published_docs = await services.mcp_publishing.get_publication(admin, docs_publication.id)
    estate.publications[published_docs.display_name] = published_docs.id
    estate.mcp_servers[published_docs.api_name] = published_docs.mcp_server_id
    estate.docs_mcp_api = published_docs.api_name
    await services.gateways.update_mcp_server_catalog(
        admin,
        published_docs.mcp_server_id,
        CatalogEntryUpdate.model_validate(
            {
                "visibility": "catalog",
                "summary": (
                    "Search Contoso product and policy documentation through a governed MCP "
                    "endpoint."
                ),
            }
        ),
    )

    gpt4o = estate.model_apis["GPT-4o"]
    gpt4o_mini = estate.model_apis["GPT-4o mini"]
    embeddings = estate.model_apis["Text embeddings (large)"]
    phi4 = estate.model_apis["Phi-4"]
    docs_mcp = estate.mcp_servers["docs-search-mcp"]
    published_docs_mcp = estate.mcp_servers[published_docs.api_name]
    orders_mcp = estate.mcp_servers["orders-mcp"]
    service_desk_mcp = estate.mcp_servers["service-desk-mcp"]

    # Per-person defaults for grants that set no limits of their own, and monthly quotas each
    # cost center's grants share on a model.
    def model(resource_id: str) -> EntitlementResource:
        return EntitlementResource.model_validate({"kind": "modelApi", "id": resource_id})

    def pool_model(resource_id: str) -> EntitlementResource:
        return EntitlementResource.model_validate(
            {"kind": "poolModel", "id": resource_id, "scopeId": claude_pool.id}
        )

    opus = claude_models["Claude Opus 4.5"]
    sonnet = claude_models["Claude Sonnet 4.5"]
    resources = [
        model(gpt4o),
        model(gpt4o_mini),
        model(phi4),
        EntitlementResource.model_validate({"kind": "mcpServer", "id": published_docs_mcp}),
        *(pool_model(resource_id) for resource_id in claude_models.values()),
    ]
    for code, center_id in estate.cost_centers.items():
        if code == "general":
            continue
        access = [
            CostCenterResourceAccess(
                resource=resource,
                mode=(
                    CostCenterResourceAccessMode.NOT_AVAILABLE
                    if code == "FIN-310" and resource.id == gpt4o_mini
                    else CostCenterResourceAccessMode.AUTOMATIC
                    if code == "CI-204" and resource.id in {gpt4o_mini, published_docs_mcp}
                    else CostCenterResourceAccessMode.REQUEST_ONLY
                ),
            )
            for resource in resources
        ]
        await services.cost_centers.update_cost_center(
            admin, center_id, CostCenterUpdate(resource_access=access)
        )
    # Saved before the grants are applied, so the gateways already enforce what the console shows.
    policy = await services.attribution.get(admin)
    await services.attribution.save(
        Actor(ADMIN.object_id, tenant_id, name=ADMIN.label),
        AttributionPolicyUpdate(
            revision=policy.revision,
            mode="header-optional",
            undecided="pick",
            order=[
                estate.cost_centers[code]
                for code in ("CI-204", "CS-110", "FIN-310", "CLM-520", "general")
            ],
            priorities=[
                AttributionPriorityUpdate(
                    principal_id=estate.principals[LIDIA.label],
                    cost_center_ids=[
                        estate.cost_centers["general"],
                        estate.cost_centers["CI-204"],
                    ],
                ),
                AttributionPriorityUpdate(
                    principal_id=estate.principals[FINANCE_AI_PILOT.label],
                    cost_center_ids=[estate.cost_centers["general"]],
                ),
            ],
            exceptions=[
                AttributionExceptionUpdate(
                    scope="costCenter",
                    cost_center_id=estate.cost_centers["FIN-310"],
                    mode="header-required",
                ),
                AttributionExceptionUpdate(
                    scope="resource",
                    resource=EntitlementResource(kind="modelApi", id=phi4),
                    mode="header-required",
                ),
            ],
        ),
    )

    def tagged(place: EntitlementResource | str, value: str) -> dict[str, Any]:
        where = (
            {"cost_center_id": estate.cost_centers[place]}
            if isinstance(place, str)
            else {"resource": place.model_dump()}
        )
        return {**where, "value": value}

    def mcp(resource_id: str) -> EntitlementResource:
        return EntitlementResource.model_validate({"kind": "mcpServer", "id": resource_id})

    # Also saved first, so the gateways already record the ones read from a caller's token.
    await _add_tags(
        services,
        admin,
        {"key": "department", "label": "Department", "source": "claim", "claim": "department",
         "everywhere": True},
        {"key": "app", "label": "Application", "source": "claim", "claim": "azp",
         "everywhere": True, "values": [{"match": VS_CODE, "value": "vs-code"},
                                        {"match": AZURE_CLI, "value": "azure-cli"}]},
        {"key": "program", "label": "Program", "source": "static",
         "uses": [tagged("CI-204", "apollo"), tagged("CS-110", "helios")]},
        {"key": "tier", "label": "Tier", "source": "static",
         "uses": [tagged(model(gpt4o), "standard"), tagged(model(phi4), "standard"),
                  tagged(pool_model(sonnet), "premium"), tagged(pool_model(opus), "premium")]},
        {"key": "data", "label": "Data", "source": "static",
         "uses": [tagged(mcp(published_docs_mcp), "internal"),
                  tagged(mcp(service_desk_mcp), "restricted")]},
    )

    cost_center_limits: dict[str, list[CostCenterLimit]] = {
        "CI-204": [
            CostCenterLimit(
                resource=model(gpt4o),
                person=PersonLimits(tokens_per_minute=20_000),
                pool=PooledQuota(monthly_tokens=40_000_000),
            ),
            # One quota across every region the pool sends Claude Sonnet calls to.
            CostCenterLimit(
                resource=pool_model(sonnet),
                person=PersonLimits(tokens_per_minute=20_000),
                pool=PooledQuota(monthly_tokens=20_000_000),
            ),
            CostCenterLimit(
                resource=EntitlementResource.model_validate(
                    {"kind": "mcpServer", "id": published_docs_mcp}
                ),
                person=PersonLimits(calls_per_minute=60),
                pool=PooledQuota(monthly_calls=60_000),
            ),
        ],
        "CS-110": [
            CostCenterLimit(
                resource=model(gpt4o_mini), pool=PooledQuota(monthly_tokens=60_000_000)
            ),
        ],
        "FIN-310": [
            CostCenterLimit(
                resource=model(phi4),
                person=PersonLimits(
                    tokens_per_minute=15_000, token_quota=6_000_000, token_quota_period="Monthly"
                ),
                pool=PooledQuota(monthly_tokens=12_000_000),
            ),
        ],
        "CLM-520": [
            CostCenterLimit(resource=model(phi4), pool=PooledQuota(monthly_calls=200_000)),
        ],
    }
    for code, limits in cost_center_limits.items():
        await services.cost_centers.set_limits(
            admin, estate.cost_centers[code], CostCenterLimitsUpdate(limits=limits)
        )

    await grant(
        SUPPORT_COPILOT,
        "modelApi",
        gpt4o_mini,
        EntitlementEnforcement(tokens=_tokens(per_minute=80_000)),
        "Production support assistant.",
    )
    await grant(
        CLAIMS_TRIAGE,
        "modelApi",
        gpt4o,
        EntitlementEnforcement(
            tokens=_tokens(per_minute=20_000, quota=5_000_000, period="Monthly")
        ),
    )
    await grant(CLAIMS_TRIAGE, "modelApi", phi4)
    await grant(ALEX, "modelApi", gpt4o)
    await grant(
        DOCS_INDEXER,
        "modelApi",
        embeddings,
        EntitlementEnforcement(tokens=_tokens(per_minute=150_000)),
    )
    # The Docs Search server's own grant, which its tools' model calls are made on and charged to.
    await grant(
        DOCS_SEARCH_SERVICE,
        "modelApi",
        gpt4o_mini,
        EntitlementEnforcement(tokens=_tokens(per_minute=60_000)),
        "The Docs Search MCP server's tools summarize what they find.",
        cost_center="general",
    )
    await grant(
        SALES_INSIGHTS,
        "mcpServer",
        orders_mcp,
        EntitlementEnforcement(requests=_calls(per_window=120, window_seconds=60)),
    )
    await grant(
        PORTAL_USER,
        "mcpServer",
        docs_mcp,
        EntitlementEnforcement(requests=_calls(per_window=60, window_seconds=60)),
        cost_center="general",
    )
    await grant(
        AI_MODEL_USERS,
        "mcpServer",
        published_docs_mcp,
        EntitlementEnforcement(requests=_calls(quota=10_000, period="Monthly")),
        cost_center="general",
    )
    await grant(
        MARKET_RESEARCH_AGENT,
        "mcpServer",
        published_docs_mcp,
        EntitlementEnforcement(requests=_calls(per_window=120, window_seconds=60)),
    )
    await grant(
        "Data Science",
        "mcpServer",
        orders_mcp,
        EntitlementEnforcement(requests=_calls(quota=10_000, period="Monthly")),
    )
    await grant("Finance Analysts", "modelApi", embeddings)
    await grant("AI Platform Engineers", "mcpServer", service_desk_mcp)
    # Both groups' GPT-4o grants are charged to General, so they overlap: someone in both gets
    # the more generous one.
    await grant(
        AI_MODEL_USERS,
        "modelApi",
        gpt4o,
        EntitlementEnforcement(tokens=_tokens(per_minute=10_000)),
        "Per-member access for the broad AI model user population.",
        cost_center="general",
    )
    await grant(
        FINANCE_AI_PILOT,
        "modelApi",
        gpt4o,
        EntitlementEnforcement(tokens=_tokens(per_minute=5_000)),
        "Finance pilot users share a smaller per-member allowance.",
        cost_center="general",
    )
    # Megan's own experiments, charged to General rather than to her team.
    await grant(
        PORTAL_USER,
        "modelApi",
        gpt4o,
        EntitlementEnforcement(tokens=_tokens(per_minute=5_000)),
        "Personal experiments, charged to General.",
        cost_center="general",
    )
    await grant(
        MARKET_RESEARCH_AGENT,
        "modelApi",
        gpt4o,
        EntitlementEnforcement(tokens=_tokens(per_minute=30_000)),
        "Autonomous market research workflows.",
    )
    await grant(
        INVOICE_RECONCILIATION_AGENT,
        "modelApi",
        phi4,
        EntitlementEnforcement(tokens=_tokens(per_minute=15_000)),
        "Invoice extraction and reconciliation.",
    )
    await grant(
        SCHEDULING_ASSISTANT,
        "modelApi",
        phi4,
        EntitlementEnforcement(tokens=_tokens(per_minute=8_000)),
        "Delegated scheduling assistant prompts.",
    )

    async def request_access(
        person: Person,
        kind: str,
        resource_id: str,
        justification: str,
        *,
        scope_id: str | None = None,
        cost_center: str | None = None,
        capture_identity: bool = True,
        captured_name: str | None = None,
        form_submission: RequestFormSubmission | None = None,
    ) -> str:
        group_ids = {
            group_id
            for group_id, members in DIRECTORY_GROUP_MEMBERS.items()
            if person.object_id in members
        }
        for code, members in COST_CENTER_MEMBERS.items():
            if person not in members:
                continue
            center = await services.cost_centers.get_cost_center(admin, estate.cost_centers[code])
            if center.verified_group_object_id is not None:
                group_ids.add(center.verified_group_object_id)
        created = await services.entitlements.create_access_request(
            Actor(
                person.object_id,
                tenant_id,
                group_ids=frozenset(group_ids),
                name=(captured_name or person.label) if capture_identity else None,
                username=_directory_detail(person) if capture_identity else None,
            ),
            AccessRequestCreate(
                resource=EntitlementResource.model_validate(
                    {"kind": kind, "id": resource_id, "scopeId": scope_id}
                ),
                justification=justification,
                cost_center_id=estate.cost_centers[cost_center] if cost_center else None,
                request_form=form_submission,
            ),
        )
        return created.id

    approved = await request_access(
        PORTAL_USER,
        "modelApi",
        gpt4o,
        "Summarizing customer interviews for the churn analysis project.",
    )
    await services.entitlements.approve_access_request(
        admin,
        approved,
        AccessRequestApproval(
            note="Approved for the churn analysis project.",
            enforcement=EntitlementEnforcement(
                tokens=_tokens(per_minute=20_000, quota=2_000_000, period="Monthly")
            ),
        ),
    )
    denied = await request_access(
        PORTAL_USER,
        "mcpServer",
        service_desk_mcp,
        "Want to open tickets from my notebook.",
        cost_center="general",
    )
    await services.entitlements.decide_access_request(
        admin,
        denied,
        state=AccessRequestState.DENIED,
        note="Limited to the AI Platform Engineers group. Use the service desk portal instead.",
    )
    # Megan builds against the development gateway first, then asks for production.
    prototype = await request_access(
        PORTAL_USER,
        "modelApi",
        estate.dev_model_apis["foundry-inference"],
        "Prototyping claims summarization with Phi-4 and Mistral Large.",
        cost_center="general",
    )
    await services.entitlements.approve_access_request(
        admin,
        prototype,
        AccessRequestApproval(
            note="Approved for development. Ask for production when the prototype is ready.",
            enforcement=EntitlementEnforcement(
                requests=_calls(per_window=30, window_seconds=60)
            ),
        ),
    )
    await request_access(
        LIDIA,
        "modelApi",
        gpt4o,
        "Quarterly forecast narratives for the finance review.",
        capture_identity=False,
    )
    await request_access(
        PRADEEP,
        "mcpServer",
        orders_mcp,
        "Agent that answers order-status questions in Teams.",
        captured_name="Pradeep G.",
    )
    _date_history(
        services.entitlement_repository,
        {approved: timedelta(days=52), denied: timedelta(days=33), prototype: timedelta(days=16)},
    )
    # Contoso began granting Claude five weeks ago. Megan's two grants share one key under CI-204,
    # the market research agent calls Opus with its own token, every agent builder may call
    # Sonnet with theirs, and the Docs Search server's tools draft longer answers with Sonnet.
    await grant(PORTAL_USER, "poolModel", sonnet, scope_id=claude_pool.id)
    await grant(
        PORTAL_USER,
        "poolModel",
        opus,
        EntitlementEnforcement(tokens=_tokens(per_minute=10_000)),
        "Long-form drafting for the churn analysis.",
        scope_id=claude_pool.id,
    )
    await grant(
        MARKET_RESEARCH_AGENT,
        "poolModel",
        opus,
        EntitlementEnforcement(tokens=_tokens(per_minute=30_000)),
        "Long-form competitor research reports.",
        scope_id=claude_pool.id,
    )
    await grant(AGENT_BUILDERS, "poolModel", sonnet, scope_id=claude_pool.id)
    await grant(
        DOCS_SEARCH_SERVICE,
        "poolModel",
        sonnet,
        EntitlementEnforcement(tokens=_tokens(per_minute=40_000)),
        "The Docs Search MCP server's answer tool drafts longer answers.",
        cost_center="general",
        scope_id=claude_pool.id,
    )
    claude_granted_at = utc_now() - timedelta(days=35)
    repository = services.entitlement_repository
    for grant_id, entitlement in list(repository.entitlements.items()):
        if entitlement.resource.kind == "poolModel":
            repository.entitlements[grant_id] = entitlement.model_copy(
                update={"created_at": claude_granted_at}
            )
    await request_access(
        JORDAN,
        "poolModel",
        opus,
        "Comparing Claude and GPT-4o on long contract summaries.",
        scope_id=claude_pool.id,
        cost_center="general",
    )

    # Apply the governed publications so their grants reach the gateway, then add one grant
    # afterwards so the console also shows a change still waiting to be applied. The Docs Search
    # server calls models as its own managed identity, so its model calls count for the people
    # they served once it's applied.
    await services.mcp_publishing.set_model_caller(
        admin,
        published_docs.id,
        McpModelCallerUpdate(principal_id=estate.principals[DOCS_SEARCH_SERVICE.label]),
    )
    await _publish_mcp(services, admin, published_docs.id, published_docs.display_name)
    for display_name in ("GPT-4o", "GPT-4o mini", "Phi-4"):
        await _publish(services, admin, estate.publications[display_name], display_name)
    await _publish_pool(services, admin, claude_pool.id, claude_pool.display_name)
    # Keys exist only where someone asked for one: the support copilot's, the key Megan's
    # notebook uses, and the one she calls Claude with, which covers both her Claude models. Her
    # General grant has none yet.
    for subject, resource_id, code in (
        (SUPPORT_COPILOT, gpt4o_mini, "CS-110"),
        (PORTAL_USER, gpt4o, "CI-204"),
        (PORTAL_USER, sonnet, "CI-204"),
    ):
        held = _held_grant(services, estate, subject, resource_id, code)
        await services.portal_access.create_key(admin, held.id, administrator=True)
    await grant(NESTOR, "modelApi", gpt4o)

    _require_synced(await services.gateways.sync_now(admin, gateway.id), gateway.name)
    connection = await services.connections.create(
        admin,
        AzureConnectionCreate(
            name="Government management",
            azure_cloud="government",
            azure_tenant_id=GOV_TENANT_ID,
            client_id=GOV_CLIENT_ID,
            client_secret=SecretStr("demo-government-management-secret-not-real"),
        ),
    )
    await services.connections.test(admin, connection.id)
    gov_gateway = await services.gateways.register(
        admin,
        GatewayCreate(
            azure_resource_id=GOV_GATEWAY_RESOURCE_ID,
            name="Contoso Government Gateway",
            azure_cloud="government",
            azure_connection_id=connection.id,
            environment="production",
        ),
    )
    estate.gov_gateway_id = gov_gateway.id
    _require_synced(await services.gateways.sync_now(admin, gov_gateway.id), gov_gateway.name)
    await services.gateways.update(admin, gov_gateway.id, GatewayUpdate(management_mode="manage"))
    gov_endpoint = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            azure_resource_id=GOV_AI_RESOURCE_ID,
            name="Contoso Government Azure OpenAI",
            azure_cloud="government",
            azure_connection_id=connection.id,
            environment="production",
        ),
    )
    _require_synced(await services.endpoints.sync_now(admin, gov_endpoint.id), gov_endpoint.name)
    estate.gov_endpoint_id = gov_endpoint.id
    gov_model_name = "GPT-4o mini (Government)"
    gov_publication = await services.publishing.create(
        admin,
        PublicationCreate(
            gateway_id=gov_gateway.id,
            model_endpoint_id=gov_endpoint.id,
            deployment_name="gpt-4o-mini",
            display_name=gov_model_name,
            enforcement=_tokens(per_minute=30_000),
            governed_access=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
        ),
    )
    await _publish(services, admin, gov_publication.id, gov_model_name)
    applied_government = await services.publishing.get_publication(admin, gov_publication.id)
    if not applied_government.model_api_id:
        raise SeedError("The fictional Government publication was not read back")
    estate.gov_model_api_id = applied_government.model_api_id
    estate.publications[gov_model_name] = applied_government.id
    estate.model_apis[gov_model_name] = applied_government.model_api_id
    await services.gateways.update_model_api_catalog(
        admin,
        applied_government.model_api_id,
        ModelApiCatalogUpdate(
            summary="Government-hosted chat; an applied direct grant prepares a key."
        ),
    )
    await grant(
        PORTAL_USER,
        "modelApi",
        applied_government.model_api_id,
        EntitlementEnforcement(tokens=_tokens(per_minute=10_000)),
        "Legacy Government key-only evaluation under General, outside Entra cost-center setup.",
        cost_center="general",
    )
    await _publish(services, admin, gov_publication.id, gov_model_name)
    gov_mcp = await services.mcp_endpoints.register(
        admin,
        McpEndpointCreate.model_validate(
            {
                "endpoint": "https://government-mcp.contoso.com/mcp",
                "name": "Government Docs Search",
                "environment": "production",
                "azureCloud": "government",
                "azureConnectionId": connection.id,
                "resourceAudience": f"api://{GOV_CLIENT_ID}",
            }
        ),
    )
    _require_synced(await services.mcp_endpoints.sync_now(admin, gov_mcp.id), gov_mcp.name)
    estate.mcp_endpoints[gov_mcp.name] = gov_mcp.id
    gov_mcp_publication = await services.mcp_publishing.create(
        admin,
        McpPublicationCreate(gateway_id=gov_gateway.id, mcp_endpoint_id=gov_mcp.id),
    )
    await _publish_mcp(services, admin, gov_mcp_publication.id, gov_mcp_publication.display_name)
    applied_government_mcp = await services.mcp_publishing.get_publication(
        admin, gov_mcp_publication.id
    )
    if not applied_government_mcp.mcp_server_id:
        raise SeedError("The fictional Government MCP publication was not read back")
    estate.gov_mcp_server_id = applied_government_mcp.mcp_server_id
    estate.gov_mcp_api_name = applied_government_mcp.api_name
    estate.mcp_servers[applied_government_mcp.api_name] = applied_government_mcp.mcp_server_id
    await grant(
        PORTAL_USER,
        "mcpServer",
        applied_government_mcp.mcp_server_id,
        EntitlementEnforcement(requests=_calls(per_window=30, window_seconds=60)),
        "Legacy Government key-only tool access under General.",
        cost_center="general",
    )
    await _publish_mcp(services, admin, gov_mcp_publication.id, gov_mcp_publication.display_name)
    _require_synced(await services.gateways.sync_now(admin, gov_gateway.id), gov_gateway.name)
    await services.pricing.add_price(
        admin,
        PriceCreate(
            cloud="government",
            publisher="OpenAI",
            model="gpt-4o-mini",
            version="2024-07-18",
            deployment_type="Standard",
            input_per_million=0.2,
            output_per_million=0.8,
            effective_from=month_start - timedelta(days=100),
            source_url="https://contoso.example/agreements/government-demo",
            note="Fictional demo-only Government contract rate, not an Azure price quote.",
        ),
    )
    # Create all legacy estate requests before enabling questions, then use real admission for
    # these two explicitly configured examples. No global required form or synthesized answers.
    form_scope = {
        "resourceKinds": ["modelApi"],
        "resources": [
            {"kind": "modelApi", "id": estate.model_apis["foundry-inference"]},
            {"kind": "modelApi", "id": gpt4o_mini},
        ],
        "environments": ["production"],
    }
    form = RequestFormDefinition.model_validate({
        "formatVersion": 2,
        "questions": [
            {"id": "intended-use", "kind": "paragraph", "label": "Intended use",
             "helpText": "Describe the application without code, secrets or datasets.",
             "required": True, "scope": form_scope},
            {"id": "data-class", "kind": "singleChoice", "label": "Data class",
             "required": True, "allowCustomAnswer": True, "scope": form_scope, "options": [
                 {"id": "synthetic", "label": "Public / synthetic"},
                 {"id": "internal", "label": "Internal"},
                 {"id": "unsure", "label": "Unsure - needs review"},
             ]},
            {"id": "use-cases", "kind": "multipleChoice", "label": "Use cases",
             "helpText": "Select all intended uses for this offering.", "required": True,
             "allowCustomAnswer": True, "scope": form_scope, "options": [
                 {"id": "summarize", "label": "Summarization"},
                 {"id": "classify", "label": "Classification"},
             ]},
            {"id": "charge-reference", "kind": "shortText", "label": "Charge reference",
             "helpText": "Informational only. The selected cost center remains authoritative.",
             "maxLength": 128, "scope": form_scope},
            {"id": "data-policy", "kind": "acknowledgment",
             "label": "I will follow the organization's data policy.",
             "required": True, "scope": form_scope},
        ],
    })
    await services.entitlements.publish_request_form(
        admin, RequestFormPublishInput(expected_revision=0, definition=form)
    )
    form.questions[0].help_text = "Describe intended usage at a high level. No sensitive code."
    await services.entitlements.publish_request_form(
        admin, RequestFormPublishInput(expected_revision=1, definition=form)
    )
    form = form.model_copy(update={"enabled": True}, deep=True)
    await services.entitlements.publish_request_form(
        admin, RequestFormPublishInput(
            expected_revision=2, definition=form, enable_confirmed=True
        )
    )
    for person, resource_id, center_code, purpose, justification, write_in in (
        (PORTAL_USER, estate.model_apis["foundry-inference"], "general",
         "Summarize synthetic claims for a fictional demonstration assistant.",
         "Taking the claims summarization prototype to production.",
         "Compare the results with mock review notes."),
        (PATTI, gpt4o_mini, "CS-110",
         "Evaluate email triage using only generated fictional messages.",
         "Prototype for customer email triage.", None),
    ):
        center = await services.cost_centers.get_cost_center(admin, estate.cost_centers[center_code])
        group_ids = (
            frozenset({center.verified_group_object_id})
            if center.verified_group_object_id is not None
            else frozenset()
        )
        resolved = await services.entitlements.resolve_request_form(
            Actor(person.object_id, tenant_id, group_ids=group_ids),
            RequestFormContextInput(
                resource=EntitlementResource(kind="modelApi", id=resource_id),
                cost_center_id=estate.cost_centers[center_code],
            ),
        )
        await request_access(
            person, "modelApi", resource_id, justification, cost_center=center_code,
            form_submission=RequestFormSubmission.model_validate({
                "revision": resolved.revision, "contextRevision": resolved.context_revision,
                "answers": [
                    {"questionId": "intended-use", "value": purpose},
                    {"questionId": "data-class", "value": {"optionIds": ["synthetic"]}},
                    {"questionId": "use-cases", "value": {
                        "optionIds": ["summarize", "classify"],
                        **({"customText": write_in} if write_in else {}),
                    }},
                    {"questionId": "charge-reference", "value": "DEMO-167"},
                    {"questionId": "data-policy", "value": True},
                ],
            }),
        )
    # Saved after every gateway was applied, so the Tags page has one that waits for a review.
    await _add_tags(
        services,
        admin,
        {"key": "project", "label": "Project", "source": "claim", "claim": "project_code",
         "uses": [{"cost_center_id": estate.cost_centers["CLM-520"]}]},
    )
    return estate


async def seed_cost_center_requests(
    requests: CostCenterRequestService, estate: Estate, tenant_id: str
) -> None:
    requester = Actor(PORTAL_USER.object_id, tenant_id)
    pending = await requests.submit(
        requester,
        CostCenterRequestCreate(
            name="Responsible AI evaluation",
            code="RAI-620",
            description="A shared evaluation space for the research team.",
            justification="Track safety evaluations and share reviewed model access with the team.",
            proposed_pocs=ProposedPocs(technical=LIDIA.label, billing=DIEGO.label),
            suggested_group_object_id=EXTRA_DIRECTORY_OBJECTS[-1].object_id,
            idempotency_key=UUID("11111111-2222-4333-8444-555555555551"),
        ),
    )
    estate.cost_center_requests["pending"] = pending.id
    prepared = await requests.submit(
        requester,
        CostCenterRequestCreate(
            name="Knowledge Engineering",
            code="KNW-430",
            justification=(
                "Allocate the knowledge engineering pilot separately from Customer Insights."
            ),
            idempotency_key=UUID("11111111-2222-4333-8444-555555555552"),
        ),
    )
    approved = await requests.approve(
        Actor(ADMIN.object_id, tenant_id),
        prepared.id,
        CostCenterRequestApproval(
            cost_center=CostCenterCreate(
                name="Knowledge Engineering",
                code="KNW-430",
                description="Approved project; its Entra security group still needs setup.",
            ),
            add_requester=True,
            note="Project approved. The platform team will finish the security-group setup.",
        ),
    )
    if approved.setup_state != "setupRequired" or approved.cost_center is None:
        raise SeedError("The fictional incomplete creation request was not retained")
    estate.cost_centers["KNW-430"] = approved.cost_center.id
    estate.cost_center_requests["approved"] = approved.id


async def seed_cost_center_membership_requests(
    app: FastAPI, estate: Estate, portal_origin: str
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://screenshot-estate"
    ) as client:
        response = await client.put(
            "/api/v1/cost-center-settings",
            json={"creationRequestsEnabled": True, "membershipRequestsEnabled": True},
        )
        response.raise_for_status()
        for code, purpose in (
            (
                "CI-204",
                "Customer research, reviewed model experiments, and shared knowledge search.",
            ),
            ("CS-110", "Governed support-assistant evaluation and customer-service analysis."),
            ("FIN-310", "Finance analysis and planning under a shared charging boundary."),
            ("CLM-520", "Claims triage experiments and reviewed operational AI offerings."),
        ):
            response = await client.patch(
                f"/api/v1/cost-centers/{estate.cost_centers[code]}",
                json={
                    "discoverable": True,
                    "publicPurpose": purpose,
                    "acknowledgeMembershipChanges": True,
                },
            )
            response.raise_for_status()
        for label, code, key in (
            ("pending", "CS-110", "11111111-2222-4333-8444-555555555553"),
            ("approved", "FIN-310", "11111111-2222-4333-8444-555555555554"),
        ):
            response = await client.post(
                "/api/v1/portal/cost-center-membership-requests",
                headers={"Origin": portal_origin},
                json={
                    "costCenterId": estate.cost_centers[code],
                    "justification": (
                        "Collaborate on reviewed analysis with this team and track shared usage."
                    ),
                    "idempotencyKey": key,
                },
            )
            response.raise_for_status()
            request_id = response.json()["id"]
            estate.cost_center_membership_requests[label] = request_id
            if label == "approved":
                response = await client.post(
                    f"/api/v1/cost-center-membership-requests/{request_id}/approve",
                    json={
                        "note": "Approved for the fictional finance collaboration pilot.",
                        "acknowledgeMembershipChanges": True,
                    },
                )
                response.raise_for_status()
                if response.json()["membershipState"] != "succeeded":
                    raise SeedError("The fictional approved membership was not confirmed")


# -- Gateway traffic ------------------------------------------------------------------------------

# Microsoft's public clients, which people sign in through to call the gateway. MOSAIC names them.
AZURE_CLI = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
VS_CODE = "aebc6443-996d-45c2-90f0-388ff96faa56"
# The most rollup cycles the seed waits for while the job reads back the quarter of logs.
MAX_ROLLUP_CYCLES = 30


def chat(model: str, prompt: int, completion: int, latency_ms: int) -> dict[str, Any]:
    """A model call's shape: the deployment it reaches, its usual tokens, and its usual latency."""

    return {
        "deployment": model,
        "model": model,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "latency_ms": latency_ms,
    }


# The department each person's token names. Applications and keys have none.
DEPARTMENTS = {
    MEGAN.label: "marketing",
    ISAIAH.label: "marketing",
    LIDIA.label: "marketing",
    DIEGO.label: "finance",
    PATTI.label: "customer-service",
    JOHANNA.label: "claims",
    ALEX.label: "engineering",
    PRADEEP.label: "engineering",
    NESTOR.label: "engineering",
}


def recorded_tags(caller: Person, client_app: str) -> str:
    """What the gateway's policy records for a call, given the tags the demo defines."""

    apps = {VS_CODE: "vs-code", AZURE_CLI: "azure-cli"}
    app = apps.get(client_app, "other") if client_app else "unknown"
    department = DEPARTMENTS.get(caller.label, "unknown") if client_app else "unknown"
    return f"app:{app},department:{department}"


async def traffic_streams(
    services: DemoServices, estate: Estate, tenant_id: str
) -> list[TrafficStream]:
    """A quarter of Contoso's gateway traffic, workload by workload.

    Calls to a governed publication carry MOSAIC's trace of the grant its policy matched: a direct
    grant beats a group grant, and a caller in several granted groups gets the most generous one.
    The rest is what a real estate also has: refusals, and calls to APIs MOSAIC only adopted, which
    it can count but not tie to anyone.
    """

    admin = Actor(ADMIN.object_id, tenant_id)
    today = utc_now().date()
    published = {
        label: await services.publishing.get_publication(admin, estate.publications[label])
        for label in ("GPT-4o", "GPT-4o mini", "Phi-4", "Text embeddings (large)")
    }
    embeddings = published["Text embeddings (large)"]
    gpt4o = estate.model_apis["GPT-4o"]
    gpt4o_mini = estate.model_apis["GPT-4o mini"]
    phi4 = estate.model_apis["Phi-4"]
    docs = estate.mcp_servers[estate.docs_mcp_api]
    api_names = {
        gpt4o: published["GPT-4o"].api_name,
        gpt4o_mini: published["GPT-4o mini"].api_name,
        phi4: published["Phi-4"].api_name,
        docs: estate.docs_mcp_api,
    }
    # Every Claude model is called through the pool's one API, and each call lands on whichever
    # region the pool picks for it. North Central US is short of Opus capacity, so it throttles
    # some calls and the pool sends them on. The pool's policy traces every attempt, which is what
    # the pool's health reads.
    claude = await services.pools.get_pool(admin, estate.pools["Anthropic Claude"])
    claude_models = {model.display_name: model.id for model in claude.models}
    opus = claude_models["Claude Opus 4.5"]
    sonnet = claude_models["Claude Sonnet 4.5"]
    keyed = {
        member.backend_name
        for model in (await services.pools.detail(admin, claude.id)).models
        for member in model.members
        if member.api_key
    }
    hosts = {
        endpoint.id: member_host(claude.api_shape, endpoint)
        for endpoint in await services.endpoints.list_endpoints(admin)
    }
    throttle_rates = {(opus, estate.foundry_north_central_endpoint_id): 0.08}
    members: dict[str, tuple[PoolMemberTraffic, ...]] = {}
    for pool_model in claude.models:
        api_names[pool_model.id] = claude.api_name
        members[pool_model.id] = tuple(
            PoolMemberTraffic(
                backend=member.backend_name,
                weight=member.weight,
                # An attempt through the model's backend pool names the backend pool. Only a
                # member reached with an API key is tried on a backend of its own.
                traced_backend=(
                    pool_model.backend_pool_name
                    if uses_backend_pools(claude.pool_type) and member.backend_name not in keyed
                    else member.backend_name
                ),
                host=hosts.get(member.model_endpoint_id, ""),
                path="/anthropic/v1/messages",
                throttle_rate=throttle_rates.get((pool_model.id, member.model_endpoint_id), 0.0),
            )
            for member in pool_model.active_members()
        )

    def granted(
        name: str,
        subject: Person,
        resource_id: str,
        *,
        caller: Person | None = None,
        client_app: str = "",
        key: bool = False,
        cost_center: str | None = None,
        automatic_grant: Entitlement | None = None,
        **shape: Any,
    ) -> TrafficStream:
        """Calls under an applied grant, from the day it was made. ``caller`` is a group member.

        ``cost_center`` picks, by code, among a subject's grants on the same resource, as the
        ``x-mosaic-cost-center`` header does.
        """

        subject_id = estate.principals[subject.label]
        wanted = estate.cost_centers[cost_center] if cost_center else None
        entitlement = next(
            (
                item
                for item in services.entitlement_repository.entitlements.values()
                if item.enabled
                and item.subject.id == subject_id
                and item.resource.id == resource_id
                and (wanted is None or item.cost_center_id == wanted)
                and item.binding is not None
                and item.binding.attribution_key
            ),
            None,
        )
        if automatic_grant is not None:
            if (
                key
                or automatic_grant.managed_by != "costCenterAutomatic"
                or automatic_grant.resource
                != EntitlementResource.model_validate({"kind": "mcpServer", "id": resource_id})
                or automatic_grant.cost_center_id != wanted
                or caller is None
            ):
                raise SeedError("The fictional automatic MCP traffic needs its exact group grant")
            entitlement = automatic_grant
        if entitlement is None or entitlement.binding is None:
            raise SeedError(f"{subject.label} has no applied grant on {resource_id}")
        binding = entitlement.binding
        return TrafficStream(
            name=name,
            resource_id=GATEWAY_RESOURCE_ID,
            api=api_names[resource_id],
            grant=binding.attribution_key or "",
            member=caller.object_id if caller else "",
            # A key call names its subscription; only a validated token names a client app.
            client_app="" if key else client_app,
            tags=recorded_tags(caller or subject, "" if key else client_app),
            tagged_from=today - timedelta(days=24),
            subscription=(binding.apim_subscription_name or "") if key else "",
            since=entitlement.created_at.date(),
            **shape,
        )

    def refused(
        name: str, api: str, denial: str, *, caller: Person | None = None, **shape: Any
    ) -> TrafficStream:
        return TrafficStream(
            name=name,
            resource_id=GATEWAY_RESOURCE_ID,
            api=api,
            denial=denial,
            member=caller.object_id if caller else "",
            **shape,
        )

    def adopted(name: str, api: str, subscription: str, **shape: Any) -> TrafficStream:
        shape.setdefault("resource_id", GATEWAY_RESOURCE_ID)
        return TrafficStream(name=name, api=api, subscription=subscription, **shape)

    # The model calls the Docs Search server's tools make as its managed identity, passing on each
    # MCP call's reference, so MOSAIC counts them for the person who called. Most summarize with
    # GPT-4o mini, and one in four drafts a longer answer with Claude Sonnet, through the pool. See
    # ADR 0025.
    served = {
        "model_caller": DOCS_SEARCH_SERVICE.object_id,
        "model_calls": (
            (
                granted(
                    "docs-search-model",
                    DOCS_SEARCH_SERVICE,
                    gpt4o_mini,
                    client_app=DOCS_SEARCH_SERVICE.object_id,
                    per_day=0,
                    **chat("gpt-4o-mini", 1700, 260, 1100),
                ),
                3,
            ),
            (
                granted(
                    "docs-search-claude",
                    DOCS_SEARCH_SERVICE,
                    sonnet,
                    client_app=DOCS_SEARCH_SERVICE.object_id,
                    per_day=0,
                    members=members[sonnet],
                    pool_model=sonnet,
                    **chat("claude-sonnet-4-5", 2400, 700, 3600),
                ),
                1,
            ),
        ),
    }
    automatic_docs = [
        item
        for item in services.entitlement_repository.entitlements.values()
        if item.enabled
        and item.managed_by == "costCenterAutomatic"
        and item.resource == EntitlementResource.model_validate({"kind": "mcpServer", "id": docs})
        and item.cost_center_id == estate.cost_centers["CI-204"]
    ]
    if len(automatic_docs) != 1:
        raise SeedError(
            "The fictional Docs Search offering needs exactly one automatic group grant"
        )

    return [
        granted(
            "support-copilot",
            SUPPORT_COPILOT,
            gpt4o_mini,
            key=True,
            per_day=1300,
            rhythm="always",
            weekend=0.6,
            tokens_per_minute=80_000,
            burst=2,
            **chat("gpt-4o-mini", 950, 230, 700),
        ),
        granted(
            "claims-gpt-4o",
            CLAIMS_TRIAGE,
            gpt4o,
            client_app=CLAIMS_TRIAGE.object_id,
            per_day=70,
            rhythm="always",
            weekend=0.4,
            tokens_per_minute=20_000,
            burst=3,
            backend_throttle_rate=0.004,
            **chat("gpt-4o", 1900, 420, 2400),
        ),
        granted(
            "claims-phi-4",
            CLAIMS_TRIAGE,
            phi4,
            client_app=CLAIMS_TRIAGE.object_id,
            per_day=160,
            rhythm="always",
            weekend=0.4,
            tokens_per_minute=30_000,
            burst=4,
            **chat("Phi-4", 650, 110, 650),
        ),
        granted(
            "alex",
            ALEX,
            gpt4o,
            client_app=VS_CODE,
            per_day=24,
            tokens_per_minute=50_000,
            **chat("gpt-4o", 1400, 520, 2600),
        ),
        granted(
            "market-research",
            MARKET_RESEARCH_AGENT,
            gpt4o,
            client_app=MARKET_RESEARCH_AGENT.object_id,
            per_day=230,
            rhythm="always",
            weekend=0.85,
            tokens_per_minute=30_000,
            burst=10,
            backend_throttle_rate=0.004,
            **chat("gpt-4o", 2100, 480, 3200),
        ),
        # Megan's grant from the request approved seven weeks ago, charged to Customer Insights:
        # a notebook that uses her key. Her scripts sign in as her and name General with the
        # cost-center header, so they charge her own grant there.
        granted(
            "megan-key",
            MEGAN,
            gpt4o,
            key=True,
            cost_center="CI-204",
            per_day=30,
            tokens_per_minute=20_000,
            **chat("gpt-4o", 1100, 380, 2200),
        ),
        granted(
            "megan-token",
            MEGAN,
            gpt4o,
            client_app=AZURE_CLI,
            cost_center="general",
            per_day=14,
            tokens_per_minute=5_000,
            **chat("gpt-4o", 1300, 450, 2400),
        ),
        granted(
            "invoices",
            INVOICE_RECONCILIATION_AGENT,
            phi4,
            client_app=INVOICE_RECONCILIATION_AGENT.object_id,
            per_day=270,
            rhythm="always",
            weekend=0.3,
            tokens_per_minute=15_000,
            burst=8,
            **chat("Phi-4", 880, 160, 700),
        ),
        granted(
            "scheduling",
            SCHEDULING_ASSISTANT,
            phi4,
            client_app=SCHEDULING_ASSISTANT_AGENT.object_id,
            per_day=80,
            tokens_per_minute=8_000,
            **chat("Phi-4", 520, 90, 500),
        ),
        # AI Model Users' members call under the group's grant, unless they have their own. Lidia
        # is in Finance AI Pilot too: naming no cost center, she gets the more generous grant.
        granted(
            "isaiah",
            AI_MODEL_USERS,
            gpt4o,
            caller=ISAIAH,
            client_app=VS_CODE,
            per_day=28,
            tokens_per_minute=10_000,
            **chat("gpt-4o", 1200, 400, 2400),
        ),
        granted(
            "lidia",
            AI_MODEL_USERS,
            gpt4o,
            caller=LIDIA,
            client_app=AZURE_CLI,
            per_day=17,
            tokens_per_minute=10_000,
            **chat("gpt-4o", 1600, 500, 2600),
        ),
        granted(
            "diego",
            FINANCE_AI_PILOT,
            gpt4o,
            caller=DIEGO,
            client_app=AZURE_CLI,
            per_day=9,
            tokens_per_minute=5_000,
            burst=2,
            **chat("gpt-4o", 1500, 450, 2500),
        ),
        granted(
            "megan-docs",
            MEGAN,
            docs,
            caller=MEGAN,
            cost_center="CI-204",
            automatic_grant=automatic_docs[0],
            client_app=VS_CODE,
            per_day=26,
            latency_ms=450,
            calls_per_minute=60,
            burst=3,
            model_call_share=0.6,
            **served,
        ),
        granted(
            "market-research-docs",
            MARKET_RESEARCH_AGENT,
            docs,
            client_app=MARKET_RESEARCH_AGENT.object_id,
            per_day=140,
            rhythm="always",
            weekend=0.85,
            latency_ms=380,
            calls_per_minute=120,
            burst=6,
        ),
        granted(
            "isaiah-docs",
            AI_MODEL_USERS,
            docs,
            caller=ISAIAH,
            client_app=VS_CODE,
            per_day=17,
            latency_ms=450,
            model_call_share=0.5,
            **served,
        ),
        granted(
            "lidia-docs",
            AI_MODEL_USERS,
            docs,
            caller=LIDIA,
            client_app=VS_CODE,
            per_day=8,
            latency_ms=450,
            model_call_share=0.7,
            **served,
        ),
        # The Docs Search server's own model use: refreshing its summaries each night.
        granted(
            "docs-search-own",
            DOCS_SEARCH_SERVICE,
            gpt4o_mini,
            client_app=DOCS_SEARCH_SERVICE.object_id,
            per_day=12,
            rhythm="nightly",
            weekend=1.0,
            **chat("gpt-4o-mini", 2400, 380, 1400),
        ),
        # Claude, through the pool. Megan's one key covers both her Claude models, and the agent
        # builders' grant serves each agent in the group with its own token.
        granted(
            "megan-claude-sonnet",
            MEGAN,
            sonnet,
            key=True,
            cost_center="CI-204",
            per_day=22,
            tokens_per_minute=20_000,
            members=members[sonnet],
            pool_model=sonnet,
            **chat("claude-sonnet-4-5", 1500, 520, 2800),
        ),
        granted(
            "megan-claude-opus",
            MEGAN,
            opus,
            key=True,
            cost_center="CI-204",
            per_day=8,
            tokens_per_minute=10_000,
            members=members[opus],
            pool_model=opus,
            **chat("claude-opus-4-5", 2600, 900, 5200),
        ),
        granted(
            "market-research-claude-opus",
            MARKET_RESEARCH_AGENT,
            opus,
            client_app=MARKET_RESEARCH_AGENT.object_id,
            per_day=90,
            rhythm="always",
            weekend=0.5,
            tokens_per_minute=30_000,
            burst=4,
            members=members[opus],
            pool_model=opus,
            **chat("claude-opus-4-5", 3200, 1100, 6100),
        ),
        granted(
            "invoices-claude-sonnet",
            AGENT_BUILDERS,
            sonnet,
            caller=INVOICE_RECONCILIATION_AGENT,
            client_app=INVOICE_RECONCILIATION_AGENT.object_id,
            per_day=40,
            rhythm="always",
            weekend=0.3,
            burst=2,
            members=members[sonnet],
            pool_model=sonnet,
            **chat("claude-sonnet-4-5", 1800, 360, 2600),
        ),
        refused(
            "johanna-claude",
            claude.api_name,
            "no-grant",
            caller=JOHANNA,
            client_app=VS_CODE,
            per_day=2,
            since=today - timedelta(days=12),
        ),
        # Nestor's grant isn't applied yet, so the gateway still refuses him.
        refused(
            "nestor",
            api_names[gpt4o],
            "no-grant",
            caller=NESTOR,
            client_app=AZURE_CLI,
            per_day=5,
            since=today - timedelta(days=1),
        ),
        refused(
            "patti",
            api_names[gpt4o],
            "no-grant",
            caller=PATTI,
            client_app=VS_CODE,
            per_day=2,
            since=today - timedelta(days=20),
        ),
        refused(
            "mini-tokens",
            api_names[gpt4o_mini],
            "tokens-off",
            per_day=3,
            since=today - timedelta(days=9),
        ),
        refused(
            "mini-unknown-key",
            api_names[gpt4o_mini],
            "key-unknown",
            per_day=4,
            rhythm="always",
            weekend=1.0,
            since=today - timedelta(days=30),
        ),
        refused(
            "no-credential",
            "azure-openai",
            "unauthenticated",
            per_day=6,
            rhythm="always",
            weekend=1.0,
        ),
        refused("bad-token", api_names[phi4], "token-invalid", per_day=3),
        adopted(
            "claims-openai",
            "azure-openai",
            "claims-triage",
            per_day=120,
            rhythm="always",
            weekend=0.4,
            **chat("gpt-4o-mini", 700, 150, 800),
        ),
        adopted(
            "support-openai",
            "azure-openai",
            "support-copilot-prod",
            per_day=30,
            rhythm="always",
            weekend=0.6,
            until=today - timedelta(days=20),
            **chat("gpt-4o", 1200, 300, 2300),
        ),
        adopted(
            "support-mistral",
            "foundry-inference",
            "support-copilot-prod",
            per_day=18,
            rhythm="always",
            weekend=0.6,
            **chat("Mistral-Large-2411", 1500, 350, 1800),
        ),
        adopted(
            "partner-orders",
            "orders-mcp",
            "fulfilment-partner",
            per_day=70,
            rhythm="always",
            weekend=0.5,
            latency_ms=300,
        ),
        # Historical fictional logs only; no current managed access or apply is implied.
        adopted(
            "docs-indexer",
            embeddings.api_name,
            embeddings.subscription_name,
            per_day=300,
            rhythm="nightly",
            weekend=1.0,
            **chat("text-embedding-3-large", 2600, 0, 450),
        ),
        adopted(
            "dev-claims",
            "azure-openai",
            "claims-triage",
            resource_id=DEV_GATEWAY_RESOURCE_ID,
            per_day=40,
            **chat("gpt-4o-mini", 700, 150, 900),
        ),
        adopted(
            "dev-foundry",
            "foundry-inference",
            "support-copilot-prod",
            resource_id=DEV_GATEWAY_RESOURCE_ID,
            per_day=22,
            **chat("Phi-4", 600, 120, 750),
        ),
    ]


async def seed_usage(services: DemoServices, estate: Estate, tenant_id: str) -> None:
    """Turn on telemetry for the managed gateway, then roll up a quarter of both gateways' logs."""

    await services.telemetry.enable(Actor(ADMIN.object_id, tenant_id), estate.gateway_id)
    services.logs.streams = await traffic_streams(services, estate, tenant_id)
    government_publication = await services.publishing.get_publication(
        Actor(ADMIN.object_id, tenant_id), estate.publications["GPT-4o mini (Government)"]
    )
    for resource_id, api_name, name, volume, shape in (
        (
            estate.gov_model_api_id,
            government_publication.api_name,
            "government-model",
            150,
            chat("gpt-4o-mini", 1000, 180, 950),
        ),
        (estate.gov_mcp_server_id, estate.gov_mcp_api_name, "government-mcp", 60, {}),
    ):
        held = _held_grant(services, estate, PORTAL_USER, resource_id, "general")
        if (
            held.binding is None
            or not held.binding.attribution_key
            or not held.binding.apim_subscription_name
        ):
            raise SeedError("The fictional Government grant and key have not been applied")
        services.logs.streams.append(
            TrafficStream(
                name=name,
                resource_id=GOV_GATEWAY_RESOURCE_ID,
                api=api_name,
                per_day=volume,
                grant=held.binding.attribution_key,
                subscription=held.binding.apim_subscription_name,
                since=held.created_at.date(),
                **shape,
            )
        )
    await services.telemetry.enable(Actor(ADMIN.object_id, tenant_id), estate.gov_gateway_id)
    for _ in range(MAX_ROLLUP_CYCLES):
        states = await services.usage_rollups.run_cycle()
        failed = next((state for state in states if state.last_error), None)
        if failed is not None:
            raise SeedError(f"Rolling up {failed.gateway_id} failed: {failed.last_error}")
        if not any(state.backfill_status == "running" for state in states):
            return
    raise SeedError(f"Rolling up the demo's usage took more than {MAX_ROLLUP_CYCLES} cycles")


async def seed_billing(services: DemoServices, estate: Estate, tenant_id: str) -> None:
    """Create fictional source configurations and reproducible published/draft billing evidence."""

    admin = Actor(ADMIN.object_id, tenant_id)
    pricing = services.pricing
    for connection in (
        BillingConnectionCreate(
            name="Azure monthly amortized costs",
            provider="azure",
            pricing_cloud="commercial",
            azure_scope=AI_RESOURCE_ID.split("/resourceGroups/")[0],
        ),
        BillingConnectionCreate(
            name="AWS monthly CUR",
            provider="aws",
            pricing_cloud="aws-bedrock",
            aws_role_arn="arn:aws:iam::123456789012:role/MosaicBillingReadRole",
            aws_cur_bucket="contoso-billing-cur",
            aws_cur_prefix="cur/",
            aws_region="us-east-1",
        ),
        BillingConnectionCreate(
            name="GCP monthly detailed export",
            provider="gcp",
            pricing_cloud="gcp-vertex",
            gcp_project_id="contoso-billing-project",
            gcp_dataset_id="billing_export",
            gcp_table_id="gcp_billing_export_resource_v1_DEMO",
            gcp_location="US",
        ),
    ):
        # Configurations only: no credentials, checks, scheduled work, or provider requests.
        await pricing.create_billing_connection(admin, connection)
    await pricing.anthropic_billing.create(
        admin,
        AnthropicBillingConnectionCreate(
            name="Claude, production workspace",
            sign_in=AnthropicBillingSignIn(
                organization_id="00000000-1111-2222-3333-444444444444",
                rule_id="fdrl_01FictionalBilling",
                workspace_id=CLAUDE_WORKSPACE,
                entra_audience="api://fictional-anthropic",
            ),
        ),
    )

    month = previous_complete_month(utc_now().date())
    target = next(
        facts
        for facts in (await pricing.deployments(tenant_id)).values()
        if facts.endpoint_id == estate.aoai_endpoint_id and facts.deployment_name == "gpt-4o"
    )
    existing = (await pricing.book(tenant_id)).match(target, utc_now().date())
    if not isinstance(existing, PriceMatch):
        raise SeedError("The fictional GPT-4o deployment needs its seeded price")
    entry = existing.entry
    if entry.input_per_million is None or entry.output_per_million is None:
        raise SeedError("The fictional GPT-4o deployment needs complete token prices")

    def extraction(input_rate: float, output_rate: float, *, tax: bool = False) -> bytes:
        stream = StringIO()
        writer = csv.writer(stream)
        writer.writerow(
            [
                "Date", "MeterCategory", "MeterName", "Product", "Quantity", "UnitOfMeasure",
                "CostInBillingCurrency", "BillingCurrencyCode", "ChargeType", "PricingModel",
                "ResourceId", "ResourceLocation",
            ]
        )
        for meter, quantity, cost, charge_type in (
            ("gpt 4o 1120 Inp glbl Tokens", 2000, input_rate * 2, "Usage"),
            ("gpt 4o 1120 Outp glbl Tokens", 500, output_rate / 2, "Usage"),
            *([("Tax", 1, 1.20, "Tax")] if tax else []),
        ):
            writer.writerow(
                [
                    f"{month}-15", "Foundry Models", meter, "Azure OpenAI", quantity,
                    "1K Tokens", cost, "USD", charge_type, "OnDemand", AI_RESOURCE_ID, "eastus2",
                ]
            )
        return stream.getvalue().encode()

    approved = await pricing.import_billing_data(
        admin,
        provider="azure",
        pricing_cloud="commercial",
        source_month=month,
        file_name="fictional-amortized-approved.csv",
        content=extraction(entry.input_per_million, entry.output_per_million),
    )
    approved = await pricing.update_billing_mappings(
        admin,
        approved.id,
        BillingMappingsUpdateRequest(
            preview_revision=approved.preview_revision,
            mappings=[
                BillingCandidateMapping(
                    candidate_id=candidate.candidate_id,
                    scope="deployment",
                    deployment_key=target.key,
                    confirmed=True,
                )
                for candidate in approved.candidates
            ],
        ),
    )
    await pricing.publish_billing_run(
        admin,
        approved.id,
        BillingPublishRequest(
            preview_revision=approved.preview_revision,
            note="Fictional demo evidence; same rate as the seed, approved today.",
        ),
    )
    await pricing.import_billing_data(
        admin,
        provider="azure",
        pricing_cloud="commercial",
        source_month=month,
        file_name="fictional-amortized-draft.csv",
        content=extraction(1.80, 7.20, tax=True),
    )


@dataclass(frozen=True)
class ClaudeMonth:
    """One fictional model's month: Anthropic's figures, and what the demo's gateways measured.

    Tokens are in millions. ``price`` is what MOSAIC holds, per million input and output tokens.
    """

    model: str
    reported: tuple[tuple[str, float, float], ...]
    # Calls, prompt tokens and output tokens on Contoso AI Gateway. None without an endpoint.
    measured: tuple[int, float, float] | None
    price: tuple[float, float] | None = None
    us: bool = False
    # Calls through Contoso AI Dev Gateway, whose tier counts no tokens for Claude.
    uncounted_calls: int = 0
    # The same as ``reported``, for batches and for prompts over 200,000 tokens.
    batches: tuple[tuple[str, float, float], ...] = ()
    long_prompts: tuple[tuple[str, float, float], ...] = ()
    # What Anthropic charged for output without saying how many tokens it was.
    uncounted_usd: float = 0
    # The same as ``measured``, from the daily figures, where the month's total is behind them.
    by_day: tuple[int, float, float] | None = None


CLAUDE_INPUT, CLAUDE_OUTPUT = "uncached_input_tokens", "output_tokens"
# One model for each thing the comparison can say, so its picture shows how each one reads.
CLAUDE_MONTH = (
    ClaudeMonth(
        "claude-opus-5-6",
        ((CLAUDE_INPUT, 18.4, 73.60), (CLAUDE_OUTPUT, 3.2, 64.00)),
        (9_870, 12.1, 2.1),
        (4, 20),
    ),
    ClaudeMonth(
        "claude-sonnet-4-6",
        ((CLAUDE_INPUT, 9.0, 27.00), (CLAUDE_OUTPUT, 1.2, 18.00)),
        (7_410, 14.3, 1.9),
        (3, 15),
    ),
    ClaudeMonth(
        "claude-fable-5-2", ((CLAUDE_INPUT, 1.2, 9.60), (CLAUDE_OUTPUT, 0.2, 8.00)), None
    ),
    ClaudeMonth(
        "claude-haiku-4-5",
        ((CLAUDE_INPUT, 22.0, 22.00), (CLAUDE_OUTPUT, 3.0, 15.00)),
        (31_600, 21.9, 2.99),
        (1, 5),
        batches=((CLAUDE_INPUT, 40.0, 20.00), (CLAUDE_OUTPUT, 5.0, 12.50)),
    ),
    ClaudeMonth(
        "claude-sonnet-5-5",
        (
            (CLAUDE_INPUT, 6.0, 12.00),
            ("cache_read_input_tokens", 22.0, 2.20),
            ("cache_creation.ephemeral_5m_input_tokens", 2.0, 5.00),
            (CLAUDE_OUTPUT, 4.0, 40.00),
        ),
        (14_300, 30.0, 4.0),
        (2, 10),
    ),
    ClaudeMonth(
        "claude-haiku-5-5",
        ((CLAUDE_INPUT, 120.0, 13.20), (CLAUDE_OUTPUT, 18.0, 9.90)),
        (212_400, 119.6, 17.96),
        (0.1, 0.5),
        us=True,
    ),
    ClaudeMonth(
        "claude-opus-5",
        ((CLAUDE_INPUT, 8.0, 40.00), (CLAUDE_OUTPUT, 1.1, 27.50)),
        (2_260, 11.0, 1.1),
        (5, 25),
        long_prompts=((CLAUDE_INPUT, 3.0, 30.00),),
    ),
    ClaudeMonth(
        "claude-sonnet-5",
        ((CLAUDE_INPUT, 10.0, 16.00), (CLAUDE_OUTPUT, 1.5, 12.00)),
        (8_120, 10.0, 1.5),
        (2, 10),
    ),
    ClaudeMonth(
        "claude-opus-4-6",
        ((CLAUDE_INPUT, 6.0, 30.00),),
        (1_720, 6.0, 0.8),
        (5, 25),
        uncounted_usd=20,
    ),
    ClaudeMonth(
        "claude-sonnet-4-5",
        ((CLAUDE_INPUT, 5.0, 15.00), (CLAUDE_OUTPUT, 0.7, 10.50)),
        (2_380, 3.1, 0.4),
        (3, 15),
        by_day=(3_840, 5.0, 0.7),
    ),
    ClaudeMonth(
        "claude-opus-4-8",
        ((CLAUDE_INPUT, 7.0, 35.00), (CLAUDE_OUTPUT, 0.9, 22.50)),
        (3_050, 4.1, 0.5),
        (5, 25),
        uncounted_calls=1_930,
    ),
    ClaudeMonth(
        "claude-opus-5-5",
        ((CLAUDE_INPUT, 2.4, 9.60), (CLAUDE_OUTPUT, 0.41, 8.20)),
        (0, 0, 0),
        (4, 20),
        uncounted_calls=4_812,
    ),
    ClaudeMonth(
        "claude-fable-5-1",
        ((CLAUDE_INPUT, 2.0, 20.00), (CLAUDE_OUTPUT, 0.3, 15.00)),
        (640, 1.98, 0.3),
    ),
    ClaudeMonth(
        "claude-sonnet-5-6",
        ((CLAUDE_INPUT, 41.2, 82.40), (CLAUDE_OUTPUT, 6.1, 61.00)),
        (61_240, 41.0, 6.08),
        (2, 10),
    ),
    # Not in Anthropic's figures at all, so no line reads its calls.
    ClaudeMonth("claude-opus-4-7", (), (430, 0.9, 0.1), (5, 25)),
)
CLAUDE_ENDPOINT = "Contoso Claude"
CLAUDE_WORKSPACE = "wrkspc_fictional01demo"


def _claude_lines(month: ClaudeMonth) -> list[Line]:
    """The month as the export script would have read it from Anthropic's report."""

    geo = "us" if month.us else "global"
    ordinary = Combination(month.model, "standard", "0-200k", geo, "standard")
    uncounted = ((CLAUDE_OUTPUT, 0, month.uncounted_usd),) if month.uncounted_usd else ()
    parts = (
        (ordinary, month.reported, None),
        (ordinary, uncounted, "Anthropic reported this cost without tokens."),
        (
            Combination(month.model, "batch", "0-200k", geo, "standard"),
            month.batches,
            "Service tier batch. A price is for the standard tier.",
        ),
        (
            Combination(month.model, "standard", "200k-1M", geo, "standard"),
            month.long_prompts,
            "Prompts over 200,000 tokens. MOSAIC can't tell them from shorter ones.",
        ),
    )
    return [
        Line(of, kind, round(tokens * 1_000_000), Decimal(str(usd)), Decimal(str(usd)), left_out)
        for of, kinds, left_out in parts
        for kind, tokens, usd in kinds
    ]


async def seed_claude_month(services: DemoServices, estate: Estate, usage: Any) -> None:
    """Add a fictional month of Claude calls, and Anthropic's own figures for the same month.

    One capture adds this on demand. It adds an endpoint, prices and usage, so the estate every
    other shot shows stays as it was. Asking twice adds nothing more.
    """

    admin = Actor(ADMIN.object_id, TENANT_ID)
    month = previous_complete_month(utc_now().date())
    file_name = f"anthropic-{month}.csv"
    runs = await services.pricing.list_billing_runs(admin)
    if any(run.source_file_name == file_name for run in runs):
        return
    served = [item for item in CLAUDE_MONTH if item.measured is not None]
    endpoint = await services.endpoints.register(
        admin,
        ModelEndpointCreate(
            provider=ModelProvider.ANTHROPIC,
            name=CLAUDE_ENDPOINT,
            environment="production",
            api_key=SecretStr("demo-anthropic-key-not-a-real-key-0001"),
            deployments=[
                DeclaredDeploymentCreate(
                    deployment_name=item.model,
                    model_name=item.model,
                    api_shape=ApiShape.ANTHROPIC_MESSAGES,
                )
                for item in served
            ],
        ),
    )
    for item in CLAUDE_MONTH:
        if item.price is None:
            continue
        await services.pricing.add_price(
            admin,
            PriceCreate(
                cloud="anthropic",
                publisher="Anthropic",
                model=item.model,
                input_per_million=item.price[0],
                output_per_million=item.price[1],
                effective_from=date.fromisoformat(f"{month}-01"),
                source_url="https://contoso.example/agreements/anthropic",
                note="Fictional demo price.",
            ),
        )

    def metrics(calls: int, prompt: float = 0, output: float = 0) -> UsageMetrics:
        tokens = [round(value * 1_000_000) for value in (prompt, output)]
        return UsageMetrics(
            requests=calls,
            ok=calls,
            metered_requests=calls if tokens[0] else 0,
            prompt_tokens=tokens[0],
            completion_tokens=tokens[1],
            total_tokens=sum(tokens),
        )

    # The tier is why this gateway counts no tokens for Claude, and the review names it.
    dev_gateway = await services.gateway_repository.get_gateway(TENANT_ID, estate.dev_gateway_id)
    if dev_gateway is None:
        raise SeedError("The fictional development gateway was not saved")
    dev_gateway.capabilities.sku_name = "Developer"
    await services.gateway_repository.record_gateway_state(dev_gateway)

    # Added to what the gateways' own logs rolled up for the month, under each endpoint's key.
    measured: list[tuple[str, Literal["month", "day"], str, dict[str, UsageMetrics]]] = [
        (
            estate.gateway_id,
            "month",
            f"{month}-01",
            {
                item.model: metrics(*item.measured)
                for item in served
                if item.measured and item.measured[0]
            },
        ),
        (
            estate.gateway_id,
            "day",
            f"{month}-15",
            {item.model: metrics(*item.by_day) for item in served if item.by_day},
        ),
        (
            estate.dev_gateway_id,
            "month",
            f"{month}-01",
            {item.model: metrics(item.uncounted_calls) for item in served if item.uncounted_calls},
        ),
    ]
    for gateway_id, period, start, models in measured:
        await usage.upsert_rollups(
            summary_items(
                TENANT_ID,
                period,
                start,
                gateway_id,
                {
                    "deployment": {
                        f"{endpoint.id}/{model}": UsageSummaryEntry(
                            key=f"{endpoint.id}/{model}", metrics=counted
                        )
                        for model, counted in models.items()
                    }
                },
                ttl=-1,
                # Apart from the gateway's own record, which this would otherwise replace.
                runtime_id="demo-claude",
            )
        )

    figures = MonthFigures(
        CLAUDE_WORKSPACE,
        month,
        utc_now(),
        tuple(line for item in CLAUDE_MONTH for line in _claude_lines(item)),
    )
    run = await services.pricing.import_billing_data(
        admin,
        provider="mosaicTemplate",
        pricing_cloud="anthropic",
        source_month=month,
        file_name=file_name,
        content=template_csv(figures).encode(),
        source_scope=CLAUDE_WORKSPACE,
    )
    names = {item.model for item in served}
    await services.pricing.update_billing_mappings(
        admin,
        run.id,
        BillingMappingsUpdateRequest(
            preview_revision=run.preview_revision,
            mappings=[
                BillingCandidateMapping(
                    candidate_id=candidate.candidate_id,
                    scope="deployment",
                    deployment_key=f"{endpoint.id}/{candidate.model}",
                    confirmed=True,
                )
                for candidate in run.candidates
                if candidate.model in names
            ],
        ),
    )


DEMO_UPDATED_MODELS = {"gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-5", "o3-mini"}


async def seed_public_catalog(services: DemoServices, tenant_id: str) -> None:
    """Activate equal fictional rates, then stage an unsigned file and a signed update to review."""

    admin = Actor(ADMIN.object_id, tenant_id)
    pricing = services.pricing
    today = utc_now().date()
    original = next(
        price
        for price in pricing._seed.prices
        if price.cloud == "commercial"
        and price.model == "gpt-4o"
        and price.version == "2024-11-20"
        and price.deployment_type == "GlobalStandard"
        and price.regions is None
        and price.effective_until is None
    )
    if original.input_per_million is None or original.output_per_million is None:
        raise SeedError("The fictional public catalog needs a complete token rate")

    def price_cloud(price: ModelPrice) -> Literal["commercial", "government"]:
        if price.cloud == "commercial":
            return "commercial"
        if price.cloud == "government":
            return "government"
        raise SeedError("The fictional public catalog has an unsupported pricing cloud")

    def package(prices: list[ModelPrice]) -> CatalogPackage:
        sources = [
            PriceSource(
                id=f"fictional-{cloud}-public",
                title=f"Fictional {cloud} public-price evidence (not a provider quote)",
                url=f"https://example.invalid/{cloud}-public-prices",
                retrieved_on=today,
            )
            for cloud in sorted({price.cloud for price in prices})
        ]
        return CatalogPackage(
            catalog=[
                CatalogDefinition(
                    cloud=price_cloud(price),
                    publisher=price.publisher or "OpenAI",
                    model=price.model,
                    version=price.version,
                    aliases=price.aliases,
                    deployment_type=price.deployment_type,
                    regions=price.regions,
                    meters=price.retail_meters,
                )
                for price in prices
            ],
            price_list=PriceSeed(
                schema_version=1,
                last_updated=today,
                currency="USD",
                sources=sources,
                prices=[
                    price.model_copy(update={"source_ids": [f"fictional-{price.cloud}-public"]})
                    for price in prices
                ],
            ),
            evidence=[
                CatalogEvidence(
                    source_id=f"fictional-{price.cloud}-public",
                    cloud=price_cloud(price),
                    price_ids=[price.id],
                    excerpt=(
                        f"Fictional {price.cloud} example only: "
                        f"USD {price.input_per_million} input "
                        f"and {price.output_per_million} output per million tokens. "
                        "Generated demo evidence, not an actual provider price quotation."
                    ),
                )
                for price in prices
            ],
        )

    same = original.model_copy(update={"id": "fictional.commercial.public"})
    active = await pricing.catalog.import_bytes(
        admin, canonical_json(package([same])).encode(), None
    )
    preview = await pricing.catalog.preview(admin, active.id, today)
    await pricing.catalog.activate(
        admin,
        active.id,
        CatalogActivateRequest(
            draft_version=preview.draft.version,
            base_revision=None,
            preview_digest=preview.preview_digest,
            effective_from=today,
            note="Fictional demo reference data; unchanged active rates, no provider calls.",
            acknowledge_source_and_gaps=True,
        ),
    )
    tomorrow = today + timedelta(days=1)
    proposed = same.model_copy(
        update={
            "id": "fictional.commercial.proposed",
            "effective_from": tomorrow,
            "input_per_million": original.input_per_million * 0.9,
            "output_per_million": original.output_per_million * 0.9,
        }
    )
    government = proposed.model_copy(
        update={
            "id": "fictional.government.proposed",
            "cloud": "government",
            "deployment_type": "Standard",
            "regions": ["usgovvirginia"],
            "input_per_million": 3.6,
            "output_per_million": 14.4,
            "cached_input_per_million": None,
            "retail_meters": RetailMeters(
                product="Fictional Government public price card",
                input="Fictional Government input tokens",
                output="Fictional Government output tokens",
            ),
        }
    )
    head = await pricing._repository.get_catalog_head(tenant_id)
    if head is None:
        raise SeedError("The fictional catalog activation did not persist")
    await pricing.catalog.import_bytes(
        admin, canonical_json(package([proposed, government])).encode(), head.revision
    )
    await publish_demo_prices(
        services,
        admin,
        package(
            [
                price.model_copy(
                    update={
                        "effective_from": today,
                        "input_per_million": round(price.input_per_million * 0.9, 4),
                        "output_per_million": round(price.output_per_million * 0.9, 4),
                    }
                )
                for price in pricing._seed.prices
                if price.cloud == "commercial"
                and price.model in DEMO_UPDATED_MODELS
                and price.deployment_type == "GlobalStandard"
                and price.regions is None
                and price.effective_until is None
                and price.input_per_million is not None
                and price.output_per_million is not None
            ]
        ),
    )


async def publish_demo_prices(
    services: DemoServices, admin: Actor, prices: CatalogPackage
) -> None:
    """Sign prices with a key made here, then find them with a check that reaches no network."""

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=MIN_KEY_BITS)
    keys = {key_id(private_key.public_key()): private_key.public_key()}
    payload = canonical_json(prices).encode()
    release = PriceRelease(
        revision=packaged_release().revision + 1,
        minimum_app_version=packaged_release().minimum_app_version,
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    commit = "0" * 40
    signed = sign(release, payload, key=private_key, keys=keys, commit=commit, now=utc_now())
    name = f"mosaic-prices-{release.revision}-{utc_now():%Y%m%d}.json"

    async def content(data: bytes) -> AsyncIterator[bytes]:
        yield data

    def published(request: httpx.Request) -> httpx.Response:
        data = pointer(commit, name).encode() if str(request.url) == LATEST_URL else signed
        return httpx.Response(200, content=content(data))

    client = httpx.AsyncClient(transport=httpx.MockTransport(published))
    services.clients.append(client)
    catalog = services.pricing.catalog
    catalog._keys = keys
    catalog._updates = PriceUpdateFeed(client)
    await catalog.set_online_checks(admin, True)
    found = await catalog.check_online(admin)
    if found.state != "available":
        raise SeedError(f"The demo's signed prices weren't staged: {found.message}")


def _budget_amount(spent: float, used: float) -> float:
    """The amount, to two significant figures, of which ``spent`` is the share ``used``."""

    exact = spent / used
    return round(exact, 1 - math.floor(math.log10(exact)))


async def seed_budgets(services: DemoServices, estate: Estate, tenant_id: str) -> None:
    """Turn budget email on, then set each budget from this month's spend so far."""

    admin = Actor(ADMIN.object_id, tenant_id)
    await services.budgets.save_email_settings(
        admin,
        EmailSettingsUpdate(
            enabled=True, sender_mailbox_id=DEMO_EMAIL_MAILBOX_ID, sender=DEMO_EMAIL_SENDER
        ),
    )
    await services.budgets.send_test_email(admin, EmailTest(to=_directory_detail(ADMIN) or ""))
    spend = await services.analytics.budget_spend(
        tenant_id,
        [estate.cost_centers[item.code] for item in BUDGETS if item.code],
        organization=True,
    )
    if spend is None:
        raise SeedError("The demo's usage has no prices, so no budget can be judged")
    for item in BUDGETS:
        cost_center_id = estate.cost_centers[item.code] if item.code else None
        figures = (
            spend.organization if cost_center_id is None else spend.cost_centers.get(cost_center_id)
        )
        spent = figures.month_to_date if figures is not None else None
        if not spent:
            # Only in the first minutes of a UTC month, before the demo's traffic adds up.
            print(f"No spend yet this month for {item.code or 'the organization'}", flush=True)
            continue
        # A budget past its limit crossed 80% first, so its 80% email went before the block.
        steps = [0.85, item.used] if item.used >= 1 else [item.used]
        for used in steps:
            await services.budgets.set_budget(
                admin,
                cost_center_id,
                BudgetUpdate(
                    amount=_budget_amount(spent, used),
                    recipients=item.recipients,
                    notify_owners=cost_center_id is not None,
                    action=item.action,
                ),
            )
    checked = await services.budgets.run_check()
    if checked is None:
        raise SeedError("Another budget check held the lease")
    overview = await services.budgets.overview(admin)
    unjudged = [view.id for view in overview.cost_centers if view.status.error]
    if unjudged:
        raise SeedError(f"Budgets {unjudged} could not be judged")
    unenforced = [
        gateway.name
        for view in overview.cost_centers
        if view.status.blocked
        for gateway in view.status.gateways
        if not gateway.enforcing
    ]
    if unenforced:
        raise SeedError(f"Gateways {unenforced} were not told about the blocked cost centers")


async def seed_role_budgets(services: DemoServices, estate: Estate, tenant_id: str) -> None:
    """Give General's people their own budgets, by role, sized from this month's use so far.

    General has no shared budget here, so its roles are the only budget on it. One person has used
    theirs up and is blocked, one is near theirs, and the rest have room left.
    """

    cost_center_id = estate.cost_centers["general"]
    usage = await services.analytics.person_use(tenant_id, [cost_center_id])
    people = (usage or {}).get(cost_center_id, {})

    def spent(person: Person) -> float:
        found = people.get(person.object_id)
        month = found.periods.get("month") if found is not None else None
        return (month.cost if month is not None else None) or 0.0

    if not all(spent(person) for person in (ALEX, ISAIAH, DIEGO)):
        # Only in the first minutes of a UTC month, before the demo's traffic adds up.
        print("No use yet this month by General's people", flush=True)
        return

    def member(person: Person, kind: RoleMemberKind) -> RoleMember:
        return RoleMember(kind=kind, object_id=person.object_id, name=person.label)

    def dollars(person: Person, used: float) -> RoleLimit:
        return RoleLimit(unit="usd", period="month", amount=_budget_amount(spent(person), used))

    view = await services.role_budgets.save(
        Actor(ADMIN.object_id, tenant_id),
        cost_center_id,
        RoleBudgetsUpdate(
            action="block",
            roles=[
                BudgetRole(
                    name="Engineer", members=[member(ALEX, "person")], limits=[dollars(ALEX, 0.6)]
                ),
                BudgetRole(
                    name="Power user",
                    members=[member(AI_MODEL_USERS, "group")],
                    limits=[
                        dollars(ISAIAH, 0.89),
                        RoleLimit(unit="tokens", period="day", amount=500_000),
                    ],
                ),
                BudgetRole(name="Daily user", default=True, limits=[dollars(DIEGO, 1.06)]),
            ],
        ),
    )
    if view.blocked != 1 or not all(gateway.enforcing for gateway in view.gateways):
        raise SeedError("The gateways were not told about the person whose budget is used up")


def build_settings(cors_origins: list[str]) -> Settings:
    return Settings(
        _env_file=None,
        environment=Environment.LOCAL,
        auth_mode=AuthMode.LOCAL,
        repository_backend=RepositoryBackend.MEMORY,
        tenant_id=TENANT_ID,
        api_client_id=None,
        model_runtime_client_id=MODEL_RUNTIME_CLIENT_ID,
        model_client_id=MODEL_CLIENT_ID,
        managed_identity_principal_id=MOSAIC_PRINCIPAL_ID,
        entra_group_claims=True,
        applicationinsights_connection_string=None,
        apim_subscription_id=None,
        apim_resource_group=None,
        apim_service_name=None,
        cors_origins=cors_origins,
        log_level="WARNING",
        # Usage comes from rollups of the demo's gateway logs. The demo seeds them itself and
        # runs no rollup loop, so every capture shows the same figures.
        usage_source=UsageSourceMode.ROLLUPS,
        usage_rollup_enabled=False,
        # The demo judges budgets itself, with the gateway and email doubles.
        budgets_enabled=False,
        notifications_enabled=False,
        approval_evaluator_enabled=False,
        # The seed runs onboarding itself, against the Azure doubles.
        model_onboarding_enabled=False,
        billing_refresh_enabled=False,
    )


class DemoModelLists:
    """Stands in for a provider's model list. It sends nothing.

    The first read of an address is the earlier list. Later ones have a new model, and a
    retirement date that wasn't there before. Both are on plainly invented models, so a picture
    never says something about a real one that isn't so.
    """

    def __init__(self) -> None:
        self._read: set[str] = set()

    async def read(
        self,
        listing: ProviderModelList,
        origin: str,
        key: str,
        allow: Callable[[], Awaitable[None]],
    ) -> ModelList:
        await allow()
        first = origin not in self._read
        self._read.add(origin)
        if listing.model_format != "Anthropic":
            return ModelList([ListedModel("gpt-4.1")])
        models = [
            ListedModel("claude-opus-5-6", "Claude Opus 5.6", "active"),
            ListedModel("claude-sonnet-5-6", "Claude Sonnet 5.6", "active"),
            ListedModel("claude-haiku-5-5", "Claude Haiku 5.5", "active"),
            ListedModel("claude-example-3", "Claude Example 3", "active")
            if first
            else ListedModel(
                "claude-example-3", "Claude Example 3", "deprecated", None,
                date(2026, 12, 1), date(2027, 2, 14),
            ),
        ]
        if not first:
            models.insert(0, ListedModel("claude-example-4", "Claude Example 4", "active"))
        return ModelList(models)


def origins_for(port: int) -> list[str]:
    return [f"http://localhost:{port}", f"http://127.0.0.1:{port}"]


async def seed_model_classes(app: FastAPI, services: DemoServices, estate: Estate) -> None:
    """Give half the models a class, so the page shows some that have none and some suggestions."""

    actor = Actor(ADMIN.object_id, TENANT_ID)
    classes: ModelClassService = app.state.model_class_service
    made = {
        item.id: item.created_at
        for item in await services.gateway_repository.list_model_apis(TENANT_ID)
    }
    chosen = [
        ModelClassChoice(
            resource=EntitlementResource(
                kind=EntitlementResourceKind.MODEL_API, id=estate.model_apis[name]
            ),
            class_key=key,
            model_created_at=made[estate.model_apis[name]],
        )
        for name, key in (("GPT-4o", "standard"), ("GPT-4o mini", "small"), ("Phi-4", "small"))
    ]
    chosen += [
        ModelClassChoice(
            resource=EntitlementResource(
                kind=EntitlementResourceKind.POOL_MODEL, id=model.id, scope_id=pool.id
            ),
            class_key="frontier",
        )
        for pool in await services.gateway_repository.list_model_pools(TENANT_ID)
        for model in pool.models
        if model.display_name == "Claude Opus 4.5"
    ]
    meanings = {"frontier": "The newest and most capable", "small": "Cheap and quick"}
    current = await classes.get(actor)
    await classes.save(
        actor,
        ModelClassSettingsUpdate(
            revision=current.revision,
            classes=[
                ModelClass(key=item.key, label=item.label, description=meanings.get(item.key))
                for item in current.classes
            ],
            assignments=chosen,
        ),
    )


async def seed_model_discovery(app: FastAPI, estate: Estate) -> None:
    """Read the fictional account twice, so versions arrive, change, and leave its catalog."""
    actor = Actor(ADMIN.object_id, TENANT_ID)
    lifecycle: ModelLifecycleService = app.state.model_lifecycle_service
    account = app.state.demo_discovery_account
    models = account.models
    earlier = [
        copy.deepcopy(item) for item in models if item["model"]["name"] not in {"gpt-4.1", "o4-mini"}
    ]
    for item in earlier:
        if item["model"]["name"] == "gpt-35-turbo":
            item["model"]["lifecycleStatus"] = "GenerallyAvailable"
    withdrawn = copy.deepcopy(next(item for item in models if item["model"]["name"] == "gpt-4o"))
    withdrawn["model"].update(name="gpt-4-turbo", version="2024-04-09")
    account.models = [*earlier, withdrawn]
    try:
        baseline = await lifecycle.discover(actor, estate.aoai_endpoint_id, uuid4())
    finally:
        account.models = models
    run = await lifecycle.discover(actor, estate.aoai_endpoint_id, uuid4())
    if baseline.status != "complete" or run.status != "complete":
        raise SeedError(f"Fictional model discovery failed: {baseline.findings}; {run.findings}")
    found = await lifecycle.list_proposals(actor, estate.aoai_endpoint_id)
    item = next(row for row in found.items if row.model.model_name == "gpt-4.1")
    proposal = await lifecycle.get_proposal(actor, estate.aoai_endpoint_id, item.id)
    await lifecycle.save_context(
        actor, estate.aoai_endpoint_id, item.id, ProposalContextUpdate(
            evidence_run_id=run.id, evidence_digest=proposal.evidence_digest, expected_revision=0,
            environment="production", gateway_id=estate.gateway_id,
            cost_center_ids=[
                general_cost_center_id(TENANT_ID),
                estate.cost_centers["CI-204"],
                estate.cost_centers["CS-110"],
            ],
        ),
    )


async def seed_government_discovery(app: FastAPI, estate: Estate) -> None:
    """Read the fictional Government account twice, by hand, so one version arrives.

    Its catalog is invented. It doesn't say which models Azure Government offers.
    """

    actor = Actor(ADMIN.object_id, TENANT_ID)
    lifecycle: ModelLifecycleService = app.state.model_lifecycle_service
    account = app.state.demo_government_account
    offered = [
        item for item in account.models if item["model"]["name"] in {"gpt-4o", "gpt-4o-mini"}
    ]
    arriving = next(item for item in account.models if item["model"]["name"] == "gpt-4.1")
    runs = []
    for models in (offered, [*offered, arriving]):
        account.models = models
        runs.append(await lifecycle.discover(actor, estate.gov_endpoint_id, uuid4()))
    if any(run.status != "complete" for run in runs):
        raise SeedError(f"Fictional Government discovery failed: {[run.findings for run in runs]}")


async def publish_new_model(services: DemoServices, estate: Estate, name: str) -> str:
    """Publish one more fictional model, and return its model API's ID."""

    endpoint_id, deployment = {
        "o3-mini": (estate.aoai_endpoint_id, "o3-mini"),
        "Mistral Large": (estate.foundry_endpoint_id, "Mistral-Large-2411"),
    }[name]
    admin = Actor(ADMIN.object_id, TENANT_ID)
    publication = await services.publishing.create(
        admin,
        PublicationCreate(
            gateway_id=estate.gateway_id,
            model_endpoint_id=endpoint_id,
            deployment_name=deployment,
            display_name=name,
            enforcement=_tokens(per_minute=60_000),
            governed_access=ModelAccessSettings(keys_enabled=True, entra_enabled=True),
        ),
    )
    await _publish(services, admin, publication.id, name)
    published = await services.publishing.get_publication(admin, publication.id)
    if not published.model_api_id:
        raise SeedError(f"{name} has no catalog model API after publishing")
    estate.publications[name] = publication.id
    estate.model_apis[name] = published.model_api_id
    return published.model_api_id


async def seed_contact_center(services: DemoServices, app: FastAPI) -> dict[str, str]:
    """Make the fictional reviewer Customer Insights' contact, with one change made and one asked.

    Contact captures add this on demand. It changes the center's roles and the pending count, so
    the estate every other shot shows stays as it was.
    """

    admin = Actor(ADMIN.object_id, TENANT_ID, name=ADMIN.label)
    contact = Actor(LIDIA.object_id, TENANT_ID, name=LIDIA.label)
    changes: CostCenterChangeRequestService = app.state.cost_center_change_request_service
    center_id = app.state.demo_estate.cost_centers["CI-204"]
    center = await services.cost_centers.get_cost_center(admin, center_id)
    if not center.pocs:
        await services.cost_centers.assign_pocs(
            admin,
            center_id,
            PocAssignmentsUpdate(
                assignments=[
                    PocSelection(role=role, object_id=LIDIA.object_id)
                    for role in ("technical", "billing")
                ],
                revision=center.poc_revision or "",
                reason="Fictional contact captures",
            ),
        )
        roles = await services.role_budgets.save(
            admin,
            center_id,
            RoleBudgetsUpdate(
                action="continue",
                roles=[
                    BudgetRole(
                        name="Power user",
                        members=[
                            RoleMember(
                                kind="person", object_id=ISAIAH.object_id, name=ISAIAH.label
                            )
                        ],
                        limits=[RoleLimit(unit="usd", period="month", amount=40)],
                    ),
                    BudgetRole(
                        name="Analyst",
                        default=True,
                        limits=[
                            RoleLimit(unit="usd", period="month", amount=15),
                            RoleLimit(unit="tokens", period="day", amount=250_000),
                        ],
                    ),
                ],
            ),
        )
        analyst = roles.roles[1]
        granted = await changes.submit(
            contact,
            center_id,
            ChangeRequestCreate(
                change=RoleBudgetChange(
                    role_id=analyst.id,
                    limits=[
                        RoleLimit(unit="usd", period="month", amount=20),
                        RoleLimit(unit="tokens", period="day", amount=250_000),
                    ],
                ),
                justification="Analysts reach $15 in the third week of most months.",
                idempotency_key=uuid5(NAMESPACE_URL, "demo-analyst-budget"),
            ),
        )
        review = await changes.get_admin(admin, granted.id)
        applied = await changes.approve(
            admin,
            granted.id,
            ChangeApproval(revision=review.revision, note="Agreed for this quarter."),
        )
        if applied.apply_state != "applied":
            raise SeedError("The fictional role change was not applied")
    budget = await app.state.budget_service.get_budget(admin, center_id)
    if budget is None:
        raise SeedError("Customer Insights has no fictional budget to change")
    asked = await changes.submit(
        contact,
        center_id,
        ChangeRequestCreate(
            change=SharedBudgetChange(amount=max(10.0, round(budget.amount * 1.45, -1))),
            justification=(
                "The research pilot runs into next month. The forecast passes the "
                "budget before this month ends, and calls would be blocked."
            ),
            idempotency_key=uuid5(NAMESPACE_URL, "demo-shared-budget"),
        ),
    )
    return {"centerId": center_id, "changeRequestId": asked.id}


def build_demo_app(console_port: int, portal_port: int) -> FastAPI:
    portal_origins = origins_for(portal_port)
    lookup = build_directory_lookup()
    app = create_app(
        build_settings([*origins_for(console_port), *portal_origins]),
        directory_lookup=lookup,
        group_management=FakeGroupManagement(
            lookup, service_principal_object_id=MOSAIC_PRINCIPAL_ID
        ),
    )
    production_lifespan = app.router.lifespan_context

    @app.post("/_demo/self-hosted-parent")
    async def seed_self_hosted_parent(request: Request) -> dict[str, str]:
        # Captures add the fictional parent on demand, leaving existing shots' estate unchanged.
        service: GatewayService = request.app.state.gateway_service
        admin = Actor(ADMIN.object_id, TENANT_ID)
        existing = next(
            (item for item in await service.list_gateways(admin)
             if item.azure_resource_id == EDGE_GATEWAY_RESOURCE_ID), None,
        )
        if existing is None:
            existing = await service.register(admin, GatewayCreate(
                azure_resource_id=EDGE_GATEWAY_RESOURCE_ID, name="Field Lab APIM",
                environment="production",
            ))
            await service.update(admin, existing.id, GatewayUpdate(management_mode="manage"))
        return {"id": existing.id}

    @app.post("/_demo/self-hosted-stage/{stage}")
    async def set_self_hosted_stage(request: Request, stage: SelfHostedDemoStage) -> dict[str, str]:
        services: DemoServices = request.app.state.demo_services
        admin = Actor(ADMIN.object_id, TENANT_ID)
        parent = next(item for item in await services.gateways.list_gateways(admin)
                      if item.azure_resource_id == EDGE_GATEWAY_RESOURCE_ID)
        runtime = (await services.gateways.self_hosted_gateways(admin, parent.id))[0]
        return {"publicationId": await advance_self_hosted(
            services, request.app.state.demo_estate, parent.id, runtime.id, stage,
        )}

    @app.post("/_demo/self-hosted-usage/{step}")
    async def report_runtime_usage(
        request: Request, step: Literal["reported", "counted"]
    ) -> dict[str, str]:
        services: DemoServices = request.app.state.demo_services
        admin = Actor(ADMIN.object_id, TENANT_ID)
        parent = next(item for item in await services.gateways.list_gateways(admin)
                      if item.azure_resource_id == EDGE_GATEWAY_RESOURCE_ID)
        runtime = (await services.gateways.self_hosted_gateways(admin, parent.id))[0]
        publication_id = await advance_self_hosted(
            services, request.app.state.demo_estate, parent.id, runtime.id, "open",
        )
        await report_self_hosted_usage(
            services, publication_id, parent.id, runtime.id, count=step == "counted",
        )
        return {"publicationId": publication_id}

    @app.post("/_demo/claude-month")
    async def add_claude_month(request: Request) -> dict[str, str]:
        state = request.app.state
        await seed_claude_month(
            state.demo_services, state.demo_estate, state.usage_rollup_repository
        )
        return {"status": "ready"}

    @app.post("/_demo/contact-center")
    async def add_contact_center(request: Request) -> dict[str, str]:
        return await seed_contact_center(request.app.state.demo_services, request.app)

    @app.post("/_demo/new-model-rules")
    async def add_new_model_rules(request: Request) -> dict[str, str]:
        state = request.app.state
        estate: Estate = state.demo_estate
        if "o3-mini" not in estate.model_apis:
            await seed_new_model_rules(
                request.app,
                state.demo_services,
                estate,
                Actor(ADMIN.object_id, TENANT_ID),
                lambda name: publish_new_model(state.demo_services, estate, name),
            )
        return {"centerId": estate.cost_centers["CS-110"]}

    @asynccontextmanager
    async def demo_lifespan(demo_app: FastAPI) -> AsyncIterator[None]:
        async with production_lifespan(demo_app):
            services = install_demo_services(demo_app, portal_origins)
            demo_app.state.demo_services = services
            try:
                estate = await seed_estate(services, TENANT_ID)
                await seed_model_classes(demo_app, services, estate)
                await seed_model_discovery(demo_app, estate)
                await seed_government_discovery(demo_app, estate)
                admin = Actor(ADMIN.object_id, TENANT_ID)
                support = await services.cost_centers.get_cost_center(
                    admin, estate.cost_centers["CS-110"],
                )
                if not support.poc_revision:
                    raise SeedError("The fictional cost-center version was not saved")
                await services.cost_centers.assign_pocs(
                    admin, support.id, PocAssignmentsUpdate(
                        assignments=[PocSelection(role="technical", object_id=LIDIA.object_id)],
                        revision=support.poc_revision, reason="Fictional review desk capture",
                    ),
                )
                await seed_billing(services, estate, TENANT_ID)
                await seed_public_catalog(services, TENANT_ID)
                center = await services.cost_centers.get_cost_center(
                    Actor(ADMIN.object_id, TENANT_ID), estate.cost_centers["CI-204"]
                )
                demo_app.state.authenticator = DemoAuthenticator(
                    TENANT_ID,
                    portal_origins,
                    cost_center_group_id=center.verified_group_object_id,
                )
                await seed_cost_center_requests(
                    demo_app.state.cost_center_request_service, estate, TENANT_ID
                )
                await seed_cost_center_membership_requests(
                    demo_app, estate, f"http://127.0.0.1:{portal_port}"
                )
                await services.portal_access.resume_automatic_keys(TENANT_ID)
                await seed_usage(services, estate, TENANT_ID)
                await seed_budgets(services, estate, TENANT_ID)
                await seed_role_budgets(services, estate, TENANT_ID)
                await seed_approvals_and_notifications(demo_app, estate, services)
                # Last, so its notifications don't change the count on every other page.
                await seed_model_onboarding(
                    demo_app,
                    admin=ADMIN.object_id,
                    gateway_id=estate.gateway_id,
                    aoai_endpoint_id=estate.aoai_endpoint_id,
                    foundry_endpoint_id=estate.foundry_endpoint_id,
                    foundry_account=demo_app.state.demo_foundry_account,
                )
                demo_app.state.demo_estate = estate
                demo_app.state.demo_services = services
                print(
                    "MOSAIC demo estate ready: "
                    f"{len(estate.principals)} principals, {len(estate.groups)} generic groups, "
                    f"{len(estate.publications)} publications, "
                    f"{len(estate.pools)} model pools, "
                    f"{len(estate.model_apis)} model APIs, {len(estate.mcp_servers)} MCP servers, "
                    f"{len(services.logs.streams)} traffic streams",
                    flush=True,
                )
                yield
            finally:
                onboarding = getattr(demo_app.state, "model_onboarding_service", None)
                if onboarding is not None:
                    await onboarding.aclose()
                await services.aclose()

    app.router.lifespan_context = demo_lifespan
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_API_PORT)
    parser.add_argument("--console-port", type=int, default=DEFAULT_CONSOLE_PORT)
    parser.add_argument("--portal-port", type=int, default=DEFAULT_PORTAL_PORT)
    args = parser.parse_args(argv)
    app = build_demo_app(args.console_port, args.portal_port)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
