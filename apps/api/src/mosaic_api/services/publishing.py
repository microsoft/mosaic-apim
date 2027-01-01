"""Publishing model deployments into API Management.

This is the only module in MOSAIC that writes to API Management, and ADR 0010 records why the
read-only boundary ADR 0001 set was opened rather than worked around. Two things bound the damage
that capability can do, and both are enforced here:

* A gateway is written to only when an administrator moved it to ``manage`` mode *and* preflight
  confirmed write access. Neither substitutes for the other.
* Every write records whether it created the resource or found it already there, so a rollback
  deletes only what this run brought into existence. Ownership is never inferred from a name.

The loop is desired state -> observed state -> deterministic plan -> explicit apply -> audited
result. Saving a publication is never the operation that changes Azure.
"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Collection, Coroutine, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

import structlog

from mosaic_api.attribution import group_overlap_warning
from mosaic_api.domain import (
    SELF_HOSTED_CHAT_API_VERSION,
    AiBackendKind,
    ApimResourceId,
    ApiShape,
    AppliedCostCenterPool,
    AppliedSelfHostedRuntime,
    AuditEvent,
    BindingSource,
    CapabilitySupport,
    DeclaredDeployment,
    DeploymentCapability,
    EntitlementBinding,
    EntitlementResource,
    EntitlementSubjectKind,
    Gateway,
    GatewayPolicyCapabilities,
    GatewayTier,
    KeyVaultSecretId,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelApi,
    ModelEndpoint,
    ModelProvider,
    PlanReview,
    Publication,
    PublicationCreate,
    PublicationStatus,
    PublicationUpdate,
    PublishableModel,
    PublishAction,
    PublishedResource,
    PublishedResourceKind,
    PublishFenceBasis,
    PublishPlan,
    PublishPlanStep,
    PublishRun,
    PublishRunStatus,
    PublishStepResult,
    PublishStepStatus,
    ReadinessCheck,
    ReadinessFreshness,
    ReviewField,
    SelfHostedGateway,
    SelfHostedRuntimeReview,
    TokenEnforcement,
    model_access_subscription_name,
    model_api_id,
    new_id,
    publication_id,
    subject_kind_for,
    utc_now,
)
from mosaic_api.endpoint_readiness import readiness_freshness, runtime_access_view
from mosaic_api.environments import (
    VerdictLevel,
    compatibility_fingerprint,
    permits,
    refuse_blocked_pairing,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.integrations import anthropic_federation, openai_federation
from mosaic_api.integrations.access_policy import governed_operations, validate_cloud_access
from mosaic_api.integrations.anthropic import (
    ANTHROPIC_ORIGIN,
    PREFIXED_ROUTES,
    publication_notices,
    serves_from_anthropic,
    with_endpoint_settings,
)
from mosaic_api.integrations.apim import ApimClient
from mosaic_api.integrations.apim.client import gateway_api_segment
from mosaic_api.integrations.apim.model_apis import (
    CURATED_SHAPE_VERSION,
    DeploymentFit,
    OperationSpec,
    assess_declared_deployment,
    assess_deployment,
    default_names,
    display_name_for,
    operations_for,
    standalone_backend_url,
    suggested_names,
    token_limits_note,
)
from mosaic_api.integrations.apim.policy_capabilities import (
    PolicyBoundary,
    changed_limit_policies,
    require_supported_limits,
    required_emitted_policies,
    required_limit_policies,
)
from mosaic_api.integrations.apim.writer import DEFAULT_SUBSCRIPTION_KEY_NAMES, ApimWriter
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.integrations.bedrock import (
    inherited_policy_digest,
    is_standalone,
    standalone_notes,
    standalone_reason,
)
from mosaic_api.integrations.bedrock_govcloud import (
    CALL_LIMITS_ONLY,
    checks_vault_cloud,
    government_key_refused,
    provider_leaves_government_notice,
    require_vault_cloud,
)
from mosaic_api.integrations.chat_policy import chat_plan_notes, is_external_chat
from mosaic_api.integrations.generative_protocols import (
    CHAT_PATH,
    CONTRACT_VERSION,
    boundary_notice,
    custom_operation_url,
    private_boundary_notice,
    publication_blockers,
    runtime_proofs,
    vertex_operation_url,
)
from mosaic_api.integrations.openai_api import publication_notices as openai_notices
from mosaic_api.integrations.policy import (
    PublicationPolicy,
    not_azure,
    render_publication_policy,
)
from mosaic_api.integrations.private_hosts import admit_private_chat_url
from mosaic_api.integrations.rbac import permits as arm_permits
from mosaic_api.integrations.vertex_policy import VERTEX_PLAN_NOTES, is_vertex
from mosaic_api.model_pools import ModelPool
from mosaic_api.observed import ObservedApi, ObservedModelDeployment
from mosaic_api.repositories import (
    CostCenterRepository,
    DirectoryRepository,
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.services.anthropic_rules import (
    FREE_THE_RULE,
    BillingRuleUsers,
    refuse_billing_rule,
)
from mosaic_api.services.apply_recovery import (
    KEYS_NOT_LOOKED_UP,
    Keys,
    Standing,
    WayBack,
    earlier_access,
    key_secret,
    open_to,
    properties,
    put_back_api,
    put_back_operations,
    put_back_product,
    refused_access,
    require_api_deny,
    restricted_access,
    untouched_access,
    ways_back,
)
from mosaic_api.services.automatic_keys import (
    ApimInitialKeyManager,
    reconcile_initial_keys,
    verify_key_runtime,
)
from mosaic_api.services.budget_gate import (
    BlockedListGate,
    ensure_blocked_list,
    gate_plan_steps,
    is_blocked_list,
)
from mosaic_api.services.change_review import build_review, review_snapshot
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import (
    NO_SAVED_RUN,
    RELEASED_WITHOUT_A_RUN,
    cost_center_intent,
    custom_grant_supported,
    denied_access_snapshot,
    effective_enforcement,
    ended_grants,
    entitlement_intent_digest,
    environment_guard,
    grant_key_display_name,
    has_no_run,
    leaves_callers,
    local_mutation_active,
    publication_lock,
    release_if_held,
    safe_access_snapshot,
    save_new_run,
    save_release,
    taken_for_a_run,
)
from mosaic_api.services.policy_capabilities import (
    deployment_policy_capabilities,
    pooled_limit_policies,
    publication_policy_capabilities,
    refresh_policy_gateway,
)
from mosaic_api.services.self_hosted import (
    RUNTIME_ACTIONS,
    CountedCalls,
    EvidenceReader,
    applied_runtime_snapshot,
    binding_name,
    binding_value,
    certificate_state,
    certificate_warnings,
    child_candidate,
    fingerprint,
    matching_binding,
    missing_evidence,
    policy_limits,
    qualify,
    recording_access,
    refuses_every_call,
    require_chat_profile,
    require_fenced_or_gone,
    require_private_chat_profile,
    require_removable_record,
    require_runtime,
    require_writable,
    runtime_fingerprint,
    runtime_rules,
    same_policy,
    simple_service_policy,
)
from mosaic_api.services.tags import load_tags
from mosaic_api.tags import applied_tags

logger = structlog.get_logger()

ClientFactory = Callable[[ApimResourceId], ApimClient]
WriterFactory = Callable[[ApimResourceId], ApimWriter]
RecoveryJournal = Callable[[PublishedResourceKind, str, bool, str], Awaitable[None]]

STALE_RUN_MESSAGE = "The API restarted while this apply was running; its result is unknown."
DENY_ALL_POLICY = (
    '<policies><inbound><return-response><set-status code="403" reason="Access unavailable"/>'
    "</return-response></inbound><backend><base/></backend><outbound><base/></outbound>"
    "<on-error><base/></on-error></policies>"
)
DENY_ALL_FRAGMENT = (
    '<fragment><return-response><set-status code="403" reason="Access unavailable"/>'
    "</return-response></fragment>"
)
EXACT_RUNTIME_RESOURCES = {
    PublishedResourceKind.GATEWAY_API, PublishedResourceKind.PUBLICATION_BINDING
}

# Dependency order: every resource is created after the resources it names. The fragment's
# set-backend-service names the backend, and API Management validates a fragment asynchronously and
# fails the write when that backend does not exist yet, so the backend comes first. A key-
# authenticated publication's fragment also names its Key Vault-backed named value, which API
# Management refuses to delete while a policy still names it, so that comes first of all. The API
# policy's include-fragment names the fragment, and the subscription's scope names the product. A
# rollback walks this order backwards and unpublish is the same list reversed, so teardown removes
# each resource before the one it names. The plan follows it too; a test holds the two together.
CREATE_ORDER: tuple[PublishedResourceKind, ...] = (
    PublishedResourceKind.NAMED_VALUE,
    PublishedResourceKind.BACKEND,
    PublishedResourceKind.POLICY_FRAGMENT,
    PublishedResourceKind.API,
    PublishedResourceKind.API_OPERATION,
    PublishedResourceKind.API_POLICY,
    PublishedResourceKind.PRODUCT,
    PublishedResourceKind.PRODUCT_API,
    PublishedResourceKind.SUBSCRIPTION,
    PublishedResourceKind.PUBLICATION_BINDING,
    PublishedResourceKind.GATEWAY_API,
)


def _follows_create_order(steps: list[PublishPlanStep]) -> bool:
    """Whether a plan's steps run in CREATE_ORDER.

    Apply runs a plan's steps in the order they were stored. A plan saved before the order changed
    keeps the old one, and the digest covers intent rather than order, so this is checked apart.
    """

    ranks = [CREATE_ORDER.index(step.kind) for step in steps]
    return ranks == sorted(ranks)


@dataclass(frozen=True)
class _Resource:
    """One API Management resource a publication owns."""

    kind: PublishedResourceKind
    name: str
    segment: str
    operation: OperationSpec | None = None


@dataclass(frozen=True)
class _Backend:
    """Where a published API forwards to, and the key it sends when its endpoint takes one.

    ``endpoint_name`` is for a refusal to name. ``key_secret`` is the versionless Key Vault secret
    identifier API Management resolves the key from. It is an identifier, never a key, and it goes
    nowhere but the named value MOSAIC writes.
    """

    origin: str
    endpoint_name: str
    key_secret: str | None = None


@dataclass(frozen=True, repr=False)
class _LiveModel:
    """A published model as API Management returned it just before an apply's first write.

    A failed apply puts it back. It lives in memory for that one run: MOSAIC never stores, logs or
    returns policy text (ADR 0004), which is also why it has no ``repr``.
    """

    api_policy: str
    fragment: str
    api: dict[str, Any]
    backend_url: str | None
    key_secret: str | None
    # Whether the product, if it has one, requires a subscription.
    product_requires_key: bool | None
    # The operations MOSAIC created, by name. An apply writes each of them again.
    operations: dict[str, dict[str, Any]]


def _kept_access(
    publication: Publication, live: _LiveModel, ended: frozenset[str], keys: Keys | None
) -> tuple[str, list[str]]:
    """What the run, and the model until an apply succeeds, say about the access in force."""

    applied = publication.applied_access
    return earlier_access(
        "model",
        [
            grant.display_name
            for grant in (applied.grants if applied else [])
            if grant.entitlement_id in ended
        ],
        open_to=open_to(live.api) if applied is None else None,
        tokens=applied is not None and applied.settings.entra_enabled,
        keys=keys,
    )


_PROTECTION_LABELS = {
    "apiKey": "API key from Key Vault",
    "mutualTls": "The gateway's client certificate",
    "networkBoundary": "No key or certificate. Only your network keeps other callers away",
}
_SERVER_LABELS = {"vllm": "vLLM", "nim": "NVIDIA NIM"}
_VERTEX_FIELD_LABELS = {
    "project_id": "Google Cloud project",
    "location": "Google Cloud location",
    "api_version": "Google API version",
    "service_account": "Google service account",
    "workload_identity_audience": "Google federation audience",
    "entra_audience": "Microsoft Entra application ID URI",
}
_ANTHROPIC_FIELD_LABELS = {
    "organizationId": "Anthropic organization ID",
    "ruleId": "Sign-in rule ID",
    "workspaceId": "Anthropic workspace ID",
    "entraAudience": "Microsoft Entra application ID URI",
}
_OPENAI_FIELD_LABELS = {
    "identityProviderId": "OpenAI identity provider ID",
    "serviceAccountId": "OpenAI service account ID",
    "entraAudience": "Microsoft Entra application ID URI",
}


# What to do about a rule that billing signs in with. A publication keeps its endpoint from the
# start, so another endpoint needs a publication of its own. This is also said once a model has been
# unpublished. The gateway keeps its token by sign-in settings, not by model or endpoint. So the
# next model published with the same settings would use the old one. The warning goes by the rule,
# which is a little wider. Nothing is held back by waiting then.
_LONGEST_TOKEN_HOURS = anthropic_federation.LONGEST_TOKEN_SECONDS // 3600
_DRAFT_WAYS_OUT = (
    "To publish this model, make a new publication from an endpoint with a rule of its own, "
    f"because this one keeps its endpoint. Or {FREE_THE_RULE} review this one again. But if a "
    "model was published with this rule before, from this endpoint or another, the gateway may "
    "still have a token from this rule. In that case, use an endpoint with a rule of its own, or "
    f"don't apply until that token has run out, up to {_LONGEST_TOKEN_HOURS} hours after you take "
    "the scope off."
)
# An Apply keeps the key the gateway's token is cached under, so it neither drops the token nor
# renews it.
_PUBLISHED_WAYS_OUT = (
    "This model is already published, so no change to it can be applied, not even one that takes "
    "someone's access away. To cut all access at once, unpublish the model. To keep it, "
    f"{FREE_THE_RULE} apply again. The gateway can use a token it already has until that "
    f"expires, up to {_LONGEST_TOKEN_HOURS} hours later. Applying doesn't change that, so there's "
    "no reason to wait before you apply."
)


def _require_covered_gateway(endpoint: ModelEndpoint, gateway: Gateway) -> None:
    """Refuse a gateway nobody has said the endpoint's provider lets sign in without a key."""

    if endpoint.is_keyless_openai():
        openai_federation.require_covered_gateway(endpoint, gateway)
    elif endpoint.is_keyless_anthropic():
        anthropic_federation.require_covered_gateway(endpoint, gateway)


def _external_blockers(endpoint: ModelEndpoint) -> tuple[str, ...]:
    """Why this endpoint's calls can't be forwarded yet, or nothing when there's no such reason."""

    if not endpoint.needs_gateway_proof():
        return ()
    return publication_blockers(
        endpoint.provider, endpoint.sign_in(), endpoint.backend_protection()
    )


def _leaves_azure_notice(endpoint: ModelEndpoint) -> str:
    """Where an external endpoint's calls go, named against the Azure cloud they'd be leaving."""

    if endpoint.azure_cloud == "government":
        return provider_leaves_government_notice(endpoint)
    return boundary_notice(endpoint.provider, str(endpoint.endpoint))


def _openai_warnings(endpoint: ModelEndpoint, gateway: Gateway) -> list[str]:
    """What an administrator should know before publishing a model from the OpenAI API."""

    if not endpoint.is_keyless_openai():
        return [_leaves_azure_notice(endpoint), *openai_notices(endpoint)]
    # For Azure Government, the keyless notices say where requests go themselves.
    leaving = [] if gateway.azure_cloud == "government" else [_leaves_azure_notice(endpoint)]
    return [*leaving, *openai_federation.sign_in_notices(endpoint, gateway)]


def _with_endpoint_settings(publication: Publication, endpoint: ModelEndpoint) -> Publication:
    """The publication with everything its endpoint decides, read afresh at each plan and apply."""

    publication = with_endpoint_settings(publication, endpoint)
    publication = openai_federation.with_sign_in(publication, endpoint)
    private = endpoint.self_hosted.backend() if endpoint.self_hosted is not None else None
    if publication.private_backend == private:
        return publication
    return publication.model_copy(update={"private_backend": private})


def _execution_checks(endpoint: ModelEndpoint) -> list[ReadinessCheck]:
    return [
        ReadinessCheck(
            key=proof.key,
            label=proof.label,
            detail=proof.detail,
            state="confirmed" if proof.confirmed else "unproven",
        )
        for proof in runtime_proofs(
            endpoint.provider, endpoint.backend_protection(), endpoint.sign_in()
        )
    ]


def _desired_resources(publication: Publication) -> list[_Resource]:
    operations = (
        governed_operations(publication) if publication.is_self_hosted()
        else operations_for(publication)
    )
    resources: list[_Resource] = []
    if publication.backend_key_name is not None:
        resources.append(
            _Resource(
                PublishedResourceKind.NAMED_VALUE,
                publication.backend_key_name,
                f"namedValues/{publication.backend_key_name}",
            )
        )
    resources.extend(
        [
            _Resource(
                PublishedResourceKind.BACKEND,
                publication.backend_name,
                f"backends/{publication.backend_name}",
            ),
            _Resource(
                PublishedResourceKind.POLICY_FRAGMENT,
                publication.fragment_name,
                f"policyFragments/{publication.fragment_name}",
            ),
            _Resource(
                PublishedResourceKind.API, publication.api_name, f"apis/{publication.api_name}"
            ),
        ]
    )
    resources.extend(
        _Resource(
            PublishedResourceKind.API_OPERATION,
            operation.name,
            f"apis/{publication.api_name}/operations/{operation.name}",
            operation=operation,
        )
        for operation in operations
    )
    resources.append(
        _Resource(
            PublishedResourceKind.API_POLICY,
            "policy",
            f"apis/{publication.api_name}/policies/policy",
        )
    )
    if publication.is_self_hosted():
        return resources
    resources.append(
        _Resource(
            PublishedResourceKind.PRODUCT,
            publication.product_name,
            f"products/{publication.product_name}",
        )
    )
    resources.append(
        _Resource(
            PublishedResourceKind.PRODUCT_API,
            publication.api_name,
            f"products/{publication.product_name}/apis/{publication.api_name}",
        )
    )
    if publication.subscription_required and publication.governed_access is None:
        resources.append(
            _Resource(
                PublishedResourceKind.SUBSCRIPTION,
                publication.subscription_name,
                f"subscriptions/{publication.subscription_name}",
            )
        )
    return resources


def _resource_key(
    resource: PublishedResource | PublishStepResult,
) -> tuple[PublishedResourceKind, str]:
    return resource.kind, resource.name


def _merge_resources(
    existing: list[PublishedResource],
    updates: list[PublishedResource],
) -> list[PublishedResource]:
    merged = {_resource_key(item): item for item in existing}
    for item in updates:
        previous = merged.get(_resource_key(item))
        if previous is not None:
            item = item.model_copy(
                update={"created_by_mosaic": previous.created_by_mosaic or item.created_by_mosaic}
            )
        merged[_resource_key(item)] = item
    return list(merged.values())


async def issued_keys(
    read: Callable[[], Awaitable[Publication | ModelPool | None]],
    owned: list[PublishedResource],
    before: list[PublishedResource],
) -> tuple[list[PublishedResource], list[str]]:
    """The keys recorded during a run that it doesn't know it owns, and what to say if unknown.

    In Azure Government, keys are issued after an apply records its success. If the run then
    fails, recovery has to turn them off, and the next apply has to find them its own. Storage
    may be what failed, so a read that fails is tried once more, and never stops recovery.
    """

    for _ in range(2):
        try:
            current = await read()
        except Exception as error:
            logger.warning("issued_keys_not_read", error=type(error).__name__)
            continue
        # A key that was there before and isn't owned now is one this run deleted.
        known = {_resource_key(item) for item in [*owned, *before]}
        return [
            item
            for item in (current.resources if current else [])
            if item.kind == PublishedResourceKind.SUBSCRIPTION
            and item.created_by_mosaic
            and _resource_key(item) not in known
        ], []
    return [], [KEYS_NOT_LOOKED_UP]


def with_new_keys(
    key_states: dict[str, str], owned: list[PublishedResource]
) -> dict[str, str]:
    """``key_states``, and as "new" each key MOSAIC owns that wasn't on the gateway before the run.

    Owning the name says nothing: it's recorded before the key is made, and that can fail.
    """

    return {
        item.name: "new"
        for item in owned
        if item.kind == PublishedResourceKind.SUBSCRIPTION and item.created_by_mosaic
    } | key_states


