"""Fictional Azure surfaces behind the screenshot demo estate.

Everything here extends the API's own test doubles in ``apps/api/tests`` with a richer, entirely
fictional Contoso inventory. The real MOSAIC services talk to these fakes over ``httpx``'s mock
transport exactly as they would talk to Azure Resource Manager, so the screenshots show what the
product really renders without touching a tenant, a subscription, or a real person's data.
"""

import json
import random
import sys
import uuid
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from itertools import accumulate
from pathlib import Path
from typing import Any, Literal

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from mosaic_api.bedrock_key_lifecycle import KeyCheckAnswer, KeyCheckEvidence
from mosaic_api.errors import UpstreamAuthorizationError, ValidationError
from mosaic_api.integrations.apim.diagnostics import (
    APPLICATION_INSIGHTS,
    AZURE_MONITOR,
    api_diagnostic_payload,
    azure_monitor_logger_payload,
)
from mosaic_api.integrations.aws_federation import AwsRole, AwsRoleSession, MosaicIdentity
from mosaic_api.integrations.bedrock_model_list import AwsModel, AwsModelList
from mosaic_api.integrations.billing_aws import AwsSessionCredentials
from mosaic_api.integrations.loganalytics import Row
from mosaic_api.integrations.teams import BOT_ISSUER, BOT_KEYS_URL, BOT_METADATA_URL

TESTS_DIR = Path(__file__).resolve().parents[2] / "apps" / "api" / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from aoai_double import (  # noqa: E402
    AI_RESOURCE_ID,
    AI_SUBSCRIPTION_ID,
    AZURE_OPENAI_USER_ROLE_ID,
    COGNITIVE_SERVICES_USER_ROLE_ID,
    FakeDeploymentServices,
    role_assignment,
)
from apim_double import (  # noqa: E402
    APIM_PRINCIPAL_ID,
    CONTRIBUTOR_PERMISSIONS,
    RESOURCE_ID,
    SUBSCRIPTION_ID,
    FakeApim,
    FakeCredential,
)
from key_vault_double import (  # noqa: E402
    KEY_VAULT_SECRETS_USER_ROLE_ID,
    VAULT_ID,
    FakeKeyStore,
    FakeKeyVaultArm,
    vault_role_assignment,
)
from loganalytics_double import FakeLogs, GatewayCall, PoolAttempt  # noqa: E402
from mcp_double import FakeMcpServer  # noqa: E402
from runtime_logs_double import FakeRuntimeLogs  # noqa: E402

__all__ = [
    "AI_RESOURCE_ID",
    "DEV_GATEWAY_RESOURCE_ID",
    "FOUNDRY_NORTH_CENTRAL_RESOURCE_ID",
    "FOUNDRY_RESOURCE_ID",
    "FOUNDRY_WEST_RESOURCE_ID",
    "GATEWAY_RESOURCE_ID",
    "GOV_AI_RESOURCE_ID",
    "GOV_GATEWAY_RESOURCE_ID",
    "KEY_VAULT_ID",
    "LOG_WORKSPACE_ID",
    "PARTNER_GATEWAY_RESOURCE_ID",
    "UNCONFIRMED_AI_RESOURCE_ID",
    "DemoApim",
    "DemoAws",
    "DemoBotTokens",
    "DemoCognitiveAccount",
    "DemoLogs",
    "DemoMcpServer",
    "DemoTeamsProvider",
    "DemoTeamsVault",
    "FakeCredential",
    "FakeKeyStore",
    "PoolMemberTraffic",
    "TrafficStream",
    "build_cognitive_accounts",
    "build_key_store",
    "build_key_vault",
    "build_mcp_servers",
    "cognitive_handler",
    "gateway_handler",
    "log_every_call",
    "mcp_handler",
    "send_logs_to_workspace",
    "stream_calls",
]


class DemoTeamsVault(FakeKeyStore):
    def __init__(self) -> None:
        super().__init__()
        self.denied: set[str] = set()

    async def read(self, uri: str) -> str:
        if uri in self.denied:
            raise UpstreamAuthorizationError("The fictional vault denied secret access.")
        value = self.current(uri)
        if value is None:
            raise ValidationError("The fictional secret is missing.")
        return value


@dataclass(frozen=True)
class DemoBotTokens:
    bot_app_id: str
    configuration_id: str = "fictional-demo-bot-identity"

    async def token(self) -> str:
        return "demo-bot-token-not-a-real-credential"


class DemoTeamsProvider:
    """Local Connector signing keys and accepted sends; no network or actual Teams messages."""

    host = "contoso-notifications.westus.logic.azure.com"
    service_url = "https://smba.trafficmanager.net/amer/"

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == BOT_METADATA_URL:
            return httpx.Response(
                200, json={
                    "issuer": BOT_ISSUER, "jwks_uri": BOT_KEYS_URL,
                    "id_token_signing_alg_values_supported": ["RS256"],
                },
            )
        if str(request.url) == BOT_KEYS_URL:
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            assert isinstance(jwk, dict)
            return httpx.Response(
                200, json={"keys": [{**jwk, "kid": "demo-key", "endorsements": ["msteams"]}]}
            )
        if request.method == "POST" and request.url.host in {
            self.host,
            "smba.trafficmanager.net",
        }:
            self.requests.append(request)
            return httpx.Response(202, json={"id": f"demo-teams-message-{len(self.requests)}"})
        raise AssertionError("Unexpected request outside the fictional Teams provider.")

    def installation(self, tenant: str, user: str, bot: str) -> tuple[str, dict[str, Any]]:
        now = datetime.now(UTC)
        token = jwt.encode(
            {
                "iss": BOT_ISSUER,
                "aud": bot,
                "exp": now + timedelta(minutes=10),
                "nbf": now - timedelta(seconds=5),
                "serviceurl": self.service_url,
            },
            self.key,
            algorithm="RS256",
            headers={"kid": "demo-key"},
        )
        return "Bearer " + token, {
            "type": "installationUpdate",
            "action": "add",
            "channelId": "msteams",
            "timestamp": now.isoformat(),
            "serviceUrl": self.service_url,
            "conversation": {
                "id": f"demo-personal-conversation-{user}",
                "tenantId": tenant,
                "conversationType": "personal",
            },
            "channelData": {"tenant": {"id": tenant}},
            "from": {"id": f"29:demo-{user}", "aadObjectId": user},
            "recipient": {"id": "28:" + bot},
        }


GATEWAY_RESOURCE_ID = RESOURCE_ID
EDGE_GATEWAY_RESOURCE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-field-lab"
    "/providers/Microsoft.ApiManagement/service/field-lab-apim"
)
# Where the fictional self-hosted gateway sends its telemetry.
EDGE_INSIGHTS_RESOURCE_ID = (
    EDGE_GATEWAY_RESOURCE_ID.split("/providers/", 1)[0]
    + "/providers/Microsoft.Insights/components/appi-field-lab"
)
GOV_GATEWAY_RESOURCE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-contoso-gov"
    "/providers/Microsoft.ApiManagement/service/apim-contoso-gov"
)
GOV_AI_RESOURCE_ID = (
    f"/subscriptions/{AI_SUBSCRIPTION_ID}/resourceGroups/rg-contoso-gov"
    "/providers/Microsoft.CognitiveServices/accounts/contoso-gov-aoai"
)
# A development copy of the Contoso gateway, with the same APIs, so the estate has one of each
# environment's gateways and the portal can offer Development and Production access separately.
DEV_GATEWAY_RESOURCE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai-dev"
    "/providers/Microsoft.ApiManagement/service/apim-contoso-ai-dev"
)
# Registered but unreadable, so the console shows how MOSAIC reports a gateway it cannot see yet.
PARTNER_GATEWAY_RESOURCE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-contoso-partners"
    "/providers/Microsoft.ApiManagement/service/apim-contoso-partners"
)
FOUNDRY_RESOURCE_ID = (
    f"/subscriptions/{AI_SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai"
    "/providers/Microsoft.CognitiveServices/accounts/contoso-foundry"
)
# Two more Foundry resources, in other regions, that also serve Claude. The same model deployed on
# several endpoints is what a pool puts behind one API (ADR 0024).
FOUNDRY_NORTH_CENTRAL_RESOURCE_ID = (
    f"/subscriptions/{AI_SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai"
    "/providers/Microsoft.CognitiveServices/accounts/contoso-foundry-ncus"
)
FOUNDRY_WEST_RESOURCE_ID = (
    f"/subscriptions/{AI_SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai"
    "/providers/Microsoft.CognitiveServices/accounts/contoso-foundry-west"
)
UNCONFIRMED_AI_RESOURCE_ID = (
    f"/subscriptions/{AI_SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai"
    "/providers/Microsoft.CognitiveServices/accounts/contoso-evidence-lab"
)

