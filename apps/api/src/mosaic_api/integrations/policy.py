import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from mosaic_api.clouds import AzureCloud, azure_ai_cloud, cloud_profile
from mosaic_api.domain import (
    ApiShape,
    ModelProvider,
    PolicyFacet,
    PolicyPreview,
    PolicyPreviewRequest,
    PolicySection,
    Publication,
    TokenEnforcement,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.anthropic import (
    append_model_guard,
    append_publication_route,
    keyless_sign_in,
    publication_facets,
    serves_from_anthropic,
)
from mosaic_api.integrations.anthropic_federation import (
    append_anthropic_sign_in,
    describe_sign_in,
)
from mosaic_api.integrations.apim.policy_semantics import analyze_policy
from mosaic_api.integrations.backend_keys import (
    describe_backend_key,
    is_backend_key_facet,
    set_backend_key,
    strip_caller_credentials,
)
from mosaic_api.integrations.body_fields import (
    REPEATED_NAMES,
    TOO_DEEP_BODY,
    UNFINISHED_BODY,
    append_scan,
    append_scan_refusals,
    scan_facet,
    scans_body,
)


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _token_limit_attributes(enforcement: TokenEnforcement) -> dict[str, str]:
    attributes = {
        "counter-key": enforcement.counter_key_expression,
        "estimate-prompt-tokens": _bool(enforcement.estimate_prompt_tokens),
    }
    if enforcement.tokens_per_minute:
        attributes["tokens-per-minute"] = str(enforcement.tokens_per_minute)
    if enforcement.token_quota:
        attributes["token-quota"] = str(enforcement.token_quota)
        attributes["token-quota-period"] = str(enforcement.token_quota_period)
    return attributes


def _serialize(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


def render_policy_preview(request: PolicyPreviewRequest) -> PolicyPreview:
    enforcement = request.enforcement

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    ET.SubElement(inbound, "base")
    ET.SubElement(
        inbound,
        "authentication-managed-identity",
        {"resource": request.backend_resource},
    )
    ET.SubElement(inbound, "llm-token-limit", _token_limit_attributes(enforcement))
    backend = ET.SubElement(policies, "backend")
    ET.SubElement(backend, "base")
    outbound = ET.SubElement(policies, "outbound")
    ET.SubElement(outbound, "base")
    on_error = ET.SubElement(policies, "on-error")
    ET.SubElement(on_error, "base")
    policy_xml = _serialize(policies)
    digest = hashlib.sha256(policy_xml.encode()).hexdigest()
    analysis = analyze_policy(policy_xml)
    return PolicyPreview(
        policy_xml=policy_xml,
        content_sha256=digest,
        facets=analysis.facets,
        unrecognized_elements=sorted(set(analysis.unrecognized_elements)),
    )


MANAGED_IDENTITY_RESOURCE = "https://cognitiveservices.azure.com"
# Foundry's Anthropic endpoint accepts only Entra tokens for this audience; a Cognitive Services
# token is refused with 401.
ANTHROPIC_MANAGED_IDENTITY_RESOURCE = "https://ai.azure.com"
# The Messages API rejects requests without a version. Clients normally send one; the gateway
# supplies this only when a request doesn't.
ANTHROPIC_VERSION = "2023-06-01"
METRIC_NAMESPACE = "mosaic"
# The only providers whose endpoints take the gateway's own Azure identity. The token opens every
# Azure AI resource the gateway can call, so no one else may receive it.
AZURE_IDENTITY_PROVIDERS = frozenset({ModelProvider.AZURE_OPENAI, ModelProvider.AZURE_AI_FOUNDRY})


def managed_identity_resource(
    shape: str | None, *, azure_cloud: AzureCloud | None = None,
    backend_url: str | None = None,
) -> str:
    """The Entra resource the gateway's managed identity requests a backend token for."""

    if backend_url is not None:
        detected = azure_ai_cloud(backend_url)
        parts = urlsplit(backend_url)
        # The host alone isn't enough: the token must be encrypted on the way, reach the port the
        # service listens on, and not share an address with someone else's credentials.
        if (
            detected is None
            or parts.scheme != "https"
            or parts.port not in {None, 443}
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError("Backend managed identity requires a verified https Azure AI address")
        if azure_cloud is not None and azure_cloud != detected:
            raise ValueError("Backend URL and Azure cloud do not match")
        azure_cloud = detected
    azure_cloud = azure_cloud or "commercial"
    profile = cloud_profile(azure_cloud)
    if shape == ApiShape.ANTHROPIC_MESSAGES:
        if azure_cloud == "government":
            raise ValueError("Anthropic managed identity is not verified in Azure Government")
        return ANTHROPIC_MANAGED_IDENTITY_RESOURCE
    return profile.cognitive_audience


@dataclass(frozen=True)
class IdentityBackend:
    """A model backend the gateway is about to sign in to with its own Azure identity.

    ``name`` is what an administrator knows its endpoint by, for a refusal to say. ``provider`` is
    None when MOSAIC doesn't know it, which is refused. ``url`` is where requests are sent, when
    the caller knows it.
    """

    name: str
    provider: str | None
    url: str | None = None


def not_azure(name: str) -> ValidationError:
    """The refusal for an endpoint that isn't Azure's and names no sign-in of its own."""

    return ValidationError(
        f"MOSAIC never sends the gateway's Azure identity to {name}: its record "
        "doesn't say it's an Azure OpenAI or Foundry endpoint, or name another way to "
        "sign in. Remove the endpoint and register it again.",
        details={"endpoint": name},
    )


def append_azure_identity(
    parent: ET.Element,
    backends: Sequence[IdentityBackend],
    *,
    shape: str | None,
    azure_cloud: AzureCloud,
    token_variable: str | None = None,
    self_hosted: bool = False,
) -> None:
    """Sign in to model backends with the gateway's Azure identity, or refuse.

    This is the only code that does so for a model, and it writes nothing unless every backend is
    known to be Azure OpenAI or Foundry. So a record that lacks its provider's own sign-in, or
    a provider added later, gets a refusal and never the token (ADR 0018). ``token_variable`` keeps
    the token in a variable for a pool whose attempts each set their own credential.
    """

    if not backends:
        raise ValidationError(
            "MOSAIC never sends the gateway's Azure identity to an endpoint it can't name."
        )
    for backend in backends:
        if backend.provider not in AZURE_IDENTITY_PROVIDERS:
            raise not_azure(backend.name)
        if backend.url is None:
            continue
        try:
            managed_identity_resource(shape, azure_cloud=azure_cloud, backend_url=backend.url)
        except ValueError as error:
            raise ValidationError(
                f"MOSAIC never sends the gateway's Azure identity to {backend.name}: its address "
                "isn't an https Azure AI address in the gateway's cloud.",
                details={"endpoint": backend.name},
            ) from error
    attributes = {"resource": managed_identity_resource(shape, azure_cloud=azure_cloud)}
    if token_variable is not None:
        attributes["output-token-variable-name"] = token_variable
    if self_hosted:
        attributes["authentication-provider"] = "WorkloadIdentity"
    ET.SubElement(parent, "authentication-managed-identity", attributes)


def add_shape_headers(parent: ET.Element, shape: str | None) -> None:
    """Request headers a shape needs on the way to its backend, if any.

    An Anthropic client authenticates with ``x-api-key``. Here that header carries a gateway
    credential, or nothing the backend should see, so it is removed before the gateway attaches
    its own credential: its managed identity token, or the backend key read from Key Vault.
    """

    if shape != ApiShape.ANTHROPIC_MESSAGES:
        return
    ET.SubElement(parent, "set-header", {"name": "x-api-key", "exists-action": "delete"})
    version = ET.SubElement(
        parent, "set-header", {"name": "anthropic-version", "exists-action": "skip"}
    )
    ET.SubElement(version, "value").text = ANTHROPIC_VERSION


def shape_removed_headers(shape: str | None) -> tuple[str, ...]:
    """The caller headers :func:`add_shape_headers` removes for a shape."""

    return ("x-api-key",) if shape == ApiShape.ANTHROPIC_MESSAGES else ()


def publication_backend(
    publication: Publication, endpoint_name: str | None, backend_url: str | None
) -> IdentityBackend:
    """Where a publication without a key would send the gateway's Azure identity.

    The provider is always the one the publication was created with, never the caller's claim.
    """

    name = endpoint_name or f"the endpoint behind {publication.display_name}"
    return IdentityBackend(name, publication.provider, backend_url)


@dataclass(frozen=True)
class PublicationPolicy:
    """The two documents a publication writes, reduced to facets before they leave this module.

    ``fragment_xml`` and ``api_policy_xml`` stay in process. ADR 0004's rule that MOSAIC-authored
    markup never crosses the API boundary applies to policy MOSAIC writes exactly as it does to
    policy it reads, so callers surface :attr:`facets` and :attr:`content_sha256` instead.
    """

    fragment_xml: str
    api_policy_xml: str
    content_sha256: str
    facets: list[PolicyFacet]
    unrecognized_elements: list[str]


def _anthropic_error(kind: str, message: str) -> str:
    return json.dumps(
        {"type": "error", "error": {"type": kind, "message": message}}, separators=(",", ":")
    )


def render_publication_policy(
    publication: Publication,
    *,
    endpoint_name: str | None = None,
    backend_url: str | None = None,
) -> PublicationPolicy:
    """Author the enforcement fragment and the thin API policy that includes it.

    Enforcement lives in the fragment rather than the API policy document so that the ownership
    seam ADR 0004 established survives publishing: there is exactly one place MOSAIC writes rules,
    and changing enforcement never rewrites a document another author might share.

    A publication whose endpoint is reached with an API key authenticates with that key rather than
    the gateway's managed identity: every caller credential is removed and the key header is set
    from the publication's Key Vault-backed named value (ADR 0018). Without a key, only an Azure
    OpenAI or Foundry endpoint is published. ``endpoint_name`` and ``backend_url`` are the
    endpoint's, where the caller has them.
    """

    if publication.api_shape in {ApiShape.VERTEX_GEMINI, ApiShape.OPENAI_CHAT}:
        raise ValidationError(
            "A model outside Azure is published only with governed access. "
            "MOSAIC writes no forwarding policy without it."
        )
    fragment = ET.Element("fragment")
    if serves_from_anthropic(publication):
        # The guard after it decides from the body, so the body has to mean one thing only.
        append_scan(fragment)
        append_scan_refusals(
            fragment,
            refused=_anthropic_error("invalid_request_error", REPEATED_NAMES),
            too_deep=_anthropic_error("invalid_request_error", TOO_DEEP_BODY),
            unfinished=_anthropic_error("api_error", UNFINISHED_BODY),
        )
    append_model_guard(fragment, publication)
    key_name = publication.backend_key_name
    sign_in = keyless_sign_in(publication)
    if key_name is not None or sign_in is not None:
        strip_caller_credentials(
            fragment,
            removed_headers=shape_removed_headers(publication.api_shape),
        )
    add_shape_headers(fragment, publication.api_shape)
    if key_name is not None:
        set_backend_key(fragment, shape=publication.api_shape, named_value=key_name)
    elif sign_in is None:
        append_azure_identity(
            fragment,
            [publication_backend(publication, endpoint_name, backend_url)],
            shape=publication.api_shape,
            azure_cloud=publication.azure_cloud,
        )
    append_publication_route(fragment, publication)
    ET.SubElement(fragment, "set-backend-service", {"backend-id": publication.backend_name})
    # Without enforcement the shape can't be token-metered on this gateway's tier, and neither
    # can it emit token metrics: both policies share the same tier support.
    if publication.enforcement is not None:
        ET.SubElement(
            fragment, "llm-token-limit", _token_limit_attributes(publication.enforcement)
        )
        metric = ET.SubElement(fragment, "llm-emit-token-metric", {"namespace": METRIC_NAMESPACE})
        ET.SubElement(metric, "dimension", {"name": "Publication", "value": publication.id})
        ET.SubElement(
            metric, "dimension", {"name": "Deployment", "value": publication.deployment_name}
        )
    fragment_xml = _serialize(fragment)

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    ET.SubElement(inbound, "base")
    ET.SubElement(inbound, "include-fragment", {"fragment-id": publication.fragment_name})
    if sign_in is not None:
        # The fragment has refused the call or removed the caller's credentials by now.
        append_anthropic_sign_in(inbound, sign_in)
    for section in ("backend", "outbound", "on-error"):
        ET.SubElement(ET.SubElement(policies, section), "base")
    api_policy_xml = _serialize(policies)

    # One digest over both documents. They are applied together and are meaningless apart, so a
    # change to either has to invalidate the plan an administrator approved.
    combined = hashlib.sha256(f"{fragment_xml}\n{api_policy_xml}".encode()).hexdigest()
    analysis = analyze_policy(fragment_xml)
    include_analysis = analyze_policy(api_policy_xml)
    if key_name is not None:
        for facet in analysis.facets:
            if is_backend_key_facet(facet, publication.api_shape):
                describe_backend_key(facet)
    return PublicationPolicy(
        fragment_xml=fragment_xml,
        api_policy_xml=api_policy_xml,
        content_sha256=combined,
        facets=[
            *([scan_facet(PolicySection.INBOUND)] if scans_body(fragment) else []),
            *publication_facets(analysis.facets, publication),
            *(
                include_analysis.facets if sign_in is None
                else describe_sign_in(include_analysis.facets)
            ),
        ],
        unrecognized_elements=sorted(
            set(analysis.unrecognized_elements) | set(include_analysis.unrecognized_elements)
        ),
    )
