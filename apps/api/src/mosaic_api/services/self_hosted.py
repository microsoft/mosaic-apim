"""Identity, inventory and qualification boundaries for self-hosted gateway profiles."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from urllib.parse import urlsplit

from mosaic_api.domain import (
    MCP_METADATA_API_NAME,
    ApimResourceId,
    ApiShape,
    AppliedSelfHostedRuntime,
    BackendProtection,
    ClientCertificateState,
    EntitlementSubjectKind,
    Gateway,
    GatewayRuntimeChoice,
    ManagementMode,
    McpAccessSnapshot,
    McpPublication,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelEndpoint,
    ModelProvider,
    Publication,
    PublicationStatus,
    PublishedResourceKind,
    PublishFenceBasis,
    PublishRun,
    PublishRunStatus,
    SelfHostedCheckName,
    SelfHostedCheckState,
    SelfHostedEvidence,
    SelfHostedEvidenceCreate,
    SelfHostedGateway,
    SelfHostedGatewayCandidate,
    SelfHostedGone,
    SelfHostedLimitKind,
    SelfHostedPublicationEvidence,
    SelfHostedRetirementPublication,
    SelfHostedStage,
    deterministic_id,
    mcp_server_url,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.access_policy import governed_operations
from mosaic_api.integrations.apim.client import (
    ApimClient,
    JsonObject,
    self_hosted_gateway_segment,
)
from mosaic_api.integrations.private_hosts import PrivateAddress, admit_private_chat_url
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.model_access import keep_lease, scope_lease

SELF_HOSTED_IMAGE = "2.13.2"
# Version 2 added the traces and token metric MOSAIC counts usage from. See ADR 0044.
RUNTIME_RULES = "self-hosted-chat/2"
MCP_RUNTIME_RULES = "self-hosted-mcp/2"
# A private model server the gateway signs in to, and one that only its network protects.
PRIVATE_CHAT_RULES = "self-hosted-openai-chat/1"
PRIVATE_CHAT_BOUNDARY_RULES = "self-hosted-openai-chat-boundary/1"
CHECKS = {
    "ingress": "The approved local TLS ingress and Azure-ingress denial are unconfirmed.",
    "backend": "Runtime workload identity and backend reachability are unconfirmed.",
    "policy": "The effective Chat and enforcement policy set is unconfirmed on this runtime.",
    "telemetry": "Grant attribution, token usage and budget propagation are unconfirmed.",
    "topology": "Single-replica topology and stale-configuration containment are unconfirmed.",
}
MCP_CHECKS = {
    **CHECKS,
    "policy": "Native MCP streaming and grant enforcement are unconfirmed on this runtime.",
    "telemetry": "MCP grant attribution, call limits and budget propagation are unconfirmed.",
    "discovery": "Local OAuth discovery and the native authentication challenge are unconfirmed.",
}
PRIVATE_CHAT_CHECKS = {
    **CHECKS,
    "backend": "Reaching the approved model server, and signing in to it, is unconfirmed.",
}
PRIVATE_CHAT_BOUNDARY_CHECKS = {
    **PRIVATE_CHAT_CHECKS,
    "boundary": "Nobody has measured that callers can't reach the model server directly.",
}
_CHECKS_BY_RULES = {
    RUNTIME_RULES: CHECKS,
    MCP_RUNTIME_RULES: MCP_CHECKS,
    PRIVATE_CHAT_RULES: PRIVATE_CHAT_CHECKS,
    PRIVATE_CHAT_BOUNDARY_RULES: PRIVATE_CHAT_BOUNDARY_CHECKS,
}
# Provable while nobody can call the API, so these come first; the rest need a caller.
QUALIFYING_CHECKS = ("ingress", "topology")
CHECK_ORDER = ("ingress", "topology", "backend", "boundary", "policy", "telemetry", "discovery")
# A proof run shows these only by having a call served.
_SERVED_CHECKS = frozenset({"backend", "boundary", "policy", "telemetry"})
LIMIT_LABELS = {
    "callLimit": "a call limit",
    "callQuota": "a call quota",
    "tokenLimit": "a tokens-per-minute limit",
    "tokenQuota": "a token quota",
}
EVIDENCE_LIFETIME = timedelta(days=30)
# A fence only has to outlast the cleanup it permits.
FENCE_LIFETIME = timedelta(hours=1)
# How long a gateway reported as gone must have shown no sign of life before its publications can be
# removed without a proof run. See ADR 0053.
GONE_QUIET_PERIOD = timedelta(hours=24)
# How far back MOSAIC looks for the last counted call, so a report can say when it was.
GONE_CALLS_SHOWN = timedelta(days=30)
GONE_BLOCKS_ACCESS = (
    "This gateway is reported as gone, so nobody can be given access on it. Withdraw the report "
    "first if it's running."
)
REPORT_MAX_AGE = timedelta(hours=1)
CLOCK_SKEW = timedelta(minutes=2)
RUNTIME_ACTIONS = (
    "Microsoft.ApiManagement/service/gateways/read",
    *(
        f"Microsoft.ApiManagement/service/{path}/{action}"
        for path in ("gateways/apis", "namedValues")
        for action in ("read", "write", "delete")
    ),
)


def _is_dns_hostname(host: str) -> bool:
    labels = host.split(".")
    return (
        len(labels) >= 2
        and labels[-1][:1].isalpha()
        and all(
            1 <= len(label) <= 63
            and label.isascii()
            and label[0].isalnum()
            and label[-1].isalnum()
            and label.replace("-", "").isalnum()
            for label in labels
        )
    )


def ingress_origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        raise ValidationError("Enter a valid HTTPS ingress origin.") from None
    if (
        re.search(r"[\x00-\x20\\%?#@]", value)
        or parsed.scheme != "https"
        or parsed.path not in {"", "/"}
        or not _is_dns_hostname(host)
        or host.endswith(".localhost")
        or (port is not None and not 1 <= port <= 65535)
        or parsed.netloc.lower() != host + (f":{port}" if port is not None else "")
    ):
        raise ValidationError(
            "Enter a DNS-based HTTPS ingress origin with no credentials, path, query or fragment."
        )
    return f"https://{host}" + (f":{port}" if port not in {None, 443} else "")


def child_candidate(
    gateway: Gateway, item: JsonObject, *, expected_name: str | None = None
) -> SelfHostedGatewayCandidate:
    name = item.get("name")
    if not isinstance(name, str):
        raise ConflictError("API Management returned a gateway without an exact identity.")
    try:
        self_hosted_gateway_segment(name)
    except ValueError:
        raise ConflictError("API Management returned an invalid self-hosted gateway.") from None
    resource_id = f"{gateway.arm_resource().canonical}/gateways/{name}"
    observed_id = item.get("id")
    if (
        not isinstance(observed_id, str)
        or observed_id.casefold() != resource_id.casefold()
        or (expected_name is not None and name.casefold() != expected_name.casefold())
    ):
        raise ConflictError("The gateway returned by API Management is outside this parent.")
    return SelfHostedGatewayCandidate(gateway_name=name, resource_id=resource_id)


async def require_runtime(
    repo: GatewayRepository, gateway: Gateway, choice: GatewayRuntimeChoice
) -> SelfHostedGateway:
    item = await repo.get_self_hosted_gateway(gateway.tenant_id, choice.runtime_id or "")
    if (
        item is None
        or item.parent_gateway_id != gateway.id
        or item.parent_resource_id.casefold() != gateway.arm_resource().canonical.casefold()
    ):
        raise ConflictError(
            "The selected self-hosted gateway is unavailable for this APIM service."
        )
    return item


def require_writable(gateway: Gateway) -> None:
    """Refuse a change to a gateway MOSAIC only observes, or can't write to."""

    if gateway.management_mode != ManagementMode.MANAGE:
        raise ConflictError(
            "This gateway is in observe mode. Switch it to managed first.",
            details={"gatewayId": gateway.id, "managementMode": str(gateway.management_mode)},
        )
    if not gateway.access.can_write:
        raise ConflictError(
            "MOSAIC cannot write to this gateway. Grant the role shown on the gateway and "
            "re-run the access check.",
            details={"gatewayId": gateway.id, "missingActions": gateway.access.missing_actions},
        )