_POLICY_TAIL = """
  <backend>
    <base />
  </backend>
  <outbound>
    <base />
  </outbound>
  <on-error>
    <base />
  </on-error>
</policies>
"""

GLOBAL_POLICY = """
<policies>
  <inbound>
    <cors allow-credentials="false">
      <allowed-origins>
        <origin>https://portal.contoso.com</origin>
      </allowed-origins>
      <allowed-methods>
        <method>GET</method>
        <method>POST</method>
      </allowed-methods>
    </cors>
    <rate-limit calls="1200" renewal-period="60" />
  </inbound>
  <backend>
    <forward-request />
  </backend>
  <outbound />
  <on-error />
</policies>
"""

AZURE_OPENAI_POLICY = """
<policies>
  <inbound>
    <base />
    <validate-azure-ad-token tenant-id="{{tenant-id}}">
      <client-application-ids>
        <application-id>{{support-copilot-app-id}}</application-id>
      </client-application-ids>
    </validate-azure-ad-token>
    <authentication-managed-identity resource="https://cognitiveservices.azure.com" />
    <set-backend-service backend-id="aoai-eastus2" />
    <llm-token-limit counter-key="@(context.Subscription.Id)" tokens-per-minute="50000"
                     estimate-prompt-tokens="true"
                     remaining-tokens-header-name="x-ratelimit-remaining-tokens" />
    <llm-emit-token-metric namespace="contoso-ai">
      <dimension name="Subscription ID" />
      <dimension name="API ID" />
    </llm-emit-token-metric>
    <llm-semantic-cache-lookup score-threshold="0.05"
                               embeddings-backend-id="aoai-eastus2"
                               embeddings-backend-auth="system-assigned" />
  </inbound>""" + _POLICY_TAIL.replace(
    "<outbound>\n    <base />",
    '<outbound>\n    <base />\n    <llm-semantic-cache-store duration="300" />',
)

FOUNDRY_POLICY = (
    """
<policies>
  <inbound>
    <base />
    <authentication-managed-identity resource="https://cognitiveservices.azure.com" />
    <set-backend-service backend-id="foundry-eastus2" />
    <llm-content-safety backend-id="content-safety" shield-prompt="true" />
    <llm-token-limit counter-key="@(context.Subscription.Id)" tokens-per-minute="20000"
                     estimate-prompt-tokens="true" />
  </inbound>"""
    + _POLICY_TAIL
)

ORDERS_POLICY = (
    """
<policies>
  <inbound>
    <base />
    <rate-limit-by-key calls="300" renewal-period="60"
                       counter-key="@(context.Subscription.Id)" />
    <quota-by-key calls="100000" renewal-period="2592000"
                  counter-key="@(context.Subscription.Id)" />
  </inbound>"""
    + _POLICY_TAIL
)

HR_POLICY = (
    """
<policies>
  <inbound>
    <base />
    <ip-filter action="allow">
      <address-range from="10.20.0.0" to="10.20.255.255" />
    </ip-filter>
    <set-header name="X-Contoso-Caller" exists-action="override">
      <value>@(context.Subscription.Name)</value>
    </set-header>
  </inbound>"""
    + _POLICY_TAIL
)

PREMIUM_PRODUCT_POLICY = (
    """
<policies>
  <inbound>
    <base />
    <quota-by-key calls="500000" renewal-period="2592000"
                  counter-key="@(context.Subscription.Id)" />
  </inbound>"""
    + _POLICY_TAIL
)

CONTENT_SAFETY_FRAGMENT = """
<fragment>
  <llm-content-safety backend-id="content-safety" shield-prompt="true">
    <categories output-type="EightSeverityLevels">
      <category name="Hate" threshold="4" />
      <category name="Violence" threshold="4" />
    </categories>
  </llm-content-safety>
</fragment>
"""


def _api(
    name: str,
    display_name: str,
    path: str,
    service_url: str | None,
    *,
    subscription_required: bool = True,
    version: str | None = None,
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "displayName": display_name,
        "path": path,
        "protocols": ["https"],
        "apiRevision": "1",
        "isCurrent": True,
        "subscriptionRequired": subscription_required,
    }
    if service_url:
        properties["serviceUrl"] = service_url
    if version:
        properties["apiVersion"] = version
    return {"name": name, "properties": properties}


def _operation(name: str, display_name: str, method: str, template: str) -> dict[str, Any]:
    return {
        "name": name,
        "properties": {"displayName": display_name, "method": method, "urlTemplate": template},
    }


APIS: list[dict[str, Any]] = [
    _api(
        "azure-openai",
        "Azure OpenAI",
        "openai",
        "https://contoso-aoai.openai.azure.com/openai",
        version="2024-10-21",
    ),
    _api(
        "foundry-inference",
        "Foundry model inference",
        "models",
        "https://contoso-foundry.services.ai.azure.com/models",
    ),
    _api("orders-api", "Orders API", "orders", "https://orders.contoso.com/api"),
    _api("hr-directory", "HR directory", "hr", "https://hr.contoso.com/api"),
    _api(
        "status-page",
        "Service status",
        "status",
        "https://status.contoso.com",
        subscription_required=False,
    ),
    _api("shipping-rates", "Shipping rates", "shipping", "https://shipping.contoso.com/api"),
]

OPERATIONS: dict[str, list[dict[str, Any]]] = {
    "azure-openai": [
        _operation(
            "chat-completions",
            "Creates a chat completion",
            "POST",
            "/deployments/{deployment-id}/chat/completions",
        ),
        _operation(
            "embeddings", "Creates embeddings", "POST", "/deployments/{deployment-id}/embeddings"
        ),
        _operation("responses", "Creates a model response", "POST", "/responses"),
        _operation(
            "images",
            "Generates images",
            "POST",
            "/deployments/{deployment-id}/images/generations",
        ),
    ],
    "foundry-inference": [
        _operation("chat-completions", "Creates a chat completion", "POST", "/chat/completions"),
        _operation("embeddings", "Creates embeddings", "POST", "/embeddings"),
        _operation("model-info", "Returns model information", "GET", "/info"),
    ],
    "orders-api": [
        _operation("list-orders", "List orders for a customer", "GET", "/customers/{id}/orders"),
        _operation("get-order", "Get an order", "GET", "/orders/{orderId}"),
        _operation("create-return", "Start a return", "POST", "/orders/{orderId}/returns"),
        _operation("track-shipment", "Track a shipment", "GET", "/shipments/{shipmentId}"),
    ],
    "hr-directory": [
        _operation("get-employee", "Get an employee", "GET", "/employees/{id}"),
        _operation("search-employees", "Search the directory", "GET", "/employees"),
        _operation("list-org-units", "List organizational units", "GET", "/org-units"),
    ],
    "status-page": [_operation("status", "Current service status", "GET", "/")],
    "shipping-rates": [
        _operation("quote", "Quote a shipment", "POST", "/quotes"),
        _operation("list-carriers", "List carriers", "GET", "/carriers"),
    ],
}

API_POLICIES: dict[str, str] = {
    "azure-openai": AZURE_OPENAI_POLICY,
    "foundry-inference": FOUNDRY_POLICY,
    "orders-api": ORDERS_POLICY,
    "hr-directory": HR_POLICY,
}

MCP_SERVERS: list[dict[str, Any]] = [
    {
        "name": "orders-mcp",
        "properties": {
            "type": "mcp",
            "displayName": "Orders MCP",
            "description": "Order lookup and returns, exposed from the Orders API.",
            "path": "orders-mcp",
            "protocols": ["https"],
            "subscriptionRequired": True,
        },
    },
    {
        "name": "docs-search-mcp",
        "properties": {
            "type": "mcp",
            "displayName": "Docs search MCP",
            "path": "docs-mcp",
            "protocols": ["https"],
            "serviceUrl": "https://mcp.contoso.com/docs",
            "subscriptionRequired": True,
            "mcpProperties": {
                "transportType": "streamable",
                "endpoints": [{"name": "mcp", "uriTemplate": "/mcp"}],
            },
        },
    },
    {
        "name": "service-desk-mcp",
        "properties": {
            "type": "mcp",
            "displayName": "IT service desk MCP",
            "path": "service-desk-mcp",
            "protocols": ["https"],
            "serviceUrl": "https://servicedesk.contoso.com/mcp",
            "subscriptionRequired": True,
            "mcpProperties": {
                "transportType": "sse",
                "endpoints": [
                    {"name": "sse", "uriTemplate": "/sse"},
                    {"name": "message", "uriTemplate": "/messages"},
                ],
            },
        },
    },
]