def publication_digest(
    publication: Publication,
    policy: PublicationPolicy,
    origin: str,
    snapshot: ModelAccessSnapshot | None = None,
    environment_fingerprint: str | None = None,
    key_secret: str | None = None,
    inherited_policies: str | None = None,
) -> str:
    """A digest over the *intent*, not the observation.

    Apply compares this against the plan's digest. Covering desired state alone is deliberate: it
    makes "the administrator edited the publication after approving a plan" a rejection, while
    leaving ordinary APIM churn to be handled by re-reading each resource during apply.

    A key-authenticated publication's digest also covers the Key Vault secret its named value
    points at, so pointing the endpoint at another secret needs a new review. The field is added
    only for such publications, so every other publication's digest is what it always was.
    """

    intent: dict[str, Any] = {
        "gatewayId": publication.gateway_id,
        "modelEndpointId": publication.model_endpoint_id,
        "deploymentName": publication.deployment_name,
        "provider": str(publication.provider),
        "displayName": publication.display_name,
        "apiName": publication.api_name,
        "apiPath": publication.api_path,
        "backendName": publication.backend_name,
        "backendUrl": origin,
        "fragmentName": publication.fragment_name,
        "productName": publication.product_name,
        "subscriptionName": publication.subscription_name,
        "subscriptionRequired": publication.subscription_required,
        "subscriptionKeyParameterNames": DEFAULT_SUBSCRIPTION_KEY_NAMES if snapshot else None,
        "shapeVersion": publication.shape_version,
        "policySha256": policy.content_sha256,
        "modelApiId": publication.model_api_id,
        "governedAccess": (
            publication.governed_access.model_dump(mode="json")
            if publication.governed_access
            else None
        ),
        "accessSnapshot": snapshot.model_dump(mode="json") if snapshot else None,
        "environmentFingerprint": environment_fingerprint,
        "previousAccessVersion": (
            publication.applied_access.version if publication.applied_access else None
        ),
        "previousAccessSnapshot": (
            publication.applied_access.model_dump(mode="json")
            if publication.applied_access
            else None
        ),
        "ownedResources": sorted(
            (
                str(item.kind),
                item.name,
                item.resource_id,
                item.created_by_mosaic,
            )
            for item in publication.resources
        ),
    }
    if publication.backend_key_name is not None:
        intent["backendKey"] = {"namedValue": publication.backend_key_name, "secret": key_secret}
    if inherited_policies is not None:
        intent["inheritedPolicies"] = inherited_policies
    if publication.private_backend is not None:
        intent["privateBackend"] = publication.private_backend.model_dump(mode="json")
    payload = json.dumps(intent, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _is_governed(publication: Publication) -> bool:
    """Whether unpublishing denies calls and suspends subscriptions before it deletes anything."""

    return publication.governed_access is not None or publication.applied_access is not None


def unpublish_digest(publication: Publication) -> str:
    """A digest over what unpublishing removes and whose access it ends.

    Unpublish runs a reviewed plan only while this still matches, so an administrator never
    confirms one teardown and gets another. A resource recorded since the review, or access applied
    since, changes it. It covers what the run reads besides the plan's own steps: the names the
    deletes and the fail-closed guard use, and whether that guard runs.
    """

    payload = json.dumps(
        {
            "operation": "unpublish",
            "publicationId": publication.id,
            "gatewayId": publication.gateway_id,
            "apiName": publication.api_name,
            "productName": publication.product_name,
            "subscriptionName": publication.subscription_name,
            "fragmentName": publication.fragment_name,
            "governed": _is_governed(publication),
            "appliedAccess": (
                publication.applied_access.model_dump(mode="json")
                if publication.applied_access
                else None
            ),
            "ownedResources": sorted(
                (str(item.kind), item.name, item.resource_id, item.created_by_mosaic)
                for item in publication.resources
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


_KIND_NOUNS: dict[PublishedResourceKind, str] = {
    PublishedResourceKind.NAMED_VALUE: "named value",
    PublishedResourceKind.BACKEND: "backend",
    PublishedResourceKind.BACKEND_POOL: "backend pool",
    PublishedResourceKind.POLICY_FRAGMENT: "policy fragment",
    PublishedResourceKind.API: "API",
    PublishedResourceKind.API_OPERATION: "operation",
    PublishedResourceKind.API_POLICY: "API policy",
    PublishedResourceKind.API_OPERATION_POLICY: "operation policy",
    PublishedResourceKind.PRODUCT: "product",
    PublishedResourceKind.PRODUCT_API: "product link",
    PublishedResourceKind.SUBSCRIPTION: "subscription",
    PublishedResourceKind.GATEWAY_API: "gateway API association",
    PublishedResourceKind.PUBLICATION_BINDING: "publication binding",
}


def _resource_label(publication: Publication, item: PublishedResource) -> str:
    if item.kind == PublishedResourceKind.API_POLICY:
        return "the API's policy"
    if item.kind == PublishedResourceKind.PRODUCT_API:
        return f"the link from product {publication.product_name} to the API"
    return f"{_KIND_NOUNS[item.kind]} {item.name}"


_REMOVAL_REASONS: dict[PublishedResourceKind, str] = {
    PublishedResourceKind.GATEWAY_API: "Detach only this owned API association.",
    PublishedResourceKind.PUBLICATION_BINDING: "Delete the owned APIM publication binding.",
    PublishedResourceKind.API: (
        "Delete the API that fronts this model. The gateway stops serving it."
    ),
    PublishedResourceKind.API_POLICY: "Delete the API's policy.",
    PublishedResourceKind.POLICY_FRAGMENT: "Delete the MOSAIC enforcement fragment.",
    PublishedResourceKind.BACKEND: "Delete the backend that points at the model endpoint.",
    PublishedResourceKind.BACKEND_POOL: "Delete the backend pool that balances the members.",
    PublishedResourceKind.PRODUCT: "Delete the product, and every subscription to it.",
    PublishedResourceKind.PRODUCT_API: "Delete the link between the product and the API.",
    PublishedResourceKind.NAMED_VALUE: (
        "Delete the named value API Management reads the model endpoint's API key through. The "
        "key itself stays in Key Vault."
    ),
}


def _removal_reason(
    publication: Publication, item: PublishedResource, grant: ModelAccessGrant | None
) -> str:
    if item.kind == PublishedResourceKind.API_OPERATION:
        return f"Delete the {item.name} operation."
    if item.kind != PublishedResourceKind.SUBSCRIPTION:
        return _REMOVAL_REASONS[item.kind]
    if grant is not None:
        return f"Delete {grant.display_name}'s subscription. Its keys stop working."
    if item.name == publication.subscription_name:
        return "Delete the subscription MOSAIC created for the product. Its keys stop working."
    return "Delete a subscription MOSAIC created. Its keys stop working."


class _CatalogRecordChanged(ConflictError):
    """A model's catalog record was added, edited or removed between reading and linking it."""


class PublishingService:
    def __init__(
        self,
        repository: GatewayRepository,
        *,
        endpoint_repository: ModelEndpointRepository,
        client_factory: ClientFactory,
        writer_factory: WriterFactory,
        directory_repository: DirectoryRepository | None = None,
        entitlement_repository: EntitlementRepository | None = None,
        model_runtime_client_id: str | None = None,
        security_group_claims: bool = True,
        environment_repository: EnvironmentRepository | None = None,
        cost_center_repository: CostCenterRepository | None = None,
        blocked_list: BlockedListGate | None = None,
        self_hosted_evidence: EvidenceReader | None = None,
        counted_calls: CountedCalls | None = None,
        billing_rule_users: BillingRuleUsers | None = None,
    ) -> None:
        self._repository = repository
        self._billing_rule_users = billing_rule_users
        self._cost_centers = cost_center_repository
        # What a new blocked list holds. Without it, a list MOSAIC creates blocks nothing until
        # the budget check writes it.
        self._blocked_list = blocked_list
        self._self_hosted_evidence = self_hosted_evidence
        self._counted_calls = counted_calls
        self._endpoints = endpoint_repository
        self._client_factory = client_factory
        self._writer_factory = writer_factory
        self._directory = directory_repository
        self._entitlements = entitlement_repository
        self._runtime_audience = model_runtime_client_id
        self._security_group_claims = security_group_claims
        # None only in tests that don't exercise environments; the built-in seeds apply then.
        self._environments = environment_repository
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._task_failures: list[BaseException] = []

    async def aclose(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active.clear()

    @staticmethod
    def _audit(
        actor: Actor,
        action: str,
        resource_id: str,
        resource_type: str = "publication",
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_object_id=actor.object_id,
            details=details or {},
        )

    async def list_publications(
        self, actor: Actor, gateway_id: str | None = None
    ) -> list[Publication]:
        return await self._repository.list_publications(actor.tenant_id, gateway_id=gateway_id)

    async def get_publication(self, actor: Actor, target_id: str) -> Publication:
        publication = await self._repository.get_publication(actor.tenant_id, target_id)
        if not publication:
            raise NotFoundError("Publication was not found", details={"id": target_id})
        return publication

    async def get_lock_owner(self, actor: Actor, target_id: str) -> str | None:
        """Diagnostic owner lookup, including mutation locks with no persisted publish run.

        A lookup alone cannot serialize authorization. Credential reads should hold
        ``model_access.publication_lock`` and reload eligibility inside that critical section.
        """

        return await self._repository.get_publication_lock(actor.tenant_id, target_id)

    async def _load_gateway(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self._repository.get_gateway(actor.tenant_id, gateway_id)
        if not gateway:
            raise NotFoundError("Gateway was not found", details={"id": gateway_id})
        return gateway

    async def _load_endpoint(self, actor: Actor, endpoint_id: str) -> ModelEndpoint:
        endpoint = await self._endpoints.get_endpoint(actor.tenant_id, endpoint_id)
        if not endpoint:
            raise NotFoundError("Model endpoint was not found", details={"id": endpoint_id})
        return endpoint

    _require_writable = staticmethod(require_writable)

    async def create(self, actor: Actor, request: PublicationCreate) -> Publication:
        target = publication_id(
            actor.tenant_id, request.gateway_id, request.model_endpoint_id, request.deployment_name
        )
        async with environment_guard(
            self._repository,
            actor.tenant_id,
            environments=True,
            gateway_ids=[request.gateway_id],
            endpoint_ids=[request.model_endpoint_id],
            publication_ids=[target],
        ):
            return await self._create(actor, request)

    async def _create(self, actor: Actor, request: PublicationCreate) -> Publication:
        gateway = await self._load_gateway(actor, request.gateway_id)
        if gateway.azure_cloud == "government":
            if request.governed_access is None:
                request = request.model_copy(
                    update={
                        "governed_access": ModelAccessSettings(
                            keys_enabled=True, entra_enabled=False
                        )
                    }
                )
            validate_cloud_access(gateway.azure_cloud, request.governed_access)
        endpoint = await self._load_endpoint(actor, request.model_endpoint_id)
        if gateway.azure_cloud != endpoint.azure_cloud:
            raise ValidationError(
                "A gateway and its model backend must be in the same Azure cloud."
            )
        if government_key_refused(gateway, endpoint):
            raise ValidationError(
                "Government model backends require the gateway's managed identity."
            )
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        external = endpoint.is_governed_external()
        if external:
            self._require_external_environment(endpoint, gateway)
        if endpoint.provider == ModelProvider.OPENAI_COMPATIBLE and not external:
            raise ValidationError(
                "MOSAIC has no curated API shape for OpenAI-compatible endpoints, so it cannot "
                "publish from them yet.",
                details={"modelEndpointId": endpoint.id, "provider": str(endpoint.provider)},
            )
        if endpoint.is_bedrock():
            reason = standalone_reason(endpoint, request.deployment_name, gateway)
            if reason:
                raise ValidationError(reason)
            if request.governed_access is None:
                raise ValidationError("Standalone Bedrock publication requires governed access.")
        deployment = await self._require_known_deployment(actor, endpoint, request.deployment_name)
        fit = self._fit(endpoint, deployment, gateway)
        if fit.api_shape is None or (
            not fit.publishable and not endpoint.needs_gateway_proof()
        ):
            raise ValidationError(
                fit.unpublishable_reason or "MOSAIC can't publish this deployment yet.",
                details={
                    "deploymentName": request.deployment_name,
                    "capability": str(fit.capability),
                },
            )
        if endpoint.uses_backend_key() and not external:
            self._require_key_identity(gateway)

        names = default_names(endpoint.name, request.deployment_name)
        settings = request.governed_access or (ModelAccessSettings() if external else None)
        target = publication_id(actor.tenant_id, gateway.id, endpoint.id, request.deployment_name)
        existing = await self._repository.get_publication(actor.tenant_id, target)
        if existing and (
            existing.created_resources()
            or existing.applied_access is not None
            or existing.access_state in {"applying", "unknown"}
        ):
            raise ConflictError(
                "This model already has a publication on this gateway. Re-plan that publication "
                "instead of publishing it again.",
                details={"id": existing.id, "status": str(existing.status)},
            )
        choice = request.runtime_target
        if existing and existing.is_self_hosted() and choice is None:
            raise ConflictError("Choose a runtime explicitly before replacing the draft.")
        if choice is not None and choice.kind == "selfHosted":
            runtime = await require_runtime(self._repository, gateway, choice)
            await self._require_runtime_profile(
                gateway, runtime, endpoint, fit, request.governed_access
            )
        else:
            self._refuse_managed_private(endpoint)
        publication = Publication(
            id=target,
            tenant_id=actor.tenant_id,
            gateway_id=gateway.id,
            azure_cloud=gateway.azure_cloud,
            model_endpoint_id=endpoint.id,
            deployment_name=request.deployment_name,
            provider=endpoint.provider,
            display_name=(
                request.display_name or display_name_for(endpoint.name, request.deployment_name)
            ),
            api_name=request.api_name or names.api_name,
            api_path=request.api_path or names.api_path,
            backend_name=names.backend_name,
            fragment_name=names.fragment_name,
            product_name=request.product_name or names.product_name,
            subscription_name=names.subscription_name,
            backend_key_name=(
                backend_key_name(names.backend_name) if endpoint.uses_backend_key() else None
            ),
            subscription_required=(
                not settings.entra_enabled
                if settings
                else request.subscription_required
            ),
            enforcement=request.enforcement,
            governed_access=settings,
            shape_version=CURATED_SHAPE_VERSION,
            api_shape=fit.api_shape,
            private_backend=endpoint.self_hosted.backend() if endpoint.self_hosted else None,
            vertex=endpoint.vertex,
            runtime_target=choice,
            created_at=existing.created_at if existing else utc_now(),
        )
        # A draft Apply would refuse anyway can be saved without limits.
        if not _external_blockers(endpoint):
            capabilities = await publication_policy_capabilities(
                self._endpoints, publication, gateway
            )
            self._require_enforcement_fit(request.enforcement, capabilities)
        return await self._repository.save_publication(
            publication, self._audit(actor, "publication.created", publication.id)
        )

    @staticmethod
    def _refuse_managed_private(endpoint: ModelEndpoint) -> None:
        settings = endpoint.self_hosted
        if settings is not None:
            raise ValidationError(
                f"{endpoint.name} is on a private network, and only the self-hosted gateway "
                f"{settings.runtime_name} is approved to call it. Choose that gateway.",
                details={"modelEndpointId": endpoint.id, "reason": "privateHostNotApproved"},
            )

    async def _require_runtime_profile(
        self, gateway: Gateway, runtime: SelfHostedGateway, endpoint: ModelEndpoint,
        fit: DeploymentFit, access: ModelAccessSettings | None,
    ) -> None:
        if endpoint.self_hosted is not None:
            await require_private_chat_profile(
                self._repository, gateway, runtime, endpoint, fit.api_shape, access
            )
            return
        require_chat_profile(
            gateway, runtime, endpoint.provider, fit.api_shape,
            fit.capability == DeploymentCapability.CHAT, access,
            backend_key=endpoint.uses_backend_key(),
        )

    @staticmethod
    def _require_external_environment(endpoint: ModelEndpoint, gateway: Gateway) -> None:
        if not endpoint.environment or gateway.environment != endpoint.environment:
            raise ConflictError(
                "External model drafts require a gateway in the exact endpoint environment.",
                details={"reason": "externalEnvironmentMismatch"},
            )

    @staticmethod
    def _require_own_sign_in(endpoint: ModelEndpoint) -> None:
        """Refuse a stored Anthropic or OpenAI record with neither a key nor sign-in settings.

        The policy renderers refuse it too. Here it's refused before there is anything to review.
        """

        if endpoint.ticks_gateways() and endpoint.sign_in() == "incompleteFederation":
            raise not_azure(endpoint.name)

    async def _refuse_billing_rule(
        self, publication: Publication, endpoint: ModelEndpoint
    ) -> None:
        """Refuse an Anthropic sign-in rule that MOSAIC also reads billing figures with.

        That also holds back a change that takes someone's access away, so it says how to go on.
        """

        federation = endpoint.anthropic.federation if endpoint.anthropic is not None else None
        if federation is None:
            return
        published = publication.may_own_gateway_state()
        await refuse_billing_rule(
            self._billing_rule_users,
            endpoint.tenant_id,
            federation.rule_id,
            instead=_PUBLISHED_WAYS_OUT if published else _DRAFT_WAYS_OUT,
            publicationId=publication.id,
            modelEndpointId=endpoint.id,
        )

    def _require_external_execution(self, endpoint: ModelEndpoint) -> None:
        """Refuse every write until a real gateway has shown the whole path works."""

        self._require_own_sign_in(endpoint)
        blockers = _external_blockers(endpoint)
        if not blockers:
            return
        raise ValidationError(
            " ".join(blockers),
            details={
                "modelEndpointId": endpoint.id,
                "reason": "externalExecutionUnproved",
                "provider": str(endpoint.provider),
            },
        )

    @staticmethod
    def _fit(
        endpoint: ModelEndpoint,
        deployment: ObservedModelDeployment | DeclaredDeployment,
        gateway: Gateway,
    ) -> DeploymentFit:
        if isinstance(deployment, DeclaredDeployment):
            return assess_declared_deployment(
                endpoint.provider,
                deployment.api_shape,
                endpoint=str(endpoint.endpoint),
                gateway_sku=gateway.capabilities.sku_name,
                sign_in=endpoint.sign_in(),
                protection=endpoint.backend_protection(),
            )
        return assess_deployment(
            endpoint.provider,
            model_name=deployment.model_name,
            model_format=deployment.model_format,
            capabilities=deployment.capabilities,
            endpoint=str(endpoint.endpoint),
            gateway_sku=gateway.capabilities.sku_name,
        )

    @staticmethod
    def _require_key_identity(gateway: Gateway) -> None:
        """A key-authenticated publication needs a gateway identity to read its key with.

        A gateway MOSAIC hasn't read yet isn't refused: that is "not known", not "has none", and
        the readiness check and the named value step both still stand between it and a live API.
        """

        if gateway.capabilities.identity_observed and not gateway.capabilities.principal_id:
            raise ValidationError(
                f"API Management reads this endpoint's API key from Key Vault with its managed "
                f"identity, and {gateway.name} has none. Turn on its system-assigned managed "
                "identity and re-run its access check first.",
                details={"gatewayId": gateway.id},
            )

    @staticmethod
    def _require_sign_in_identity(gateway: Gateway) -> None:
        if gateway.capabilities.identity_observed and not gateway.capabilities.principal_id:
            raise ValidationError(
                f"The gateway signs in to Google with its managed identity, and {gateway.name} "
                "has none. Turn on its system-assigned managed identity and re-run its access "
                "check first.",
                details={"gatewayId": gateway.id},
            )

    @staticmethod
    def _require_enforcement_fit(
        enforcement: TokenEnforcement | None,
        capabilities: GatewayPolicyCapabilities,
        *,
        boundary: PolicyBoundary = "save",
    ) -> None:
        """Token enforcement is required exactly when the gateway can apply it.

        Silently dropping limits an administrator asked for would be worse than refusing them, and
        a publication that could be metered but isn't would be ungoverned by accident.
        """

        unmetered = (
            capabilities.api_shape == ApiShape.ANTHROPIC_MESSAGES
            and capabilities.tier in {GatewayTier.CLASSIC, GatewayTier.CONSUMPTION}
            and capabilities.policies["llm-token-limit"].reason == "unsupportedTier"
        )
        if enforcement is None and not unmetered:
            raise ValidationError("Token enforcement is required for this publication.")
        require_supported_limits(
            capabilities,
            required_limit_policies(enforcement, counter_key_effective=True),
            boundary=boundary,
        )

    async def _require_known_deployment(
        self, actor: Actor, endpoint: ModelEndpoint, deployment_name: str
    ) -> ObservedModelDeployment | DeclaredDeployment:
        if endpoint.declares_deployments():
            declared = endpoint.declared(deployment_name)
            if declared is None:
                raise ValidationError(
                    "Declare this deployment on the endpoint before publishing it. MOSAIC can't "
                    "list the deployments of an endpoint it reaches with an API key.",
                    details={
                        "modelEndpointId": endpoint.id,
                        "deploymentName": deployment_name,
                        "declared": sorted(
                            item.deployment_name for item in endpoint.declared_deployments
                        ),
                    },
                )
            return declared
        deployments = await self._endpoints.list_observed_for_endpoint(
            ObservedModelDeployment,
            actor.tenant_id,
            endpoint.id,
            "observedModelDeployment",
        )
        if not deployments:
            raise ConflictError(
                "MOSAIC has not read the deployments on this endpoint yet. Sync it first.",
                details={"modelEndpointId": endpoint.id},
            )
        match = next(
            (item for item in deployments if item.deployment_name == deployment_name), None
        )
        if match is None:
            raise ValidationError(
                "MOSAIC has not observed that deployment on this endpoint.",
                details={
                    "modelEndpointId": endpoint.id,
                    "deploymentName": deployment_name,
                    "observed": sorted(item.deployment_name for item in deployments),
                },
            )
        return match

    async def update(self, actor: Actor, target_id: str, request: PublicationUpdate) -> Publication:
        async with publication_lock(self._repository, actor.tenant_id, target_id):
            return await self._update(actor, target_id, request)

    async def _update(
        self, actor: Actor, target_id: str, request: PublicationUpdate
    ) -> Publication:
        publication = await self.get_publication(actor, target_id)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before editing it")
        if (
            "governed_access" in request.model_fields_set
            and request.governed_access is None
            and (publication.governed_access is not None or publication.applied_access is not None)
        ):
            raise ValidationError(
                "Governed access cannot be cleared. Disable keys and Entra independently instead."
            )
        changes = request.model_dump(exclude_unset=True, by_alias=False)
        changes = {
            key: value for key, value in changes.items()
            if value is not None or key == "enforcement"
        }
        if not changes:
            return publication
        settings = request.governed_access or publication.governed_access
        gateway = await self._load_gateway(actor, publication.gateway_id)
        if (
            "enforcement" in changes and request.enforcement != publication.enforcement
            and not publication_blockers(
                publication.provider,
                protection=(
                    publication.private_backend.protection if publication.private_backend else None
                ),
            )
        ):
            capabilities = await publication_policy_capabilities(
                self._endpoints, publication, gateway
            )
            if request.enforcement is None:
                self._require_enforcement_fit(None, capabilities)
            else:
                require_supported_limits(
                    capabilities,
                    changed_limit_policies(
                        required_limit_policies(
                            publication.enforcement, counter_key_effective=settings is None
                        ),
                        required_limit_policies(
                            request.enforcement, counter_key_effective=settings is None
                        ),
                    ),
                )
        validate_cloud_access(gateway.azure_cloud, settings)
        if publication.is_self_hosted() and (settings is None or settings.keys_enabled):
            raise ValidationError("Self-hosted publishing does not support caller keys.")
        if settings:
            changes["subscription_required"] = not settings.entra_enabled
        updated = Publication.model_validate(
            {
                **publication.model_dump(by_alias=False),
                **changes,
                "etag": publication.etag,
                # Editing intent invalidates any approved plan. Clearing the reference is what makes
                # a later apply fail loudly rather than quietly applying superseded changes.
                "last_plan_id": None,
                "last_plan_digest": None,
                "status": (
                    PublicationStatus.DRAFT
                    if publication.status == PublicationStatus.PLANNED
                    else publication.status
                ),
                "updated_at": utc_now(),
            }
        )
        return await self._repository.save_publication(
            updated, self._audit(actor, "publication.updated", updated.id)
        )

    async def delete(self, actor: Actor, target_id: str) -> None:
        async with publication_lock(self._repository, actor.tenant_id, target_id):
            await self._delete(actor, target_id)

    async def _delete(self, actor: Actor, target_id: str) -> None:
        publication = await self.get_publication(actor, target_id)
        if publication.may_own_gateway_state():
            raise ConflictError(
                "This publication still owns resources in API Management. Unpublish it first so "
                "MOSAIC can remove them, rather than forgetting they exist.",
                details={
                    "id": publication.id,
                    "resources": [item.name for item in publication.created_resources()],
                },
            )
        await require_removable_record(
            self._repository, self._self_hosted_evidence, self._counted_calls,
            self._client_factory, publication,
        )
        await self._repository.delete_publication(
            publication, self._audit(actor, "publication.removed", publication.id)
        )

    async def link_model_api(self, actor: Actor, publication_id: str) -> ModelApi:
        """Explicitly adopt a successfully published API, never an arbitrary imported API."""

        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self.get_publication(actor, publication_id)
            gateway = await self._load_gateway(actor, publication.gateway_id)
            if (
                publication.status != PublicationStatus.PUBLISHED
                or publication.access_state in {"applying", "unknown"}
                or not self._owns(publication, PublishedResourceKind.API, publication.api_name)
            ):
                raise ConflictError("Only an owned, successfully published API can be linked")
            client = self._client_factory(gateway.arm_resource())
            if await client.get_api(publication.api_name) is None:
                raise ConflictError("The publication's owned API no longer exists in the gateway")
            return await self._materialize_model_api(actor, publication)

    async def _materialize_model_api(self, actor: Actor, publication: Publication) -> ModelApi:
        """Record the published API in the catalog, linked to its publication.

        A model's class counts only for its record's creation time (ADR 0058). So a record that's
        there is replaced only as it was read, and a new one is made only while there's none.
        Written over a removal, a record would get its old class back. Written over an import, it
        would lose the class given since. If the record changed, this reads it once more and
        decides again.
        """

        if not self._owns(publication, PublishedResourceKind.API, publication.api_name):
            raise ConflictError("MOSAIC cannot materialize an API it does not own")
        try:
            saved = await self._save_linked_model_api(actor, publication)
        except _CatalogRecordChanged:
            saved = await self._save_linked_model_api(actor, publication)
        current = await self.get_publication(actor, publication.id)
        await self._repository.record_publication_state(
            current.model_copy(update={"model_api_id": saved.id, "updated_at": utc_now()})
        )
        return saved

    async def _link_before_unpublish(self, actor: Actor, publication: Publication) -> None:
        """Link the API's catalog record and this publication, if either doesn't name the other.

        An unlinked record counts as an import, which the gateway serves whatever MOSAIC does. So
        people would still be offered the model after its API is gone. And a grant finds its
        publication only when both name each other, so without that it couldn't show as revoked.
        An Apply can leave either side out, and so can importing the API again after its record
        was removed.
        """

        if not self._owns(publication, PublishedResourceKind.API, publication.api_name):
            return
        record = await self._repository.get_model_api(
            actor.tenant_id,
            model_api_id(actor.tenant_id, publication.gateway_id, publication.api_name),
        )
        if record is None or record.publication_id not in {None, publication.id}:
            return
        if record.publication_id is None:
            try:
                await self._repository.replace_model_api(
                    record.model_copy(
                        update={"publication_id": publication.id, "updated_at": utc_now()}
                    ),
                    self._audit(actor, "modelApi.publicationLinked", record.id, "modelApi"),
                )
            except ConflictError as exc:
                raise ConflictError(
                    "Someone changed this model's catalog entry just now, so nothing was "
                    "unpublished. Try again.",
                    details={"id": publication.id, "reason": "modelApiChanged"},
                ) from exc
        # Checked even if the record was linked already: a stop between the two saves leaves that.
        await self._link_publication(actor, publication, record.id)

    async def _link_publication(self, actor: Actor, publication: Publication, record: str) -> None:
        current = await self.get_publication(actor, publication.id)
        if current.model_api_id != record:
            await self._repository.record_publication_state(
                current.model_copy(update={"model_api_id": record, "updated_at": utc_now()})
            )

    async def _save_linked_model_api(self, actor: Actor, publication: Publication) -> ModelApi:
        record_id = model_api_id(actor.tenant_id, publication.gateway_id, publication.api_name)
        existing = await self._repository.get_model_api(actor.tenant_id, record_id)
        if existing and existing.publication_id not in {None, publication.id}:
            raise ConflictError("This model API already belongs to a different publication")
        changes: dict[str, Any] = {
            "publication_id": publication.id,
            "display_name": publication.display_name,
            "path": publication.api_path,
            "protocols": ["https"],
            "subscription_required": publication.subscription_required,
            "operation_count": len(operations_for(publication)),
            "product_names": sorted(
                set(existing.product_names if existing else []) | {publication.product_name}
            ),
            "updated_at": utc_now(),
        }
        if publication.provider == ModelProvider.AWS_BEDROCK:
            changes["cost_telemetry"] = "aggregateOnly"
        event = self._audit(actor, "modelApi.publicationLinked", record_id, "modelApi")
        try:
            if existing:
                return await self._repository.replace_model_api(
                    existing.model_copy(update=changes), event
                )
            return await self._repository.create_model_api(
                ModelApi(
                    id=record_id,
                    tenant_id=actor.tenant_id,
                    gateway_id=publication.gateway_id,
                    api_name=publication.api_name,
                    ai_kind=(
                        AiBackendKind.ANTHROPIC
                        if serves_from_anthropic(publication)
                        else AiBackendKind.AZURE_OPENAI
                        if publication.provider == ModelProvider.AZURE_OPENAI
                        else AiBackendKind.AZURE_AI_FOUNDRY
                    ),
                    ai_signals=["Published and owned by MOSAIC"],
                    imported_by=actor.object_id,
                    **changes,
                ),
                event,
            )
        except ConflictError as exc:
            raise _CatalogRecordChanged(exc.message) from exc

    async def publishable_models(self, actor: Actor, gateway_id: str) -> list[PublishableModel]:
        gateway = await self._load_gateway(actor, gateway_id)
        endpoints = await self._endpoints.list_endpoints(actor.tenant_id)
        publications = {
            item.model_endpoint_id + "|" + item.deployment_name: item
            for item in await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
        }
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        candidates: list[PublishableModel] = []
        for endpoint in endpoints:
            if (
                endpoint.provider == ModelProvider.OPENAI_COMPATIBLE
                and not endpoint.compatible_chat
            ):
                continue
            deployments: list[ObservedModelDeployment | DeclaredDeployment]
            if endpoint.declares_deployments():
                deployments = list(endpoint.declared_deployments)
            else:
                deployments = list(
                    await self._endpoints.list_observed_for_endpoint(
                        ObservedModelDeployment,
                        actor.tenant_id,
                        endpoint.id,
                        "observedModelDeployment",
                    )
                )
            runtime = next(
                (item for item in endpoint.runtime_access if item.gateway_id == gateway_id), None
            )
            for deployment in deployments:
                existing = publications.get(f"{endpoint.id}|{deployment.deployment_name}")
                api_name, api_path = suggested_names(endpoint.name, deployment.deployment_name)
                fit = self._fit(endpoint, deployment, gateway)
                bedrock_reason = (
                    standalone_reason(endpoint, deployment.deployment_name, gateway)
                    if endpoint.is_bedrock() else None
                )
                capabilities = deployment_policy_capabilities(gateway, endpoint, deployment)
                token_capability = capabilities.policies["llm-token-limit"]
                unmetered = (
                    fit.api_shape == ApiShape.ANTHROPIC_MESSAGES
                    and capabilities.tier in {GatewayTier.CLASSIC, GatewayTier.CONSUMPTION}
                    and token_capability.reason == "unsupportedTier"
                )
                policy_fit = token_capability.support == CapabilitySupport.AVAILABLE or unmetered
                verdict = permits(catalog, gateway.environment, endpoint.environment)
                observed = deployment if isinstance(deployment, ObservedModelDeployment) else None
                other_environment = endpoint.is_governed_external() and (
                    not endpoint.environment or endpoint.environment != gateway.environment
                )
                private = endpoint.self_hosted
                other_gateway = private is not None and private.gateway_id != gateway.id
                candidates.append(
                    PublishableModel(
                        model_endpoint_id=endpoint.id,
                        endpoint_name=endpoint.name,
                        provider=endpoint.provider,
                        deployment_name=deployment.deployment_name,
                        model_name=deployment.model_name,
                        model_version=deployment.model_version,
                        model_format=observed.model_format if observed else None,
                        model_publisher=observed.model_publisher if observed else None,
                        capability=fit.capability,
                        api_shape=fit.api_shape,
                        publishable=(
                            fit.publishable and policy_fit and bedrock_reason is None
                            and not other_environment and not other_gateway
                        ),
                        reviewable=(
                            endpoint.needs_gateway_proof() and fit.api_shape is not None
                            and not other_environment and not other_gateway
                            and verdict.level != VerdictLevel.BLOCKED
                        ),
                        unpublishable_reason=bedrock_reason or fit.unpublishable_reason or (
                            token_capability.message if not policy_fit
                            else "This model server is approved for a self-hosted gateway of "
                            "another API Management service." if other_gateway
                            else "A model outside Azure is published only through a gateway in the "
                            "same environment as its endpoint." if other_environment
                            else None
                        ),
                        token_limits_supported=(
                            token_capability.support == CapabilitySupport.AVAILABLE
                        ),
                        token_limits_note=(
                            token_capability.message
                            if token_capability.support != CapabilitySupport.AVAILABLE else None
                        ),
                        policy_capabilities=capabilities,
                        publication_id=existing.id if existing else None,
                        publication_status=existing.status if existing else None,
                        suggested_api_name=api_name,
                        suggested_api_path=api_path,
                        runtime_access=(
                            runtime_access_view(runtime) if runtime is not None else None
                        ),
                        environment_verdict=verdict,
                        declared=observed is None,
                        self_hosted_runtime_id=private.runtime_id if private else None,
                    )
                )
        candidates.sort(key=lambda item: (item.endpoint_name.casefold(), item.deployment_name))
        return candidates

    async def plan(self, actor: Actor, target_id: str) -> PublishPlan:
        async with publication_lock(self._repository, actor.tenant_id, target_id):
            return await self._plan(actor, target_id)

    async def _plan(self, actor: Actor, target_id: str) -> PublishPlan:
        publication = await self.get_publication(actor, target_id)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before replanning")
        endpoint = await self._load_endpoint(actor, publication.model_endpoint_id)
        external = endpoint.is_governed_external()
        self._require_own_sign_in(endpoint)
        await self._refuse_billing_rule(publication, endpoint)
        if _external_blockers(endpoint):
            return await self._plan_external(actor, publication, endpoint)
        publication = _with_endpoint_settings(publication, endpoint)
        gateway = await self._load_gateway(actor, publication.gateway_id)
        if external:
            self._require_external_environment(endpoint, gateway)
        self._require_writable(gateway)
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        gateway = await self._refreshed(client, publication, endpoint, gateway, boundary="plan")
        runtime = await self._runtime(actor, publication, gateway, endpoint)
        inherited = await self._inherited_review(client, publication, endpoint, gateway, runtime)
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        environment_fingerprint = compatibility_fingerprint(
            catalog, gateway.environment, endpoint.environment
        )

        backend = await self._backend(publication, endpoint, gateway)
        origin = backend.origin
        snapshot, access_warnings = await self._access_snapshot(publication, gateway)
        policy = self._policy(publication, snapshot, runtime, backend)
        self._require_policy_fit(
            publication, policy,
            await publication_policy_capabilities(self._endpoints, publication, gateway),
            boundary="plan",
        )
        await self._reject_collisions(actor, publication, gateway, client)
        runtime_review, runtime_snapshot, runtime_steps = (
            await self._review_runtime(
                publication, gateway, runtime, client, backend, policy, snapshot, actor.object_id
            )
            if runtime is not None else (None, None, [])
        )

        if snapshot:
            steps = await self._governed_steps(publication, snapshot, client, resource)
            if runtime_steps:
                activation = next(i for i, step in enumerate(steps) if step.stage == "activate")
                steps[activation:activation] = runtime_steps
            live = await client.get_api(publication.api_name)
            key_names = (
                (live.get("properties") or {}).get("subscriptionKeyParameterNames")
                if live
                else None
            )
            if key_names and (
                not isinstance(key_names, dict)
                or any(
                    key_names.get(kind, default) != default
                    for kind, default in DEFAULT_SUBSCRIPTION_KEY_NAMES.items()
                )
            ):
                access_warnings.append(
                    "This API's customized subscription key names will be reset to "
                    "Ocp-Apim-Subscription-Key (header) and subscription-key (query). "
                    "Callers must use these governed defaults."
                )
        else:
            steps = []
            for item in _desired_resources(publication):
                existed = await self._exists(client, publication, item)
                steps.append(
                    PublishPlanStep(
                        kind=item.kind,
                        name=item.name,
                        action=PublishAction.UPDATE if existed else PublishAction.CREATE,
                        reason=self._reason(item, existed=existed),
                        resource_id=f"{resource.canonical}/{item.segment}",
                        existed=existed,
                    )
                )

        digest = publication_digest(
            publication, policy, origin, snapshot, environment_fingerprint=environment_fingerprint,
            key_secret=backend.key_secret, inherited_policies=inherited,
        )
        plan = PublishPlan(
            id=new_id("publishplan"),
            tenant_id=actor.tenant_id,
            publication_id=publication.id,
            gateway_id=gateway.id,
            steps=steps,
            facets=policy.facets,
            policy_content_sha256=policy.content_sha256,
            digest=self._runtime_digest(digest, runtime_snapshot, runtime_steps, publication),
            warnings=(self._warnings(publication, gateway, endpoint) if runtime is None else [
                "Only the selected local ingress may serve this API. Streaming token counts are "
                "estimates; counters do not synchronize across gateways.",
                *self._private_warnings(publication, runtime, runtime_review),
            ]) + [
                *([verdict.reason] if verdict.level == VerdictLevel.WARNING else []),
                *access_warnings,
            ],
            runtime_review=runtime_review,
            runtime_snapshot=runtime_snapshot,
            executable=True if endpoint.needs_gateway_proof() else None,
            execution_checks=_execution_checks(endpoint),
            actor_object_id=actor.object_id,
            access_snapshot=snapshot,
            previous_access_version=(
                publication.applied_access.version if publication.applied_access else None
            ),
        )
        plan.review = build_review(publication, plan, snapshot)
        await self._repository.save_publish_plan(plan)
        await self._repository.record_publication_state(
            publication.model_copy(
                update={
                    "status": (
                        publication.status
                        if publication.status == PublicationStatus.PUBLISHED
                        else PublicationStatus.PLANNED
                    ),
                    "last_plan_id": plan.id,
                    "last_plan_digest": plan.digest,
                    "updated_at": utc_now(),
                }
            )
        )
        return plan

    async def _refreshed(
        self,
        client: ApimClient,
        publication: Publication,
        endpoint: ModelEndpoint,
        gateway: Gateway,
        *,
        boundary: PolicyBoundary,
    ) -> Gateway:
        """The gateway as it is now, once the publication's limits still fit it.

        An endpoint without a key is reached as the gateway's own identity, so that is read again
        too, even while nobody has access.
        """

        settings = publication.governed_access
        serves = settings is None or settings.keys_enabled or settings.entra_enabled
        keyless = endpoint.ticks_gateways()
        if serves or keyless:
            gateway = await refresh_policy_gateway(client, gateway, identity=keyless)
        # A draft could be saved without limits while it waited for its proof.
        if serves and (settings is None or endpoint.needs_gateway_proof()):
            self._require_enforcement_fit(
                publication.enforcement,
                await publication_policy_capabilities(self._endpoints, publication, gateway),
                boundary=boundary,
            )
        return gateway

    async def _plan_external(
        self, actor: Actor, publication: Publication, endpoint: ModelEndpoint
    ) -> PublishPlan:
        """Review saved intent without probing providers, secrets, directory or gateway state."""
        gateway = await self._load_gateway(actor, publication.gateway_id)
        if endpoint.is_governed_external():
            self._require_external_environment(endpoint, gateway)
        publication = _with_endpoint_settings(publication, endpoint)
        _require_covered_gateway(endpoint, gateway)
        # Refuses a private server on any gateway but the approved one, blocked or not.
        runtime = await self._runtime(actor, publication, gateway, endpoint)
        private = publication.private_backend
        deployment = await self._require_known_deployment(
            actor, endpoint, publication.deployment_name
        )
        if not isinstance(deployment, DeclaredDeployment) or (
            deployment.api_shape != publication.api_shape
        ):
            raise ValidationError("The draft no longer matches its exact declared API contract")
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        credential = (
            await self._endpoints.get_credential(
                actor.tenant_id, endpoint.credential_reference_id
            ) if endpoint.credential_reference_id else None
        )
        blockers = list(_external_blockers(endpoint))
        labels = _VERTEX_FIELD_LABELS
        if endpoint.vertex is not None:
            routes = [
                vertex_operation_url(
                    endpoint.vertex.project_id, publication.deployment_name, streaming=stream
                ) for stream in (False, True)
            ]
            authentication = (
                "Keyless sign-in to Google"
                if endpoint.vertex.auth_mode == "workloadIdentityFederation"
                else "A stored Google credential"
            )
            configuration = endpoint.vertex.model_dump(mode="json")
        elif endpoint.is_keyless_anthropic():
            routes = [f"{ANTHROPIC_ORIGIN}/v1{route}" for route in PREFIXED_ROUTES.values()]
            authentication = "Keyless sign-in to Anthropic"
            labels = _ANTHROPIC_FIELD_LABELS
            sign_in = publication.anthropic_sign_in
            configuration = (
                sign_in.model_dump(mode="json", exclude_none=True) if sign_in is not None else {}
            )
        elif endpoint.is_keyless_openai():
            routes = [custom_operation_url(str(endpoint.endpoint))]
            authentication = "Keyless sign-in to OpenAI"
            labels = _OPENAI_FIELD_LABELS
            configuration = (
                publication.open_ai_sign_in.model_dump(mode="json")
                if publication.open_ai_sign_in is not None
                else {}
            )
        elif private is not None:
            routes = [admit_private_chat_url(str(endpoint.endpoint)).base_url + CHAT_PATH]
            authentication = _PROTECTION_LABELS[private.protection]
            configuration = private.model_dump(mode="json")
        elif endpoint.compatible_chat or endpoint.is_openai_api():
            routes = [custom_operation_url(str(endpoint.endpoint))]
            authentication = "API key from Key Vault"
            configuration = {"compatibleChat": True}
        else:
            raise ValidationError("Native Vertex configuration is missing")
        if endpoint.uses_backend_key() and credential is None:
            blockers.append("The saved credential reference is missing; no secret was read.")
        fingerprint = compatibility_fingerprint(
            catalog, gateway.environment, endpoint.environment
        )
        intent = {
            "contractVersion": CONTRACT_VERSION,
            "publication": publication.model_dump(mode="json", exclude={
                "etag", "updated_at", "status", "last_plan_id", "last_plan_digest",
            }),
            "routes": routes,
            "configuration": configuration,
            "credentialSecretUri": str(credential.secret_uri) if credential else None,
            "gateway": gateway.id,
            "gatewayResource": gateway.azure_resource_id,
            "environmentFingerprint": fingerprint,
            "blockers": blockers,
        }
        digest = hashlib.sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()
        review = review_snapshot(publication, None)
        review.fields.extend([
            ReviewField(key="external/environment", category="Routing",
                        label="Environment", value=endpoint.environment or "Unassigned"),
            ReviewField(key="external/authMode", category="Authentication",
                        label="How the gateway signs in", value=authentication),
            ReviewField(key="external/contractVersion", category="Routing",
                        label="Request format version", value=CONTRACT_VERSION),
            ReviewField(key="external/gateway", category="Routing",
                        label="Gateway record", value=gateway.id),
            ReviewField(key="external/credential", category="Authentication",
                        label="Credential record",
                        value=endpoint.credential_reference_id or "None: no key is stored"),
        ])
        for key, value in configuration.items():
            if (label := labels.get(key)) is not None:
                review.fields.append(ReviewField(
                    key=f"external/configuration/{key}", category="Authentication",
                    label=label, value=str(value),
                ))
        if private is not None and runtime is not None:
            approval = endpoint.self_hosted.approval if endpoint.self_hosted else None
            review.fields.extend([
                ReviewField(key="external/server", category="Routing",
                            label="Model server", value=_SERVER_LABELS[private.server]),
                ReviewField(key="external/privateAddress", category="Routing",
                            label="Approved address", value=private.address),
                ReviewField(key="external/runtime", category="Routing",
                            label="Self-hosted gateway", value=runtime.gateway_name),
            ])
            if approval is not None:
                review.fields.append(ReviewField(
                    key="external/approved", category="Routing", label="Address approved",
                    value=approval.approved_at.date().isoformat(),
                ))
            if private.client_certificate_id is not None:
                review.fields.append(ReviewField(
                    key="external/clientCertificate", category="Authentication",
                    label="Client certificate in API Management",
                    value=private.client_certificate_id,
                ))
        second_route = (
            "Token counting goes to" if endpoint.is_keyless_anthropic() else "Streamed calls go to"
        )
        for index, route in enumerate(routes):
            review.fields.append(ReviewField(
                key=f"external/routes/{index}", category="Routing",
                label="Calls go to" if index == 0 else second_route,
                value="POST " + route,
            ))
        settings = publication.governed_access
        if settings is not None:
            review.fields.extend([
                ReviewField(key="external/callerKeys", category="Authentication",
                            label="Callers can use a key",
                            value="Yes" if settings.keys_enabled else "No"),
                ReviewField(key="external/callerEntra", category="Authentication",
                            label="Callers can use a Microsoft Entra token",
                            value="Yes" if settings.entra_enabled else "No"),
            ])
        plan = PublishPlan(
            id=new_id("publishplan"), tenant_id=actor.tenant_id,
            publication_id=publication.id, gateway_id=gateway.id, digest=digest,
            executable=False, execution_blocked_reasons=blockers, steps=[],
            execution_checks=_execution_checks(endpoint),
            actor_object_id=actor.object_id,
            warnings=[
                *(
                    [
                        *publication_notices(endpoint),
                        *anthropic_federation.sign_in_notices(gateway),
                    ]
                    if endpoint.is_keyless_anthropic()
                    else _openai_warnings(endpoint, gateway)
                    if endpoint.is_openai_api()
                    else [_leaves_azure_notice(endpoint)]
                    if runtime is None or private is None
                    else self._private_warnings(publication, runtime)
                ),
                "This review read MOSAIC's saved settings only. It didn't check the gateway, the "
                "key, the provider or the model.",
                *blockers,
            ],
            review=PlanReview(
                baseline="new" if not publication.applied_access else "partial",
                target=review,
                impact=[
                    "This review changed nothing in API Management, and nobody gained or lost "
                    "access.",
                    "Grants for this model take effect only after it's applied.",
                ],
            ),
        )
        await self._repository.save_publish_plan(plan)
        await self._repository.record_publication_state(publication.model_copy(update={
            "status": (
                publication.status if publication.status == PublicationStatus.PUBLISHED
                else PublicationStatus.PLANNED
            ),
            "last_plan_id": plan.id, "last_plan_digest": plan.digest, "updated_at": utc_now(),
        }))
        return plan

    @staticmethod
    def _policy(
        publication: Publication, snapshot: ModelAccessSnapshot | None,
        runtime: SelfHostedGateway | None = None,
        backend: _Backend | None = None,
    ) -> PublicationPolicy:
        name, url = (backend.endpoint_name, backend.origin) if backend else (None, None)
        if snapshot is None:
            if publication.is_self_hosted():
                raise ValidationError("Self-hosted publishing requires a governed access snapshot.")
            return render_publication_policy(publication, endpoint_name=name, backend_url=url)
        if runtime is not None and any(
            grant.enabled and grant.subject.kind != EntitlementSubjectKind.USER
            for grant in snapshot.grants
        ):
            raise ValidationError("This self-hosted profile supports only direct user grants.")
        from mosaic_api.integrations.access_policy import render_governed_policy

        return render_governed_policy(
            publication, snapshot, self_hosted_gateway=runtime.gateway_name if runtime else None,
            endpoint_name=name, backend_url=url,
        )

    async def _runtime(
        self, actor: Actor, publication: Publication, gateway: Gateway, endpoint: ModelEndpoint
    ) -> SelfHostedGateway | None:
        if not publication.is_self_hosted() or publication.runtime_target is None:
            self._refuse_managed_private(endpoint)
            return None
        runtime = await require_runtime(self._repository, gateway, publication.runtime_target)
        fit = self._fit(
            endpoint,
            await self._require_known_deployment(actor, endpoint, publication.deployment_name),
            gateway,
        )
        await self._require_runtime_profile(
            gateway, runtime, endpoint, replace(fit, api_shape=publication.api_shape),
            publication.governed_access,
        )
        return runtime

    @staticmethod
    def _runtime_items(
        publication: Publication, runtime: SelfHostedGateway
    ) -> tuple[_Resource, _Resource]:
        marker = binding_name(publication)
        return (
            _Resource(PublishedResourceKind.PUBLICATION_BINDING, marker, f"namedValues/{marker}"),
            _Resource(
                PublishedResourceKind.GATEWAY_API, runtime.gateway_name,
                gateway_api_segment(runtime.gateway_name, publication.api_name),
            ),
        )

    async def _review_runtime(
        self, publication: Publication, gateway: Gateway, runtime: SelfHostedGateway,
        client: ApimClient, backend: _Backend, policy: PublicationPolicy,
        snapshot: ModelAccessSnapshot | None, actor_object_id: str,
    ) -> tuple[SelfHostedRuntimeReview, AppliedSelfHostedRuntime | None, list[PublishPlanStep]]:
        child = await client.get_self_hosted_gateway(runtime.gateway_name)
        if child is None:
            raise ConflictError("The selected self-hosted gateway no longer exists in APIM.")
        child_candidate(gateway, child, expected_name=runtime.gateway_name)
        await self._reject_foreign_links(publication, gateway, runtime, client)
        await self._check_chat_operations(publication, client, publication.resources)
        binding, association = self._runtime_items(publication, runtime)
        live_binding = await client.get_named_value(binding.name)
        live_association = await client.get_gateway_api(runtime.gateway_name, publication.api_name)
        if live_binding is not None and not matching_binding(
            live_binding, binding_value(publication, runtime.gateway_name)
        ):
            raise ConflictError("The APIM publication binding has drifted or is unowned.")
        steps = []
        for item, observed, reason in (
            (binding, live_binding, "Record the model deployment and selected runtime in APIM."),
            (association, live_association, "Attach this API to the selected self-hosted gateway."),
        ):
            exact = f"{gateway.arm_resource().canonical}/{item.segment}"
            owned = any(
                row.created_by_mosaic and row.kind == item.kind and row.resource_id == exact
                for row in publication.resources
            )
            if (observed is not None) != owned:
                raise ConflictError("An unowned or missing APIM runtime resource prevents review.")
            steps.append(PublishPlanStep(
                kind=item.kind, name=item.name, resource_id=exact, existed=owned,
                action=PublishAction.NO_CHANGE if owned else PublishAction.CREATE,
                reason="Retain the existing owned resource." if owned else reason, stage="policy",
            ))
        permissions = await client.effective_permissions()
        inherited = await client.get_service_policy(strict=True)
        scope = self._runtime_scope(publication, runtime, backend, inherited)
        qualification = await qualify(
            self._self_hosted_evidence, publication, snapshot, actor_object_id, scope,
            rules=runtime_rules(publication),
            limits=policy_limits(policy.fragment_xml, policy.api_policy_xml), gone=runtime.gone,
        )
        blockers = list(qualification.blockers)
        private = publication.private_backend
        certificate = (
            certificate_state(
                private.client_certificate_id,
                await client.get_client_certificate(private.client_certificate_id), utc_now(),
            )
            if private is not None and private.client_certificate_id is not None else None
        )
        if certificate is not None and certificate.problem is not None:
            blockers.insert(0, certificate.problem)
        if not simple_service_policy(inherited):
            blockers.insert(0, "Custom parent policy is outside the first self-hosted profile.")
        if not runtime.image_digest:
            blockers.insert(0, "Record the running image digest before qualifying it.")
        if not all(arm_permits(permissions or [], action) for action in RUNTIME_ACTIONS):
            blockers.insert(0, "APIM association and binding permissions are unconfirmed.")
        parent_origin = str(gateway.capabilities.gateway_url).rstrip("/").lower()
        if runtime.ingress_origin == parent_origin:
            blockers.insert(0, "The registered ingress is the parent Azure-managed ingress.")
        operation = governed_operations(publication)[0]
        operation_path = f"/{publication.api_path.strip('/')}/{operation.url_template.lstrip('/')}"
        review = SelfHostedRuntimeReview(
            runtime_id=runtime.id, gateway_name=runtime.gateway_name,
            image_version=runtime.image_version, ingress_origin=runtime.ingress_origin,
            parent_name=gateway.name, parent_resource_id=gateway.arm_resource().canonical,
            parent_ingress=(str(gateway.capabilities.gateway_url).rstrip("/")
                            if gateway.capabilities.gateway_url else None),
            api_name=publication.api_name, association_id=steps[1].resource_id,
            binding_id=steps[0].resource_id,
            operation_path=operation_path,
            api_version=None if private else SELF_HOSTED_CHAT_API_VERSION, blockers=blockers,
            stage=qualification.stage, narrowing=qualification.narrowing,
            applied_stage=(
                publication.applied_runtime.stage
                if publication.applied_runtime and publication.access_state == "applied" else None
            ),
            checks=qualification.checks, limits=qualification.limits,
            observed_limits=qualification.observed_limits,
            private_backend=private, client_certificate=certificate,
        )
        applied = (
            None if blockers
            else applied_runtime_snapshot(
                runtime, scope, qualification, actor_object_id,
                protection=private.protection if private else None,
            )
        )
        return review, applied, steps

    @staticmethod
    def _runtime_scope(
        publication: Publication, runtime: SelfHostedGateway,
        backend: _Backend, inherited: str | None,
    ) -> str:
        # Not the policy itself: it can only be measured once applied, and it changes with every
        # grant. The plan digest pins it, and the kinds of limit it uses are checked separately.
        private = publication.private_backend
        return fingerprint({
            "runtime": runtime_fingerprint(runtime), "rules": runtime_rules(publication),
            "origin": backend.origin, "publication": publication.id,
            "apiPath": publication.api_path,
            "inheritedPolicy": inherited,
            "binding": binding_value(publication, runtime.gateway_name),
            **({"privateBackend": private.model_dump(mode="json")} if private else {}),
        })

    @staticmethod
    def _runtime_digest(
        digest: str, snapshot: AppliedSelfHostedRuntime | None,
        steps: list[PublishPlanStep], publication: Publication,
    ) -> str:
        if not publication.is_self_hosted():
            return digest
        return fingerprint({
            "intent": digest,
            "qualification": snapshot.model_dump(mode="json") if snapshot else None,
            "writes": [step.model_dump(mode="json") for step in steps],
        })

    async def _reject_foreign_links(
        self, publication: Publication, gateway: Gateway, runtime: SelfHostedGateway,
        client: ApimClient, *, include_selected: bool = False,
    ) -> None:
        selected_seen = False
        for row in await client.list_self_hosted_gateways():
            child = child_candidate(gateway, row)
            selected = child.gateway_name.casefold() == runtime.gateway_name.casefold()
            selected_seen = selected_seen or selected
            if selected and not include_selected:
                continue
            if await client.get_gateway_api(child.gateway_name, publication.api_name) is not None:
                raise ConflictError("This API is also attached to a different or unowned runtime.")
        # A gateway resource that was deleted took its links with it.
        if not selected_seen and runtime.gone is None:
            raise ConflictError("The APIM gateway inventory does not include the selected runtime.")

    @staticmethod
    async def _check_chat_operations(
        publication: Publication, client: ApimClient, owned: list[PublishedResource],
        *, require_chat: bool = False,
    ) -> None:
        api = await client.get_api(publication.api_name)
        if api is None and not require_chat:
            return
        properties = api.get("properties") if api else None
        if not isinstance(properties, dict) or properties.get("serviceUrl"):
            raise ConflictError("The self-hosted API configuration could not be verified.")
        expected = governed_operations(publication)[0]
        operations = await client.list_operations(publication.api_name, strict=True)
        resource_id = (
            f"{client.resource.canonical}/apis/{publication.api_name}/operations/{expected.name}"
        )
        if len(operations) > 1 or (require_chat and len(operations) != 1):
            raise ConflictError("The self-hosted API must expose only the reviewed Chat operation.")
        for operation in operations:
            observed = operation.get("properties")
            if (
                operation.get("name") != expected.name or not isinstance(observed, dict)
                or observed.get("method") != expected.method
                or observed.get("urlTemplate") != expected.url_template
                or not any(
                    item.created_by_mosaic and item.kind == PublishedResourceKind.API_OPERATION
                    and item.name == expected.name and item.resource_id == resource_id
                    for item in owned
                )
            ):
                raise ConflictError("The self-hosted API has an unknown or unowned operation.")
            if await client.get_operation_policy(
                publication.api_name, expected.name, strict=True
            ) is not None:
                raise ConflictError("An operation policy overrides the reviewed runtime guard.")

    @staticmethod
    def _require_policy_fit(
        publication: Publication,
        policy: PublicationPolicy,
        capabilities: GatewayPolicyCapabilities,
        *,
        boundary: PolicyBoundary,
    ) -> None:
        emitted = required_emitted_policies(policy.fragment_xml, policy.api_policy_xml)
        configured = (
            required_limit_policies(
                publication.enforcement,
                counter_key_effective=publication.governed_access is None,
            )
            if any(requirement.policy == "llm-token-limit" for requirement in emitted)
            else ()
        )
        require_supported_limits(capabilities, (*configured, *emitted), boundary=boundary)

    async def _backend(
        self, publication: Publication, endpoint: ModelEndpoint, gateway: Gateway
    ) -> _Backend:
        """Where the published API forwards to, and for a key endpoint, which secret it sends.

        The secret is read from the endpoint's credential reference each time, so pointing the
        endpoint at another secret is picked up by the next plan, and approving it is a review of
        its own because the digest covers it.
        """

        self._require_external_execution(endpoint)
        if gateway.azure_cloud != endpoint.azure_cloud:
            raise ValidationError(
                "A gateway and its model backend must be in the same Azure cloud."
            )
        if government_key_refused(gateway, endpoint):
            raise ValidationError(
                "Government model backends require the gateway's managed identity."
            )
        origin = (
            admit_private_chat_url(str(endpoint.endpoint)).base_url
            if endpoint.self_hosted is not None
            else standalone_backend_url(publication.api_shape, str(endpoint.endpoint))
        )
        if publication.backend_key_name is None:
            if endpoint.uses_backend_key():
                raise ConflictError(
                    "This publication authenticates with the gateway's managed identity, but its "
                    "endpoint is reached with an API key. Remove the publication and publish the "
                    "model again.",
                    details={"publicationId": publication.id, "modelEndpointId": endpoint.id},
                )
            if is_vertex(publication):
                if publication.vertex != endpoint.vertex:
                    raise ConflictError(
                        "This endpoint's Google settings changed after the model was published. "
                        "Remove the publication and publish the model again.",
                        details={"publicationId": publication.id},
                    )
                self._require_sign_in_identity(gateway)
            _require_covered_gateway(endpoint, gateway)
            return _Backend(origin, endpoint.name)
        self._require_key_identity(gateway)
        credential = (
            await self._endpoints.get_credential(
                endpoint.tenant_id, endpoint.credential_reference_id
            )
            if endpoint.uses_backend_key() and endpoint.credential_reference_id
            else None
        )
        if credential is None:
            raise ConflictError(
                "MOSAIC can't find the Key Vault secret this endpoint's API key is in. Set the "
                "endpoint's Key Vault secret URI, then plan again.",
                details={"publicationId": publication.id, "modelEndpointId": endpoint.id},
            )
        try:
            secret = KeyVaultSecretId.parse(str(credential.secret_uri))
        except ValueError:
            raise ConflictError(
                "The endpoint's Key Vault secret URI isn't a Key Vault secret identifier. Set it "
                "again, then plan again.",
                details={"publicationId": publication.id, "modelEndpointId": endpoint.id},
            ) from None
        if checks_vault_cloud(endpoint):
            require_vault_cloud(secret, endpoint.azure_cloud)
        return _Backend(origin, endpoint.name, secret.versionless)

    async def _inherited_review(
        self, client: ApimClient, publication: Publication,
        endpoint: ModelEndpoint, gateway: Gateway, runtime: SelfHostedGateway | None = None,
    ) -> str | None:
        """A digest of the policies around a publication that owns its own backend forward.

        Its API policy replaces the inherited forward, so a customer rule there would be dropped
        without this check. Every other publication inherits and gets None.
        """

        subject = (
            "OpenAI-compatible" if is_external_chat(publication)
            else "Vertex AI" if is_vertex(publication) else "Bedrock"
        )
        if is_external_chat(publication) or is_vertex(publication):
            declared = endpoint.declared(publication.deployment_name)
            if declared is None or declared.api_shape != publication.api_shape:
                raise ValidationError(
                    "This model is no longer declared on its endpoint. Declare it again, then "
                    "review the publication."
                )
        elif is_standalone(publication):
            reason = standalone_reason(endpoint, publication.deployment_name, gateway)
            if reason:
                raise ValidationError(reason)
            if publication.governed_access is None:
                raise ValidationError("Standalone Bedrock publication requires governed access.")
            declared = endpoint.declared(publication.deployment_name)
            if declared is None or declared.api_shape != ApiShape.ANTHROPIC_MESSAGES:
                raise ValidationError(
                    "Declare the Bedrock model with the Anthropic Messages shape."
                )
        else:
            return None
        snapshot = publication.applied_access
        expected: tuple[str, ...] = (
            self._policy(
                # What the gateway runs signs in as it was applied, not as the endpoint says now.
                publication.model_copy(update={"open_ai_sign_in": snapshot.open_ai_sign_in}),
                snapshot,
                runtime,
                _Backend(str(endpoint.endpoint), endpoint.name),
            ).api_policy_xml
            if snapshot else DENY_ALL_POLICY,
        )
        if (
            publication.access_state == "failed"
            and snapshot is not None
            and not snapshot.settings.keys_enabled
            and not snapshot.settings.entra_enabled
            and not any(grant.enabled for grant in snapshot.grants)
            and self._owns(publication, PublishedResourceKind.API, publication.api_name)
        ):
            expected += (DENY_ALL_POLICY,)
        return await inherited_policy_digest(
            client, publication, expected_api_policies=expected,
            subject=subject,
        )

    async def _access_snapshot(
        self, publication: Publication, gateway: Gateway, *,
        boundary: PolicyBoundary = "plan",
    ) -> tuple[ModelAccessSnapshot | None, list[str]]:
        settings = publication.governed_access
        validate_cloud_access(gateway.azure_cloud, settings)
        if settings is None:
            if publication.applied_access is not None:
                raise ValidationError(
                    "An applied governed publication cannot return to legacy mode"
                )
            return None, []
        if self._directory is None or self._entitlements is None:
            raise ValidationError("Governed access repositories are not configured")
        if gateway.capabilities.ai_gateway_policies == CapabilitySupport.UNAVAILABLE:
            raise ValidationError("This gateway does not support the required AI gateway policies")
        if publication.model_api_id is None and publication.created_resources():
            raise ConflictError(
                "Link this existing publication to its model API before planning governed access",
                details={"publicationId": publication.id},
            )
        warnings = [
            "This is a publication-wide batch: every direct grant and authentication-method change "
            "listed in this snapshot will be applied together. Group and other-resource grants "
            "remain desired-state only.",
            "Existing generic, product, all-API and all-access keys will not authorize this API. "
            "The legacy bootstrap subscription is suspended when present.",
            "Governed key authentication uses Ocp-Apim-Subscription-Key (header) or "
            "subscription-key (query); each apply explicitly enforces these parameter names.",
        ]
        grants: list[ModelAccessGrant] = []
        pools: dict[str, AppliedCostCenterPool] = {}
        if publication.model_api_id is not None:
            model = await self._repository.get_model_api(
                publication.tenant_id, publication.model_api_id
            )
            if (
                model is None
                or model.publication_id != publication.id
                or model.gateway_id != publication.gateway_id
                or model.api_name != publication.api_name
                or model.id
                != model_api_id(publication.tenant_id, publication.gateway_id, publication.api_name)
            ):
                raise ConflictError("The publication has no trustworthy model API association")
            entitlements = await self._entitlements.list_entitlements(
                publication.tenant_id, resource_id=model.id
            )
            book = await load_book(self._cost_centers, publication.tenant_id)
            saw_security_group_grant = False
            for entitlement in entitlements:
                if entitlement.resource.kind != "modelApi" or entitlement.subject.kind == "group":
                    warnings.append(
                        f"Grant {entitlement.id} is not a supported direct model grant and will "
                        "not be enforced by this apply."
                    )
                    continue
                is_security_group = (
                    entitlement.subject.kind == EntitlementSubjectKind.SECURITY_GROUP
                )
                saw_security_group_grant = saw_security_group_grant or is_security_group
                principal = await self._directory.get_principal(
                    publication.tenant_id, entitlement.subject.id
                )
                intent = cost_center_intent(entitlement, principal, book)
                if intent is None:
                    # Charged to a cost center MOSAIC no longer has, so it can't be charged at
                    # all: it stays out rather than charge nobody.
                    warnings.append(
                        f"Grant {entitlement.id}'s cost center no longer exists; it is excluded "
                        "from runtime access."
                    )
                    continue
                charged = book.get(entitlement.cost_center_id)
                if not custom_grant_supported(
                    entitlement,
                    intent,
                    azure_cloud=gateway.azure_cloud,
                    settings=settings,
                    group_claims_enabled=self._security_group_claims,
                ):
                    warnings.append(
                        f"Grant {entitlement.id}'s custom cost-center authentication is not "
                        "supported; it is excluded from runtime access."
                    )
                    continue
                if (
                    entitlement.managed_by != "costCenterAutomatic"
                    and charged is not None
                    and charged.recheck_pending(entitlement.id, entitlement.subject.id)
                ):
                    # Its subject may have lost the right to charge the cost center, and MOSAIC
                    # hasn't finished checking: it stays out rather than outlive that right.
                    warnings.append(
                        f"Grant {entitlement.id} is waiting for MOSAIC to check that its subject "
                        f"may still charge {charged.name} ({charged.code}); it is excluded from "
                        "runtime access until then. Open the cost center and choose Check grants "
                        "again."
                    )
                    continue
                enforcement = effective_enforcement(entitlement, intent)
                if entitlement.enabled:
                    capabilities = await publication_policy_capabilities(
                        self._endpoints, publication, gateway, resource=entitlement.resource
                    )
                    requirements = required_limit_policies(enforcement)
                    if intent.pool is not None:
                        requirements += pooled_limit_policies(
                            intent.pool.monthly_tokens, intent.pool.monthly_calls,
                            field_prefix="costCenter.limits.pool",
                        )
                    require_supported_limits(capabilities, requirements, boundary=boundary)
                if (
                    entitlement.enabled
                    and
                    publication.enforcement is None
                    and enforcement is not None
                    and enforcement.tokens is not None
                ):
                    # Granting access without the token limits an administrator set would widen
                    # it, so the grant stays out until its limits fit what the gateway can apply.
                    warnings.append(
                        f"Grant {entitlement.id} sets token limits, itself or through its cost "
                        "center's per-person limits, which this gateway can't apply to this "
                        "publication; it is excluded from runtime access. Use call limits "
                        "instead."
                    )
                    continue
                if (
                    entitlement.enabled
                    and
                    publication.enforcement is None
                    and intent.pool is not None
                    and intent.pool.monthly_tokens is not None
                ):
                    warnings.append(
                        f"Grant {entitlement.id}'s cost center pools tokens on this model, which "
                        "this gateway can't meter; it is excluded from runtime access until the "
                        "pool counts calls instead."
                    )
                    continue
                if principal is None or entitlement.subject.kind != subject_kind_for(
                    principal.kind
                ):
                    warnings.append(
                        f"Grant {entitlement.id} has a missing or mismatched principal; it is "
                        "excluded from runtime access."
                    )
                    continue
                if is_security_group and not settings.entra_enabled:
                    warning = (
                        "Grants to security groups need Entra access. Turn on Entra sign-in for "
                        "this model to apply them."
                    )
                    if warning not in warnings:
                        warnings.append(warning)
                    continue
                grants.append(
                    ModelAccessGrant(
                        entitlement_id=entitlement.id,
                        subject=entitlement.subject,
                        object_id=(
                            principal.object_id.casefold()
                            if is_security_group
                            else principal.object_id
                        ),
                        display_name=principal.label or principal.object_id,
                        subscription_name=(
                            None
                            if is_security_group
                            else model_access_subscription_name(
                                publication.tenant_id, publication.id, entitlement.id
                            )
                        ),
                        enabled=entitlement.enabled,
                        enforcement=enforcement,
                        limits_source="grant" if entitlement.enforcement else "costCenter",
                        intent_digest=entitlement_intent_digest(entitlement, principal, intent),
                        cost_center_id=intent.cost_center_id,
                        cost_center_code=intent.code,
                        default_cost_center=intent.default_for_subject,
                        granted_at=entitlement.created_at,
                        keys_allowed=intent.keys_allowed,
                        revoked=entitlement.revocation is not None,
                        required_cost_center_group_id=intent.required_cost_center_group_id,
                        attribution=intent.attribution,
                    )
                )
                if intent.pool is not None:
                    pools[intent.cost_center_id] = AppliedCostCenterPool(
                        cost_center_id=intent.cost_center_id,
                        cost_center_code=intent.code,
                        monthly_tokens=intent.pool.monthly_tokens,
                        monthly_calls=intent.pool.monthly_calls,
                    )
            if saw_security_group_grant and not self._security_group_claims:
                warnings.append(
                    "Group claims aren't configured for this deployment, so the gateway can't "
                    "match grants to security groups."
                )
            if overlap := group_overlap_warning(grant for grant in grants if grant.enabled):
                warnings.append(overlap)
        included = {grant.entitlement_id for grant in grants}
        if publication.applied_access:
            grants.extend(
                grant.model_copy(update={"enabled": False})
                for grant in publication.applied_access.grants
                if grant.entitlement_id not in included
            )
        grants.sort(key=lambda grant: grant.entitlement_id)
        return (
            ModelAccessSnapshot(
                version=publication.applied_access.version + 1 if publication.applied_access else 1,
                azure_cloud=gateway.azure_cloud,
                settings=settings,
                audience=self._runtime_audience if gateway.azure_cloud == "commercial" else None,
                publication_enforcement=publication.enforcement,
                grants=grants,
                pools=sorted(pools.values(), key=lambda pool: pool.cost_center_id),
                tags=applied_tags(
                    await load_tags(self._cost_centers, publication.tenant_id),
                    grants,
                    tokens=settings.entra_enabled,
                    resource=(
                        EntitlementResource(kind="modelApi", id=publication.model_api_id)
                        if publication.model_api_id is not None
                        else None
                    ),
                ),
                open_ai_sign_in=publication.open_ai_sign_in,
            ),
            warnings,
        )

    @staticmethod
    def _owns(publication: Publication, kind: PublishedResourceKind, name: str) -> bool:
        return any(
            item.kind == kind and item.name == name and item.created_by_mosaic
            for item in publication.resources
        )

    async def _governed_steps(
        self,
        publication: Publication,
        snapshot: ModelAccessSnapshot,
        client: ApimClient,
        resource: ApimResourceId,
    ) -> list[PublishPlanStep]:
        steps: list[PublishPlanStep] = []
        base: dict[tuple[PublishedResourceKind, str], PublishPlanStep] = {}
        # First of all: every governed policy reads the gateway's blocked lists. See ADR 0023.
        steps.extend(await gate_plan_steps(client, resource))
        for item in _desired_resources(publication):
            exists = await self._exists(client, publication, item)
            if exists and not self._owns(publication, item.kind, item.name):
                raise ConflictError(
                    f"MOSAIC does not own {item.kind} {item.name}; governed access will not "
                    "replace customer resources or policy.",
                    details={"kind": str(item.kind), "name": item.name},
                )
            base[(item.kind, item.name)] = PublishPlanStep(
                kind=item.kind,
                name=item.name,
                action=PublishAction.UPDATE if exists else PublishAction.CREATE,
                reason=self._reason(item, existed=exists),
                resource_id=f"{resource.canonical}/{item.segment}",
                existed=exists,
                stage="prepare",
            )

        api = base[(PublishedResourceKind.API, publication.api_name)]
        api_policy = base[(PublishedResourceKind.API_POLICY, "policy")]
        if api.existed:
            steps.append(
                api_policy.model_copy(
                    update={
                        "stage": "prepare",
                        "reason": "Temporarily deny all calls while this model-wide batch applies.",
                    }
                )
            )
        if publication.backend_key_name is not None:
            # Before anything that names it: the fragment's key header refers to it.
            steps.append(base[(PublishedResourceKind.NAMED_VALUE, publication.backend_key_name)])
        steps.append(base[(PublishedResourceKind.BACKEND, publication.backend_name)])
        steps.append(
            api.model_copy(
                update={
                    "reason": "Require a subscription until the governed policy is installed, "
                    "and reset key parameter names to Ocp-Apim-Subscription-Key/subscription-key."
                }
            )
        )
        if publication.is_self_hosted() and not api.existed:
            steps.append(api_policy.model_copy(update={
                "stage": "prepare", "reason": "Install deny-all before exposing any operation.",
            }))

        grants = {
            grant.subscription_name: grant
            for grant in snapshot.grants
            if grant.subscription_name is not None
        }
        subscription_names = set(grants)
        subscription_names.update(
            item.name
            for item in publication.resources
            if item.kind == PublishedResourceKind.SUBSCRIPTION and item.created_by_mosaic
        )
        subscriptions: list[PublishPlanStep] = []
        deletions: list[PublishPlanStep] = []
        for name in sorted(subscription_names):
            live = await client.get_subscription(name)
            if live is not None and not self._owns(
                publication, PublishedResourceKind.SUBSCRIPTION, name
            ):
                raise ConflictError(
                    "The planned subscription already exists without MOSAIC ownership",
                    details={"subscriptionName": name},
                )
            if live is not None:
                self._validate_subscription_scope(publication, resource, name, live)
            grant = grants.get(name)
            # Keys are created on request, by a grant's holder or an administrator, and never by
            # an apply. A grant without one keeps none; the policy already knows its name, so a
            # key created later works without another apply.
            if live is None:
                continue
            if grant is not None and grant.revoked:
                deletions.append(
                    PublishPlanStep(
                        kind=PublishedResourceKind.SUBSCRIPTION,
                        name=name,
                        action=PublishAction.DELETE,
                        reason=(
                            f"Delete the key of grant {grant.entitlement_id}, revoked when its "
                            "subject left its cost center."
                        ),
                        resource_id=f"{resource.canonical}/subscriptions/{name}",
                        existed=True,
                        entitlement_id=grant.entitlement_id,
                        stage="prepare",
                    )
                )
                continue
            step = PublishPlanStep(
                kind=PublishedResourceKind.SUBSCRIPTION,
                name=name,
                action=PublishAction.UPDATE,
                reason=(
                    f"Suspend the key of grant {grant.entitlement_id} while access is applied."
                    if grant
                    else "Retire this publication's legacy or obsolete subscription."
                ),
                resource_id=f"{resource.canonical}/subscriptions/{name}",
                existed=True,
                entitlement_id=grant.entitlement_id if grant else None,
                subscription_state="suspended",
                stage="prepare",
            )
            subscriptions.append(step)
        steps.extend(deletions)
        steps.extend(subscriptions)
        for item in _desired_resources(publication):
            if item.kind in {
                PublishedResourceKind.NAMED_VALUE,
                PublishedResourceKind.API,
                PublishedResourceKind.BACKEND,
                PublishedResourceKind.API_POLICY,
            }:
                continue
            step = base[(item.kind, item.name)]
            if item.kind == PublishedResourceKind.POLICY_FRAGMENT:
                step = step.model_copy(update={"stage": "policy"})
            steps.append(step)
        steps.append(
            api_policy.model_copy(
                update={
                    "stage": "policy",
                    "reason": "Install the reviewed, fail-closed access policy.",
                }
            )
        )
        steps.append(
            api.model_copy(
                update={
                    "stage": "activate",
                    "reason": (
                        "Allow token-only calls after installing the reviewed authorization policy."
                        if snapshot.settings.entra_enabled
                        else "Keep subscription authentication required."
                    ),
                }
            )
        )
        for step in subscriptions:
            grant = grants.get(step.name)
            if grant and grant.enabled and grant.keys_allowed and snapshot.settings.keys_enabled:
                steps.append(
                    step.model_copy(
                        update={
                            "stage": "activate",
                            "subscription_state": "active",
                            "reason": f"Activate key access for grant {grant.entitlement_id}.",
                        }
                    )
                )
        return steps

    @staticmethod
    def _validate_subscription_scope(
        publication: Publication, resource: ApimResourceId, name: str, live: dict[str, Any]
    ) -> None:
        properties = live.get("properties") or {}
        relative = (
            f"/products/{publication.product_name}"
            if name == publication.subscription_name
            else f"/apis/{publication.api_name}"
        )
        expected = {relative.casefold(), f"{resource.canonical}{relative}".casefold()}
        if str(properties.get("scope", "")).rstrip("/").casefold() not in expected:
            raise ConflictError(
                "The managed subscription's live scope changed. Resolve it before applying.",
                details={"subscriptionName": name},
            )

    @staticmethod
    def _reason(item: _Resource, *, existed: bool) -> str:
        subject = {
            PublishedResourceKind.NAMED_VALUE: (
                "the named value API Management reads the model endpoint's API key through, from "
                "Key Vault"
            ),
            PublishedResourceKind.POLICY_FRAGMENT: "the MOSAIC enforcement fragment",
            PublishedResourceKind.BACKEND: "the backend pointing at the model endpoint",
            PublishedResourceKind.BACKEND_POOL: "the backend pool that balances the members",
            PublishedResourceKind.API: "the API that fronts this model",
            PublishedResourceKind.API_OPERATION: f"the {item.name} operation",
            PublishedResourceKind.API_POLICY: "the API policy that includes the fragment",
            PublishedResourceKind.PRODUCT: "the product that carries this API",
            PublishedResourceKind.PRODUCT_API: "the link between the product and the API",
            PublishedResourceKind.SUBSCRIPTION: "the subscription callers authenticate with",
        }[item.kind]
        return f"{'Replace' if existed else 'Create'} {subject}."

    @staticmethod
    def _private_warnings(
        publication: Publication, runtime: SelfHostedGateway,
        review: SelfHostedRuntimeReview | None = None,
    ) -> list[str]:
        """What an administrator should know about a model server on their own network."""

        private = publication.private_backend
        if private is None:
            return []
        return [
            private_boundary_notice(private.address, runtime.gateway_name),
            *chat_plan_notes(publication),
            *certificate_warnings(review.client_certificate if review else None, utc_now()),
        ]

    @staticmethod
    def _warnings(publication: Publication, gateway: Gateway, endpoint: ModelEndpoint) -> list[str]:
        """Report what an administrator should know without blocking a legitimate publish.

        A gateway that cannot yet call the endpoint is a real problem, but it is fixed with a role
        assignment MOSAIC cannot make, and refusing to publish would not bring that assignment any
        closer. The published API would return 401 from the model rather than silently misbehave.
        """

        warnings: list[str] = []
        if endpoint.is_bedrock():
            warnings.extend(standalone_notes(publication))
        if endpoint.is_anthropic_api():
            if endpoint.azure_cloud == "government":
                if not endpoint.is_keyless_anthropic():
                    # The keyless notices below say where requests go themselves.
                    warnings.append(provider_leaves_government_notice(endpoint))
                warnings.append(CALL_LIMITS_ONLY)
            warnings.extend(publication_notices(endpoint))
        if endpoint.is_keyless_anthropic():
            warnings.extend(anthropic_federation.sign_in_notices(gateway))
        if endpoint.is_governed_external():
            warnings.extend(
                _openai_warnings(endpoint, gateway)
                if endpoint.is_openai_api()
                else [_leaves_azure_notice(endpoint)]
            )
            warnings.extend(
                VERTEX_PLAN_NOTES if is_vertex(publication) else chat_plan_notes(publication)
            )
        runtime = next(
            (item for item in endpoint.runtime_access if item.gateway_id == gateway.id), None
        )
        if endpoint.ticks_gateways():
            # Its notices already say that only the gateway's first call can tell.
            pass
        elif runtime is None:
            warnings.append(
                "MOSAIC has not evaluated whether this gateway can call the model endpoint. "
                "Re-check the endpoint's runtime access to find out before relying on this API."
            )
        elif readiness_freshness(runtime) != ReadinessFreshness.CURRENT:
            warnings.append(
                "The saved gateway access check is not current. Run Check access on the "
                "endpoint before relying on its recorded result."
            )
        elif not runtime.can_invoke:
            warnings.append(
                runtime.message
                or (
                    "This gateway is not known to have the role it needs to call the model "
                    "endpoint, so published requests may be rejected by the model."
                )
            )
        if (
            not publication.subscription_required
            and publication.governed_access is None
            and publication.enforcement is not None
        ):
            warnings.append(
                "This API does not require a subscription, so the token limit counts every "
                "caller together rather than per subscription."
            )
        note = token_limits_note(publication.api_shape, gateway.capabilities.sku_name)
        if note is not None and publication.enforcement is None:
            warnings.append(note)
        if publication.shape_version != CURATED_SHAPE_VERSION:
            warnings.append(
                f"This publication was authored against operation shape "
                f"{publication.shape_version}; MOSAIC now ships {CURATED_SHAPE_VERSION}."
            )
        return warnings

    async def _reject_collisions(
        self, actor: Actor, publication: Publication, gateway: Gateway, client: ApimClient
    ) -> None:
        """Refuse to take over an API or path MOSAIC did not create.

        Replacing somebody else's API because its name matched is the single most destructive thing
        this feature could do, and it would look like success.
        """

        owned_apis = {
            item.name
            for item in publication.resources
            if item.kind == PublishedResourceKind.API and item.created_by_mosaic
        }
        live_api = await client.get_api(publication.api_name)
        if live_api is not None and publication.api_name not in owned_apis:
            raise ConflictError(
                "An API with this name already exists in the gateway and MOSAIC did not create "
                "it. Choose a different name rather than replacing it.",
                details={"apiName": publication.api_name, "gatewayId": gateway.id},
            )
        for item in _desired_resources(publication):
            if item.kind not in {
                PublishedResourceKind.NAMED_VALUE,
                PublishedResourceKind.POLICY_FRAGMENT,
                PublishedResourceKind.API_POLICY,
            }:
                continue
            if await self._exists(client, publication, item) and not self._owns(
                publication, item.kind, item.name
            ):
                raise ConflictError(
                    "MOSAIC will not replace customer resources or policy it does not own",
                    details={"kind": str(item.kind), "name": item.name},
                )
        observed = await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway.id, "observedApi"
        )
        wanted = publication.api_path.strip("/").casefold()
        clash = next(
            (
                item
                for item in observed
                if item.path.strip("/").casefold() == wanted and item.name not in owned_apis
            ),
            None,
        )
        if clash is not None:
            raise ConflictError(
                "Another API in this gateway is already served at that path.",
                details={"apiPath": publication.api_path, "conflictingApi": clash.name},
            )

    async def _exists(self, client: ApimClient, publication: Publication, item: _Resource) -> bool:
        match item.kind:
            case PublishedResourceKind.NAMED_VALUE:
                return await client.get_named_value(item.name) is not None
            case PublishedResourceKind.POLICY_FRAGMENT:
                return await client.get_policy_fragment_resource(item.name) is not None
            case PublishedResourceKind.BACKEND | PublishedResourceKind.BACKEND_POOL:
                return await client.get_backend(item.name) is not None
            case PublishedResourceKind.API:
                return await client.get_api(item.name) is not None
            case PublishedResourceKind.API_OPERATION:
                return await client.get_api_operation(publication.api_name, item.name) is not None
            case PublishedResourceKind.API_POLICY:
                return await client.get_api_policy(publication.api_name) is not None
            case PublishedResourceKind.API_OPERATION_POLICY:
                return (
                    await client.get_operation_policy(publication.api_name, item.name) is not None
                )
            case PublishedResourceKind.PRODUCT:
                return await client.get_product(item.name) is not None
            case PublishedResourceKind.PRODUCT_API:
                linked = await client.list_product_apis(publication.product_name)
                return any(entry.get("name") == publication.api_name for entry in linked)
            case PublishedResourceKind.SUBSCRIPTION:
                return await client.get_subscription(item.name) is not None
            case _:
                raise ConflictError("This resource requires exact runtime ownership verification.")

    async def apply(
        self,
        actor: Actor,
        target_id: str,
        plan_id: str | None = None,
        *,
        authorize: Callable[[], Awaitable[None]] | None = None,
    ) -> PublishRun:
        """Run a reviewed plan. ``authorize`` may still refuse once every check has passed."""

        owner = new_id("publishrun")
        await self._repository.acquire_publication_lock(actor.tenant_id, target_id, owner)
        self._active.add(target_id)
        try:
            return await self._apply_locked(actor, target_id, plan_id, owner, authorize)
        except BaseException:
            self._active.discard(target_id)
            await release_if_held(self._repository, actor.tenant_id, target_id, owner)
            raise

    async def _apply_locked(
        self,
        actor: Actor,
        target_id: str,
        plan_id: str | None,
        owner: str,
        authorize: Callable[[], Awaitable[None]] | None,
    ) -> PublishRun:
        publication = await self.get_publication(actor, target_id)
        endpoint = await self._load_endpoint(actor, publication.model_endpoint_id)
        self._require_external_execution(endpoint)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before applying")
        await self._refuse_billing_rule(publication, endpoint)
        publication = _with_endpoint_settings(publication, endpoint)
        gateway = await self._load_gateway(actor, publication.gateway_id)
        external = endpoint.is_governed_external()
        if external:
            self._require_external_environment(endpoint, gateway)
        self._require_writable(gateway)
        client = self._client_factory(gateway.arm_resource())
        gateway = await self._refreshed(client, publication, endpoint, gateway, boundary="apply")
        runtime = await self._runtime(actor, publication, gateway, endpoint)
        inherited = await self._inherited_review(client, publication, endpoint, gateway, runtime)

        resolved = plan_id or publication.last_plan_id
        if not resolved:
            raise ConflictError(
                "Plan this publication before applying it, so the changes are reviewed first.",
                details={"id": publication.id},
            )
        plan = await self._repository.get_publish_plan(actor.tenant_id, resolved)
        if plan is None or plan.target != "model" or plan.publication_id != publication.id:
            raise NotFoundError("Publish plan was not found", details={"id": resolved})
        if plan.executable is False or plan.execution_blocked_reasons:
            raise ValidationError(
                "This offline review cannot be applied.",
                details={"executionBlockedReasons": plan.execution_blocked_reasons},
            )
        if plan.operation != "publish" or any(
            step.action == PublishAction.DELETE
            # A publish plan deletes only a revoked grant's key, before it applies anything else.
            and not (step.kind == PublishedResourceKind.SUBSCRIPTION and step.stage == "prepare")
            for step in plan.steps
        ):
            # Plans saved before unpublishing was planned carry no operation, only delete steps.
            raise ConflictError(
                "That plan unpublishes this model, and apply runs only publish plans. Re-plan "
                "the publication to publish it.",
                details={"planId": plan.id, "operation": "unpublish"},
            )

        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        environment_fingerprint = compatibility_fingerprint(
            catalog, gateway.environment, endpoint.environment
        )
        backend = await self._backend(publication, endpoint, gateway)
        snapshot, _ = await self._access_snapshot(publication, gateway, boundary="apply")
        policy = self._policy(publication, snapshot, runtime, backend)
        self._require_policy_fit(
            publication, policy,
            await publication_policy_capabilities(self._endpoints, publication, gateway),
            boundary="apply",
        )
        runtime_snapshot: AppliedSelfHostedRuntime | None = None
        runtime_steps: list[PublishPlanStep] = []
        if runtime is not None:
            review, runtime_snapshot, runtime_steps = await self._review_runtime(
                publication, gateway, runtime, client, backend, policy, snapshot, actor.object_id
            )
            if (
                runtime_snapshot is None or plan.runtime_snapshot != runtime_snapshot
                or plan.runtime_review is None or plan.runtime_review.blockers
            ):
                raise ConflictError(
                    "The selected self-hosted runtime is not verified for this reviewed plan.",
                    details={"blockers": review.blockers, "reason": "localGatewayNotReady"},
                )
            approved_steps = [step for step in plan.steps if step.kind in EXACT_RUNTIME_RESOURCES]
            if approved_steps != runtime_steps:
                raise ConflictError("The reviewed gateway association or binding has changed.")
        digest = publication_digest(
            publication, policy, backend.origin, snapshot,
            environment_fingerprint=environment_fingerprint, key_secret=backend.key_secret,
            inherited_policies=inherited,
        )
        reviewed_digest = self._runtime_digest(digest, runtime_snapshot, runtime_steps, publication)
        if reviewed_digest != plan.digest:
            raise ConflictError(
                "This publication changed after the plan was produced. Re-plan it and review the "
                "new changes before applying.",
                details={"planId": plan.id, "planDigest": plan.digest},
            )
        if not snapshot and not _follows_create_order(plan.steps):
            raise ConflictError(
                "This plan does not create resources in the order MOSAIC now uses, so API "
                "Management could reject a step that names a resource not created yet. Re-plan "
                "this publication and review the new order before applying.",
                details={"planId": plan.id},
            )

        if authorize is not None:
            await authorize()
        if endpoint.ticks_gateways():
            # An administrator can untick the gateway while the checks above run.
            latest = await self._load_endpoint(actor, publication.model_endpoint_id)
            _require_covered_gateway(latest, gateway)
            openai_federation.require_reviewed_sign_in(publication, latest)
            # Billing can't take a saved endpoint's rule, but an API from before it checked could.
            await self._refuse_billing_rule(publication, latest)
        run = self._claim(actor, publication, plan, owner)
        # If an operator released this lock meanwhile, stop before anything is saved.
        await self._assert_lock(publication, run)
        await save_new_run(self._repository, run)
        await self._mark_applying(publication, run.id)
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        if snapshot:
            self._spawn(
                self._run_governed_apply(publication, gateway, client, plan, policy, backend, run,
                                         runtime=runtime)
            )
        else:
            self._spawn(self._run_apply(publication, gateway, client, plan, policy, backend, run))
        return run

    async def plan_unpublish(self, actor: Actor, target_id: str) -> PublishPlan:
        """Plan what unpublishing removes and whose access it ends, without removing anything.

        The plan lists every resource MOSAIC created, in the order unpublish deletes them, and
        carries the access the gateway applied last, so an administrator sees who loses access
        before confirming. It changes nothing on the publication. Unpublish runs only such a plan,
        and only while :func:`unpublish_digest` still matches it.
        """

        async with publication_lock(self._repository, actor.tenant_id, target_id):
            publication = await self.get_publication(actor, target_id)
            gateway = await self._load_gateway(actor, publication.gateway_id)
            self._require_writable(gateway)
            removals = self._unpublish_removals(publication)
            plan = PublishPlan(
                id=new_id("publishplan"),
                tenant_id=actor.tenant_id,
                publication_id=publication.id,
                operation="unpublish",
                gateway_id=gateway.id,
                digest=unpublish_digest(publication),
                steps=[self._removal_step(publication, item) for item in removals],
                warnings=self._unpublish_warnings(publication),
                actor_object_id=actor.object_id,
                access_snapshot=publication.applied_access,
                runtime_snapshot=publication.applied_runtime,
            )
            plan.review = build_review(publication, plan, publication.applied_access)
            await self._repository.save_publish_plan(plan)
            return plan

    async def unpublish(
        self, actor: Actor, target_id: str, plan_id: str | None = None
    ) -> PublishRun:
        """Run a reviewed unpublish plan: exactly its steps, and only if it still matches."""

        if not plan_id:
            raise ConflictError(
                "Review what unpublishing removes before you unpublish. Plan the unpublish, check "
                "the resources and grants it lists, then unpublish that plan.",
                details={"id": target_id, "reason": "planRequired"},
            )
        owner = new_id("publishrun")
        await self._repository.acquire_publication_lock(actor.tenant_id, target_id, owner)
        self._active.add(target_id)
        try:
            return await self._unpublish_locked(actor, target_id, plan_id, owner)
        except BaseException:
            self._active.discard(target_id)
            await release_if_held(self._repository, actor.tenant_id, target_id, owner)
            raise

    async def _unpublish_locked(
        self, actor: Actor, target_id: str, plan_id: str, owner: str
    ) -> PublishRun:
        publication = await self.get_publication(actor, target_id)
        gateway = await self._load_gateway(actor, publication.gateway_id)
        self._require_writable(gateway)
        plan = await self._repository.get_publish_plan(actor.tenant_id, plan_id)
        if (
            plan is None
            or plan.target != "model"
            or plan.operation != "unpublish"
            or plan.publication_id != publication.id
        ):
            raise NotFoundError("Unpublish plan was not found", details={"id": plan_id})
        if unpublish_digest(publication) != plan.digest or (
            publication.is_self_hosted() and plan.runtime_snapshot != publication.applied_runtime
        ):
            raise ConflictError(
                "This publication changed after its unpublish plan was made, so the plan no "
                "longer says what unpublishing removes or who loses access. Review a new plan "
                "before you unpublish.",
                details={"planId": plan.id, "reason": "stalePlan"},
            )
        run = self._claim(actor, publication, plan, owner)
        if publication.is_self_hosted() and publication.runtime_target is not None:
            # Refused before the run is saved, so a missing proof never leaves a lock to recover.
            run.fence_basis = await self._require_fence(
                publication, self._client_factory(gateway.arm_resource()),
                await require_runtime(self._repository, gateway, publication.runtime_target),
            )
        # If an operator released this lock meanwhile, stop before anything is saved.
        await self._assert_lock(publication, run)
        await self._link_before_unpublish(actor, publication)
        await save_new_run(self._repository, run)
        await self._mark_applying(publication, run.id)
        self._spawn(self._run_unpublish(publication, gateway, plan, run))
        return run

    async def _require_fence(
        self, publication: Publication, client: ApimClient, runtime: SelfHostedGateway, *,
        recovering: bool = False,
    ) -> PublishFenceBasis | None:
        return await require_fenced_or_gone(
            self._repository, self._self_hosted_evidence, self._counted_calls, client,
            publication, runtime, recovering=recovering,
        )

    @staticmethod
    def _unpublish_removals(publication: Publication) -> list[PublishedResource]:
        owned = publication.created_resources()
        if not owned:
            raise ConflictError(
                "MOSAIC did not create anything in API Management for this publication, so there "
                "is nothing to remove.",
                details={"id": publication.id},
            )
        order = {kind: index for index, kind in enumerate(CREATE_ORDER)}
        removals = sorted(owned, key=lambda item: order[item.kind], reverse=True)
        if _is_governed(publication):
            # Keep the deny policy attached until the API itself is gone. Removing a policy first
            # can expose the backend under inherited APIM policies while cleanup is still running.
            removals.sort(key=lambda item: (
                0 if item.kind == PublishedResourceKind.GATEWAY_API else
                1 if item.kind == PublishedResourceKind.API else 2
            ))
        return removals

    @staticmethod
    def _removal_step(publication: Publication, item: PublishedResource) -> PublishPlanStep:
        grant = next(
            (
                grant
                for grant in (
                    publication.applied_access.grants if publication.applied_access else []
                )
                if item.kind == PublishedResourceKind.SUBSCRIPTION
                and grant.subscription_name == item.name
            ),
            None,
        )
        return PublishPlanStep(
            kind=item.kind,
            name=item.name,
            action=PublishAction.DELETE,
            reason=_removal_reason(publication, item, grant),
            resource_id=item.resource_id,
            existed=True,
            entitlement_id=grant.entitlement_id if grant else None,
        )

    @staticmethod
    def _unpublish_warnings(publication: Publication) -> list[str]:
        warnings: list[str] = []
        if _is_governed(publication):
            warnings.append(
                "Before it deletes anything, MOSAIC replaces this API's policy with one that "
                "refuses every call, and suspends every grant's subscription, so callers are cut "
                "off first."
            )
        if any(
            item.kind == PublishedResourceKind.PRODUCT and item.name == publication.product_name
            for item in publication.created_resources()
        ):
            warnings.append(
                f"Deleting product {publication.product_name} also deletes every subscription to "
                "it, including any that API Management or another administrator added."
            )
        warnings.extend(
            f"MOSAIC didn't create {_resource_label(publication, item)}, so it stays in API "
            "Management."
            for item in publication.resources
            if not item.created_by_mosaic
        )
        return warnings

    def _claim(
        self, actor: Actor, publication: Publication, plan: PublishPlan, owner: str
    ) -> PublishRun:
        return PublishRun(
            id=owner,
            tenant_id=publication.tenant_id,
            publication_id=publication.id,
            gateway_id=publication.gateway_id,
            plan_id=plan.id,
            plan_digest=plan.digest,
            actor_object_id=actor.object_id,
            access_snapshot=plan.access_snapshot,
            runtime_snapshot=plan.runtime_snapshot,
        )

    def _spawn(self, coroutine: Coroutine[Any, Any, None]) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)

    def _task_finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._task_failures.append(error)

    async def _assert_lock(self, publication: Publication, run: PublishRun) -> None:
        if (
            await self._repository.get_publication_lock(publication.tenant_id, publication.id)
            != run.id
        ):
            raise ConflictError("The publication write lock is no longer owned by this run")

    async def _release_run(self, publication: Publication, run: PublishRun) -> None:
        await self._repository.release_publication_lock(
            publication.tenant_id, publication.id, run.id
        )

    async def _progress(
        self,
        publication: Publication,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
    ) -> None:
        await self._assert_lock(publication, run)
        # The run is saved first, so its own time has to say when that was. A process can die before
        # the publication is saved too, and a proof run made earlier would then still look current.
        await self._repository.save_publish_run(
            run.model_copy(update={"steps": list(results), "updated_at": utc_now()})
        )
        await self._record_state(
            publication,
            status=PublicationStatus.APPLYING,
            resources=resources,
            run_id=run.id,
            error=None,
            applied=False,
        )

    async def _interrupted(
        self, publication: Publication, run: PublishRun, message: str, notes: Sequence[str] = ()
    ) -> None:
        # Best effort diagnostics are not a successful apply. The non-expiring lock remains even
        # if storage is unavailable, so a different instance cannot apply or release credentials.
        try:
            current = await self._repository.get_publish_run(run.tenant_id, run.id) or run
            await self._repository.save_publish_run(
                current.model_copy(
                    update={
                        "status": PublishRunStatus.INTERRUPTED,
                        "errors": [
                            *current.errors,
                            *(
                                note
                                for note in notes
                                if not any(note in error for error in current.errors)
                            ),
                            message,
                        ],
                        "updated_at": utc_now(),
                    }
                )
            )
            current_publication = await self._repository.get_publication(
                publication.tenant_id, publication.id
            )
            if current_publication and current_publication.last_run_id == run.id:
                await self._repository.record_publication_state(
                    current_publication.model_copy(
                        update={
                            "access_state": "unknown",
                            "status": PublicationStatus.FAILED,
                            "last_error": " ".join([*notes, message]),
                            "last_run_id": run.id,
                            "updated_at": utc_now(),
                        }
                    )
                )
        except Exception:
            logger.exception("publish_interruption_not_recorded", publication_id=publication.id)

    async def _run_governed_apply(
        self,
        publication: Publication,
        gateway: Gateway,
        client: ApimClient,
        plan: PublishPlan,
        policy: PublicationPolicy,
        backend: _Backend,
        run: PublishRun,
        *,
        runtime: SelfHostedGateway | None = None,
    ) -> None:
        started = utc_now()
        writer = self._writer_factory(gateway.arm_resource())
        results: list[PublishStepResult] = []
        owned = list(publication.resources)
        failure: str | None = None
        # What the run must say about keys, however recovery ends.
        notes: list[str] = []
        live_model: _LiveModel | None = None
        standing: Standing = "unread"
        # The state of every key MOSAIC created for the model before this run, by name.
        key_states: dict[str, str] = {}
        # Whether anything of the model's own may have changed in API Management.
        touched = False
        items = {(item.kind, item.name): item for item in _desired_resources(publication)}
        try:
            try:
                if runtime is None:
                    live_model, standing = await self._read_live_model(publication, client)
                    key_states = await self._key_states(publication, client)
                for step in plan.steps:
                    await self._assert_lock(publication, run)
                    result = PublishStepResult(
                        kind=step.kind,
                        name=step.name,
                        action=step.action,
                        resource_id=step.resource_id,
                        stage=step.stage,
                    )
                    results.append(result)
                    item = items.get((step.kind, step.name)) or _Resource(
                        step.kind, step.name, f"subscriptions/{step.name}"
                    )
                    write_started = False
                    try:
                        if step.kind in EXACT_RUNTIME_RESOURCES:
                            if runtime is None:
                                raise ConflictError("The plan did not select a local runtime.")
                            await self._apply_runtime_resource(
                                publication, runtime, client, writer, step, result, run,
                                results, owned,
                            )
                            continue
                        if runtime is not None and step.stage == "activate":
                            await self._require_runtime_activation(
                                publication, gateway, runtime, client, backend, policy, run, owned,
                            )
                        if is_blocked_list(step.kind, step.name):
                            # Before any policy that reads it. MOSAIC keeps it for the gateway, so
                            # the publication never owns it, and no rollback deletes it.
                            await ensure_blocked_list(
                                self._blocked_list, client, writer, publication.tenant_id
                            )
                            result.status = PublishStepStatus.SUCCEEDED
                            await self._progress(publication, run, results, owned)
                            continue
                        if step.action == PublishAction.DELETE:
                            touched = True
                            owned = await self._delete_revoked_key(
                                publication, client, writer, step, owned
                            )
                            result.status = PublishStepStatus.SUCCEEDED
                            await self._progress(publication, run, results, owned)
                            continue
                        exists = await self._exists(client, publication, item)
                        current = publication.model_copy(update={"resources": owned})
                        if exists and not self._owns(current, step.kind, step.name):
                            raise ConflictError(
                                f"{step.kind} {step.name} appeared without MOSAIC ownership; "
                                "the reviewed plan cannot overwrite it."
                            )
                        if step.kind == PublishedResourceKind.SUBSCRIPTION and exists:
                            live = await client.get_subscription(step.name)
                            if live is not None:
                                self._validate_subscription_scope(
                                    publication, writer.resource, step.name, live
                                )
                        result.created_by_mosaic = not exists
                        await self._progress(publication, run, results, owned)
                        write_started = touched = True
                        await self._write_governed_step(
                            writer, publication, policy, backend, step, item, plan.access_snapshot
                        )
                        if runtime is not None and step.stage == "activate":
                            await self._require_runtime_activation(
                                publication, gateway, runtime, client, backend, policy, run, owned,
                            )
                        result.status = PublishStepStatus.SUCCEEDED
                        owned = _merge_resources(
                            owned,
                            [
                                PublishedResource(
                                    kind=result.kind,
                                    name=result.name,
                                    resource_id=result.resource_id,
                                    created_by_mosaic=result.created_by_mosaic,
                                )
                            ],
                        )
                        await self._progress(publication, run, results, owned)
                    except Exception as error:
                        result.status = PublishStepStatus.FAILED
                        result.error = str(error)
                        failure = f"{step.kind} {step.name}: {error}"
                        if result.write_outcome == "pending":
                            await self._progress(publication, run, results, owned)
                            actual = publication.model_copy(update={"resources": owned})
                            await self._establish_deny(actual, client, writer)
                            await self._interrupted(
                                publication, run,
                                "The APIM association or binding write is unconfirmed. "
                                "Reconcile exact ownership before releasing this run.",
                            )
                            return
                        if write_started and result.created_by_mosaic:
                            # A failed ARM poll/response is not proof that the create did nothing.
                            # Retain confirmed creation for denial and subsequent reconciliation.
                            if await self._exists(client, publication, item):
                                owned = _merge_resources(
                                    owned,
                                    [
                                        PublishedResource(
                                            kind=result.kind,
                                            name=result.name,
                                            resource_id=result.resource_id,
                                            created_by_mosaic=True,
                                        )
                                    ],
                                )
                        break
                if failure is None:
                    if gateway.azure_cloud == "government":
                        # If this fails, something may let calls past the access policy. The old
                        # policy would be passed in the same way, so it doesn't go back.
                        put_back, live_model = live_model, None
                        await verify_key_runtime(
                            client,
                            publication,
                            repository=self._repository,
                            fragment_xml=policy.fragment_xml,
                            api_policy_xml=policy.api_policy_xml,
                        )
                        live_model = put_back
                    await self._finish_success(
                        publication, run, results, started, access_snapshot=plan.access_snapshot
                    )
            except Exception as error:
                failure = str(error)
            if failure is not None and not touched and runtime is None:
                await self._untouched_failure(
                    publication, run, results, owned, started, failure, live_model, standing
                )
            elif failure is not None:
                if gateway.azure_cloud == "government":
                    notes = [KEYS_NOT_LOOKED_UP]
                    issued, notes = await issued_keys(
                        lambda: self._repository.get_publication(
                            publication.tenant_id, publication.id
                        ),
                        owned,
                        publication.resources,
                    )
                    owned = [*owned, *issued]
                await self._governed_failure(
                    publication, client, writer, run, results, owned, started, failure, backend,
                    live_model, with_new_keys(key_states, owned), notes,
                )
            else:
                await self._release_run(publication, run)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE, notes)
            raise
        except Exception as error:
            await self._interrupted(
                publication, run, f"Apply outcome could not be durably established: {error}", notes
            )
            raise
        finally:
            self._active.discard(publication.id)

    async def _apply_runtime_resource(
        self, publication: Publication, runtime: SelfHostedGateway, client: ApimClient,
        writer: ApimWriter, step: PublishPlanStep, result: PublishStepResult, run: PublishRun,
        results: list[PublishStepResult], owned: list[PublishedResource],
    ) -> None:
        binding, association = self._runtime_items(publication, runtime)
        item = binding if step.kind == binding.kind else association
        if step.resource_id != writer.resource_id(item.segment) or step.name != item.name:
            raise ConflictError("This write does not match the reviewed APIM resource.")
        marker = binding_value(publication, runtime.gateway_name)
        existing = (
            await client.get_named_value(item.name) if item == binding
            else await client.get_gateway_api(
                runtime.gateway_name, publication.api_name
            )
        )
        if step.action == PublishAction.NO_CHANGE:
            if (
                existing is None
                or not any(row.created_by_mosaic and row.kind == step.kind
                           and row.resource_id == step.resource_id for row in owned)
                or (item == binding and not matching_binding(existing, marker))
            ):
                raise ConflictError("The owned APIM resource changed after review.")
            result.write_outcome = "retained"
        else:
            if existing is not None or step.action != PublishAction.CREATE:
                result.write_outcome = "notCreated"
                raise ConflictError("An unowned APIM resource appeared after review.")
            result.write_outcome = "pending"
            await self._progress(publication, run, results, owned)
            status = (
                await writer.create_publication_binding(item.name, marker)
                if item == binding
                else await writer.attach_gateway_api(runtime.gateway_name, publication.api_name)
            )
            if status != 201:
                result.write_outcome = "notCreated"
                raise ConflictError("APIM reported an existing resource; MOSAIC does not own it.")
            result.created_by_mosaic = True
            result.write_outcome = "created"
            owned[:] = _merge_resources(owned, [
                PublishedResource(kind=item.kind, name=item.name, resource_id=step.resource_id,
                                  created_by_mosaic=True)
            ])
        result.status = PublishStepStatus.SUCCEEDED
        await self._progress(publication, run, results, owned)

    async def _require_runtime_activation(
        self, publication: Publication, gateway: Gateway, runtime: SelfHostedGateway,
        client: ApimClient, backend: _Backend, policy: PublicationPolicy, run: PublishRun,
        owned: list[PublishedResource],
    ) -> None:
        choice = publication.runtime_target
        assert choice is not None
        current = await require_runtime(self._repository, gateway, choice)
        inherited = await client.get_service_policy(strict=True)
        scope = self._runtime_scope(publication, current, backend, inherited)
        approved = run.runtime_snapshot
        child = await client.get_self_hosted_gateway(current.gateway_name)
        if child is None:
            raise ConflictError("The selected APIM gateway disappeared before activation.")
        child_candidate(gateway, child, expected_name=current.gateway_name)
        await self._reject_foreign_links(publication, gateway, runtime, client)
        await self._check_chat_operations(publication, client, owned, require_chat=True)
        marker = await client.get_named_value(binding_name(publication))
        value = binding_value(publication, runtime.gateway_name)
        if (
            approved is None
            or approved.runtime_id != current.id
            or approved.ingress_origin != current.ingress_origin
            or approved.runtime_fingerprint != runtime_fingerprint(current)
            or (current.gone is not None and approved.stage != "closed")
            or approved.evidence_scope != scope
            or not simple_service_policy(inherited)
            or await missing_evidence(
                self._self_hosted_evidence, publication.tenant_id, scope,
                approved.required_checks, rules=runtime_rules(publication),
                limits=approved.limits,
            )
            or marker is None or not matching_binding(marker, value)
            or await client.get_gateway_api(runtime.gateway_name, publication.api_name) is None
        ):
            raise ConflictError("APIM binding, association or runtime evidence changed.")
        live_policy = await client.get_api_policy(publication.api_name, strict=True)
        live_fragment = await client.get_policy_fragment(publication.fragment_name, strict=True)
        if not (
            same_policy(live_policy, policy.api_policy_xml)
            and same_policy(live_fragment, policy.fragment_xml)
        ):
            raise ConflictError("The APIM runtime guard did not match the reviewed policy.")

    async def _delete_revoked_key(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        step: PublishPlanStep,
        owned: list[PublishedResource],
    ) -> list[PublishedResource]:
        """Delete a revoked grant's key, which only this publication may own, and forget it."""

        current = publication.model_copy(update={"resources": owned})
        if step.kind != PublishedResourceKind.SUBSCRIPTION or not self._owns(
            current, PublishedResourceKind.SUBSCRIPTION, step.name
        ):
            raise ConflictError(
                "MOSAIC deletes only the keys it created for this publication's grants.",
                details={"subscriptionName": step.name},
            )
        live = await client.get_subscription(step.name)
        if live is not None:
            self._validate_subscription_scope(publication, writer.resource, step.name, live)
            await writer.delete_subscription(step.name)
        return [
            item
            for item in owned
            if not (item.kind == PublishedResourceKind.SUBSCRIPTION and item.name == step.name)
        ]

    async def _write_governed_step(
        self,
        writer: ApimWriter,
        publication: Publication,
        policy: PublicationPolicy,
        backend: _Backend,
        step: PublishPlanStep,
        item: _Resource,
        snapshot: ModelAccessSnapshot | None,
    ) -> None:
        if step.kind == PublishedResourceKind.API_POLICY and step.stage == "prepare":
            await writer.put_api_policy(publication.api_name, DENY_ALL_POLICY)
        elif step.kind == PublishedResourceKind.SUBSCRIPTION:
            grant = (
                next(
                    (
                        grant
                        for grant in snapshot.grants
                        if grant.subscription_name is not None
                        and grant.subscription_name == step.name
                    ),
                    None,
                )
                if snapshot
                else None
            )
            if step.name == publication.subscription_name:
                await writer.put_subscription(
                    step.name,
                    display_name=publication.display_name,
                    product_name=publication.product_name,
                    state="suspended",
                )
            else:
                await writer.put_api_subscription(
                    step.name,
                    display_name=(
                        grant_key_display_name(grant.display_name, grant.cost_center_code)
                        if grant
                        else publication.display_name
                    ),
                    api_name=publication.api_name,
                    state=step.subscription_state or "suspended",
                )
        else:
            effective = publication
            if step.kind == PublishedResourceKind.API and step.stage == "prepare":
                effective = publication.model_copy(update={"subscription_required": True})
            await self._write(writer, effective, policy, backend, item)

    async def _establish_deny(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        journal: RecoveryJournal | None = None,
    ) -> tuple[bool, list[str]]:
        """Deny before restoring typed policy. Never remove a guard as part of rollback."""

        errors: list[str] = []
        if not self._owns(publication, PublishedResourceKind.API, publication.api_name):
            return True, errors  # No owned API has been written, so no target grant is live.
        try:
            if await client.get_api(publication.api_name) is None:
                return True, errors
            existed = await client.get_api_policy(publication.api_name) is not None
            await writer.put_api_policy(publication.api_name, DENY_ALL_POLICY)
            if journal:
                await journal(PublishedResourceKind.API_POLICY, "policy", not existed, "policy")
            return True, errors
        except Exception as error:
            errors.append(f"Installing the deny-all API policy failed: {error}")
        if self._owns(
            publication, PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name
        ):
            try:
                await writer.put_policy_fragment(
                    publication.fragment_name,
                    DENY_ALL_FRAGMENT,
                    description="MOSAIC fail-closed recovery",
                )
                if journal:
                    await journal(
                        PublishedResourceKind.POLICY_FRAGMENT,
                        publication.fragment_name,
                        False,
                        "policy",
                    )
                return True, errors
            except Exception as error:
                errors.append(f"Installing the deny-all fragment failed: {error}")
        return False, errors

    async def _suspend_owned_subscriptions(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        journal: RecoveryJournal | None = None,
        failed: set[str] | None = None,
    ) -> list[str]:
        """Suspend every key MOSAIC created. Returns what failed, with the names in ``failed``."""

        errors: list[str] = []
        for resource in publication.created_resources():
            if resource.kind != PublishedResourceKind.SUBSCRIPTION:
                continue
            try:
                live = await client.get_subscription(resource.name)
                if live is None:
                    continue
                self._validate_subscription_scope(publication, writer.resource, resource.name, live)
                if resource.name == publication.subscription_name:
                    await writer.put_subscription(
                        resource.name,
                        display_name=publication.display_name,
                        product_name=publication.product_name,
                        state="suspended",
                    )
                else:
                    # A grant's key keeps its name, which ends with its cost center's code.
                    grant = next(
                        (
                            item
                            for item in (
                                publication.applied_access.grants
                                if publication.applied_access
                                else []
                            )
                            if item.subscription_name == resource.name
                        ),
                        None,
                    )
                    await writer.put_api_subscription(
                        resource.name,
                        display_name=(
                            grant_key_display_name(grant.display_name, grant.cost_center_code)
                            if grant
                            else publication.display_name
                        ),
                        api_name=publication.api_name,
                        state="suspended",
                    )
                if journal:
                    await journal(
                        PublishedResourceKind.SUBSCRIPTION, resource.name, False, "prepare"
                    )
            except Exception as error:
                errors.append(f"Suspending subscription {resource.name} failed: {error}")
                if failed is not None:
                    failed.add(resource.name)
        return errors

    def _recovery_journal(
        self,
        publication: Publication,
        writer: ApimWriter,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
    ) -> RecoveryJournal:
        async def record(kind: PublishedResourceKind, name: str, created: bool, stage: str) -> None:
            item = next(
                (
                    item
                    for item in _desired_resources(publication)
                    if item.kind == kind and item.name == name
                ),
                _Resource(kind, name, f"subscriptions/{name}"),
            )
            resource_id = writer.resource_id(item.segment)
            results.append(
                PublishStepResult(
                    kind=kind,
                    name=name,
                    action=PublishAction.CREATE if created else PublishAction.UPDATE,
                    status=PublishStepStatus.SUCCEEDED,
                    resource_id=resource_id,
                    created_by_mosaic=created,
                    stage=stage,
                )
            )
            resources[:] = _merge_resources(
                resources,
                [
                    PublishedResource(
                        kind=kind,
                        name=name,
                        resource_id=resource_id,
                        created_by_mosaic=created,
                    )
                ],
            )
            await self._progress(publication, run, results, resources)

        return record

    async def _read_live_model(
        self, publication: Publication, client: ApimClient
    ) -> tuple[_LiveModel | None, Standing]:
        """What an apply that fails should put back, if anything serves callers, and if not, why."""

        if not self._owns(publication, PublishedResourceKind.API, publication.api_name):
            return None, "unpublished"
        api = await client.get_api(publication.api_name)
        if api is None:
            return None, "unpublished"
        policy = await client.get_api_policy(publication.api_name, strict=True)
        fragment = await client.get_policy_fragment(publication.fragment_name, strict=True)
        if refuses_every_call(policy) or refuses_every_call(fragment):
            return None, "refusing"
        if policy is None or fragment is None or not all(
            self._owns(publication, kind, name)
            for kind, name in (
                (PublishedResourceKind.API_POLICY, "policy"),
                (PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name),
            )
        ):
            return None, "unread"
        backend_url = properties(await client.get_backend(publication.backend_name)).get("url")
        product = properties(await client.get_product(publication.product_name))
        operations = {}
        for item in publication.created_resources():
            if item.kind == PublishedResourceKind.API_OPERATION:
                found = await client.get_api_operation(publication.api_name, item.name)
                if found is not None:
                    operations[item.name] = properties(found)
        live = _LiveModel(
            api_policy=policy,
            fragment=fragment,
            api=properties(api),
            backend_url=backend_url if isinstance(backend_url, str) else None,
            key_secret=(
                key_secret(await client.get_named_value(publication.backend_key_name))
                if publication.backend_key_name is not None
                else None
            ),
            product_requires_key=product.get("subscriptionRequired"),
            operations=operations,
        )
        return live, "serving"

    @staticmethod
    async def _key_states(publication: Publication, client: ApimClient) -> dict[str, str]:
        states = {}
        for item in publication.created_resources():
            if item.kind == PublishedResourceKind.SUBSCRIPTION:
                state = properties(await client.get_subscription(item.name)).get("state")
                if isinstance(state, str):
                    states[item.name] = state
        return states

    async def _put_back(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        live: _LiveModel,
        key_states: dict[str, str],
        ended: frozenset[str],
        journal: RecoveryJournal,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
    ) -> Keys:
        """Write back what served callers before the apply. Returns the keys it couldn't settle.

        Everything the old policy relies on goes back before the policy does, while the API still
        refuses every call. The text is what API Management returned, which it accepts again
        unchanged (docs/verification.md).

        The keys of grants the plan ends are suspended before the policy lets calls in, with any
        that were suspended before the apply. The others are turned on after it. Keys don't depend
        on the policy, so that affects nobody else. One that can't be suspended doesn't keep
        everyone else out, but it's reported.
        """

        await require_api_deny(client, writer, publication.api_name, DENY_ALL_POLICY)
        # The old policy may not guard an operation this run added. If it's an open one, a product
        # this run linked would let in keys that couldn't call before.
        for result in results:
            if (
                result.kind
                in {PublishedResourceKind.API_OPERATION, PublishedResourceKind.PRODUCT_API}
                and result.created_by_mosaic
                and result.status != PublishStepStatus.ROLLED_BACK
            ):
                await self._remove(writer, publication, result.kind, result.name)
                result.status = PublishStepStatus.ROLLED_BACK
                resources[:] = [
                    item for item in resources if _resource_key(item) != _resource_key(result)
                ]
        name = publication.backend_key_name
        if name is not None and live.key_secret is not None:
            if key_secret(await client.get_named_value(name)) != live.key_secret:
                await writer.put_named_value(name, secret_identifier=live.key_secret)
                await journal(PublishedResourceKind.NAMED_VALUE, name, False, "prepare")
        if live.backend_url is not None:
            now = properties(await client.get_backend(publication.backend_name)).get("url")
            if now != live.backend_url:
                await self._write_backend(writer, publication, live.backend_url.rstrip("/"))
                await journal(
                    PublishedResourceKind.BACKEND, publication.backend_name, False, "prepare"
                )
        if await put_back_product(
            client, writer, publication.product_name, live.product_requires_key
        ):
            await journal(PublishedResourceKind.PRODUCT, publication.product_name, False, "prepare")

        async def operation(name: str, created: bool) -> None:
            await journal(PublishedResourceKind.API_OPERATION, name, created, "prepare")

        await put_back_operations(
            client, writer, publication.api_name, live.operations, operation
        )
        # A refused update leaves the old fragment there, so writing it again only adds a delay.
        if await client.get_policy_fragment(publication.fragment_name) != live.fragment:
            await writer.put_policy_fragment(
                publication.fragment_name,
                live.fragment,
                description=f"MOSAIC enforcement for {publication.display_name}",
            )
            await journal(
                PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name, False, "policy"
            )
        if await put_back_api(
            client, writer, publication.api_name, live.api, path=publication.api_path
        ):
            await journal(PublishedResourceKind.API, publication.api_name, False, "prepare")
        applied = publication.applied_access
        ending = {
            grant.subscription_name
            for grant in (applied.grants if applied else [])
            if grant.entitlement_id in ended and grant.subscription_name is not None
        }
        keys = Keys()
        for name, state in key_states.items():
            if name in ending or state != "active":
                await self._settle_key(
                    publication, client, writer, name, "suspended", keys, journal, ended,
                    new=state == "new",
                )
        # Last but for the keys, because it's what lets calls in again.
        await writer.put_api_policy(publication.api_name, live.api_policy)
        await journal(PublishedResourceKind.API_POLICY, "policy", False, "policy")
        for name, state in key_states.items():
            if name not in ending and state == "active":
                await self._settle_key(publication, client, writer, name, "active", keys, journal)
        return keys

    async def _settle_key(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        name: str,
        wanted: Literal["active", "suspended"],
        keys: Keys,
        journal: RecoveryJournal,
        ended: frozenset[str] = frozenset(),
        *,
        new: bool = False,
    ) -> None:
        """Give one key its state. One that fails is reported, and never stops the others."""

        applied = publication.applied_access
        grant = next(
            (
                item
                for item in (applied.grants if applied else [])
                if item.subscription_name == name
            ),
            None,
        )
        try:
            current = await client.get_subscription(name)
            if current is None:
                return  # Deleted, as a revoked grant's key is. Recovery never creates one.
            if properties(current).get("state") == wanted:
                return
            self._validate_subscription_scope(publication, writer.resource, name, current)
            if name == publication.subscription_name:
                await writer.put_subscription(
                    name,
                    display_name=publication.display_name,
                    product_name=publication.product_name,
                    state=wanted,
                )
            else:
                await writer.put_api_subscription(
                    name,
                    display_name=(
                        grant_key_display_name(grant.display_name, grant.cost_center_code)
                        if grant
                        else publication.display_name
                    ),
                    api_name=publication.api_name,
                    state=wanted,
                )
        except Exception as error:
            keys.problems.append(f"Subscription {name} couldn't be made {wanted}: {error}")
            keys.unsettled.add(name)
            whose = grant.display_name if grant else "the model's own key"
            if new:
                keys.new_on.append(name)
            elif wanted == "active":
                keys.not_back.append(whose)
            elif grant is not None and grant.entitlement_id in ended:
                keys.still_work.append(whose)
            else:
                keys.not_off.append(whose)
            return
        await journal(
            PublishedResourceKind.SUBSCRIPTION, name, False,
            "activate" if wanted == "active" else "prepare",
        )

    async def _restrict_access(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        candidate: ModelAccessSnapshot,
        key_states: dict[str, str],
        backend: _Backend,
        journal: RecoveryJournal,
        resources: list[PublishedResource],
    ) -> Keys:
        """Serve what was applied, less what the plan ends, with a policy rendered again.

        Returns the keys it couldn't settle. None of them undoes this: the policy itself refuses
        the grants the plan ends, whatever their keys' state. It routes to whatever backend is
        there: the one the plan wrote, unless putting back was tried first and got that far
        (ADR 0011).
        """

        await require_api_deny(client, writer, publication.api_name, DENY_ALL_POLICY)
        actual = publication.model_copy(update={"resources": list(resources)})
        failed: set[str] = set()
        keys = Keys(
            await self._suspend_owned_subscriptions(actual, client, writer, journal, failed)
        )
        restored = self._policy(publication, candidate, backend=backend)
        # The restored policy reads the gateway's blocked list, so it must exist.
        await ensure_blocked_list(self._blocked_list, client, writer, publication.tenant_id)
        await writer.put_policy_fragment(
            publication.fragment_name,
            restored.fragment_xml,
            description="MOSAIC last safe access snapshot",
        )
        await journal(
            PublishedResourceKind.POLICY_FRAGMENT,
            publication.fragment_name,
            not self._owns(
                actual, PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name
            ),
            "policy",
        )
        await writer.put_api_policy(publication.api_name, restored.api_policy_xml)
        await journal(PublishedResourceKind.API_POLICY, "policy", False, "policy")
        await writer.put_api(
            publication.api_name,
            display_name=publication.display_name,
            path=publication.api_path,
            subscription_required=not candidate.settings.entra_enabled,
            description="Published by MOSAIC; restricted recovery state.",
            use_default_subscription_key_names=True,
        )
        await journal(PublishedResourceKind.API, publication.api_name, False, "activate")
        for grant in candidate.grants:
            if (
                not grant.enabled
                or not grant.keys_allowed
                or not candidate.settings.keys_enabled
                or grant.subscription_name is None
            ):
                continue
            # Only a key that worked before this run comes back. Recovery never creates one.
            if state := key_states.get(grant.subscription_name):
                failed.discard(grant.subscription_name)
                await self._settle_key(
                    publication, client, writer, grant.subscription_name,
                    "active" if state == "active" else "suspended", keys, journal,
                    new=state == "new",
                )
        # The rest of the new keys, whose grants this policy refuses.
        keys.new_on.extend(name for name in sorted(failed) if key_states.get(name) == "new")
        return keys

    async def _untouched_failure(
        self,
        publication: Publication,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
        started: datetime,
        failure: str,
        live: _LiveModel | None,
        standing: Standing,
    ) -> None:
        """An apply that failed before it wrote anything of the model's leaves the model alone."""

        await self._assert_lock(publication, run)
        target = run.access_snapshot
        ended = ended_grants(publication.applied_access, target) if target else frozenset()
        names: list[str] = []
        summary = untouched_access("model", standing)
        if live is not None:
            summary, names = _kept_access(publication, live, ended, None)
        # "Rolled back" would read as working again, so it's not for a model nobody can call.
        failed = standing in {"refusing", "unpublished"}
        await self._record_state(
            publication,
            status=PublicationStatus.FAILED if failed else PublicationStatus.ROLLED_BACK,
            resources=resources,
            run_id=run.id,
            error=f"{failure} {summary}",
            applied=False,
            put_back=True,
        )
        await self._finish_run(
            run,
            PublishRunStatus.FAILED if failed else PublishRunStatus.ROLLED_BACK,
            started,
            results=results,
            orphaned=[],
            errors=[failure, *names, summary],
        )
        await self._release_run(publication, run)

    async def _governed_failure(
        self,
        publication: Publication,
        client: ApimClient,
        writer: ApimWriter,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
        started: datetime,
        failure: str,
        backend: _Backend,
        live: _LiveModel | None,
        key_states: dict[str, str],
        notes: list[str],
    ) -> None:
        """Refuse every call, then get back to serving the people the plan doesn't remove.

        :func:`ways_back` says how, and in which order to try (ADR 0011).
        """

        target = run.access_snapshot
        if target is None:
            raise RuntimeError("A governed run must record its reviewed access snapshot")
        await self._assert_lock(publication, run)
        actual = publication.model_copy(update={"resources": resources})
        journal = self._recovery_journal(publication, writer, run, results, resources)
        denied, recovery_errors = await self._establish_deny(actual, client, writer, journal)
        previous = publication.applied_access
        ended = ended_grants(previous, target)
        candidate = safe_access_snapshot(publication, target)
        safe = denied_access_snapshot(target)
        outcome, settled, keys = "refused", False, Keys()
        ways: list[WayBack] = []
        if denied and not publication.is_self_hosted() and self._owns(
            actual, PublishedResourceKind.API, publication.api_name
        ):
            ways = ways_back(
                live=live is not None,
                ended=bool(ended),
                others=any(grant.enabled for grant in candidate.grants),
                same_sign_in=previous is not None and candidate.settings == previous.settings,
                callers_left=leaves_callers(target),
                can_restrict=leaves_callers(candidate),
            )
        if denied:
            # If persisting progress fails here, the API stays denied and the lock is retained.
            await self._progress(publication, run, results, resources)
        for way in ways:
            try:
                await self._assert_lock(publication, run)
                if way == "putBack" and live is not None:
                    keys = await self._put_back(
                        publication, client, writer, live, key_states, ended, journal, results,
                        resources,
                    )
                    outcome = "putBack"
                else:
                    keys = await self._restrict_access(
                        publication, client, writer, candidate, key_states, backend, journal,
                        resources,
                    )
                    safe = candidate
                    if any(grant.enabled for grant in candidate.grants) and (
                        candidate.settings.keys_enabled or candidate.settings.entra_enabled
                    ):
                        outcome = "restricted"
                settled = True
                recovery_errors.extend(keys.problems)
                break
            except Exception as error:
                recovery_errors.append(
                    f"Putting back the policy that was live failed: {error}"
                    if way == "putBack"
                    else f"Restoring the last safe access snapshot failed: {error}"
                )
                actual = publication.model_copy(update={"resources": resources})
                denied, guard_errors = await self._establish_deny(actual, client, writer, journal)
                recovery_errors.extend(guard_errors)
                if not denied:
                    break
        if not settled:
            actual = publication.model_copy(update={"resources": resources})
            recovery_errors.extend(
                await self._suspend_owned_subscriptions(actual, client, writer, journal)
            )
        put_back = outcome == "putBack"
        if put_back and live is not None:
            summary, names = _kept_access(publication, live, ended, keys)
        else:
            summary, names = self._recovery_summary(publication, outcome, keys, denied=denied)
        # The notification has only this line, so it says what couldn't be looked up too.
        summary = " ".join([summary, *notes])
        await self._record_state(
            publication,
            status=PublicationStatus.ROLLED_BACK if put_back else PublicationStatus.FAILED,
            resources=resources,
            run_id=run.id,
            # The model shows this until an apply succeeds, so nobody takes a removal as done.
            error=f"{failure} {summary}"
            if denied and not publication.is_self_hosted()
            else " ".join([failure, *notes]),
            applied=False,
            access_snapshot=safe if denied and not put_back else None,
            access_state=None if put_back else "failed" if denied else "unknown",
            put_back=put_back,
            new_keys=[name for name, state in key_states.items() if state == "new"],
        )
        if put_back:
            try:
                await self._audit_put_back(publication, run, ended, keys)
            except Exception as error:
                # The run keeps the same facts. Losing access over a missing event helps nobody.
                logger.exception("put_back_not_audited", publication_id=publication.id)
                recovery_errors.append(
                    f"The audit log has no record of this: {type(error).__name__}."
                )
        errors = [failure, *recovery_errors, *names, summary]
        await self._finish_run(
            run,
            PublishRunStatus.ROLLED_BACK
            if put_back
            else PublishRunStatus.FAILED
            if denied
            else PublishRunStatus.INTERRUPTED,
            started,
            results=results,
            errors=errors,
            orphaned=resources if not denied else [],
        )
        if denied:
            await self._release_run(publication, run)

    async def _audit_put_back(
        self, publication: Publication, run: PublishRun, ended: frozenset[str], keys: Keys
    ) -> None:
        """Keep who the plan was to remove, since the access they had is back in force."""

        current = await self._repository.get_publication(publication.tenant_id, publication.id)
        if current is None:
            raise ConflictError("The publication disappeared while applying")
        applied = publication.applied_access
        await self._repository.save_publication(
            current,
            self._audit(
                Actor(run.actor_object_id or "system:publishing", publication.tenant_id),
                "publication.earlierAccessPutBack",
                publication.id,
                details={
                    "runId": run.id,
                    "planId": run.plan_id,
                    "keysNotSuspended": len(keys.still_work),
                    "removalsNotInForce": [
                        {
                            "entitlementId": grant.entitlement_id,
                            "subjectKind": str(grant.subject.kind),
                            "subjectId": grant.subject.id,
                        }
                        for grant in (applied.grants if applied else [])
                        if grant.entitlement_id in ended
                    ],
                },
            ),
        )

    @staticmethod
    def _recovery_summary(
        publication: Publication, outcome: str, keys: Keys, *, denied: bool
    ) -> tuple[str, list[str]]:
        """What callers are left with when the earlier access isn't back, in the run's last line."""

        if not denied:
            return (
                "Runtime denial could not be confirmed. The durable lock is retained; "
                "stop the original writer and complete explicit recovery.",
                [],
            )
        if publication.is_self_hosted():
            return (
                "The API Management deny policy was written. Verify local ingress is fenced "
                "before retrying or cleaning up.",
                [],
            )
        if outcome == "restricted":
            return restricted_access(keys)
        return refused_access("model"), []

    async def _run_apply(
        self,
        publication: Publication,
        gateway: Gateway,
        client: ApimClient,
        plan: PublishPlan,
        policy: PublicationPolicy,
        backend: _Backend,
        run: PublishRun,
    ) -> None:
        started = utc_now()
        writer = self._writer_factory(gateway.arm_resource())
        resources = {(item.kind, item.name): item for item in _desired_resources(publication)}
        tracked = list(publication.resources)
        results: list[PublishStepResult] = []
        failure: str | None = None
        try:
            for step in plan.steps:
                await self._assert_lock(publication, run)
                item = resources.get((step.kind, step.name))
                if item is None:
                    continue
                result = PublishStepResult(
                    kind=step.kind,
                    name=step.name,
                    action=step.action,
                    resource_id=step.resource_id,
                )
                try:
                    observed = await self._exists(client, publication, item)
                    result.created_by_mosaic = not observed
                    if not step.existed and observed:
                        raise ConflictError(
                            f"{step.kind} {step.name} appeared after the plan was produced. "
                            "MOSAIC will not overwrite something it did not create. Re-plan to "
                            "review it.",
                            details={"kind": str(step.kind), "name": step.name},
                        )
                    await self._progress(publication, run, [*results, result], tracked)
                    await self._write(writer, publication, policy, backend, item)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    result.status = PublishStepStatus.FAILED
                    result.error = str(error)
                    results.append(result)
                    failure = f"{step.kind} {step.name}: {error}"
                    break
                result.status = PublishStepStatus.SUCCEEDED
                results.append(result)
                tracked = _merge_resources(
                    tracked,
                    [
                        PublishedResource(
                            kind=result.kind,
                            name=result.name,
                            resource_id=result.resource_id,
                            created_by_mosaic=result.created_by_mosaic,
                        )
                    ],
                )
                await self._progress(publication, run, results, tracked)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            self._active.discard(publication.id)
            raise
        except Exception as error:
            logger.exception("publish_apply_failed", publication_id=publication.id)
            failure = str(error)

        try:
            if failure is None:
                await self._finish_success(publication, run, results, started)
            else:
                await self._rollback(publication, writer, run, results, started, failure)
            await self._release_run(publication, run)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            raise
        except Exception as error:
            await self._interrupted(publication, run, f"Publish result was not recorded: {error}")
            raise
        finally:
            self._active.discard(publication.id)

    async def _run_unpublish(
        self, publication: Publication, gateway: Gateway, plan: PublishPlan, run: PublishRun
    ) -> None:
        started = utc_now()
        writer = self._writer_factory(gateway.arm_resource())
        results: list[PublishStepResult] = []
        remaining: list[PublishedResource] = list(publication.resources)
        errors: list[str] = []
        governed = _is_governed(publication)
        denied_snapshot = (
            denied_access_snapshot(publication.applied_access).model_copy(
                update={"version": publication.applied_access.version + 1}
            )
            if publication.applied_access
            else None
        )
        try:
            await self._assert_lock(publication, run)
            runtime = None
            if governed:
                client = self._client_factory(writer.resource)
                if publication.is_self_hosted() and publication.runtime_target is not None:
                    runtime = await require_runtime(
                        self._repository, gateway, publication.runtime_target
                    )
                    await self._reject_foreign_links(publication, gateway, runtime, client)
                    # A proof run can expire, or arrive, after the request was accepted.
                    run.fence_basis = await self._require_fence(publication, client, runtime)
                    await self._check_chat_operations(publication, client, remaining)
                    marker = await client.get_named_value(binding_name(publication))
                    if marker is not None and not matching_binding(
                        marker, binding_value(publication, runtime.gateway_name)
                    ):
                        raise ConflictError("The APIM publication binding has drifted.")
                denied, guard_errors = await self._establish_deny(publication, client, writer)
                errors.extend(guard_errors)
                errors.extend(await self._suspend_owned_subscriptions(publication, client, writer))
                if not denied:
                    raise ConflictError(
                        "Unpublish could not establish a fail-closed runtime policy"
                    )
            for step in plan.steps:
                await self._assert_lock(publication, run)
                result = PublishStepResult(
                    kind=step.kind,
                    name=step.name,
                    action=PublishAction.DELETE,
                    resource_id=step.resource_id,
                )
                try:
                    await self._progress(publication, run, [*results, result], remaining)
                    if runtime is not None and step.kind in EXACT_RUNTIME_RESOURCES:
                        await self._remove_runtime_resource(
                            publication, runtime, client, writer, step, remaining
                        )
                    else:
                        if runtime is not None and step.kind == PublishedResourceKind.API:
                            await self._reject_foreign_links(
                                publication, gateway, runtime, client, include_selected=True
                            )
                        await self._remove(writer, publication, step.kind, step.name)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    result.status = PublishStepStatus.FAILED
                    result.error = str(error)
                    errors.append(f"{step.kind} {step.name}: {error}")
                else:
                    result.status = PublishStepStatus.SUCCEEDED
                    remaining = [
                        item
                        for item in remaining
                        if not (item.kind == step.kind and item.name == step.name)
                    ]
                results.append(result)
                await self._progress(publication, run, results, remaining)
                if governed and result.status == PublishStepStatus.FAILED:
                    break
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            self._active.discard(publication.id)
            raise
        except Exception as error:
            await self._interrupted(publication, run, f"Unpublish outcome is unknown: {error}")
            self._active.discard(publication.id)
            raise

        try:
            succeeded = not errors
            await self._record_state(
                publication,
                status=(PublicationStatus.DRAFT if succeeded else PublicationStatus.FAILED),
                resources=remaining,
                run_id=run.id,
                error="; ".join(errors) or None,
                applied=False,
                unpublished=succeeded,
                access_snapshot=denied_snapshot,
                access_state=("applied" if succeeded else "failed") if governed else None,
            )
            if succeeded and governed:
                await self._project_bindings(publication, None, run)
            await self._finish_run(
                run,
                PublishRunStatus.SUCCEEDED if succeeded else PublishRunStatus.FAILED,
                started,
                results=results,
                errors=errors,
                orphaned=[] if succeeded else remaining,
            )
            await self._release_run(publication, run)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            raise
        except Exception as error:
            await self._interrupted(publication, run, f"Unpublish result was not recorded: {error}")
            raise
        finally:
            self._active.discard(publication.id)

    async def _remove_runtime_resource(
        self, publication: Publication, runtime: SelfHostedGateway, client: ApimClient,
        writer: ApimWriter, step: PublishPlanStep, remaining: list[PublishedResource],
    ) -> None:
        binding, association = self._runtime_items(publication, runtime)
        item = binding if step.kind == binding.kind else association
        if (
            step.resource_id != writer.resource_id(item.segment) or step.name != item.name
            or not any(row.created_by_mosaic and row.kind == item.kind
                       and row.resource_id == step.resource_id for row in remaining)
        ):
            raise ConflictError("MOSAIC does not own this exact runtime resource.")
        if item == association:
            await writer.detach_gateway_api(runtime.gateway_name, publication.api_name)
        else:
            existing = await client.get_named_value(item.name)
            if existing is None:
                return
            if not matching_binding(existing, binding_value(publication, runtime.gateway_name)):
                raise ConflictError("The APIM binding changed and will not be removed.")
            await writer.delete_named_value(item.name)

    async def _rollback(
        self,
        publication: Publication,
        writer: ApimWriter,
        run: PublishRun,
        results: list[PublishStepResult],
        started: datetime,
        failure: str,
    ) -> None:
        """Undo, in reverse, only the resources this run brought into existence.

        A step that replaced a pre-existing resource is deliberately not reverted: MOSAIC never
        stored the previous content (ADR 0004 discards policy markup on purpose), so "restoring"
        it would mean inventing it. Those resources are named in the run's errors instead, because
        an operator needs to know exactly what was left changed.
        """

        errors = [failure]
        orphaned: list[PublishedResource] = []
        replaced: list[str] = []
        for result in reversed(results):
            if result.status != PublishStepStatus.SUCCEEDED:
                continue
            if not result.created_by_mosaic:
                result.status = PublishStepStatus.SKIPPED
                replaced.append(f"{result.kind} {result.name}")
                continue
            try:
                await self._remove(writer, publication, result.kind, result.name)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                result.status = PublishStepStatus.ROLLBACK_FAILED
                result.error = str(error)
                errors.append(f"rollback of {result.kind} {result.name}: {error}")
                orphaned.append(
                    PublishedResource(
                        kind=result.kind,
                        name=result.name,
                        resource_id=result.resource_id,
                        created_by_mosaic=True,
                    )
                )
            else:
                result.status = PublishStepStatus.ROLLED_BACK

        rolled_back = {
            _resource_key(result)
            for result in results
            if result.status == PublishStepStatus.ROLLED_BACK
        }
        resources = [
            item for item in publication.resources if _resource_key(item) not in rolled_back
        ]
        resources = _merge_resources(resources, orphaned)
        if replaced:
            errors.append(
                "MOSAIC replaced these existing resources before the failure and cannot restore "
                "their previous contents: " + ", ".join(sorted(replaced))
            )
        status = PublishRunStatus.ROLLBACK_FAILED if orphaned else PublishRunStatus.ROLLED_BACK
        await self._record_state(
            publication,
            status=(PublicationStatus.FAILED if orphaned else PublicationStatus.ROLLED_BACK),
            resources=resources,
            run_id=run.id,
            error=failure,
            applied=False,
        )
        await self._finish_run(
            run, status, started, results=results, errors=errors, orphaned=orphaned
        )

    async def _finish_success(
        self,
        publication: Publication,
        run: PublishRun,
        results: list[PublishStepResult],
        started: datetime,
        *,
        access_snapshot: ModelAccessSnapshot | None = None,
    ) -> None:
        await self._assert_lock(publication, run)
        applied_at = utc_now()
        # A revoked grant's key this run deleted is no longer the publication's.
        deleted = {
            (result.kind, result.name)
            for result in results
            if result.status == PublishStepStatus.SUCCEEDED
            and result.action == PublishAction.DELETE
        }
        resources = _merge_resources(
            [item for item in publication.resources if (item.kind, item.name) not in deleted],
            [
                PublishedResource(
                    kind=result.kind,
                    name=result.name,
                    resource_id=result.resource_id,
                    created_by_mosaic=result.created_by_mosaic,
                    applied_at=applied_at,
                )
                for result in results
                if result.status == PublishStepStatus.SUCCEEDED
                and result.action != PublishAction.DELETE
                # The gateway's blocked list is the gateway's, not this publication's.
                and not is_blocked_list(result.kind, result.name)
            ],
        )
        async with recording_access(self._repository, publication, run.runtime_snapshot):
            await self._record_state(
                publication,
                status=PublicationStatus.PUBLISHED,
                resources=resources,
                run_id=run.id,
                error=None,
                applied=True,
                access_snapshot=access_snapshot,
                access_state="applied" if access_snapshot else None,
                applied_runtime=run.runtime_snapshot,
            )
        current = await self._repository.get_publication(publication.tenant_id, publication.id)
        if current is None:
            raise ConflictError("The publication disappeared while applying")
        try:
            await self._materialize_model_api(
                Actor(run.actor_object_id or "system:publishing", publication.tenant_id), current
            )
        except _CatalogRecordChanged:
            # The gateway already runs what was asked. Failing here would take that back over a
            # catalog entry. An administrator can still link it from the publication, and an
            # unpublish does so first.
            logger.warning("model_api_not_linked", publication_id=publication.id, run_id=run.id)
        if access_snapshot:
            await self._project_bindings(current, access_snapshot, run)
            gateway = await self._repository.get_gateway(current.tenant_id, current.gateway_id)
            if (
                gateway is not None
                and gateway.azure_cloud == "government"
                and self._directory is not None
                and self._entitlements is not None
            ):
                resource = gateway.arm_resource()
                await reconcile_initial_keys(
                    current,
                    gateway,
                    repository=self._repository,
                    directory=self._directory,
                    entitlements=self._entitlements,
                    book=await load_book(self._cost_centers, current.tenant_id),
                    manager=ApimInitialKeyManager(
                        self._client_factory(resource), self._writer_factory(resource)
                    ),
                    actor_object_id=run.actor_object_id or "system:publishing",
                )
        await self._finish_run(
            run, PublishRunStatus.SUCCEEDED, started, results=results, errors=[], orphaned=[]
        )

    async def _finish_run(
        self,
        run: PublishRun,
        status: PublishRunStatus,
        started: datetime,
        *,
        results: list[PublishStepResult],
        errors: list[str],
        orphaned: list[PublishedResource],
    ) -> None:
        completed = utc_now()
        await self._repository.save_publish_run(
            run.model_copy(
                update={
                    "status": status,
                    "completed_at": completed,
                    "duration_ms": int((completed - started).total_seconds() * 1000),
                    "steps": results,
                    "rolled_back": status
                    in {PublishRunStatus.ROLLED_BACK, PublishRunStatus.ROLLBACK_FAILED},
                    "orphaned_resources": orphaned,
                    "errors": errors,
                    "updated_at": completed,
                }
            )
        )

    async def _project_bindings(
        self,
        publication: Publication,
        snapshot: ModelAccessSnapshot | None,
        run: PublishRun,
    ) -> None:
        if self._entitlements is None:
            return
        from mosaic_api.integrations.access_policy import (
            governed_counter_key_expression,
            grant_counter_identity,
        )

        grants = {grant.entitlement_id: grant for grant in snapshot.grants} if snapshot else {}
        records = await self._entitlements.list_entitlements(
            publication.tenant_id,
            resource_id=publication.model_api_id
            or model_api_id(publication.tenant_id, publication.gateway_id, publication.api_name),
        )
        actor = Actor(run.actor_object_id or "system:publishing", publication.tenant_id)
        for entitlement in records:
            grant = grants.get(entitlement.id)
            binding = entitlement.binding
            if (
                grant
                and grant.enabled
                and snapshot
                and (snapshot.settings.keys_enabled or snapshot.settings.entra_enabled)
            ):
                binding = EntitlementBinding(
                    gateway_id=publication.gateway_id,
                    apim_subscription_name=grant.subscription_name,
                    counter_key_expression=governed_counter_key_expression(publication, grant),
                    attribution_key=grant_counter_identity(publication, grant),
                    attribution_per_member=grant.is_group_grant,
                    source=BindingSource.ORCHESTRATED,
                    bound_at=utc_now(),
                )
            elif binding and binding.source == BindingSource.ORCHESTRATED:
                binding = None
            else:
                continue
            await self._entitlements.save_entitlement(
                entitlement.model_copy(update={"binding": binding, "runtime": None}),
                self._audit(actor, "entitlement.runtimeProjected", entitlement.id, "entitlement"),
            )

    async def _mark_applying(self, publication: Publication, run_id: str) -> None:
        await self._record_state(
            publication,
            status=PublicationStatus.APPLYING,
            resources=publication.resources,
            run_id=run_id,
            error=None,
            applied=False,
            access_state="applying" if publication.governed_access else None,
        )

    async def _record_state(
        self,
        publication: Publication,
        *,
        status: PublicationStatus,
        resources: list[PublishedResource],
        run_id: str | None,
        error: str | None,
        applied: bool,
        unpublished: bool = False,
        access_snapshot: ModelAccessSnapshot | None = None,
        access_state: str | None = None,
        applied_runtime: AppliedSelfHostedRuntime | None = None,
        put_back: bool = False,
        new_keys: Collection[str] = (),
    ) -> None:
        """Re-read before writing, so an apply never resurrects a publication that was removed.

        ``put_back`` is for a failed apply that left what was live before it: the access recorded
        then is recorded again, even if this run had already recorded its own. ``new_keys`` names
        the keys a failed apply turned off again, so none of them may still read as ready.
        """

        current = await self._repository.get_publication(publication.tenant_id, publication.id)
        if current is None:
            raise ConflictError("The publication disappeared while applying")
        updates: dict[str, object] = {
            "status": status,
            "resources": resources,
            "last_error": error,
            "updated_at": utc_now(),
        }
        if run_id is not None:
            updates["last_run_id"] = run_id
        if new_keys:
            # One that was ready before the run, and wasn't on the gateway, was deleted there. It
            # stays ready, because that's how the next apply finds out, and doesn't make it again.
            made = {name for name in new_keys if publication.key_lifecycle.get(name) != "ready"}
            updates["key_lifecycle"] = {
                name: "pending" if state == "ready" and name in made else state
                for name, state in current.key_lifecycle.items()
            }
        if status in {PublicationStatus.FAILED, PublicationStatus.ROLLED_BACK}:
            updates["applied_review"] = None
            updates["applied_runtime"] = None
        if applied:
            updates["last_applied_at"] = utc_now()
            updates["unpublished_at"] = None
            updates["applied_review"] = review_snapshot(publication, access_snapshot)
            updates["applied_runtime"] = applied_runtime
        if unpublished:
            updates["applied_review"] = None
            updates["applied_runtime"] = None
            updates["unpublished_at"] = utc_now()
            updates["key_policy_hashes"] = {}
            updates["key_lifecycle"] = {
                name: "deleted" if state == "deleted" else "pending"
                for name, state in current.key_lifecycle.items()
            }
        if put_back:
            updates["applied_access"] = publication.applied_access
            updates["access_state"] = publication.access_state
            updates["last_applied_at"] = publication.last_applied_at
            # It describes what is live again.
            updates["applied_review"] = publication.applied_review
        if access_snapshot is not None:
            updates["applied_access"] = access_snapshot
        if access_state is not None:
            updates["access_state"] = access_state
            if access_state in {"failed", "unknown"}:
                updates["applied_review"] = None
        await self._repository.record_publication_state(current.model_copy(update=updates))

    @staticmethod
    async def _write_backend(writer: ApimWriter, publication: Publication, origin: str) -> None:
        write = (
            writer.put_verified_backend
            if is_external_chat(publication) or is_vertex(publication)
            else writer.put_backend
        )
        await write(
            publication.backend_name,
            url=origin,
            title=f"MOSAIC backend for {publication.display_name}",
        )

    async def _write(
        self,
        writer: ApimWriter,
        publication: Publication,
        policy: PublicationPolicy,
        backend: _Backend,
        item: _Resource,
    ) -> None:
        match item.kind:
            case PublishedResourceKind.NAMED_VALUE:
                if backend.key_secret is None:
                    raise ConflictError(
                        "MOSAIC doesn't know which Key Vault secret holds this endpoint's key. "
                        "Plan the publication again.",
                        details={"publicationId": publication.id},
                    )
                await writer.put_named_value(item.name, secret_identifier=backend.key_secret)
            case PublishedResourceKind.POLICY_FRAGMENT:
                await writer.put_policy_fragment(
                    item.name,
                    policy.fragment_xml,
                    description=f"MOSAIC enforcement for {publication.display_name}",
                )
            case PublishedResourceKind.BACKEND:
                await self._write_backend(writer, publication, backend.origin)
            case PublishedResourceKind.API:
                await writer.put_api(
                    item.name,
                    display_name=publication.display_name,
                    path=publication.api_path,
                    subscription_required=publication.subscription_required,
                    description=(
                        f"Published by MOSAIC for the {publication.deployment_name} deployment."
                    ),
                    use_default_subscription_key_names=publication.governed_access is not None,
                )
            case PublishedResourceKind.API_OPERATION:
                operation = item.operation
                if operation is None:
                    return
                await writer.put_api_operation(
                    publication.api_name,
                    operation.name,
                    display_name=operation.display_name,
                    method=operation.method,
                    url_template=operation.url_template,
                    description=operation.description,
                )
            case PublishedResourceKind.API_POLICY:
                await writer.put_api_policy(publication.api_name, policy.api_policy_xml)
            case PublishedResourceKind.PRODUCT:
                await writer.put_product(
                    item.name,
                    display_name=publication.display_name,
                    description=(
                        f"Published by MOSAIC for the {publication.deployment_name} deployment."
                    ),
                    subscription_required=(
                        True if publication.governed_access else publication.subscription_required
                    ),
                )
            case PublishedResourceKind.PRODUCT_API:
                await writer.put_product_api(publication.product_name, publication.api_name)
            case PublishedResourceKind.SUBSCRIPTION:
                await writer.put_subscription(
                    item.name,
                    display_name=publication.display_name,
                    product_name=publication.product_name,
                )

    async def _remove(
        self,
        writer: ApimWriter,
        publication: Publication,
        kind: PublishedResourceKind,
        name: str,
    ) -> None:
        match kind:
            case PublishedResourceKind.NAMED_VALUE:
                await writer.delete_named_value(name)
            case PublishedResourceKind.POLICY_FRAGMENT:
                await writer.delete_policy_fragment(name)
            case PublishedResourceKind.BACKEND:
                await writer.delete_backend(name)
            case PublishedResourceKind.API:
                await writer.delete_api(name)
            case PublishedResourceKind.API_OPERATION:
                await writer.delete_api_operation(publication.api_name, name)
            case PublishedResourceKind.API_POLICY:
                await writer.delete_api_policy(publication.api_name)
            case PublishedResourceKind.PRODUCT:
                await writer.delete_product(name)
            case PublishedResourceKind.PRODUCT_API:
                await writer.delete_product_api(publication.product_name, publication.api_name)
            case PublishedResourceKind.SUBSCRIPTION:
                await writer.delete_subscription(name)

    async def get_run(self, actor: Actor, run_id: str) -> PublishRun:
        run = await self._repository.get_publish_run(actor.tenant_id, run_id)
        if not run or run.target != "model":
            raise NotFoundError("Publish run was not found", details={"id": run_id})
        return run

    async def list_runs(self, actor: Actor, target_id: str) -> list[PublishRun]:
        await self.get_publication(actor, target_id)
        return [
            run
            for run in await self._repository.list_publish_runs(actor.tenant_id, target_id)
            if run.target == "model"
        ]

    async def get_plan(self, actor: Actor, plan_id: str) -> PublishPlan:
        plan = await self._repository.get_publish_plan(actor.tenant_id, plan_id)
        if not plan or plan.target != "model":
            raise NotFoundError("Publish plan was not found", details={"id": plan_id})
        return plan

    async def wait_for_idle(self) -> None:
        """Drain in-flight applies. Used by tests and shutdown, not by request handlers."""

        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        if self._task_failures:
            error = self._task_failures.pop(0)
            self._task_failures.clear()
            raise error

    async def reap_stale_publish_runs(self, tenant_id: str) -> int:
        """Only diagnose pre-lock legacy runs; never reap another instance's durable owner."""

        stale = await self._repository.list_unfinished_publish_runs(tenant_id)
        active = set(self._active)
        reaped = 0
        for run in stale:
            if run.target != "model":
                continue
            if run.publication_id in active:
                continue
            if await self._repository.get_publication_lock(tenant_id, run.publication_id):
                continue
            completed = utc_now()
            await self._repository.save_publish_run(
                run.model_copy(
                    update={
                        "status": PublishRunStatus.FAILED,
                        "completed_at": completed,
                        "errors": [*run.errors, STALE_RUN_MESSAGE],
                        "updated_at": completed,
                    }
                )
            )
            publication = await self._repository.get_publication(tenant_id, run.publication_id)
            if publication and publication.status == PublicationStatus.APPLYING:
                await self._repository.record_publication_state(
                    publication.model_copy(
                        update={
                            "status": PublicationStatus.FAILED,
                            "last_error": STALE_RUN_MESSAGE,
                            "access_state": (
                                "unknown"
                                if publication.governed_access
                                else publication.access_state
                            ),
                            "updated_at": completed,
                        }
                    )
                )
            reaped += 1
        return reaped

    async def recover_interrupted(
        self,
        actor: Actor,
        target_id: str,
        *,
        run_id: str,
        confirm_quiesced: bool = False,
    ) -> PublishRun:
        """Inspect a retained lock, or explicitly deny access after an operator quiesces ARM.

        ``confirm_quiesced`` attests that the original worker has been stopped and *all* ARM
        operations it submitted have reached a terminal state. A mere timeout/restart is not
        evidence: APIM cannot fence an already-submitted asynchronous operation. There is no
        automated lock theft, lease expiry, or startup recovery.
        """

        publication = await self._repository.get_publication(actor.tenant_id, target_id)
        run = await self._repository.get_publish_run(actor.tenant_id, run_id)
        # Read last. If it's still this lock, no later change is in what was just read.
        owner = await self._repository.get_publication_lock(actor.tenant_id, target_id)
        if owner != run_id:
            raise ConflictError("Recovery must name the exact run holding this publication's lock")
        if has_no_run(run_id, run, "model", target_id, on_record=publication is not None):
            unsaved = taken_for_a_run(run_id)
            diagnostic = PublishRun(
                id=run_id,
                tenant_id=actor.tenant_id,
                publication_id=target_id,
                gateway_id=publication.gateway_id if publication else "",
                plan_id="",
                plan_digest="",
                actor_object_id=actor.object_id,
                status=PublishRunStatus.INTERRUPTED,
                errors=[
                    (RELEASED_WITHOUT_A_RUN if confirm_quiesced else NO_SAVED_RUN)
                    if unsaved else
                    "Retained mutation or credential-read lock; process liveness is unknown. "
                    "No ARM apply was admitted. Confirm the original process is stopped before "
                    "releasing this lock."
                ],
            )
            if not confirm_quiesced:
                return diagnostic
            if local_mutation_active(run_id):
                raise ConflictError("This process still has an active desired-state mutation")
            if unsaved and target_id in self._active:
                raise ConflictError(
                    "This process still has an active writer. Stop it before attempting recovery."
                )
            diagnostic.completed_at = utc_now()
            run = await save_release(self._repository, diagnostic)
            if publication:
                await self._repository.replace_published(
                    publication.model_copy(
                        update={
                            "last_plan_id": None,
                            "last_plan_digest": None,
                            "updated_at": utc_now(),
                        }
                    ),
                    self._audit(
                        actor,
                        "publication.unsavedRunRecovered" if unsaved
                        else "publication.mutationRecovered",
                        target_id,
                    ),
                    expected=publication,
                )
            await release_if_held(self._repository, actor.tenant_id, target_id, run_id)
            return run
        if (
            run is None
            or run.target != "model"
            or publication is None
            or run.publication_id != target_id
        ):
            raise ConflictError(
                "The retained lock has no matching publication/run recovery evidence"
            )
        if not confirm_quiesced:
            return run
        if target_id in self._active:
            raise ConflictError(
                "This process still has an active writer. Stop it before attempting recovery."
            )
        gateway = await self._load_gateway(actor, publication.gateway_id)
        self._require_writable(gateway)
        client = self._client_factory(gateway.arm_resource())
        writer = self._writer_factory(gateway.arm_resource())
        await self._assert_lock(publication, run)
        runtime = None
        if publication.is_self_hosted() and publication.runtime_target is not None:
            runtime = await require_runtime(
                self._repository, gateway, publication.runtime_target
            )
            basis = await self._require_fence(publication, client, runtime, recovering=True)
            # An unpublish keeps what allowed it, and with that the wait it already passed.
            run.fence_basis = run.fence_basis or basis
        # A visible resource never resolves an unconfirmed association or binding create.
        resources = list(publication.resources)
        for step in run.steps:
            if step.kind in EXACT_RUNTIME_RESOURCES:
                if runtime is None:
                    raise ConflictError("Recovery has no matching registered runtime.")
                binding, association = self._runtime_items(publication, runtime)
                item = binding if step.kind == binding.kind else association
                exact_id = writer.resource_id(item.segment)
                if step.resource_id != exact_id or step.name != item.name:
                    raise ConflictError("The recovery journal names a different runtime resource.")
                if step.write_outcome in {"pending", "created"}:
                    live = (
                        await client.get_named_value(item.name) if item == binding
                        else await client.get_gateway_api(
                            runtime.gateway_name, publication.api_name
                        )
                    )
                    if live is not None and step.write_outcome == "pending":
                        raise ConflictError(
                            "An unconfirmed APIM resource still exists. Do not claim or detach it "
                            "as part of recovery. Reconcile ownership first."
                        )
                    if live is not None:
                        if item == binding and not matching_binding(
                            live, binding_value(publication, runtime.gateway_name)
                        ):
                            raise ConflictError("The APIM publication binding has drifted.")
                        resources = _merge_resources(resources, [PublishedResource(
                            kind=step.kind, name=step.name, resource_id=step.resource_id,
                            created_by_mosaic=True,
                        )])
                continue
            if not step.created_by_mosaic or step.action == PublishAction.DELETE:
                continue
            item = _Resource(step.kind, step.name, "")
            if await self._exists(client, publication, item):
                resources = _merge_resources(
                    resources,
                    [
                        PublishedResource(
                            kind=step.kind,
                            name=step.name,
                            resource_id=step.resource_id,
                            created_by_mosaic=True,
                        )
                    ],
                )
        actual = publication.model_copy(update={"resources": resources})
        governed = publication.governed_access is not None or run.access_snapshot is not None
        errors: list[str] = []
        safe: ModelAccessSnapshot | None = None
        recovery_steps = list(run.steps)
        if governed:
            journal = self._recovery_journal(actual, writer, run, recovery_steps, resources)
            if runtime is not None and publication.runtime_target is not None:
                # Reading what's there took a while, so look again before anything is written.
                await self._require_fence(
                    publication, client,
                    await require_runtime(self._repository, gateway, publication.runtime_target),
                    recovering=True,
                )
            denied, errors = await self._establish_deny(actual, client, writer, journal)
            errors.extend(await self._suspend_owned_subscriptions(actual, client, writer, journal))
            if not denied or errors:
                await self._interrupted(
                    actual,
                    run,
                    "Explicit recovery could not confirm complete denial: " + "; ".join(errors),
                )
                return await self.get_run(actor, run.id)
            snapshot = run.access_snapshot or publication.applied_access
            if snapshot:
                safe = denied_access_snapshot(snapshot).model_copy(
                    update={
                        "version": max(
                            snapshot.version,
                            publication.applied_access.version if publication.applied_access else 0,
                        )
                        + 1
                    }
                )
        message = (
            "Operator-confirmed quiescence: runtime access is denied. Re-plan and review before "
            "restoring any grants."
            if governed
            else "Operator-confirmed quiescence: ownership retained. Re-plan before retrying."
        )
        await self._record_state(
            publication,
            status=PublicationStatus.FAILED,
            resources=resources,
            run_id=run.id,
            error=message,
            applied=False,
            access_snapshot=safe,
            access_state="failed" if governed else "pending",
        )
        recovered = run.model_copy(
            update={
                "status": PublishRunStatus.INTERRUPTED,
                "steps": recovery_steps,
                "errors": [*run.errors, message],
                "completed_at": utc_now(),
                "updated_at": utc_now(),
            }
        )
        await self._repository.save_publish_run(recovered)
        current = await self.get_publication(actor, target_id)
        await self._repository.save_publication(
            current, self._audit(actor, "publication.recovered", target_id)
        )
        await self._release_run(publication, run)
        return recovered