def _require_supported_runtime(gateway: Gateway, runtime: SelfHostedGateway) -> None:
    if (
        gateway.azure_cloud != "commercial"
        or (gateway.capabilities.sku_name or "").casefold() != "developer"
        or runtime.image_version != SELF_HOSTED_IMAGE
    ):
        raise ValidationError(
            f"The first self-hosted profile requires Commercial Developer APIM and image "
            f"{SELF_HOSTED_IMAGE}. Use a qualified runtime."
        )


def require_chat_profile(
    gateway: Gateway,
    runtime: SelfHostedGateway,
    provider: ModelProvider,
    api_shape: ApiShape | None,
    chat: bool,
    access: ModelAccessSettings | None,
    *,
    backend_key: bool,
) -> None:
    _require_supported_runtime(gateway, runtime)
    if (
        provider != ModelProvider.AZURE_OPENAI
        or api_shape != ApiShape.AZURE_OPENAI
        or not chat
        or access is None
        or access.keys_enabled
        or backend_key
    ):
        raise ValidationError(
            "Self-hosted publishing supports governed Azure OpenAI Chat with Entra only "
            "and workload identity to the backend."
        )


async def require_private_chat_profile(
    repository: GatewayRepository,
    gateway: Gateway,
    runtime: SelfHostedGateway,
    endpoint: ModelEndpoint,
    api_shape: ApiShape | None,
    access: ModelAccessSettings | None,
) -> None:
    """Refuse a private model server on any gateway but the one it was approved for."""

    _require_supported_runtime(gateway, runtime)
    if api_shape != ApiShape.OPENAI_CHAT or access is None or access.keys_enabled:
        raise ValidationError(
            "A self-hosted model server is published as governed chat, and its callers sign in "
            "with Microsoft Entra only. Turn off caller keys."
        )
    await approved_address(repository, gateway, runtime, endpoint)


async def approved_address(
    repository: GatewayRepository,
    gateway: Gateway,
    runtime: SelfHostedGateway,
    endpoint: ModelEndpoint,
) -> PrivateAddress:
    """The address a gateway may call, checked again each time rather than trusted as stored.

    Every plan and apply comes through here, so a rule that gets stricter, a record that no longer
    says what was approved, or a gateway registered at that address since, stops the next one.
    """

    settings = endpoint.self_hosted
    if settings is None:
        raise ValidationError("This endpoint isn't a self-hosted model server.")
    try:
        address = admit_private_chat_url(str(endpoint.endpoint))
    except ValueError as error:
        raise ValidationError(
            f"{error}. Remove this endpoint and register the server again.",
            details={"modelEndpointId": endpoint.id, "reason": "privateHostRefused"},
        ) from None
    if (
        settings.gateway_id != gateway.id
        or settings.runtime_id != runtime.id
        or settings.approval.runtime_id != runtime.id
        or settings.approval.address != address.authority
    ):
        raise ValidationError(
            f"{endpoint.name} is approved only for the self-hosted gateway "
            f"{settings.runtime_name}. Publish it there, or register the server again for this "
            "gateway.",
            details={"modelEndpointId": endpoint.id, "reason": "privateHostNotApproved"},
        )
    await refuse_gateway_address(repository, gateway.tenant_id, address)
    return address


async def refuse_gateway_address(
    repository: GatewayRepository, tenant_id: str, address: PrivateAddress
) -> None:
    """Refuse the address of any gateway MOSAIC knows, which could have it call itself forever.

    A gateway with a domain of its own can be recognized only once it's registered here.
    """

    own: set[str | None] = set()
    for gateway in await repository.list_gateways(tenant_id):
        if gateway.capabilities.gateway_url is not None:
            own.add(urlsplit(str(gateway.capabilities.gateway_url)).hostname)
        for runtime in await repository.list_self_hosted_gateways(tenant_id, gateway.id):
            own.add(urlsplit(runtime.ingress_origin).hostname)
    if address.host in {name.lower() for name in own if name}:
        raise ValidationError(
            f"{address.host} is a gateway's own address, not a model server's. Register the model "
            "server at its own address."
        )


CERTIFICATE_WARNING = timedelta(days=30)


def certificate_state(
    certificate_id: str, item: JsonObject | None, now: datetime
) -> ClientCertificateState:
    """What API Management says about a client certificate, and anything that would stop a call."""

    properties = (item or {}).get("properties")
    if not isinstance(properties, dict):
        return ClientCertificateState(
            certificate_id=certificate_id,
            problem=f"API Management has no client certificate named {certificate_id}.",
        )
    try:
        expires = datetime.fromisoformat(str(properties.get("expirationDate")))
    except ValueError:
        return ClientCertificateState(
            certificate_id=certificate_id,
            problem=f"API Management didn't say when client certificate {certificate_id} expires.",
        )
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=now.tzinfo)
    vault = properties.get("keyVault")
    status = vault.get("lastStatus") if isinstance(vault, dict) else None
    problem = None
    if expires <= now:
        problem = f"Client certificate {certificate_id} expired on {expires.date().isoformat()}."
    elif isinstance(status, dict) and str(status.get("code", "")).casefold() != "success":
        problem = f"API Management can't read client certificate {certificate_id} from Key Vault."
    return ClientCertificateState(
        certificate_id=certificate_id, expires_on=expires, problem=problem
    )


def certificate_warnings(state: ClientCertificateState | None, now: datetime) -> list[str]:
    if (
        state is None or state.problem is not None or state.expires_on is None
        or state.expires_on - now > CERTIFICATE_WARNING
    ):
        return []
    return [
        f"Client certificate {state.certificate_id} expires on "
        f"{state.expires_on.date().isoformat()}. Calls stop then unless it's renewed."
    ]


def runtime_rules(publication: Publication | McpPublication, *, applied: bool = False) -> str:
    """The checks a publication is held to, as planned now or as its last apply left it."""

    if isinstance(publication, McpPublication):
        return MCP_RUNTIME_RULES
    planned = publication.private_backend.protection if publication.private_backend else None
    runtime = publication.applied_runtime
    protection = runtime.protection if applied and runtime is not None else planned
    if protection is None:
        return RUNTIME_RULES
    return PRIVATE_CHAT_BOUNDARY_RULES if protection == "networkBoundary" else PRIVATE_CHAT_RULES


def binding_name(publication: Publication | McpPublication) -> str:
    digest = hashlib.sha256(publication.api_name.casefold().encode()).hexdigest()
    return f"mosaic-binding-{digest[:24]}"