def _gateway_tool(name: str, description: str, operation: str) -> dict[str, Any]:
    return {
        "name": name,
        "properties": {
            "displayName": name,
            "description": description,
            "operationId": f"{RESOURCE_ID}/apis/orders-api/operations/{operation}",
        },
    }


MCP_TOOLS: dict[str, list[dict[str, Any]]] = {
    "orders-mcp": [
        _gateway_tool("listOrders", "List recent orders for a customer", "list-orders"),
        _gateway_tool("getOrder", "Get the details of one order", "get-order"),
        _gateway_tool("startReturn", "Start a return for an order", "create-return"),
        _gateway_tool("trackShipment", "Track a shipment", "track-shipment"),
    ],
}

PRODUCTS: list[dict[str, Any]] = [
    {
        "name": "ai-starter",
        "properties": {
            "displayName": "AI Starter",
            "description": "Shared models for prototypes and internal tools.",
            "state": "published",
            "subscriptionRequired": True,
            "approvalRequired": False,
            "subscriptionsLimit": 1,
        },
    },
    {
        "name": "ai-premium",
        "properties": {
            "displayName": "AI Premium",
            "description": "Higher limits for production workloads.",
            "state": "published",
            "subscriptionRequired": True,
            "approvalRequired": True,
            "subscriptionsLimit": 5,
        },
    },
    {
        "name": "partner-apis",
        "properties": {
            "displayName": "Partner APIs",
            "description": "Order and shipment APIs for fulfilment partners.",
            "state": "notPublished",
            "subscriptionRequired": True,
            "approvalRequired": True,
        },
    },
]

PRODUCT_APIS: dict[str, list[str]] = {
    "ai-starter": ["azure-openai"],
    "ai-premium": ["azure-openai", "foundry-inference"],
    "partner-apis": ["orders-api", "orders-mcp"],
}

PRODUCT_POLICIES: dict[str, str] = {"ai-premium": PREMIUM_PRODUCT_POLICY}


def _subscription(
    name: str, display_name: str, scope: str, owner: str | None, created: str
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "displayName": display_name,
        "scope": f"{RESOURCE_ID}/{scope}",
        "state": "active",
        "createdDate": created,
    }
    if owner:
        properties["ownerId"] = f"{RESOURCE_ID}/users/{owner}"
    return {"name": name, "properties": properties}


SUBSCRIPTIONS: list[dict[str, Any]] = [
    _subscription(
        "support-copilot-prod",
        "Support Copilot (production)",
        "products/ai-premium",
        "adele-vance",
        "2026-03-02T09:15:00Z",
    ),
    _subscription(
        "claims-triage",
        "Claims triage",
        "products/ai-starter",
        "alex-wilber",
        "2026-04-18T14:02:00Z",
    ),
    _subscription(
        "fulfilment-partner",
        "Fulfilment partner",
        "products/partner-apis",
        "diego-siciliani",
        "2026-05-06T11:40:00Z",
    ),
    _subscription("hr-portal", "HR portal", "apis/hr-directory", None, "2026-01-27T08:05:00Z"),
    # Opens every API. It has no holder, because MOSAIC would read a holder's grants into it.
    _subscription(
        "nightly-monitoring", "Nightly monitoring", "apis", None, "2025-11-12T10:30:00Z"
    ),
]

_PEOPLE = [
    ("adele-vance", "Adele", "Vance", "11a0f3c2-4b6d-4e8f-9a1b-2c3d4e5f6a7b"),
    ("alex-wilber", "Alex", "Wilber", "22b1e4d3-5c7e-4f90-8b2c-3d4e5f6a7b8c"),
    ("diego-siciliani", "Diego", "Siciliani", "33c2f5e4-6d8f-4a01-9c3d-4e5f6a7b8c9d"),
    ("megan-bowen", "Megan", "Bowen", "44d3a6f5-7e90-4b12-8d4e-5f6a7b8c9d0e"),
]

USERS: list[dict[str, Any]] = [
    {
        "name": name,
        "properties": {
            "firstName": first,
            "lastName": last,
            "email": f"{first.lower()}.{last.lower()}@contoso.com",
            "state": "active",
            "identities": [{"provider": "Aad", "id": object_id}],
        },
    }
    for name, first, last, object_id in _PEOPLE
]

GROUPS: list[dict[str, Any]] = [
    {
        "name": "administrators",
        "properties": {"displayName": "Administrators", "type": "system", "builtIn": True},
    },
    {
        "name": "developers",
        "properties": {"displayName": "Developers", "type": "system", "builtIn": True},
    },
    {"name": "guests", "properties": {"displayName": "Guests", "type": "system", "builtIn": True}},
    {
        "name": "ai-platform",
        "properties": {
            "displayName": "AI platform team",
            "description": "Owns the shared model gateway.",
            "type": "custom",
            "builtIn": False,
        },
    },
]

GROUP_MEMBERS: dict[str, list[str]] = {
    "administrators": ["adele-vance"],
    "developers": ["alex-wilber", "diego-siciliani", "megan-bowen"],
    "ai-platform": ["adele-vance", "alex-wilber"],
}

BACKENDS: list[dict[str, Any]] = [
    {
        "name": "aoai-eastus2",
        "properties": {
            "title": "Azure OpenAI (East US 2)",
            "url": "https://contoso-aoai.openai.azure.com/openai",
            "protocol": "http",
        },
    },
    {
        "name": "foundry-eastus2",
        "properties": {
            "title": "Foundry models (East US 2)",
            "url": "https://contoso-foundry.services.ai.azure.com/models",
            "protocol": "http",
        },
    },
    {
        "name": "content-safety",
        "properties": {
            "title": "Content safety",
            "url": "https://contoso-safety.cognitiveservices.azure.com",
            "protocol": "http",
        },
    },
    {
        "name": "orders-backend",
        "properties": {
            "title": "Orders service",
            "url": "https://orders.contoso.com/api",
            "protocol": "http",
        },
    },
]

NAMED_VALUES: list[dict[str, Any]] = [
    {
        "name": "tenant-id",
        "properties": {"displayName": "tenant-id", "secret": False, "tags": ["entra"]},
    },
    {
        "name": "support-copilot-app-id",
        "properties": {"displayName": "support-copilot-app-id", "secret": False, "tags": ["entra"]},
    },
    {
        "name": "orders-api-key",
        "properties": {
            "displayName": "orders-api-key",
            "secret": True,
            "tags": ["orders"],
            "keyVault": {
                "secretIdentifier": "https://kv-contoso-ai.vault.azure.net/secrets/orders-api-key"
            },
        },
    },
]

FRAGMENTS: dict[str, tuple[str, str]] = {
    "ai-content-safety": ("Shared prompt shield and content categories", CONTENT_SAFETY_FRAGMENT),
}


class DemoApim(FakeApim):
    """The Contoso AI gateway: several AI and ordinary APIs, MCP servers, and consumers.

    Reads fall back to what MOSAIC itself wrote, so a sync after publishing observes the
    publication's API, product, backend, and subscriptions the way a real gateway would.
    """

    def __init__(
        self,
        resource_id: str = GATEWAY_RESOURCE_ID,
        public_ip: str = "203.0.113.24",
        azure_cloud: Literal["commercial", "government"] = "commercial",
    ) -> None:
        super().__init__(permissions=CONTRIBUTOR_PERMISSIONS, sku_name="StandardV2")
        self.resource_id = resource_id
        self.public_ip_addresses = [public_ip]
        self.azure_cloud = azure_cloud
        if azure_cloud == "government":
            self.sku_name = "Premium"

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/listSecrets"):
            # A placeholder shaped like a key, so the reveal flow renders. Captures blur it.
            return httpx.Response(
                200,
                json={
                    "primaryKey": "demo0primary0key0not0a0real0secret0",
                    "secondaryKey": "demo0secondary0key0not0a0real0secret",
                },
            )
        path = request.url.path
        if self.resource_id != RESOURCE_ID and path.casefold().startswith(
            self.resource_id.casefold()
        ):
            # The base fake serves one fixed resource ID; present this gateway under it.
            request = httpx.Request(
                request.method,
                request.url.copy_with(path=RESOURCE_ID + path[len(self.resource_id) :]),
                headers=request.headers,
                content=request.content,
            )
        response = self.handler(request)
        if self.azure_cloud == "government":
            for header in ("Azure-AsyncOperation", "Operation-Location", "Location"):
                location = response.headers.get(header)
                if location and location.startswith("https://management.azure.com/"):
                    response.headers[header] = location.replace(
                        "https://management.azure.com/", "https://management.usgovcloudapi.net/", 1
                    )
        return response

    def _service(self) -> dict[str, Any]:
        service = super()._service()
        name = self.resource_id.rsplit("/", 1)[-1]
        service["name"] = name
        suffix = "azure-api.us" if self.azure_cloud == "government" else "azure-api.net"
        service["properties"]["gatewayUrl"] = f"https://{name}.{suffix}"
        if self.azure_cloud == "government":
            service["location"] = "usgovvirginia"
        return service

    def _written_children(self, prefix: str) -> list[dict[str, Any]]:
        depth = prefix.count("/") + 1
        return [
            {"name": key.rsplit("/", 1)[-1], **value}
            for key, value in sorted(self.written.items())
            if key.startswith(f"{prefix}/") and key.count("/") == depth
        ]

    def _merged(self, prefix: str, static: list[dict[str, Any]]) -> httpx.Response:
        written = self._written_children(prefix)
        names = {item["name"] for item in written}
        return self._collection([item for item in static if item["name"] not in names] + written)

    def _route(
        self,
        suffix: str,
        page: str | None,
        api_filter: str | None,
    ) -> httpx.Response:
        if suffix == "policies/policy":
            if self.azure_cloud == "government" or self.resource_id == EDGE_GATEWAY_RESOURCE_ID:
                return self._policy(
                    "<policies><inbound><base /></inbound><backend><base /></backend>"
                    "<outbound><base /></outbound><on-error><base /></on-error></policies>"
                )
            return self._policy(GLOBAL_POLICY)
        if suffix == "apis":
            if api_filter and "mcp" in api_filter:
                written = [
                    item
                    for item in self._written_children("apis")
                    if item.get("properties", {}).get("type") == "mcp"
                ]
                names = {item["name"] for item in written}
                return self._collection(
                    [
                        item
                        for item in MCP_SERVERS
                        if self.azure_cloud != "government" and item["name"] not in names
                    ]
                    + written
                )
            return self._merged(
                "apis", [] if self.azure_cloud == "government" else [*APIS, *MCP_SERVERS]
            )
        parts = suffix.split("/")
        collections: dict[str, list[dict[str, Any]]] = {
            "products": PRODUCTS,
            "subscriptions": SUBSCRIPTIONS,
            "users": USERS,
            "groups": GROUPS,
            "backends": BACKENDS,
            "namedValues": NAMED_VALUES,
            "policyFragments": [
                {"name": name, "properties": {"description": description}}
                for name, (description, _) in FRAGMENTS.items()
            ],
        }
        if suffix in collections:
            return self._merged(
                suffix, [] if self.azure_cloud == "government" else collections[suffix]
            )
        if parts[0] == "apis" and len(parts) >= 2:
            return self._api_route(parts[1], parts[2:])
        if parts[0] == "products" and len(parts) >= 3:
            product = parts[1]
            if parts[2:] == ["apis"]:
                return self._collection(
                    [{"name": api, "properties": {}} for api in PRODUCT_APIS.get(product, [])]
                )
            if parts[2:] == ["policies", "policy"]:
                policy = PRODUCT_POLICIES.get(product)
                return self._policy(policy) if policy else self._missing(suffix)
        if parts[0] == "groups" and parts[2:] == ["users"]:
            return self._collection(
                [{"name": user, "properties": {}} for user in GROUP_MEMBERS.get(parts[1], [])]
            )
        if parts[0] == "policyFragments" and len(parts) == 2 and parts[1] in FRAGMENTS:
            return self._policy(FRAGMENTS[parts[1]][1])
        if parts[0] in {"apis", "products", "groups", "policyFragments", "users"}:
            return self._missing(suffix)
        return super()._route(suffix, page, api_filter)

    def _api_route(self, name: str, rest: list[str]) -> httpx.Response:
        definition = next((item for item in [*APIS, *MCP_SERVERS] if item["name"] == name), None)
        if not rest:
            return httpx.Response(200, json=definition) if definition else self._missing(name)
        if rest == ["operations"]:
            static = OPERATIONS.get(name, [])
            return self._merged(f"apis/{name}/operations", static)
        if rest == ["policies", "policy"]:
            policy = API_POLICIES.get(name)
            return self._policy(policy) if policy else self._missing(name)
        if rest == ["tools"]:
            return self._collection(MCP_TOOLS.get(name, []))
        if rest == ["products"]:
            return self._collection(
                [
                    {"name": product, "properties": {}}
                    for product, apis in PRODUCT_APIS.items()
                    if name in apis
                ]
            )
        return self._missing(name)

    @staticmethod
    def _missing(what: str) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": "ResourceNotFound", "message": what}})


def gateway_handler(apim: DemoApim, *others: DemoApim) -> Any:
    """Route each Contoso gateway to its fake, and refuse the partner gateway outright.

    Anything that names no gateway, such as an operation poll, goes to ``apim``, the only gateway
    MOSAIC writes to.
    """

    async def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.casefold()
        for other in others:
            if path.startswith(other.resource_id.casefold()):
                return await other.handle(request)
        if path.startswith(PARTNER_GATEWAY_RESOURCE_ID.casefold()):
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": "AuthorizationFailed",
                        "message": (
                            "The client does not have authorization to perform action "
                            "'Microsoft.ApiManagement/service/read' over this scope."
                        ),
                    }
                },
            )
        return await apim.handle(request)

    return handle


def _deployment(
    name: str,
    model: str,
    version: str,
    capabilities: dict[str, str],
    *,
    model_format: str = "OpenAI",
    publisher: str = "OpenAI",
    sku: str = "GlobalStandard",
    capacity: int = 100,
) -> dict[str, Any]:
    return {
        "name": name,
        "type": "Microsoft.CognitiveServices/accounts/deployments",
        "sku": {"name": sku, "capacity": capacity},
        "properties": {
            "model": {
                "format": model_format,
                "name": model,
                "version": version,
                "publisher": publisher,
            },
            "provisioningState": "Succeeded",
            "raiPolicyName": "Microsoft.DefaultV2",
            "capabilities": capabilities,
        },
    }


def _available(
    name: str,
    version: str,
    capabilities: dict[str, str],
    *,
    lifecycle: str = "GenerallyAvailable",
    model_format: str = "OpenAI",
    kind: str = "OpenAI",
) -> dict[str, Any]:
    return {
        "kind": kind,
        "skuName": "GlobalStandard",
        "model": {
            "name": name,
            "format": model_format,
            "version": version,
            "lifecycleStatus": lifecycle,
            "capabilities": capabilities,
            "skus": [
                {
                    "name": sku, "usageName": f"quota-{sku}",
                    "capacity": {"minimum": 1, "maximum": 2000, "step": 1, "default": 100},
                }
                for sku in ("GlobalStandard", "ProvisionedManaged", "GlobalBatch")
            ],
        },
    }


CHAT = {"chatCompletion": "true"}
EMBEDDINGS = {"embeddings": "true"}


def _claude(name: str, version: str, *, capacity: int) -> dict[str, Any]:
    """A Claude deployment on a Foundry resource, named after its model as Foundry suggests."""

    return _deployment(
        name,
        name,
        version,
        CHAT,
        model_format="Anthropic",
        publisher="Anthropic",
        capacity=capacity,
    )


AOAI_DEPLOYMENTS = [
    _deployment("gpt-4o", "gpt-4o", "2024-11-20", CHAT, capacity=450),
    _deployment("gpt-4o-mini", "gpt-4o-mini", "2024-07-18", CHAT, capacity=900),
    _deployment("o3-mini", "o3-mini", "2025-01-31", CHAT, capacity=150),
    _deployment(
        "text-embedding-3-large",
        "text-embedding-3-large",
        "1",
        EMBEDDINGS,
        sku="Standard",
        capacity=120,
    ),
    _deployment(
        "gpt-4o-realtime",
        "gpt-4o-realtime-preview",
        "2024-12-17",
        {"realtime": "true"},
        capacity=6,
    ),
]

AOAI_MODELS = [
    _available("gpt-4.1", "2025-04-14", CHAT),
    _available("gpt-4o", "2024-11-20", CHAT),
    _available("gpt-4o-mini", "2024-07-18", CHAT),
    _available("o3-mini", "2025-01-31", CHAT),
    _available("o4-mini", "2025-04-16", CHAT),
    _available("text-embedding-3-large", "1", EMBEDDINGS),
    _available("text-embedding-3-small", "1", EMBEDDINGS),
    _available("gpt-35-turbo", "0125", CHAT, lifecycle="Deprecated"),
]