def binding_value(publication: Publication | McpPublication, child_name: str) -> str:
    if isinstance(publication, McpPublication):
        source = {"kind": "mcp", "endpoint": publication.mcp_endpoint_id}
    else:
        source = {
            "kind": "model",
            "endpoint": publication.model_endpoint_id,
            "deployment": publication.deployment_name,
        }
    return json.dumps(
        {
            "version": 1,
            **source,
            "publication": publication.id,
            "api": publication.api_name,
            "target": "selfHosted",
            "gateway": child_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def matching_binding(item: JsonObject, value: str) -> bool:
    props = item.get("properties")
    return (
        isinstance(props, dict)
        and props.get("secret") is False
        and props.get("value") == value
        and props.get("keyVault") is None
    )


def simple_service_policy(xml: str | None) -> bool:
    if xml is None:
        return True
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return False
    return root.tag == "policies" and all(
        section.tag in {"inbound", "backend", "outbound", "on-error"}
        and all(
            (
                element.tag == "base"
                or (section.tag == "backend" and element.tag == "forward-request")
            )
            and not element.attrib
            and not len(element)
            for element in section
        )
        for section in root
    )


def _policy_content(xml: str) -> list[tuple[str, dict[str, str], list[str], int]]:
    """Every element in document order, without the indentation between elements.

    Only whitespace that is all the text an element has around its children is indentation. Any
    other text is a value the gateway acts on, so it's kept exactly, spaces included.
    """

    content = []
    for element in ET.fromstring(xml).iter():
        text = [element.text or "", *(child.tail or "" for child in element)]
        if len(element) and not "".join(text).strip(" \t\r\n"):
            text = []
        content.append((element.tag, element.attrib, text, len(element)))
    return content


def same_policy(live: str | None, reviewed: str) -> bool:
    """Whether API Management holds the policy that was reviewed.

    It stores a policy re-indented, with its own line endings, so the text it returns never equals
    the text MOSAIC sent. Everything but indentation and comments must still match.
    """

    if live is None:
        return False
    try:
        return _policy_content(live) == _policy_content(reviewed)
    except ET.ParseError:
        return False


def refuses_every_call(document: str | None) -> bool:
    """Whether a policy or a fragment answers every call itself, whatever it answers.

    An administrator who shuts an API by hand doesn't have to use MOSAIC's wording, or put it
    where MOSAIC does. A ``return-response`` that no condition guards ends every call before it's
    routed in ``inbound``, instead of calling the model in ``backend``, and instead of giving the
    caller its answer in ``outbound``. In ``on-error`` it only answers a call that already failed.
    """

    if document is None:
        return False
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        return False
    if root.tag == "fragment":
        return root.find("return-response") is not None
    return any(
        root.find(f"{section}/return-response") is not None
        for section in ("inbound", "backend", "outbound")
    )


def fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def runtime_fingerprint(runtime: SelfHostedGateway) -> str:
    # Where usage is counted from, and a report that it's gone, change nothing a proof run measured.
    return fingerprint(runtime.model_dump(
        mode="json", exclude={"mcp_discovery_link", "usage_source", "gone", "etag"}
    ))


@dataclass(frozen=True)
class RuntimeEvidence:
    """What has been measured for one scope. ``None`` limits mean every kind was observed."""

    scope: str
    rules_revision: str
    checked_at: datetime
    expires_at: datetime
    confirmed: frozenset[str]
    limits: frozenset[str] | None = None
    states: Mapping[str, SelfHostedCheckState] = field(default_factory=dict)


# Reads by tenant and scope. Production reads recorded proof runs (``recorded_evidence``); MOSAIC
# never calls a local ingress itself, because it usually can't reach one.
EvidenceReader = Callable[[str, str], Awaitable[RuntimeEvidence | None]]


def check_labels(rules: str) -> dict[str, str]:
    return _CHECKS_BY_RULES[rules]


def recorded_evidence(repo: GatewayRepository) -> EvidenceReader:
    async def read(tenant_id: str, scope: str) -> RuntimeEvidence | None:
        records = await repo.list_self_hosted_evidence(tenant_id, scope=scope)
        return combine_evidence(records, scope, utc_now())

    return read


def combine_evidence(
    records: Sequence[SelfHostedEvidence], scope: str, now: datetime
) -> RuntimeEvidence | None:
    """Reduce proof runs, oldest first, to each check's latest result.

    A run that didn't make a check leaves the earlier result alone; one that failed it replaces an
    earlier confirmation, so re-running after a change can only be used to find out, never to hide.
    """

    if not records:
        return None
    states: dict[str, SelfHostedCheckState] = {}
    limits: dict[str, datetime] = {}
    for record in records:
        fence = record.fence_scope == scope
        results: dict[str, str] = (
            dict.fromkeys(QUALIFYING_CHECKS, record.fence) if fence
            else {str(name): str(outcome) for name, outcome in record.results.items()}
        )
        expires = record.fence_expires_at if fence else record.expires_at
        for check, outcome in results.items():
            if outcome == "notRun" or expires is None:
                continue
            live: Literal["confirmed", "failed", "expired"] = (
                "failed" if outcome == "failed" else "confirmed" if now < expires else "expired"
            )
            states[check] = SelfHostedCheckState(
                check=cast(SelfHostedCheckName, check),
                state=live,
                needed_for="qualifying" if check in QUALIFYING_CHECKS else "open",
                checked_at=record.checked_at,
                expires_at=expires if live != "failed" else None,
            )
            if check == "policy":
                if outcome == "failed":
                    limits.clear()
                else:
                    limits.update(dict.fromkeys(record.observed_limits, expires))
    return RuntimeEvidence(
        scope=scope,
        rules_revision=records[-1].rules_revision,
        checked_at=records[-1].checked_at,
        # Each check carries its own expiry above, so the set as a whole never lapses.
        expires_at=datetime.max.replace(tzinfo=now.tzinfo),
        confirmed=frozenset(name for name, item in states.items() if item.state == "confirmed"),
        limits=frozenset(kind for kind, until in limits.items() if now < until),
        states=states,
    )


def policy_limits(*documents: str | None) -> list[SelfHostedLimitKind]:
    """The kinds of limit these policies enforce, whoever they enforce them on."""

    found: set[SelfHostedLimitKind] = set()
    for document in documents:
        for element in ET.fromstring(document).iter() if document else ():
            if element.tag == "rate-limit-by-key":
                found.add("callLimit")
            elif element.tag == "quota-by-key":
                found.add("callQuota")
            elif element.tag == "llm-token-limit":
                if "tokens-per-minute" in element.attrib:
                    found.add("tokenLimit")
                if "token-quota" in element.attrib:
                    found.add("tokenQuota")
    return sorted(found)


AccessSnapshot = ModelAccessSnapshot | McpAccessSnapshot


def _callers(snapshot: AccessSnapshot | None) -> dict[str, JsonObject]:
    """Each enabled grant as compiled, so any change to what it allows or requires shows."""

    if snapshot is None or not (
        snapshot.settings.entra_enabled or snapshot.settings.keys_enabled
    ):
        return {}
    return {
        grant.entitlement_id: grant.model_dump(mode="json", exclude={"display_name"})
        for grant in snapshot.grants if grant.enabled
    }


def serves_callers(snapshot: AccessSnapshot | None) -> bool:
    return bool(_callers(snapshot))


def publication_stage(snapshot: AccessSnapshot | None, actor_object_id: str) -> SelfHostedStage:
    callers = _callers(snapshot)
    if snapshot is None or not callers:
        return "closed"
    own = all(
        grant.subject.kind == EntitlementSubjectKind.USER
        and grant.object_id.casefold() == actor_object_id.casefold()
        for grant in snapshot.grants if grant.enabled
    )
    return "qualifying" if own else "open"


def only_narrows(
    publication: Publication | McpPublication, snapshot: AccessSnapshot | None, scope: str,
    limits: Iterable[str],
) -> bool:
    """Whether a plan leaves every remaining caller exactly as applied and adds nobody.

    Expiry must never keep access alive: an administrator revoking a grant after the
    evidence expired is making the runtime safer, not trusting it further.
    """

    applied, before = publication.applied_runtime, publication.applied_access
    if (
        applied is None or before is None or snapshot is None
        or publication.access_state != "applied" or applied.evidence_scope != scope
        or snapshot.settings != before.settings or snapshot.pools != before.pools
        or getattr(snapshot, "publication_enforcement", None)
        != getattr(before, "publication_enforcement", None)
        or not set(limits) <= set(applied.limits)
    ):
        return False
    remaining, previous = _callers(snapshot), _callers(before)
    return bool(remaining) and len(remaining) < len(previous) and all(
        previous.get(entitlement) == caller for entitlement, caller in remaining.items()
    )


@dataclass(frozen=True)
class Qualification:
    """What a plan needs from a runtime, and what has been measured there."""

    stage: SelfHostedStage
    narrowing: bool
    required: list[SelfHostedCheckName]
    limits: list[SelfHostedLimitKind]
    observed_limits: list[SelfHostedLimitKind]
    checks: list[SelfHostedCheckState]
    blockers: list[str]


def required_checks(stage: str, rules: str) -> list[SelfHostedCheckName]:
    names: Iterable[str] = (
        () if stage == "closed"
        else QUALIFYING_CHECKS if stage == "qualifying"
        else check_labels(rules)
    )
    return [cast(SelfHostedCheckName, name) for name in names]


async def qualify(
    reader: EvidenceReader | None, publication: Publication | McpPublication,
    snapshot: AccessSnapshot | None, actor_object_id: str, scope: str, *,
    rules: str, limits: list[SelfHostedLimitKind], gone: SelfHostedGone | None = None,
) -> Qualification:
    stage = publication_stage(snapshot, actor_object_id)
    narrowing = stage != "closed" and only_narrows(publication, snapshot, scope, limits)
    required = [] if narrowing else required_checks(stage, rules)
    evidence = await reader(publication.tenant_id, scope) if reader is not None else None
    return Qualification(
        stage=stage, narrowing=narrowing, required=required, limits=limits,
        observed_limits=(
            [] if evidence is None else limits if evidence.limits is None
            else [kind for kind in limits if kind in evidence.limits]
        ),
        checks=check_states(evidence, rules),
        blockers=[
            *([GONE_BLOCKS_ACCESS] if gone is not None and stage != "closed" else []),
            *missing_checks(evidence, scope, required, rules=rules, limits=limits),
        ],
    )


def check_states(evidence: RuntimeEvidence | None, rules: str) -> list[SelfHostedCheckState]:
    states = []
    for name in sorted(check_labels(rules), key=CHECK_ORDER.index):
        known = evidence.states.get(name) if evidence else None
        if known is None:
            confirmed = evidence is not None and name in evidence.confirmed
            known = SelfHostedCheckState(
                check=cast(SelfHostedCheckName, name),
                state="confirmed" if confirmed else "unproven",
                needed_for="qualifying" if name in QUALIFYING_CHECKS else "open",
                checked_at=evidence.checked_at if evidence and confirmed else None,
                expires_at=evidence.expires_at if evidence and confirmed else None,
            )
        states.append(known)
    return states


def missing_checks(
    evidence: RuntimeEvidence | None, scope: str, required: Iterable[str], *,
    rules: str, limits: Iterable[str] = (),
) -> list[str]:
    required = list(required)
    if not required:
        return []
    labels = check_labels(rules)
    if evidence is None:
        return [labels[check] for check in required]
    now = utc_now()
    if (
        evidence.scope != scope
        or evidence.rules_revision != rules
        or not evidence.checked_at <= now < evidence.expires_at
    ):
        return ["The selected runtime's evidence is stale or no longer matches this plan."]
    missing = [labels[check] for check in required if check not in evidence.confirmed]
    if "policy" in required and "policy" in evidence.confirmed and evidence.limits is not None:
        missing.extend(
            f"No proof run has seen this runtime enforce {LIMIT_LABELS[kind]}."
            for kind in limits if kind not in evidence.limits
        )
    return missing


async def missing_evidence(
    reader: EvidenceReader | None, tenant_id: str, scope: str, required: Iterable[str], *,
    rules: str, limits: Iterable[str] = (),
) -> list[str]:
    evidence = await reader(tenant_id, scope) if reader is not None else None
    return missing_checks(evidence, scope, required, rules=rules, limits=limits)


async def last_run_of(
    repo: GatewayRepository, publication: Publication | McpPublication
) -> PublishRun | None:
    """The last apply or unpublish of a publication, whether or not it succeeded."""

    if publication.last_run_id is None:
        return None
    return await repo.get_publish_run(publication.tenant_id, publication.last_run_id)


def teardown_scope(
    publication: Publication | McpPublication, runtime: SelfHostedGateway,
    last_run: PublishRun | None,
) -> str:
    """What a fence covers: this runtime as the latest run left it.

    Any later apply, even one that failed, may have sent the runtime an allow it still holds. So
    a fence stands only until the next run, and cleanup after one needs a new measurement.

    The run's end is part of it. The publication shows a result before its run has ended, and
    nothing marks a run whose process died. So a fence recorded while the run has no end, or before
    it was recovered, can only be used to recover it. Recovery sets a new end, and only closes.
    """

    applied = publication.last_applied_at
    ended = last_run.completed_at if last_run is not None else None
    return fingerprint({
        "teardown": publication.id, "runtime": runtime_fingerprint(runtime),
        "run": publication.last_run_id, "ended": ended.isoformat() if ended else None,
        "applied": applied.isoformat() if applied else None,
    })


async def _last_written(
    repo: GatewayRepository, publication: Publication | McpPublication,
    last_run: PublishRun | None,
) -> datetime | None:
    """The latest time MOSAIC knows the last run on a publication was still at work.

    That's when the run ended, once it has given up the publication's lock. Until then it's when
    progress was last saved: a run can have an end and still need recovering, and an attempt at that
    may have written since. A process that died may also have written once more after its last save.
    ``teardown_scope`` keeps a fence recorded meanwhile from allowing cleanup.
    """

    if publication.last_run_id is None:
        return publication.last_applied_at
    if last_run is not None and last_run.completed_at is not None:
        holder = await repo.get_publication_lock(publication.tenant_id, publication.id)
        if holder != last_run.id:
            return last_run.completed_at
    saved = publication.updated_at
    return saved if last_run is None else max(saved, last_run.updated_at)


async def require_fenced_ingress(
    repo: GatewayRepository, reader: EvidenceReader | None,
    publication: Publication | McpPublication, runtime: SelfHostedGateway,
) -> None:
    """Refuse cleanup until the local ingress was seen refusing the callers it used to serve.

    A cached allow can survive loss of cloud connectivity, so an ARM deny isn't a fence.
    """

    if publication.access_state == "applied" and serves_callers(publication.applied_access):
        raise ConflictError(
            "This publication still serves callers on its self-hosted gateway. Disable its "
            "grants and apply, then record a proof run that shows the gateway refuses them.",
            details={"reason": "localGatewayNotFenced"},
        )
    rules = runtime_rules(publication, applied=True)
    scope = teardown_scope(publication, runtime, await last_run_of(repo, publication))
    if await missing_evidence(
        reader, publication.tenant_id, scope, QUALIFYING_CHECKS, rules=rules,
    ):
        raise ConflictError(
            "The local ingress is not confirmed fenced. Make a new proof run that shows the "
            "gateway refuses its former callers, record it, then try again within the hour. If "
            "the gateway no longer exists, retire it under Gateways, Self-hosted gateways.",
            details={"reason": "localGatewayNotFenced"},
        )


# When a self-hosted gateway last had a call counted, by lowercased API name, from a day on.
CountedCalls = Callable[[SelfHostedGateway, datetime], Awaitable[Mapping[str, datetime]]]
# Whether a self-hosted gateway's calls are being counted, so a call would show it's running.
CallsCounted = Callable[[SelfHostedGateway], Awaitable[bool]]
WaitState = Literal["closed", "recovered", "notAttached", "enabled", "answered", "interrupted",
                    "running"]


@dataclass(frozen=True)
class PublicationWait:
    """What one publication's quiet period is counted from, or why it hasn't started."""

    publication: Publication | McpPublication
    state: WaitState
    since: datetime | None = None
    # The latest sign after ``since`` that the gateway still ran.
    answered_at: datetime | None = None


@dataclass(frozen=True)
class GoneReview:
    """What MOSAIC's records say about a gateway reported as gone."""

    waits: list[PublicationWait]
    last_proof_run: datetime | None
    last_counted_call: datetime | None
    # The latest start of any publication's wait, or None when no wait has started.
    quiet_since: datetime | None
    # Why a report made at the reviewed time no longer counts.
    voided: str | None

    def named(self, state: WaitState) -> list[PublicationWait]:
        return [wait for wait in self.waits if wait.state == state]


async def runtime_publications(
    repo: GatewayRepository, runtime: SelfHostedGateway
) -> list[Publication | McpPublication]:
    models = await repo.list_publications(runtime.tenant_id, gateway_id=runtime.parent_gateway_id)
    servers = await repo.list_mcp_publications(
        runtime.tenant_id, gateway_id=runtime.parent_gateway_id
    )
    found: list[Publication | McpPublication] = [*models, *servers]
    return [
        item for item in found
        if item.runtime_target is not None and item.runtime_target.runtime_id == runtime.id
    ]


def waits_with_its_gateway(publication: Publication | McpPublication) -> bool:
    """Whether a publication has to pass its wait before anything leaves its gateway.

    Callers can be served through resources MOSAIC didn't create, so those count too.
    """

    return publication.may_own_gateway_state() or publication.applied_runtime is not None


def _kept_close(run: PublishRun | None, declared_at: datetime | None) -> datetime | None:
    """When its publication was closed, if the run is an unpublish this same report allowed.

    It only takes access away, so one that stopped partway, or is still going, doesn't start the
    wait again. It keeps its own start: the gateway's may be later, and would hide a call that was
    counted late.
    """

    basis = run.fence_basis if run is not None else None
    if basis is None or declared_at is None or basis.declared_at != declared_at:
        return None
    return basis.closed_at


def _wait(
    publication: Publication | McpPublication, run: PublishRun | None, declared_at: datetime
) -> PublicationWait:
    """When a publication was last shut to everyone, going by its last run."""

    if publication.access_state == "unknown":
        return PublicationWait(publication, "interrupted")
    if kept := _kept_close(run, declared_at):
        return PublicationWait(publication, "closed", kept)
    if publication.access_state == "applying" or publication.status == PublicationStatus.APPLYING:
        return PublicationWait(publication, "running")
    if serves_callers(publication.applied_access):
        return PublicationWait(publication, "enabled")
    if run is not None and run.completed_at is None:
        # Its result is saved before its end. If its process died in between, nothing says when it
        # stopped writing. Recovering it sets an end, and only closes, so the wait starts there.
        return PublicationWait(publication, "running")
    if run is None or run.status == PublishRunStatus.SUCCEEDED:
        since = publication.last_applied_at
    else:
        # A run that failed may have let someone in before it was put back.
        since = run.completed_at
    if since is None:
        return PublicationWait(publication, "enabled")
    recovered = run is not None and run.status == PublishRunStatus.INTERRUPTED
    return PublicationWait(publication, "recovered" if recovered else "closed", since)


async def _cant_be_closed(
    client: ApimClient, runtime: SelfHostedGateway, publication: Publication | McpPublication
) -> bool:
    """Whether API Management lost the link that another apply would need to close it again.

    An apply makes a link again only if MOSAIC removed it, so it's no longer on record, and only
    while the gateway is there to link to.
    """

    if await client.get_gateway_api(runtime.gateway_name, publication.api_name) is not None:
        return False
    return any(
        item.kind == PublishedResourceKind.GATEWAY_API for item in publication.resources
    ) or await client.get_self_hosted_gateway(runtime.gateway_name) is None


async def review_gone(
    repo: GatewayRepository, client: ApimClient, calls: CountedCalls | None,
    runtime: SelfHostedGateway, declared_at: datetime,
    publication: Publication | McpPublication | None = None,
) -> GoneReview:
    """Read when each publication on a runtime was shut, and any sign of life since.

    Nothing in Azure shows that a gateway stopped, so this only looks for signs that it didn't: a
    proof run reached it, or it answered a call that was counted. ``publication`` is used in place
    of its stored record, which a run in progress has already changed.
    """

    waits: list[PublicationWait] = []
    applied: str | None = None
    for item in await runtime_publications(repo, runtime):
        if publication is not None and item.id == publication.id:
            item = publication
        run = (
            await repo.get_publish_run(item.tenant_id, item.last_run_id)
            if item.last_run_id else None
        )
        if run is not None and run.fence_basis is None and run.started_at > declared_at:
            applied = item.display_name
        if waits_with_its_gateway(item):
            waits.append(_wait(item, run, declared_at))

    proofs = [
        (max(record.created_at, record.checked_at), record.publication_id)
        for record in await repo.list_self_hosted_evidence(
            runtime.tenant_id, runtime_id=runtime.id
        )
    ]
    earliest = min([declared_at, *(wait.since for wait in waits if wait.since)])
    counted = (
        dict(await calls(runtime, earliest - GONE_CALLS_SHOWN)) if calls is not None else {}
    )
    last_proof = max((at for at, _ in proofs), default=None)
    last_call = max(counted.values(), default=None)
    last_sign = max((at for at in (last_proof, last_call) if at), default=None)

    settled: list[PublicationWait] = []
    for wait in waits:
        item, since = wait.publication, wait.since
        own = [at for at, owner in proofs if owner == item.id]
        own += [at for api, at in counted.items() if api == item.api_name.casefold()]
        later = since is not None and last_sign is not None and last_sign > since
        if (wait.state == "enabled" or later) and await _cant_be_closed(client, runtime, item):
            # Nobody knows when the link went, so only the report gives a time to count from.
            wait = PublicationWait(item, "notAttached", declared_at)
        elif since is not None and own and max(own) > since:
            wait = PublicationWait(item, "answered", since, max(own))
        settled.append(wait)
    starts = [wait.since for wait in settled if wait.since]
    quiet_since = max(starts, default=None)
    if (
        quiet_since is not None and len(starts) == len(settled)
        and last_sign is not None and last_sign > quiet_since
    ):
        # Something on this gateway answered after the last of these was closed.
        settled = [
            PublicationWait(wait.publication, "answered", quiet_since, last_sign)
            if wait.since == quiet_since else wait for wait in settled
        ]
    voided = None
    if applied is not None:
        voided = f"{applied} was applied after this gateway was reported as gone"
    elif last_sign is not None and last_sign > declared_at:
        voided = (
            f"This gateway was still running on {_when(last_sign)}, after it was reported as gone"
        )
    return GoneReview(settled, last_proof, last_call, quiet_since, voided)


def _when(at: datetime) -> str:
    at = at.astimezone(UTC)
    return f"{at.day} {at:%B %Y at %H:%M} UTC"


def _names(waits: Iterable[PublicationWait]) -> list[str]:
    return sorted(wait.publication.display_name for wait in waits)


def refuse_unless_shut(review: GoneReview) -> None:
    """Refuse a gateway that still lets someone in, or showed it was running after it was closed."""

    if enabled := review.named("enabled"):
        names = _names(enabled)
        raise ConflictError(
            f"This gateway still allows callers on {', '.join(names)}. Disable every grant there "
            "and apply, then report the gateway as gone.",
            details={"reason": "goneCallersEnabled", "publications": names},
        )
    if answered := review.named("answered"):
        names = _names(answered)
        at = max(wait.answered_at for wait in answered if wait.answered_at)
        raise ConflictError(
            f"This gateway was still running on {_when(at)}, after it was closed for "
            f"{', '.join(names)}. If it's gone now, apply there again with every grant disabled. "
            "The wait starts again from then.",
            details={"reason": "goneAnswered", "publications": names, "at": at.isoformat()},
        )


async def _refuse_a_replacement(
    client: ApimClient, publication: Publication | McpPublication, runtime: SelfHostedGateway
) -> None:
    """Refuse to detach an API from a gateway made after this one was found missing.

    MOSAIC's own link went with the gateway that was reported. An empty replacement is no obstacle.
    """

    names = [publication.api_name]
    if isinstance(publication, McpPublication):
        names.append(MCP_METADATA_API_NAME)
    attached = [
        name for name in names
        if await client.get_gateway_api(runtime.gateway_name, name) is not None
    ]
    if attached:
        raise ConflictError(
            "API Management didn't have this gateway when it was reported as gone. A gateway with "
            f"the same name is there now, with {' and '.join(attached)} attached. MOSAIC may not "
            "have attached that, so it won't remove it. Detach it in the Azure portal and try "
            "again. If you use the new gateway, withdraw the report instead.",
            details={"reason": "goneGatewayReplaced", "apis": attached},
        )


async def require_fenced_or_gone(
    repo: GatewayRepository, reader: EvidenceReader | None, calls: CountedCalls | None,
    client: ApimClient, publication: Publication | McpPublication, runtime: SelfHostedGateway, *,
    recovering: bool = False, review: GoneReview | None = None,
) -> PublishFenceBasis | None:
    """Refuse cleanup until former callers were seen refused, or the gateway is taken to be gone.

    ``recovering`` is for a run that was cut off. Recovery only closes: it refuses every call and
    enables nobody, so a standing report allows it without the quiet period. ``review`` is one made
    a moment ago for the same report, for a caller that only asks what would be allowed.

    Returns which of the two it went by, for the run to keep. Without a report it can only have been
    a proof run, so that's None, and an older MOSAIC still reads the run.
    """

    gone, proven = runtime.gone, True
    try:
        await require_fenced_ingress(repo, reader, publication, runtime)
    except ConflictError:
        if gone is None:
            raise
        proven = False
    if gone is None:
        return None
    if proven:
        review = None
    elif review is None:
        review = await review_gone(repo, client, calls, runtime, gone.declared_at, publication)
    if review is not None and review.voided is not None:
        raise ConflictError(
            f"{review.voided}, so the report no longer counts. Withdraw the report. If the "
            "gateway is gone now, report it again.",
            details={"reason": "goneReportVoided"},
        )
    if not recovering and not gone.gateway_in_apim:
        await _refuse_a_replacement(client, publication, runtime)
    if review is None:
        return PublishFenceBasis(basis="proofRun")
    basis = PublishFenceBasis(
        basis="markedGone", declared_at=gone.declared_at, declared_by=gone.declared_by
    )
    if recovering:
        return basis
    refuse_unless_shut(review)
    if running := review.named("running"):
        names = _names(running)
        raise ConflictError(
            f"A run on {', '.join(names)} hasn't finished. Wait for it. If it was cut off, recover "
            "it first: the report allows that now.",
            details={"reason": "goneRunActive", "publications": names},
        )
    if interrupted := review.named("interrupted"):
        names = _names(interrupted)
        raise ConflictError(
            f"Recover the interrupted run on {', '.join(names)} first. The report allows that now.",
            details={"reason": "goneNeedsRecovery", "publications": names},
        )
    quiet_since = review.quiet_since or gone.declared_at
    ready_at = quiet_since + GONE_QUIET_PERIOD
    if utc_now() < ready_at:
        raise ConflictError(
            "This gateway is reported as gone, but it might only be cut off. MOSAIC waits until "
            f"{_when(ready_at)} for a sign that it's still running, then you can unpublish.",
            details={"reason": "goneWaiting", "readyAt": ready_at.isoformat()},
        )
    closed_at = next(
        (wait.since for wait in review.waits if wait.publication.id == publication.id), None
    )
    return basis.model_copy(update={"quiet_since": quiet_since, "closed_at": closed_at})


async def require_removable_record(
    repo: GatewayRepository, reader: EvidenceReader | None, calls: CountedCalls | None,
    client_factory: Callable[[ApimResourceId], ApimClient],
    publication: Publication | McpPublication,
) -> None:
    """Refuse to drop the record of what was served on a self-hosted gateway before it's shut.

    MOSAIC made nothing there that this would leave behind. But the record holds when callers were
    turned off, and without it the gateway's other publications could be removed sooner.
    """

    if publication.runtime_target is None or not publication.is_self_hosted():
        return
    if not waits_with_its_gateway(publication):
        return
    gateway = await repo.get_gateway(publication.tenant_id, publication.gateway_id)
    if gateway is None:
        raise ConflictError("The publication's gateway is no longer registered.")
    runtime = await require_runtime(repo, gateway, publication.runtime_target)
    await require_fenced_or_gone(
        repo, reader, calls, client_factory(gateway.arm_resource()), publication, runtime
    )


def refuse_while_a_record_waits(
    publications: Sequence[Publication] | Sequence[McpPublication],
) -> None:
    """Refuse to remove a publication's record along with what it publishes, past that check."""

    waiting = [item for item in publications if waits_with_its_gateway(item)]
    if not waiting:
        return
    names = ", ".join(item.display_name for item in waiting)
    raise ConflictError(
        f"Remove the record of {names} first, from its self-hosted gateway or its own page. It "
        "holds when callers were turned off there, which the gateway's other publications wait "
        "for.",
        details={
            "reason": "recordHoldsAWait",
            # Not "publications": the console heads those with "Unpublish or recover these first".
            "records": [
                {
                    "id": item.id,
                    "displayName": item.display_name,
                    "status": str(item.status),
                    "gatewayId": item.gateway_id,
                }
                for item in waiting
            ],
        },
    )


GRANTS_LEFT = "Remove grants for this MCP server before deleting its publication."


def _could_call(snapshot: AccessSnapshot | None) -> list[str]:
    """Who can call a publication, or once nobody can, who it was closed to."""

    if snapshot is None:
        return []
    enabled = _callers(snapshot)
    return [
        grant.display_name for grant in snapshot.grants
        if not enabled or grant.entitlement_id in enabled
    ]


@dataclass(frozen=True)
class _Holder:
    """What holds a publication's lock, and so refuses every change to it."""

    # The run it belongs to, whatever result or end that has on record.
    run: PublishRun | None
    since: datetime | None

    @property
    def cut_off(self) -> bool:
        """Whether MOSAIC saved that the run was interrupted. The publication may not say so yet.

        A recovery saves the same, but with an end.
        """

        return (
            self.run is not None and self.run.status == PublishRunStatus.INTERRUPTED
            and self.run.completed_at is None
        )


async def _lock_holder(
    repo: GatewayRepository, publication: Publication | McpPublication
) -> _Holder | None:
    """What holds a publication's lock, or None while nothing does.

    Giving up the lock is the last thing a run does. Nothing marks a run whose process died before
    that. The lock names its run even if the publication doesn't yet. A holder without a run is a
    change that isn't one, for a moment, or an apply or an unpublish that hasn't saved its run. That
    one may never do so. Letting go of its lock then changes nothing else.
    """

    lock = await repo.read_publication_lock(publication.tenant_id, publication.id)
    if lock is None:
        return None
    run = await repo.get_publish_run(publication.tenant_id, lock.owner_id)
    if run is None or not run.plan_id:
        # Without a plan it's the record of letting go of the lock, which was cut off.
        return _Holder(None, lock.taken_at)
    return _Holder(run, run.started_at)


# What the lock answers to any change while it's held, word for word.
_LOCK_IS_HELD = (
    "An apply or mutation is already running for this publication. "
    "Interrupted runs require explicit recovery."
)


def _shows_its_wait(
    publication: Publication | McpPublication, wait: PublicationWait,
    holder: _Holder | None, declared_at: datetime | None,
) -> bool:
    """Whether a row says what a publication's wait does, or that a change to it hasn't finished.

    While something holds the lock, three things matter more than that: that a run was cut off, that
    the publication was never closed to somebody, and that the gateway answered since it was closed.
    The last only if letting go of the lock keeps the wait. Otherwise recovery starts one that no
    earlier answer counts against.
    """

    if wait.state == "answered" and holder is not None and (
        holder.run is None or _kept_close(holder.run, declared_at)
    ):
        return True
    if (
        publication.access_state == "applying" or publication.status == PublicationStatus.APPLYING
        or wait.state == "running"
    ):
        return False
    return (
        holder is None or wait.state == "interrupted"
        or serves_callers(publication.applied_access)
    )


def _still_allowed(
    run: PublishRun, wait: PublicationWait | None, declared_at: datetime | None
) -> bool:
    """Whether what let an unfinished unpublish start still stands.

    The page says so beside one: that a proof run shows the gateway refuses everyone, or once the
    gateway is reported as gone, that the wait is over.
    """

    if declared_at is None:
        return run.fence_basis is None or run.fence_basis.basis == "proofRun"
    # One that removed everything has no wait of its own any more.
    return wait is None or (wait.state == "closed" and _kept_close(run, declared_at) is not None)


async def retirement_publications(
    repo: GatewayRepository, reader: EvidenceReader | None, calls: CountedCalls | None,
    client: ApimClient, runtime: SelfHostedGateway, review: GoneReview, *,
    grants: Mapping[str, int], read_only: str | None,
) -> list[SelfHostedRetirementPublication]:
    """Where each publication on a runtime stands, and whether it could be removed now.

    The checks that guard an unpublish and a removal answer that, so what's offered is what's
    allowed. Nothing is offered while anything holds the publication's lock. ``grants`` counts each
    MCP publication's, and ``read_only`` is why the parent can't be changed.
    """

    waits = {wait.publication.id: wait for wait in review.waits}
    declared_at = runtime.gone.declared_at if runtime.gone is not None else None
    shown: list[SelfHostedRetirementPublication] = []
    for item in await runtime_publications(repo, runtime):
        wait = waits.get(item.id)
        row = SelfHostedRetirementPublication(
            publication_id=item.id, target="mcp" if isinstance(item, McpPublication) else "model",
            display_name=item.display_name, state="notPublished",
            record_only=not item.may_own_gateway_state(), grants=grants.get(item.id, 0),
        )
        shown.append(row)
        holder = await _lock_holder(repo, item)
        if holder is None and not waits_with_its_gateway(item):
            _offer(row, read_only)
            continue
        row.callers = _could_call(item.applied_access)
        row.run_started_at = holder.since if holder else None
        if holder is not None and holder.cut_off:
            row.state, row.record_only = "interrupted", False
            continue
        since = None
        if wait is not None and (wait.state != "notAttached" or declared_at is not None):
            since = wait.since
        if wait is None or not _shows_its_wait(item, wait, holder, declared_at):
            run = holder.run if holder else await last_run_of(repo, item)
            plan = await repo.get_publish_plan(item.tenant_id, run.plan_id) if run else None
            removing = plan is not None and plan.operation == "unpublish"
            allowed = removing and run is not None and _still_allowed(run, wait, declared_at)
            row.state = "unpublishing" if allowed else "running"
            if holder is None and run is not None:
                row.run_started_at = run.started_at
            # An unpublish that removed everything has only a record left, but not one to offer yet.
            row.record_only = False
            if holder is not None and holder.run is None:
                # Letting go of its lock starts no wait again.
                row.since = since
            elif allowed and item.access_state != "applying":
                row.since = _kept_close(run, declared_at)
            continue
        row.state, row.answered_at = wait.state, wait.answered_at
        if wait.state == "interrupted":
            continue
        if holder is not None and wait.state == "notAttached":
            # Recovering a run starts its wait again, so there's no time to show yet.
            row.since = since if holder.run is None else None
            row.blocked_message = _LOCK_IS_HELD
            continue
        row.since = since
        try:
            await require_fenced_or_gone(repo, reader, calls, client, item, runtime, review=review)
        except ConflictError as error:
            reason = error.details.get("reason")
            row.blocked_reason = reason if isinstance(reason, str) else None
            row.blocked_message = error.message
        else:
            if holder is None:
                _offer(row, read_only)
            elif holder.run is None and wait.state == "answered":
                # What answered was a proof run that lets it go, so only the lock is in the way.
                row.state, row.answered_at, row.record_only = "running", None, False
            else:
                row.blocked_message = _LOCK_IS_HELD
    return shown


def _offer(row: SelfHostedRetirementPublication, read_only: str | None) -> None:
    """Offer what's next for a publication whose gateway is no longer in the way."""

    if row.record_only:
        if row.grants:
            row.blocked_reason, row.blocked_message = "grantsLeft", GRANTS_LEFT
        else:
            row.can_remove = True
    elif read_only is not None:
        row.blocked_reason, row.blocked_message = "parentReadOnly", read_only
    else:
        row.can_unpublish = True


# How long an apply waits to record who it let in, while a report or another apply is being saved.
_RECORD_ATTEMPTS = 20


def _records_scope(runtime_id: str) -> str:
    """Held to save a report that a gateway is gone, or who an apply let in on it."""

    return f"selfHosted:{runtime_id}"


_RECORDS_BUSY = "Another change to this self-hosted gateway is being saved. Try again in a moment."


@asynccontextmanager
async def recording_access(
    repo: GatewayRepository, publication: Publication | McpPublication,
    applied: AppliedSelfHostedRuntime | None,
) -> AsyncIterator[None]:
    """Hold off a report that the gateway is gone while an apply records who it let in.

    A report saved first is found here, so the apply fails and closes the publication again.
    """

    if applied is None or applied.stage == "closed":
        yield
        return
    tenant_id, scope = publication.tenant_id, _records_scope(applied.runtime_id)
    async with scope_lease(
        repo, tenant_id, scope, busy_message=_RECORDS_BUSY, attempts=_RECORD_ATTEMPTS
    ) as owner:
        runtime = await repo.get_self_hosted_gateway(tenant_id, applied.runtime_id)
        if runtime is not None and runtime.gone is not None:
            raise ConflictError(
                "This gateway was reported as gone while the apply ran, so MOSAIC stopped the "
                "apply to close the publication again.",
                details={"reason": "goneReported"},
            )
        await keep_lease(repo, tenant_id, scope, owner)
        yield


async def access_records(
    repo: GatewayRepository, runtime: SelfHostedGateway
) -> dict[str, tuple[object, ...]]:
    """What changes when a run starts or records who it let in, or a proof run is recorded."""

    proofs = await repo.list_self_hosted_evidence(runtime.tenant_id, runtime_id=runtime.id)
    return {
        **{
            item.id: (item.last_run_id, item.access_state, item.last_applied_at)
            for item in await runtime_publications(repo, runtime)
        },
        **{record.id: (record.created_at,) for record in proofs},
    }


@asynccontextmanager
async def recording_gone(
    repo: GatewayRepository, runtime: SelfHostedGateway, reviewed: Mapping[str, tuple[object, ...]]
) -> AsyncIterator[None]:
    """Save a report only if nothing it was reviewed on has changed since.

    ``reviewed`` is from before the review. Nothing holds a proof run off, so one can still land
    after this look. It's later than the report then, and ends it.
    """

    scope = _records_scope(runtime.id)
    async with scope_lease(repo, runtime.tenant_id, scope, busy_message=_RECORDS_BUSY) as owner:
        if await access_records(repo, runtime) != reviewed:
            raise ConflictError(
                "A run on this gateway started or finished, or a proof run was recorded, while it "
                "was being reported. Check what changed, then report the gateway again.",
                details={"reason": "goneRunActive"},
            )
        await keep_lease(repo, runtime.tenant_id, scope, owner)
        yield


async def evidence_record(
    repo: GatewayRepository, runtime: SelfHostedGateway,
    publication: Publication | McpPublication, payload: SelfHostedEvidenceCreate, recorded_by: str,
) -> SelfHostedEvidence:
    """Check a proof run against what is applied now, and bound what it can confirm."""

    now = utc_now()
    is_mcp = isinstance(publication, McpPublication)
    rules = runtime_rules(publication, applied=True)
    if payload.rules_revision != rules:
        raise ValidationError(
            "This report was made for a different version of the checks. Run the verifier that "
            "ships with this MOSAIC."
        )
    if not now - REPORT_MAX_AGE <= payload.checked_at <= now + CLOCK_SKEW:
        raise ValidationError("Record a proof run within an hour of running it.")
    if not set(payload.results) <= set(check_labels(rules)):
        raise ValidationError("The report contains a check this publication doesn't have.")
    made = {name: outcome for name, outcome in payload.results.items() if outcome != "notRun"}
    if not made and payload.fence == "notRun":
        raise ValidationError("The report doesn't contain any result to record.")
    applied = publication.applied_runtime
    last_run = await last_run_of(repo, publication)
    written = await _last_written(repo, publication, last_run)
    if written is not None and payload.checked_at < written:
        raise ConflictError(
            "MOSAIC was still changing this publication after this proof run was made, so the "
            "report doesn't show what the gateway does now. If an apply or unpublish is still "
            "going, wait for it to finish. Then make a new proof run and record that one."
        )
    if made:
        if (
            applied is None or publication.access_state != "applied"
            or applied.runtime_id != runtime.id
            or applied.runtime_fingerprint != runtime_fingerprint(runtime)
        ):
            raise ConflictError("Apply this publication to the self-hosted gateway first.")
        if payload.evidence_scope != applied.evidence_scope:
            raise ConflictError(
                "This report measured a different configuration from the one applied now. "
                "Run it again."
            )
        if made.get("boundary") == "confirmed" and made.get("backend") != "confirmed":
            # A server that's down or misnamed is unreachable too, which says nothing about who
            # could reach it when it works.
            raise ValidationError(
                "The report says callers can't reach the model server, but not that the gateway "
                "could. Run every step together."
            )
        if applied.stage == "closed" and any(
            outcome == "confirmed" and name in _SERVED_CHECKS
            for name, outcome in made.items()
        ):
            raise ConflictError(
                "No caller was enabled on this publication, so its traffic can't have been proven."
            )
    fenced = payload.fence != "notRun"
    if payload.fence == "confirmed" and (
        publication.access_state == "applied" and serves_callers(publication.applied_access)
    ):
        raise ConflictError("Callers are still enabled, so the ingress isn't fenced.")
    applied_limits = set(applied.limits) if applied else set()
    return SelfHostedEvidence(
        # One report is one record, however often it's sent.
        id=deterministic_id("evidence", runtime.tenant_id, publication.id, payload.report_sha256),
        tenant_id=runtime.tenant_id,
        parent_gateway_id=runtime.parent_gateway_id,
        runtime_id=runtime.id,
        publication_id=publication.id,
        target="mcp" if is_mcp else "model",
        rules_revision=rules,
        evidence_scope=payload.evidence_scope if made else None,
        fence_scope=teardown_scope(publication, runtime, last_run) if fenced else None,
        checked_at=payload.checked_at,
        expires_at=payload.checked_at + EVIDENCE_LIFETIME,
        fence_expires_at=payload.checked_at + FENCE_LIFETIME if fenced else None,
        results=made,
        fence=payload.fence,
        # Only limits the applied policy really has can have been seen working.
        observed_limits=sorted(set(payload.observed_limits) & applied_limits),
        steps=payload.steps,
        report_sha256=payload.report_sha256,
        verifier_version=payload.verifier_version,
        recorded_by=recorded_by,
    )


def _operation_path(publication: Publication | McpPublication) -> str:
    if isinstance(publication, McpPublication):
        return mcp_server_url("", publication.api_path)
    operation = governed_operations(publication)[0]
    return f"/{publication.api_path.strip('/')}/{operation.url_template.lstrip('/')}"


async def publication_evidence(
    reader: EvidenceReader | None, publication: Publication | McpPublication
) -> SelfHostedPublicationEvidence:
    applied = publication.applied_runtime if publication.access_state == "applied" else None
    is_mcp = isinstance(publication, McpPublication)
    rules = runtime_rules(publication, applied=True)
    evidence = (
        await reader(publication.tenant_id, applied.evidence_scope)
        if reader is not None and applied is not None else None
    )
    limits = applied.limits if applied else []
    return SelfHostedPublicationEvidence(
        publication_id=publication.id, target="mcp" if is_mcp else "model",
        display_name=publication.display_name, api_name=publication.api_name,
        api_path=publication.api_path, operation_path=_operation_path(publication),
        stage=applied.stage if applied else None,
        rules_revision=rules, evidence_scope=applied.evidence_scope if applied else None,
        checks=check_states(evidence, rules), limits=limits,
        observed_limits=[
            kind for kind in limits
            if evidence is not None and (evidence.limits is None or kind in evidence.limits)
        ],
    )


async def require_applied_ingress(
    repo: GatewayRepository,
    gateway: Gateway,
    publication: Publication | McpPublication,
    reader: EvidenceReader | None,
    actor_object_id: str,
) -> str:
    applied = publication.applied_runtime
    choice = publication.runtime_target
    unavailable = "Local gateway access is not confirmed. Ask an administrator to review it."
    if choice is None or applied is None or publication.access_state != "applied":
        raise ConflictError(unavailable, details={"reason": "localGatewayNotReady"})
    try:
        runtime = await require_runtime(repo, gateway, choice)
    except ConflictError:
        raise ConflictError(unavailable, details={"reason": "localGatewayNotReady"}) from None
    parent = gateway.arm_resource().canonical
    association = f"{parent}/gateways/{runtime.gateway_name}/apis/{publication.api_name}"
    metadata = f"{parent}/namedValues/{binding_name(publication)}"
    expected = {association, metadata}
    owned = {item.resource_id for item in publication.created_resources()}
    is_mcp = isinstance(publication, McpPublication)
    rules = runtime_rules(publication, applied=True)
    if is_mcp:
        discovery = f"{parent}/gateways/{runtime.gateway_name}/apis/{MCP_METADATA_API_NAME}"
        if runtime.mcp_discovery_link != discovery:
            raise ConflictError(unavailable, details={"reason": "localGatewayNotReady"})
    if (
        applied.runtime_id != runtime.id
        or applied.ingress_origin != runtime.ingress_origin
        or applied.ingress_origin == str(gateway.capabilities.gateway_url).rstrip("/").lower()
        or applied.runtime_fingerprint != runtime_fingerprint(runtime)
        or not expected <= owned
        or runtime.gone is not None
        # A closed publication serves nobody; a qualifying one, only whoever is proving it.
        or applied.stage == "closed"
        or (
            applied.stage == "qualifying"
            and (applied.qualifier_object_id or "").casefold() != actor_object_id.casefold()
        )
        or await missing_evidence(
            reader,
            publication.tenant_id,
            applied.evidence_scope,
            required_checks(applied.stage, rules),
            rules=rules,
            limits=applied.limits,
        )
    ):
        raise ConflictError(unavailable, details={"reason": "localGatewayNotReady"})
    return applied.ingress_origin


def applied_runtime_snapshot(
    runtime: SelfHostedGateway, scope: str, qualification: Qualification, actor_object_id: str,
    *, protection: BackendProtection | None = None,
) -> AppliedSelfHostedRuntime:
    return AppliedSelfHostedRuntime(
        runtime_id=runtime.id,
        ingress_origin=runtime.ingress_origin,
        runtime_fingerprint=runtime_fingerprint(runtime),
        evidence_scope=scope,
        stage=qualification.stage,
        qualifier_object_id=actor_object_id if qualification.stage == "qualifying" else None,
        limits=qualification.limits,
        required_checks=qualification.required,
        protection=protection,
    )