FOUNDRY_DEPLOYMENTS = [
    _deployment(
        "Phi-4", "Phi-4", "7", CHAT, model_format="Microsoft", publisher="Microsoft", capacity=1
    ),
    _deployment(
        "DeepSeek-R1",
        "DeepSeek-R1",
        "1",
        CHAT,
        model_format="DeepSeek",
        publisher="DeepSeek",
        capacity=1,
    ),
    _deployment(
        "Mistral-Large-2411",
        "Mistral-Large-2411",
        "2",
        CHAT,
        model_format="Mistral AI",
        publisher="Mistral AI",
        capacity=1,
    ),
    _deployment(
        "Cohere-embed-v3-multilingual",
        "Cohere-embed-v3-multilingual",
        "1",
        EMBEDDINGS,
        model_format="Cohere",
        publisher="Cohere",
        capacity=1,
    ),
    _claude("claude-opus-4-5", "20251101", capacity=250),
    _claude("claude-sonnet-4-5", "20250929", capacity=500),
    _claude("claude-haiku-4-5", "20251001", capacity=400),
]

# Contoso's other Foundry resources serve Claude only. Opus is on all three and Sonnet on two.
# Haiku is on two as well, but no pool serves it yet, so the Pools page suggests one.
FOUNDRY_NORTH_CENTRAL_DEPLOYMENTS = [
    _claude("claude-opus-4-5", "20251101", capacity=150),
    _claude("claude-sonnet-4-5", "20250929", capacity=300),
    _claude("claude-haiku-4-5", "20251001", capacity=200),
]
FOUNDRY_WEST_DEPLOYMENTS = [_claude("claude-opus-4-5", "20251101", capacity=150)]

FOUNDRY_MODELS = [
    _available("Phi-4", "7", CHAT, model_format="Microsoft", kind="AIServices"),
    _available("DeepSeek-R1", "1", CHAT, model_format="DeepSeek", kind="AIServices"),
    _available("Mistral-Large-2411", "2", CHAT, model_format="Mistral AI", kind="AIServices"),
    _available("Llama-3.3-70B-Instruct", "5", CHAT, model_format="Meta", kind="AIServices"),
    _available(
        "Cohere-embed-v3-multilingual", "1", EMBEDDINGS, model_format="Cohere", kind="AIServices"
    ),
    _available("claude-opus-4-5", "20251101", CHAT, model_format="Anthropic", kind="AIServices"),
    _available("claude-sonnet-4-5", "20250929", CHAT, model_format="Anthropic", kind="AIServices"),
    _available("claude-haiku-4-5", "20251001", CHAT, model_format="Anthropic", kind="AIServices"),
]

# Every Azure AI account in Contoso's AI subscription, as a subscription scan lists them.
SUBSCRIPTION_ACCOUNTS: list[tuple[str, str, str, str]] = [
    (AI_RESOURCE_ID, "OpenAI", "eastus2", "https://contoso-aoai.openai.azure.com/"),
    (
        FOUNDRY_RESOURCE_ID,
        "AIServices",
        "eastus2",
        "https://contoso-foundry.cognitiveservices.azure.com/",
    ),
    (
        FOUNDRY_NORTH_CENTRAL_RESOURCE_ID,
        "AIServices",
        "northcentralus",
        "https://contoso-foundry-ncus.cognitiveservices.azure.com/",
    ),
    (
        FOUNDRY_WEST_RESOURCE_ID,
        "AIServices",
        "westus3",
        "https://contoso-foundry-west.cognitiveservices.azure.com/",
    ),
]


class DemoCognitiveAccount(FakeDeploymentServices):
    """One fictional Azure AI account, served under its own resource ID."""

    def __init__(
        self,
        *,
        resource_id: str,
        kind: str,
        endpoint: str,
        deployments: list[dict[str, Any]],
        models: list[dict[str, Any]],
        runtime_role_id: str,
        location: str = "eastus2",
        account_status: int = 200,
    ) -> None:
        super().__init__()
        self.kind = kind
        self.resource_id = resource_id
        self.account_name = resource_id.rsplit("/", 1)[-1]
        self.endpoint = endpoint
        self.location = location
        self.account_status = account_status
        self.deployments = deployments
        self.models = models
        for usage in self.usages:
            usage["limit"] = 2000
        self.capacities = [
            {
                "location": location, "properties": {
                    "model": {key: value for key, value in model["model"].items()
                              if key in {"format", "name", "version"}},
                    "skuName": "ProvisionedManaged", "availableCapacity": 2000,
                },
            }
            for model in models
        ]
        # The gateway's managed identity can call the account, so runtime access reads "ready".
        self.role_assignments = [role_assignment(runtime_role_id, resource_id, APIM_PRINCIPAL_ID)]
        self.accounts_by_subscription = {
            AI_SUBSCRIPTION_ID: [
                {
                    "id": account_id,
                    "name": account_id.rsplit("/", 1)[-1],
                    "kind": account_kind,
                    "location": account_location,
                    "properties": {"endpoint": account_endpoint},
                }
                for account_id, account_kind, account_location, account_endpoint in (
                    SUBSCRIPTION_ACCOUNTS
                )
            ]
        }

    def owns(self, path: str) -> bool:
        """Whether a request path is this account or beneath it, and not a longer-named sibling."""

        path = path.casefold()
        resource_id = self.resource_id.casefold()
        return path == resource_id or path.startswith(f"{resource_id}/")

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.owns(path):
            # The base fake serves one fixed resource ID; present every account under it.
            request = httpx.Request(
                request.method,
                request.url.copy_with(path=AI_RESOURCE_ID + path[len(self.resource_id) :]),
                headers=request.headers,
                content=request.content,
            )
        return super().handler(request)

    def _account(self) -> dict[str, Any]:
        account = super()._account()
        account["id"] = self.resource_id
        account["name"] = self.account_name
        account["location"] = self.location
        account["properties"]["endpoint"] = self.endpoint
        return account


def build_cognitive_accounts() -> list[DemoCognitiveAccount]:
    return [
        DemoCognitiveAccount(
            resource_id=GOV_AI_RESOURCE_ID,
            kind="OpenAI",
            endpoint="https://contoso-gov-aoai.openai.azure.us/",
            deployments=[
                {**item, "sku": {**item["sku"], "name": "Standard"}}
                for item in AOAI_DEPLOYMENTS
                if item["name"] == "gpt-4o-mini"
            ],
            models=AOAI_MODELS,
            runtime_role_id=AZURE_OPENAI_USER_ROLE_ID,
            location="usgovvirginia",
        ),
        DemoCognitiveAccount(
            resource_id=FOUNDRY_RESOURCE_ID,
            kind="AIServices",
            endpoint="https://contoso-foundry.cognitiveservices.azure.com/",
            deployments=FOUNDRY_DEPLOYMENTS,
            models=FOUNDRY_MODELS,
            runtime_role_id=COGNITIVE_SERVICES_USER_ROLE_ID,
        ),
        DemoCognitiveAccount(
            resource_id=FOUNDRY_NORTH_CENTRAL_RESOURCE_ID,
            kind="AIServices",
            endpoint="https://contoso-foundry-ncus.cognitiveservices.azure.com/",
            deployments=FOUNDRY_NORTH_CENTRAL_DEPLOYMENTS,
            models=FOUNDRY_MODELS,
            runtime_role_id=COGNITIVE_SERVICES_USER_ROLE_ID,
            location="northcentralus",
        ),
        DemoCognitiveAccount(
            resource_id=FOUNDRY_WEST_RESOURCE_ID,
            kind="AIServices",
            endpoint="https://contoso-foundry-west.cognitiveservices.azure.com/",
            deployments=FOUNDRY_WEST_DEPLOYMENTS,
            models=FOUNDRY_MODELS,
            runtime_role_id=COGNITIVE_SERVICES_USER_ROLE_ID,
            location="westus3",
        ),
        DemoCognitiveAccount(
            resource_id=UNCONFIRMED_AI_RESOURCE_ID,
            kind="OpenAI",
            endpoint="https://contoso-evidence-lab.openai.azure.com/",
            deployments=[],
            models=[],
            runtime_role_id=AZURE_OPENAI_USER_ROLE_ID,
            account_status=403,
        ),
        # Last: requests no account owns, such as a subscription scan, fall back to it.
        DemoCognitiveAccount(
            resource_id=AI_RESOURCE_ID,
            kind="OpenAI",
            endpoint="https://contoso-aoai.openai.azure.com/",
            deployments=AOAI_DEPLOYMENTS,
            models=AOAI_MODELS,
            runtime_role_id=AZURE_OPENAI_USER_ROLE_ID,
        ),
    ]


def cognitive_handler(accounts: list[DemoCognitiveAccount]) -> Any:
    fallback = accounts[-1]

    def handle(request: httpx.Request) -> httpx.Response:
        for account in accounts:
            if account.owns(request.url.path):
                return account.handler(request)
        return fallback.handler(request)

    return handle


# The vault the demo keeps its partner's Foundry key in. The Contoso gateways' identity holds Key
# Vault Secrets User on it, so the console shows them able to read the key.
KEY_VAULT_ID = VAULT_ID


def build_key_vault() -> FakeKeyVaultArm:
    vault = FakeKeyVaultArm()
    vault.assignments.append(
        vault_role_assignment(KEY_VAULT_SECRETS_USER_ROLE_ID, VAULT_ID, APIM_PRINCIPAL_ID)
    )
    return vault


class DemoAws:
    """AWS as the demo sees it: one role that lets MOSAIC in, and a check that takes any key.

    No request leaves the process, and the session it gives out signs in nowhere. The first read of
    a region's models is the earlier list. Later ones have a new model and an end date, both on
    plainly invented models.
    """

    def __init__(self) -> None:
        self._read: set[str] = set()

    async def read_catalog(
        self,
        region: str,
        credentials: AwsSessionCredentials,
        allow: Callable[[], Awaitable[None]],
    ) -> AwsModelList:
        del credentials
        await allow()
        first = region not in self._read
        self._read.add(region)

        def listed(model_id: str, name: str, ends_on: date | None = None) -> AwsModel:
            return AwsModel(
                model_id, name, "LEGACY" if ends_on else "ACTIVE", ends_on,
                (f"global.{model_id}", f"us.{model_id}"),
            )

        models = [
            listed("anthropic.claude-sonnet-5", "Claude Sonnet 5"),
            listed(
                "anthropic.claude-example-3", "Claude Example 3",
                None if first else date(2027, 2, 14),
            ),
        ]
        if not first:
            models.append(listed("anthropic.claude-example-4", "Claude Example 4"))
        return AwsModelList(models)

    async def identity(self) -> MosaicIdentity:
        return MosaicIdentity(
            "https://sts.windows.net/5f2d7c1e-8a3b-4c9d-b0e1-f2a3b4c5d6e7/",
            "api://3c9d1f0e-7b2a-4e6d-8f51-a2b3c4d5e6f7", "6e3f8d2a-9b4c-4d0e-a1f2-a3b4c5d6e7f8",
        )

    async def session(
        self,
        role: AwsRole,
        *,
        region: str,
        name: str,
        allow: Callable[[], Awaitable[None]] | None = None,
    ) -> AwsRoleSession:
        del region, name
        if allow is not None:
            await allow()
        return AwsRoleSession(
            AwsSessionCredentials(
                "DEMOACCESSKEYNOTREAL", "demo-secret-not-real", "demo-session-not-real",
                assumed_role_arn=role.arn,
            ),
            datetime.now(UTC) + timedelta(hours=12),
        )

    async def check(self, origin: str, key: str, *, model: str, now: datetime) -> KeyCheckEvidence:
        del origin, key, model
        return KeyCheckEvidence(
            answer=KeyCheckAnswer.ACCEPTED, checked_at=now, status_code=200
        )


def build_key_store() -> FakeKeyStore:
    """The same vault's secrets, where MOSAIC keeps the partner's Foundry key it was given."""

    return FakeKeyStore()


@dataclass
class DemoMcpServer(FakeMcpServer):
    """An MCP server that introduces itself by its own name rather than the fixture's."""

    server_name: str = "contoso-mcp"
    server_title: str = "Contoso MCP"
    server_version: str = "1.0.0"

    def handler(self, request: httpx.Request) -> httpx.Response:
        response = super().handler(request)
        if not response.headers.get("content-type", "").startswith("application/json"):
            return response
        payload = json.loads(response.content)
        result = payload.get("result")
        if not isinstance(result, dict) or "serverInfo" not in result:
            return response
        result["serverInfo"] = {
            "name": self.server_name,
            "title": self.server_title,
            "version": self.server_version,
        }
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.casefold() != "content-length"
        }
        return httpx.Response(
            response.status_code, headers=headers, content=json.dumps(payload).encode("utf-8")
        )


def _tool(
    name: str,
    title: str,
    description: str,
    *,
    read_only: bool | None = None,
    destructive: bool | None = None,
) -> dict[str, Any]:
    tool: dict[str, Any] = {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
    }
    annotations: dict[str, Any] = {}
    if read_only is not None:
        annotations["readOnlyHint"] = read_only
        annotations["openWorldHint"] = False
    if destructive is not None:
        annotations["destructiveHint"] = destructive
    if annotations:
        tool["annotations"] = annotations
    return tool


def build_mcp_servers() -> dict[str, DemoMcpServer]:
    """MCP servers keyed by host, each with its own tools and identity."""

    return {
        "government-mcp.contoso.com": DemoMcpServer(
            server_name="contoso-government-docs",
            server_title="Government Docs Search",
            tool_pages=[
                [
                    _tool(
                        "search_documents",
                        "Search documents",
                        "Search the fictional Government demonstration library.",
                        read_only=True,
                    ),
                ]
            ],
        ),
        "mcp.contoso.com": DemoMcpServer(
            server_name="contoso-docs",
            server_title="Contoso Docs Search",
            server_version="2.4.0",
            instructions="Search product and policy documentation before answering.",
            tool_pages=[
                [
                    _tool(
                        "search_docs",
                        "Search documentation",
                        "Full-text and semantic search across product and policy docs.",
                        read_only=True,
                    ),
                    _tool(
                        "get_document",
                        "Get a document",
                        "Fetch one document by ID.",
                        read_only=True,
                    ),
                    _tool(
                        "list_collections",
                        "List collections",
                        "List searchable collections.",
                        read_only=True,
                    ),
                ]
            ],
        ),
        "servicedesk.contoso.com": DemoMcpServer(
            server_name="contoso-servicedesk",
            server_title="IT Service Desk",
            server_version="1.7.2",
            instructions=None,
            tool_pages=[
                [
                    _tool(
                        "create_ticket",
                        "Create a ticket",
                        "Open an IT support ticket.",
                        read_only=False,
                        destructive=False,
                    ),
                    _tool(
                        "get_ticket_status",
                        "Get ticket status",
                        "Look up a ticket's status.",
                        read_only=True,
                    ),
                    _tool(
                        "search_knowledge_base",
                        "Search knowledge base",
                        "Search IT knowledge base articles.",
                        read_only=True,
                    ),
                    _tool(
                        "reset_mfa",
                        "Reset MFA",
                        "Reset a user's multifactor registration.",
                    ),
                ]
            ],
        ),
        "crm.contoso.com": DemoMcpServer(
            server_name="contoso-crm",
            server_title="Sales CRM",
            server_version="0.9.1",
            instructions=None,
            tool_pages=[
                [
                    _tool(
                        "find_account",
                        "Find an account",
                        "Find a customer account by name.",
                        read_only=True,
                    ),
                    _tool(
                        "list_opportunities",
                        "List opportunities",
                        "List open opportunities for an account.",
                        read_only=True,
                    ),
                    _tool(
                        "update_opportunity",
                        "Update an opportunity",
                        "Change an opportunity's stage or amount.",
                        read_only=False,
                        destructive=True,
                    ),
                ]
            ],
        ),
    }


def mcp_handler(servers: dict[str, DemoMcpServer]) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        server = servers.get(request.url.host)
        if server is None:
            return httpx.Response(404)
        return server.handler(request)

    return handle


# -- Gateway logs ----------------------------------------------------------------------------------

Rhythm = Literal["office", "always", "nightly"]

# The relative share of a stream's calls in each UTC hour, midnight to noon and then noon to
# midnight. Contoso's people work US hours, about 13:00 to 23:00 UTC; its services run around the
# clock with a daytime swell; its batch jobs run overnight.
RHYTHMS: dict[Rhythm, tuple[float, ...]] = {
    "office": (
        *(0.3, 0.2, 0.1, 0.05, 0.05, 0.05, 0.05, 0.1, 0.2, 0.3, 0.5, 0.8),
        *(1.4, 2.6, 3.6, 4.0, 3.8, 3.2, 3.5, 3.7, 3.2, 2.3, 1.3, 0.6),
    ),
    "always": (
        *(0.6, 0.5, 0.45, 0.4, 0.4, 0.45, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
        *(1.2, 1.4, 1.5, 1.6, 1.6, 1.5, 1.5, 1.4, 1.3, 1.1, 0.9, 0.7),
    ),
    "nightly": (0.0, 0.2, 1.0, 1.4, 1.4, 1.0, 0.3, *[0.0] * 17),
}
_CUMULATIVE = {rhythm: list(accumulate(weights)) for rhythm, weights in RHYTHMS.items()}
_HOURS = range(24)

# Adoption grew over the quarter: GROWTH_DAYS ago, each workload made this share fewer calls.
GROWTH = 0.45
GROWTH_DAYS = 90

# Refusals the gateway makes before MOSAIC's policy can trace a caller, with the policy that failed.
UNTRACED_REFUSALS = {"unauthenticated": "", "token-invalid": "validate-azure-ad-token"}
# MOSAIC's policy refuses a missing or malformed credential with 401, and everything else with 403.
UNAUTHORIZED_DENIALS = frozenset(
    ("no-credential", "keys-off", "tokens-off", "key-malformed", "token-malformed")
)

# Where both Contoso gateways send their resource logs. Captures blur it as a resource ID.
LOG_WORKSPACE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-contoso-ai"
    "/providers/Microsoft.OperationalInsights/workspaces/log-contoso-ai"
)


def send_logs_to_workspace(apim: DemoApim, workspace_id: str = LOG_WORKSPACE_ID) -> None:
    """Give a gateway the diagnostic setting that sends its resource logs to the workspace."""

    apim.seed(
        "providers/Microsoft.Insights/diagnosticSettings",
        {
            "value": [
                {
                    "name": "contoso-ai-logs",
                    "properties": {
                        "workspaceId": workspace_id,
                        "logAnalyticsDestinationType": "Dedicated",
                        "logs": [{"categoryGroup": "allLogs", "enabled": True}],
                        "metrics": [{"category": "AllMetrics", "enabled": True}],
                    },
                }
            ]
        },
    )


def log_every_call(apim: DemoApim) -> None:
    """Give a gateway the Azure Monitor logging Contoso set up for All APIs in the portal.

    It predates MOSAIC, which is why the gateway logs calls to the APIs MOSAIC adopted but didn't
    publish: an API without a diagnostic of its own logs as the All APIs setting says.
    """

    apim.seed(f"loggers/{AZURE_MONITOR}", azure_monitor_logger_payload())
    apim.seed(
        f"diagnostics/{AZURE_MONITOR}",
        api_diagnostic_payload(f"{apim.resource_id}/loggers/{AZURE_MONITOR}", llm=True),
    )


def report_to_insights(apim: DemoApim, resource_id: str) -> None:
    """Connect a gateway to Application Insights, as someone does for All APIs in the portal."""

    logger = resource_id.rsplit("/", 1)[-1]
    apim.seed(
        f"loggers/{logger}",
        {"properties": {"loggerType": "applicationInsights", "resourceId": resource_id}},
    )
    apim.seed(
        f"diagnostics/{APPLICATION_INSIGHTS}",
        {
            "properties": {
                "loggerId": f"{apim.resource_id}/loggers/{logger}",
                "verbosity": "information",
                "metrics": True,
                "sampling": {"samplingType": "fixed", "percentage": 100},
            }
        },
    )


@dataclass(frozen=True)
class PoolMemberTraffic:
    """A pool member a stream's calls can land on, and how the pool's attempt trace names it.

    The gateway logs ``backend`` as the one that served a call. The attempt trace names
    ``traced_backend``, the model's backend pool for a member reached with the managed identity,
    with the ``host`` and ``path`` the attempt was sent to. ``throttle_rate`` is how often the
    member answers 429 to a call the pool then sends to another member.
    """

    backend: str
    weight: int = 1
    traced_backend: str = ""
    host: str = ""
    path: str = ""
    throttle_rate: float = 0.0


@dataclass(frozen=True)
class TrafficStream:
    """A steady flow of calls from one caller to one API, as the gateway would log them.

    ``per_day`` is a weekday's calls at today's volume. Adoption grew over the quarter, so earlier
    days carry fewer, and a weekend day carries ``weekend`` of a weekday. Calls over the stream's
    per-minute limits are throttled as the gateway throttles them.
    """

    name: str
    resource_id: str
    api: str
    per_day: float
    rhythm: Rhythm = "office"
    weekend: float = 0.1
    # MOSAIC's attribution trace: the grant, and the caller and client app a token named.
    grant: str = ""
    member: str = ""
    client_app: str = ""
    # The tags the trace records, from the day the tags were applied.
    tags: str = ""
    tagged_from: date | None = None
    # The API Management subscription whose key the calls carry.
    subscription: str = ""
    deployment: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 900
    tokens_per_minute: int | None = None
    calls_per_minute: int | None = None
    # Agents and services send several requests within the same minute.
    burst: int = 1
    since: date | None = None
    until: date | None = None
    # A refusal: MOSAIC's policy reason, or one of UNTRACED_REFUSALS.
    denial: str = ""
    error_rate: float = 0.004
    backend_throttle_rate: float = 0.0
    # A pool's members. Each call that reaches a backend lands on one of them, as the pool's load
    # balancer spreads calls by weight.
    members: tuple[PoolMemberTraffic, ...] = ()
    # The pool model the calls ask for. The pool's policy traces it with every attempt.
    pool_model: str = ""
    # An MCP stream whose server calls models as an application (ADR 0025): ``model_caller`` is
    # the application's object ID, which the MCP call's trace names beside its own reference, and
    # ``model_calls`` the shapes of the model calls the server makes while serving a tool call,
    # passing the reference on, each weighted by how often a tool picks it. A shape with
    # ``members`` calls a pool model. ``model_call_share`` is how many tool calls use a model.
    model_caller: str = ""
    model_calls: tuple[tuple["TrafficStream", int], ...] = ()
    model_call_share: float = 1.0


def _call_times(rng: random.Random, day: date, count: int, stream: TrafficStream) -> list[datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    cumulative = _CUMULATIVE[stream.rhythm]
    times: list[datetime] = []
    while len(times) < count:
        hour = rng.choices(_HOURS, cum_weights=cumulative)[0]
        minute = start + timedelta(hours=hour, minutes=rng.randrange(60))
        size = 1
        if stream.burst > 1:
            size = rng.randint(max(1, stream.burst * 2 // 3), stream.burst + stream.burst // 3)
        size = min(size, count - len(times), 60)
        for second in sorted(rng.sample(range(60), size)):
            times.append(minute + timedelta(seconds=second, milliseconds=rng.randrange(1000)))
    return sorted(times)


def _tokens(rng: random.Random, mean: int) -> int:
    return max(1, round(rng.gauss(mean, mean * 0.35))) if mean else 0


def _attempts(
    rng: random.Random, stream: TrafficStream, served: PoolMemberTraffic, status: int
) -> list[PoolAttempt]:
    """The attempts a pool's policy traced for one call, ending on the member that served it.

    A member that throttles answers some calls 429 first, and the pool sends them on.
    """

    def attempt(member: PoolMemberTraffic, code: int) -> PoolAttempt:
        return PoolAttempt(
            model=stream.pool_model,
            backend=member.traced_backend or member.backend,
            status=code,
            host=member.host,
            path=member.path,
        )

    attempts = [
        attempt(member, 429)
        for member in stream.members
        if member is not served and member.throttle_rate and rng.random() < member.throttle_rate
    ]
    attempts.append(attempt(served, status))
    return attempts


def stream_calls(stream: TrafficStream, day: date, today: date) -> list[GatewayCall]:
    """One day of a stream's calls: the same calls every time for the same stream and day."""

    if (stream.since and day < stream.since) or (stream.until and day > stream.until):
        return []
    rng = random.Random(f"{stream.name}|{day.isoformat()}")
    # Attempts draw from a generator of their own, so tracing them leaves the calls the same.
    attempt_rng = random.Random(f"{stream.name}|{day.isoformat()}|attempts")
    # Model calls an MCP server makes draw on their own generator, so every stream's own calls
    # stay the same whether or not its server calls models.
    tools = random.Random(f"{stream.name}|{day.isoformat()}|tools")
    age = min(max((today - day).days, 0), GROWTH_DAYS)
    volume = stream.per_day * (1 - GROWTH * age / GROWTH_DAYS)
    if day.weekday() >= 5:
        volume *= stream.weekend
    count = int(volume * rng.uniform(0.85, 1.15) + rng.random())
    minute_tokens: dict[datetime, int] = defaultdict(int)
    minute_calls: dict[datetime, int] = defaultdict(int)
    calls: list[GatewayCall] = []
    for time in _call_times(rng, day, count, stream):
        quick = rng.randint(3, 25)
        if stream.denial in UNTRACED_REFUSALS:
            calls.append(
                GatewayCall(
                    time=time,
                    api=stream.api,
                    response_code=401,
                    backend_code=0,
                    total_time_ms=quick,
                    backend_time_ms=0,
                    traced=False,
                    last_error_source=UNTRACED_REFUSALS[stream.denial],
                )
            )
            continue
        if stream.denial:
            calls.append(
                GatewayCall(
                    time=time,
                    api=stream.api,
                    response_code=401 if stream.denial in UNAUTHORIZED_DENIALS else 403,
                    backend_code=0,
                    total_time_ms=quick,
                    backend_time_ms=0,
                    traced=False,
                    denial_reason=stream.denial,
                    denied_caller=stream.member,
                    client_app=stream.client_app,
                )
            )
            continue
        metered = stream.deployment is not None
        prompt = _tokens(rng, stream.prompt_tokens) if metered else 0
        completion = _tokens(rng, stream.completion_tokens) if metered else 0
        minute = time.replace(second=0, microsecond=0)
        code, backend, source = 200, 200, ""
        if stream.tokens_per_minute and (
            minute_tokens[minute] + prompt + completion > stream.tokens_per_minute
        ):
            code, backend, source = 429, 0, "llm-token-limit"
        elif stream.calls_per_minute and minute_calls[minute] >= stream.calls_per_minute:
            code, backend, source = 429, 0, "rate-limit-by-key"
        else:
            roll = rng.random()
            if roll < stream.backend_throttle_rate:
                code, backend, source = 429, 429, "forward-request"
            elif roll < stream.backend_throttle_rate + stream.error_rate * 0.7:
                code, backend, source = 400, 400, "forward-request"
            elif roll < stream.backend_throttle_rate + stream.error_rate:
                code = rng.choice((500, 502, 503))
                backend, source = code, "forward-request"
        admitted = code == 200
        if admitted:
            minute_tokens[minute] += prompt + completion
            minute_calls[minute] += 1
        total = max(40, round(stream.latency_ms * rng.lognormvariate(0, 0.45)))
        if backend == 0:
            total = quick
        backend_id = ""
        attempts: list[PoolAttempt] = []
        # Only a pool's calls draw a member, so every other stream's calls stay the same.
        if stream.members and backend:
            weights = [member.weight for member in stream.members]
            served = rng.choices(stream.members, weights=weights)[0]
            backend_id = served.backend
            if stream.pool_model:
                attempts = _attempts(attempt_rng, stream, served, backend)
        call = GatewayCall(
            time=time,
            api=stream.api,
            response_code=code,
            backend_code=backend,
            total_time_ms=total,
            backend_time_ms=max(0, total - rng.randint(6, 30)) if backend else 0,
            subscription=stream.subscription,
            grant=stream.grant,
            member=stream.member,
            client_app=stream.client_app,
            tags=(
                stream.tags
                if stream.tagged_from is None or time.date() >= stream.tagged_from
                else ""
            ),
            traced=bool(stream.grant),
            last_error_source=source,
            prompt_tokens=prompt if metered and admitted else None,
            completion_tokens=completion if metered and admitted else None,
            deployment=stream.deployment if metered and admitted else None,
            model=stream.model if metered and admitted else None,
            backend_id=backend_id,
            attempts=attempts,
        )
        if admitted and stream.model_calls and stream.model_caller:
            calls.extend(_served_model_calls(stream, call, tools))
        else:
            calls.append(call)
    return calls


def _served_model_calls(
    stream: TrafficStream, mcp_call: GatewayCall, rng: random.Random
) -> list[GatewayCall]:
    """An MCP call that names its model caller, and the model calls its server made serving it.

    The gateway gives every call to such a server its own reference. A tool that uses a model
    passes it on, as the server's application, so the model calls run while the MCP call does.
    Now and then one passes on a reference no MCP call has, or calls after its MCP call ended, so
    the rollup has a reference it can't use to count. A pool model's calls land on the members
    the pool picks, as its other calls do. These draw on their own ``rng``, so the MCP calls
    themselves stay as they were.
    """

    reference = str(uuid.UUID(int=rng.getrandbits(128), version=4))
    mcp = replace(mcp_call, reference=reference, model_caller=stream.model_caller)
    # A tool only calls a model once the server's application holds a grant on it.
    day = mcp.time.date()
    shapes = [
        (shape, weight)
        for shape, weight in stream.model_calls
        if not (shape.since and day < shape.since) and not (shape.until and day > shape.until)
    ]
    if not shapes or rng.random() >= stream.model_call_share:
        return [mcp]
    shape = rng.choices([shape for shape, _ in shapes], weights=[weight for _, weight in shapes])[0]
    served: list[GatewayCall] = []
    offset = rng.randint(80, 400)
    for _ in range(rng.choice((1, 1, 1, 2))):
        latency = max(300, round(shape.latency_ms * rng.lognormvariate(0, 0.35)))
        passed = reference
        start = mcp.time + timedelta(milliseconds=offset)
        roll = rng.random()
        if roll < 0.015:
            passed = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        elif roll < 0.025:
            start = mcp.time + timedelta(minutes=8)
        backend_id = ""
        attempts: list[PoolAttempt] = []
        if shape.members:
            weights = [member.weight for member in shape.members]
            member = rng.choices(shape.members, weights=weights)[0]
            backend_id = member.backend
            if shape.pool_model:
                attempts = _attempts(rng, shape, member, 200)
        served.append(
            GatewayCall(
                time=start,
                api=shape.api,
                total_time_ms=latency,
                backend_time_ms=max(0, latency - rng.randint(6, 30)),
                grant=shape.grant,
                client_app=shape.client_app,
                reference=passed,
                prompt_tokens=_tokens(rng, shape.prompt_tokens),
                completion_tokens=_tokens(rng, shape.completion_tokens),
                deployment=shape.deployment,
                model=shape.model,
                backend_id=backend_id,
                attempts=attempts,
            )
        )
        offset += latency + rng.randint(40, 200)
    # The tool call lasts as long as the model calls it waited for.
    return [replace(mcp, total_time_ms=mcp.total_time_ms + offset), *served]


@dataclass
class DemoLogs(FakeLogs):
    """Log Analytics for the demo gateways, generated a day at a time from traffic streams.

    A rollup cycle reads a handful of days, so only those stay cached; a quarter of calls never
    sits in memory at once.
    """

    streams: list[TrafficStream] = field(default_factory=list)
    # How long a call takes to reach the workspace: the newest calls can't be read yet.
    ingestion_lag: timedelta = timedelta(minutes=3)
    # What each Application Insights resource holds from self-hosted gateways.
    insights: dict[str, FakeRuntimeLogs] = field(default_factory=dict)
    _days: OrderedDict[tuple[str, date], list[GatewayCall]] = field(
        default_factory=OrderedDict, init=False, repr=False
    )

    async def query(
        self, resource_id: str, query: str, *, start: datetime, end: datetime
    ) -> list[Row]:
        reported = self.insights.get(resource_id.casefold())
        if reported is not None:
            return await reported.query(resource_id, query, start=start, end=end)
        now = self.clock()
        visible = now - self.ingestion_lag
        day = start.astimezone(UTC).date()
        last = (min(end, now) - timedelta(microseconds=1)).astimezone(UTC).date()
        calls: list[GatewayCall] = []
        while day <= last:
            calls.extend(
                call for call in self._day(resource_id, day, now.date()) if call.time <= visible
            )
            day += timedelta(days=1)
        # The base class answers from ``calls`` without awaiting, so no other query sees these.
        self.calls = calls
        return await super().query(resource_id, query, start=start, end=end)

    def _day(self, resource_id: str, day: date, today: date) -> list[GatewayCall]:
        key = (resource_id.casefold(), day)
        cached = self._days.get(key)
        if cached is not None:
            self._days.move_to_end(key)
            return cached
        calls = sorted(
            (
                call
                for stream in self.streams
                if stream.resource_id.casefold() == key[0]
                for call in stream_calls(stream, day, today)
            ),
            key=lambda call: call.time,
        )
        self._days[key] = calls
        while len(self._days) > 8:
            self._days.popitem(last=False)
        return calls
