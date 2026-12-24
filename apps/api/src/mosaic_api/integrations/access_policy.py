"""Compile governed model access into an APIM fragment, never a per-request control-plane call.

Only native APIM subscription validation and a validated Entra JWT establish a grant. The
compiler deliberately replaces legacy subscription counters with credential-independent grant
counters. APIM's distributed limits are safeguards, not an exact billing ledger.

Only curated operations APIM can meter are forwarded: chat-completions and responses, or the
Anthropic Messages operation. Routes without a deployment in their path require a matching request
model. Request quotas use UTC calendar keys; weeks start on Monday. A snapshot without publication
token enforcement renders no token policies at all, because its API shape can't be token-metered on
its gateway's tier (ADR 0012).
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from typing import Literal, Protocol

from mosaic_api.attribution import (
    COST_CENTER_AMBIGUOUS,
    COST_CENTER_REFUSED,
    COST_CENTER_REQUIRED,
    AttributionGrant,
    attribution_mode,
    depends_on_groups,
    ordered_grants,
    preferred_codes,
    refuses_undecided,
)
from mosaic_api.budgets import (
    BLOCKED_COST_CENTERS_NAMED_VALUE,
    BLOCKED_LIST_PATTERN,
    BUDGET_KEY_LENGTH,
    budget_key,
)
from mosaic_api.domain import (
    COST_CENTER_CODE_PATTERN,
    COST_CENTER_HEADER,
    ON_BEHALF_HEADER,
    SELF_HOSTED_CHAT_API_VERSION,
    ApiShape,
    AppliedCostCenterPool,
    AppliedTag,
    EntitlementSubjectKind,
    McpAccessGrant,
    McpAccessSnapshot,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    PolicyFacet,
    PolicyFacetKind,
    PolicySection,
    PoolAccessGrant,
    Publication,
    QuotaPeriod,
    model_access_subscription_name,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.anthropic import (
    append_publication_route,
    keyless_sign_in,
    publication_facets,
)
from mosaic_api.integrations.anthropic_federation import append_anthropic_sign_in, sign_in_facet
from mosaic_api.integrations.apim.model_apis import OperationSpec, operations_for
from mosaic_api.integrations.apim.policy_semantics import analyze_policy
from mosaic_api.integrations.backend_keys import (
    describe_backend_key,
    is_backend_key_facet,
    named_value_reference,
    set_backend_key,
    strip_caller_credentials,
)
from mosaic_api.integrations.bedrock import (
    BEDROCK_REDIRECT_BODY,
    BEDROCK_REMOVED_RESPONSE_HEADERS,
    MESSAGES_PATH,
    is_standalone,
    standalone_notes,
)
from mosaic_api.integrations.bedrock_govcloud import (
    StandaloneContract,
    key_allowed_on_government,
    standalone_contract,
)
from mosaic_api.integrations.body_fields import (
    REPEATED_NAMES,
    TOO_DEEP_BODY,
    UNFINISHED_BODY,
    UNFINISHED_TRACE_PREFIX,
    append_scan,
    append_unfinished_trace,
    scan_facet,
    scan_refused,
    scan_result,
    scan_too_deep,
    scan_unfinished,
    scans_body,
)
from mosaic_api.integrations.chat_policy import (
    CHAT_REDIRECT_BODY,
    CHAT_REMOVED_RESPONSE_HEADERS,
    CHAT_REQUEST_REFUSED,
    append_chat_route,
    append_client_certificate,
    append_owned_forward,
    chat_forward_notes,
    chat_request_guard,
    describe_private_sign_in,
    is_external_chat,
)
from mosaic_api.integrations.loganalytics.runtime_kql import OUTCOME_TRACE_PREFIX
from mosaic_api.integrations.policy import (
    METRIC_NAMESPACE,
    PublicationPolicy,
    _serialize,
    _token_limit_attributes,
    add_shape_headers,
    append_azure_identity,
    publication_backend,
    shape_removed_headers,
)
from mosaic_api.integrations.policy_text import (
    _expression as _expression,
)
from mosaic_api.integrations.policy_text import (
    _literal as _literal,
)
from mosaic_api.integrations.policy_text import (
    _variable as _variable,
)
from mosaic_api.integrations.runtime_usage_policy import (
    add_outcome_traces,
    add_token_dimensions,
    place_traces,
)
from mosaic_api.integrations.stream_usage import (
    STREAM_BODY_VARIABLE,
    STREAM_USAGE_REFUSED,
    append_stream_usage,
    asks_for_stream_usage,
    stream_usage_body,
    stream_usage_facet,
    stream_usage_refused,
    stream_usage_result,
    stream_usage_unfinished,
)
from mosaic_api.integrations.tag_policy import append_tags, describe_tags
from mosaic_api.integrations.token_exchange import (
    EXCHANGE_TRACE_PREFIX,
    append_token_exchange,
    describe_exchange_trace,
)
from mosaic_api.integrations.trace_keys import trace_pairs
from mosaic_api.integrations.vertex_policy import (
    VERTEX_FORWARD_NOTES,
    VERTEX_REDIRECT_BODY,
    VERTEX_REMOVED_RESPONSE_HEADERS,
    VERTEX_REQUEST_REFUSED,
    append_vertex_route,
    google_token_exchange,
    is_vertex,
    vertex_request_guard,
)
from mosaic_api.role_budgets import BLOCKED_PEOPLE_NAMED_VALUES

MAX_FRAGMENT_BYTES = 512 * 1024
_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_RESOURCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SUPPORTED_OPERATIONS = frozenset({"chat-completions", "responses"})
# Token counting is left out: it isn't a model call, and nothing meters or needs it at runtime.
_ANTHROPIC_OPERATIONS = frozenset({"messages"})
_COUNTER_PREFIX = "mosaic:governed:"
_SUBSCRIPTION_COUNTERS = frozenset(
    {
        "@(context.Subscription.Id)",
        "@(context.Subscription?.Id)",
        "@(context.Subscription.Key)",
        "@(context.Subscription?.Key)",
    }
)
_GRANT = '(string)context.Variables["mosaic-grant"]'
_HAS_KEY = '(bool)context.Variables["mosaic-has-key"]'
_HAS_TOKEN = '(bool)context.Variables["mosaic-has-token"]'
_KEY_GRANT = '(string)context.Variables["mosaic-key-grant"]'
_MEMBER = '(string)context.Variables["mosaic-member"]'
_TOKEN_GRANT = '(string)context.Variables["mosaic-token-grant"]'
# The cost-center header's code, lowercased: empty when the call names none, "!" when the header
# is malformed. A key's own cost center fills it in when the header is absent, so a token presented
# with the key resolves to the key's grant. See ADR 0022.
_COST_CENTER_HEADER = '(string)context.Variables["mosaic-cost-center-header"]'
_SELECTED_COST_CENTER = '(string)context.Variables["mosaic-cc"]'
_KEY_COST_CENTER = '(string)context.Variables["mosaic-key-cost-center"]'
_TOKEN_COST_CENTER = '(string)context.Variables["mosaic-token-cost-center"]'
# The matched grant's cost center code, lowercased, set once the grant is resolved. Pooled quotas
# read it, and so can later checks, such as one refusing a blocked cost center.
_GRANT_COST_CENTER = '(string)context.Variables["mosaic-cost-center"]'
# A key lookup's answer for a key whose grant's cost center turned keys off.
_KEYS_OFF = "-"
# The validated token's oid and azp, lowercased. Empty for a key-only call and until the token
# validates, so nothing unvalidated is ever recorded.
_CALLER = '(string)context.Variables["mosaic-caller"]'
_CLIENT = '(string)context.Variables["mosaic-client"]'
# The MCP call a call belongs to: on an MCP server MOSAIC publishes with a model caller, its own
# request ID; on a governed model, the reference an application's token brought. See ADR 0025.
MCP_CALL = '(string)context.Variables["mosaic-mcp-call"]'
# What a governed model records for a reference an application sent that isn't one GUID, so the
# server's builder can see it's wrong. Nothing else about the call changes.
MCP_CALL_MALFORMED = "!"
_MCP_CALL_PATTERN = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
# Readers split the message on spaces into key=value pairs and ignore keys they don't know.
# Only a change that breaks those readers bumps the version.
GRANT_ATTRIBUTION_TRACE_PREFIX = "mosaic-attribution v=1"
DENIAL_TRACE_PREFIX = "mosaic-deny v=1"
# What a trace's metadata records in place of a value the call doesn't have, such as a key call's
# client application. API Management refuses an empty one, and with it the whole call.
TRACE_METADATA_ABSENT = "-"
_DENIAL_REASON = re.compile(r"[a-z][a-z-]{1,31}")
_STATUS_REASONS = {
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 500: "Internal Server Error",
    503: "Service Unavailable",
}
_DENIED = "Model access denied."
_GROUPS_OVERAGE_DENIED = (
    "Model access denied. Your token doesn't list your groups because you belong to too many; "
    "ask an administrator to resolve group-claim overage. Direct token grants for custom cost "
    "centers still require cost-center membership."
)
# The response header that carries a cost-center refusal's code. Only those refusals set it: the
# others share one body on purpose, and a code would tell them apart. See ADR 0038.
ERROR_HEADER = "x-mosaic-error"
_HELD = '(string)context.Variables["mosaic-held"]'
_HELD_CODES = '(string)context.Variables["mosaic-held-codes"]'
_REFUSAL = '(string)context.Variables["mosaic-cost-center-refusal"]'
_REASON = '(string)context.Variables["mosaic-cost-center-reason"]'
_SOURCE = '(string)context.Variables["mosaic-cost-center-source"]'
_NAME_ONE = (
    f' + "Send the {COST_CENTER_HEADER} header with one of the cost centers you hold a grant '
    f'under: " + {_HELD_CODES} + "."'
)
COST_CENTER_REQUIRED_DENIED = (
    '@("Access denied. This call must name the cost center it is charged to. "' + _NAME_ONE + ")"
)
_GROUPS_MISSING = '(bool)context.Variables["mosaic-groups-missing"]'
# A priority can't settle a token that lists no groups, and the header can't where it's ignored.
COST_CENTER_AMBIGUOUS_DENIED = (
    f'@("Access denied. " + ({_GROUPS_MISSING} ? "Your token does not list your groups, so the '
    'gateway cannot tell which cost center to charge. " : "You hold this under more than one cost '
    f'center and nothing decides which one to charge. ") + (({_HELD}).Contains("|=i") ? "The '
    f'gateway ignores the {COST_CENTER_HEADER} header for you, so only an administrator can change '
    f'this." : ""{_NAME_ONE} + ({_GROUPS_MISSING} ? "" : " An administrator can also set a '
    'priority for you.")))'
)
COST_CENTER_UNHELD_DENIED = (
    '@("Access denied. You hold no grant under the cost center the '
    + COST_CENTER_HEADER
    + ' header names. "'
    + _NAME_ONE
    + ")"
)
COST_CENTER_DENIED = (
    "Access denied. You hold no grant under the cost center the x-mosaic-cost-center header "
    "names, or the header isn't a cost center code."
)
COST_CENTER_MISMATCH_DENIED = (
    "Access denied. This key belongs to a grant under a different cost center than the "
    "x-mosaic-cost-center header names."
)
COST_CENTER_KEYS_OFF_DENIED = (
    "Model access denied. Keys are turned off for this grant's cost center; use a Microsoft Entra "
    "token."
)
# The matched grant's cost center's key on the gateway's blocked list. See ADR 0023.
_BUDGET_KEY = '(string)context.Variables["mosaic-budget-key"]'
# Deliberately not _literal(): API Management replaces this reference with the list, which MOSAIC
# writes as hex keys, commas and "-" only, so nothing it holds can end the string early.
_BLOCKED_LIST = '"{{' + BLOCKED_COST_CENTERS_NAMED_VALUE + '}}"'
# Said only when the gateway chose the cost center, since the caller may hold another.
_CHOSEN_HINT = (
    f'({_SOURCE} == "inferred" ? " This call named no cost center, so the gateway chose it. To '
    f'charge another you hold a grant under, send the {COST_CENTER_HEADER} header." : "")'
)
# The same, where some grants make the gateway ignore the header: for a caller who holds one,
# sending it would change nothing.
_CHOSEN_OR_FIXED_HINT = (
    f'({_SOURCE} == "key" || {_SOURCE} == "header" ? "" : ({_HELD}).Contains("|=i") ? " The '
    'gateway chose this cost center and ignores the header for you, so only an administrator can '
    f'change it." : {_CHOSEN_HINT})'
)
BUDGET_DENIED = (
    '@("Access denied. Cost center " + (string)context.Variables["mosaic-cost-center"] + '
    '" has used its monthly budget, so its calls are refused until an administrator raises the '
    'budget or the month ends." + ' + _CHOSEN_HINT + ")"
)
BLOCKED_LIST_UNREADABLE = (
    "Access is unavailable: this gateway's list of cost centers whose budgets block their calls "
    "isn't one MOSAIC wrote."
)
# The caller's key on the gateway's lists of blocked people. See ADR 0033.
_PERSON_KEY = '(string)context.Variables["mosaic-person-key"]'
_BLOCKED_PEOPLE = ", ".join('"{{' + name + '}}"' for name in BLOCKED_PEOPLE_NAMED_VALUES)
PERSON_BUDGET_DENIED = (
    '@("Access denied. You have used your own budget under cost center " + '
    '(string)context.Variables["mosaic-cost-center"] + ", so your calls charged to it are refused '
    'until the budget resets or an administrator changes it." + ' + _CHOSEN_HINT + ")"
)
BLOCKED_PEOPLE_UNREADABLE = (
    "Access is unavailable: this gateway's lists of people whose budgets block their calls aren't "
    "ones MOSAIC wrote."
)
# Response headers the gateway adds from the limits that applied to a call.
REMAINING_TOKENS_HEADER = "x-mosaic-remaining-tokens"
REMAINING_QUOTA_TOKENS_HEADER = "x-mosaic-remaining-quota-tokens"
REMAINING_CALLS_HEADER = "x-mosaic-remaining-calls"
COST_CENTER_REMAINING_QUOTA_TOKENS_HEADER = "x-mosaic-cost-center-remaining-quota-tokens"
_PERIOD_LABELS: dict[QuotaPeriod, str] = {
    "Hourly": "hour",
    "Daily": "day",
    "Weekly": "week (starting Monday)",
    "Monthly": "month",
    "Yearly": "year",
}


class AccessPolicyPublication(Protocol):
    tenant_id: str
    id: str


class AccessPolicyGrant(AttributionGrant, Protocol):
    enabled: bool


def trace_metadata_value(expression: str) -> str:
    """A trace metadata value that can't be empty: the C# ``expression``, or ``-`` when it's blank.

    API Management requires a value. One that evaluates to an empty or blank string fails the
    whole call with 500, "The value field is required.", before it reaches the backend.
    """

    if not expression.strip() or expression.lstrip().startswith("@"):
        raise ValueError(f"Expected a C# expression without its @(...): {expression!r}")
    absent = _literal(TRACE_METADATA_ABSENT)
    return f"@(String.IsNullOrWhiteSpace({expression}) ? {absent} : {expression})"


def append_trace_metadata(trace: ET.Element, name: str, expression: str) -> None:
    """Add a property to a trace's Application Insights telemetry.

    Every ``metadata`` element is added here, so none can evaluate to an empty value.
    """

    if not name.strip():
        raise ValueError("A trace metadata element needs a name.")
    ET.SubElement(trace, "metadata", {"name": name, "value": trace_metadata_value(expression)})


def append_denial_trace(parent: ET.Element, reason: str, *, with_caller: bool = False) -> None:
    """Record why MOSAIC refused a call, just before the refusal.

    The reason is a fixed code, never request content. ``with_caller`` adds the validated
    token's oid and azp, which are empty for a key-only call; use it only where those variables
    have been initialized.
    """

    if not _DENIAL_REASON.fullmatch(reason):
        raise ValueError(f"Invalid denial reason code: {reason!r}")
    trace = ET.SubElement(parent, "trace", {"source": "mosaic", "severity": "information"})
    ET.SubElement(trace, "message").text = (
        f'@("{DENIAL_TRACE_PREFIX} r={reason} o=" + {_CALLER} + " a=" + {_CLIENT})'
        if with_caller
        else f"{DENIAL_TRACE_PREFIX} r={reason}"
    )


def _deny(
    parent: ET.Element,
    *,
    reason: str,
    with_caller: bool = False,
    code: int = 403,
    message: str = _DENIED,
    named: bool = False,
) -> None:
    """Refuse the call. ``named`` also returns the reason as the ``x-mosaic-error`` header."""

    append_denial_trace(parent, reason, with_caller=with_caller)
    response = ET.SubElement(parent, "return-response")
    ET.SubElement(
        response,
        "set-status",
        {"code": str(code), "reason": _STATUS_REASONS.get(code, "Forbidden")},
    )
    if named:
        header = ET.SubElement(
            response, "set-header", {"name": ERROR_HEADER, "exists-action": "override"}
        )
        ET.SubElement(header, "value").text = reason
    ET.SubElement(response, "set-body").text = message


def _reject(
    parent: ET.Element,
    condition: str,
    *,
    reason: str,
    with_caller: bool = False,
    code: int = 403,
    message: str = _DENIED,
    named: bool = False,
) -> None:
    when = ET.SubElement(ET.SubElement(parent, "choose"), "when", {"condition": condition})
    _deny(when, reason=reason, with_caller=with_caller, code=code, message=message, named=named)


def reject_repeated_names(parent: ET.Element, *, with_caller: bool = False) -> None:
    """Refuse a body two servers could read differently, before the policy decides from it.

    A check that stops answers 500, so a caller isn't told that a sound request is wrong.
    """

    append_scan(parent)
    for condition, message in ((scan_refused(), REPEATED_NAMES), (scan_too_deep(), TOO_DEEP_BODY)):
        _reject(
            parent,
            condition,
            reason="request",
            code=400,
            with_caller=with_caller,
            message=message,
        )
    stopped = ET.SubElement(
        ET.SubElement(parent, "choose"), "when", {"condition": scan_unfinished()}
    )
    append_unfinished_trace(stopped, scan_result())
    _deny(
        stopped, reason="unfinished", code=500, with_caller=with_caller, message=UNFINISHED_BODY
    )


def _initialize_caller(parent: ET.Element) -> None:
    _variable(parent, "mosaic-caller", "")
    _variable(parent, "mosaic-client", "")


def _record_validated_caller(parent: ET.Element) -> None:
    """Copy the validated token's oid and azp into the caller variables the traces read."""

    for variable, claim in (("mosaic-caller", "oid"), ("mosaic-client", "azp")):
        _variable(parent, variable, _validated_claim(claim))


def _validated_claim(claim: str) -> str:
    name = _literal(claim)
    return _expression(
        [
            'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
            ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
            f"if (jwt == null || jwt.Claims == null || !jwt.Claims.ContainsKey({name}))"
            ' { return ""; }',
            f"var values = jwt.Claims[{name}];",
            "if (values == null || values.Length != 1 || String.IsNullOrWhiteSpace(values[0]))"
            ' { return ""; }',
            "return values[0].ToLowerInvariant();",
        ]
    )


def grant_counter_identity(publication: AccessPolicyPublication, grant: AccessPolicyGrant) -> str:
    """The shared credential-independent identity, before each native policy's namespace."""
    identity = json.dumps(
        [publication.tenant_id, publication.id, grant.entitlement_id],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def cost_center_counter_identity(publication: AccessPolicyPublication, cost_center_id: str) -> str:
    """A pooled quota's counter identity: one cost center on one publication."""

    identity = json.dumps(
        [publication.tenant_id, publication.id, "cost-center", cost_center_id],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _code(grant: AccessPolicyGrant) -> str:
    return grant.cost_center_code.casefold()


def _match(publication: AccessPolicyPublication, grant: AccessPolicyGrant) -> str:
    """What a lookup returns for a grant: its counter identity and its cost center's code."""

    return f"{grant_counter_identity(publication, grant)}|{_code(grant)}"


def _cost_center_filter() -> str:
    # The lookups read the selected cost center into `cc` once, at the start.
    return '(cc == "" || cc == '


def _read_cost_center_header(parent: ET.Element) -> None:
    """Read the cost-center header once, into a code the lookups compare without case."""

    header = _literal(COST_CENTER_HEADER)
    _variable(
        parent,
        "mosaic-cost-center-header",
        _expression(
            [
                f'if (!context.Request.Headers.ContainsKey({header})) {{ return ""; }}',
                f"var values = context.Request.Headers[{header}];",
                'if (values == null || values.Length != 1 || values[0] == null) { return "!"; }',
                "var code = values[0].Trim();",
                "if (!System.Text.RegularExpressions.Regex.IsMatch(code, "
                f'{_literal("^" + COST_CENTER_CODE_PATTERN.pattern + "$")})) {{ return "!"; }}',
                "return code.ToLowerInvariant();",
            ]
        ),
    )
    _variable(parent, "mosaic-cc", f"@({_COST_CENTER_HEADER})")


def _split_match(parent: ET.Element, source: str, grant: str, cost_center: str) -> None:
    """Split a lookup's ``identity|code`` answer into the grant and its cost center's code.

    A token's answer adds the reason the gateway would choose the grant, which is read apart.
    """

    value = f'(string)context.Variables["{source}"]'
    for index, variable in enumerate((grant, cost_center)):
        _variable(
            parent,
            variable,
            _expression(
                [
                    f"var parts = ({value}).Split('|');",
                    f'return parts.Length > {index} ? parts[{index}] : "";',
                ]
            ),
        )


def _cost_center_ids(parent: ET.Element, grants: Sequence[AccessPolicyGrant]) -> None:
    """The matched grant's cost center ID, from its code: one line per cost center, not grant."""

    codes = sorted({_code(grant): grant.cost_center_id for grant in grants if _code(grant)}.items())
    lines = [f"var code = {_GRANT_COST_CENTER};"]
    for code, cost_center_id in codes:
        lines.append(f"if (code == {_literal(code)}) {{ return {_literal(cost_center_id)}; }}")
    _variable(parent, "mosaic-cost-center-id", _expression([*lines, 'return "";']))


def _budget_message(message: str, grants: Sequence[AccessPolicyGrant]) -> str:
    """A budget refusal that offers the header only to a caller whose header is followed."""

    return (
        message.replace(_CHOSEN_HINT, _CHOSEN_OR_FIXED_HINT) if _ignores_header(grants) else message
    )


def append_budget_check(
    parent: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
) -> None:
    """Refuse a call charged to a cost center whose budget blocks its calls. See ADR 0023.

    Runs once the grant and its cost center are known, and before anything counts the call. The
    gateway's ``mosaic-blocked-cost-centers`` named value lists the blocked cost centers' keys,
    which MOSAIC writes, so a block needs no new policy. The keys are compared between commas, so
    one can't match inside another. A list that isn't one MOSAIC wrote refuses every call: a
    damaged list must never let a blocked cost center's calls through.
    """

    keys = sorted(
        {_code(grant): budget_key(grant.cost_center_id) for grant in grants if _code(grant)}.items()
    )
    lines = [f"var code = {_GRANT_COST_CENTER};"]
    for code, key in keys:
        lines.append(f"if (code == {_literal(code)}) {{ return {_literal(key)}; }}")
    _variable(parent, "mosaic-budget-key", _expression([*lines, 'return "";']))
    pattern = _literal(f"^(?:{BLOCKED_LIST_PATTERN.pattern})$")
    _reject(
        parent,
        _expression(
            [
                f"var blocked = {_BLOCKED_LIST};",
                f"return !System.Text.RegularExpressions.Regex.IsMatch(blocked, {pattern});",
            ]
        ),
        reason="budget-list",
        with_caller=True,
        code=503,
        message=BLOCKED_LIST_UNREADABLE,
    )
    _reject(
        parent,
        _expression(
            [
                f"var blocked = {_BLOCKED_LIST};",
                f"var key = {_BUDGET_KEY};",
                'return key != "" && ("," + blocked + ",").Contains("," + key + ",");',
            ]
        ),
        reason="budget",
        with_caller=True,
        message=_budget_message(BUDGET_DENIED, grants),
    )
    _append_person_budget_check(parent, publication, grants, pattern)


def _append_person_budget_check(
    parent: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    pattern: str,
) -> None:
    """Refuse a call by someone who has used up their own budget under its cost center. ADR 0033.

    The person is the validated token's, or for a key alone, the one its grant names. Their key is
    a hash of the cost center's key and their object ID, so the lists hold no identities.
    """

    lines = [
        f"var center = {_BUDGET_KEY};",
        f"var person = {_CALLER};",
        'var grant = (string)context.Variables["mosaic-grant"];',
    ]
    lines += [
        f'if (person == "" && grant == {_literal(grant_counter_identity(publication, grant))}) '
        f"{{ person = {_literal(grant.object_id.lower())}; }}"
        for grant in grants
        if not grant.is_group_grant
    ]
    lines += [
        'if (center == "" || person == "") { return ""; }',
        "var hash = System.Security.Cryptography.SHA256.Create().ComputeHash("
        'System.Text.Encoding.UTF8.GetBytes(center + ":" + person));',
        'return BitConverter.ToString(hash).Replace("-", "")'
        f".Substring(0, {BUDGET_KEY_LENGTH}).ToLowerInvariant();",
    ]
    _variable(parent, "mosaic-person-key", _expression(lines))
    _reject(
        parent,
        _expression(
            [
                f"var lists = new string[] {{ {_BLOCKED_PEOPLE} }};",
                "foreach (var blocked in lists) {",
                "    if (!System.Text.RegularExpressions.Regex.IsMatch(blocked, "
                f"{pattern})) {{ return true; }}",
                "}",
                "return false;",
            ]
        ),
        reason="person-budget-list",
        with_caller=True,
        code=503,
        message=BLOCKED_PEOPLE_UNREADABLE,
    )
    _reject(
        parent,
        _expression(
            [
                f"var lists = new string[] {{ {_BLOCKED_PEOPLE} }};",
                f"var key = {_PERSON_KEY};",
                'return key != "" && ("," + String.Join(",", lists) + ",")'
                '.Contains("," + key + ",");',
            ]
        ),
        reason="person-budget",
        with_caller=True,
        message=_budget_message(PERSON_BUDGET_DENIED, grants),
    )


def governed_counter_key_expression(
    publication: AccessPolicyPublication,
    grant: AccessPolicyGrant,
    *,
    prefix: str = _COUNTER_PREFIX,
) -> str:
    """The publication token counter expression for one governed grant."""

    identity = grant_counter_identity(publication, grant)
    if grant.is_group_grant:
        return f'@("{prefix}publication-tokens:{identity}:" + {_MEMBER})'
    return f'@("{prefix}publication-tokens:{identity}")'


def append_grant_attribution_trace(
    fragment: ET.Element,
    grants: Sequence[AccessPolicyGrant],
    *,
    keys: Sequence[tuple[str, str, str]] = (),
    tags: Sequence[AppliedTag] = (),
) -> None:
    """Tag an authorized call with its grant, member and client, and any further ``keys``.

    Each of ``keys`` is a message key, the C# expression for its value, and the name of the
    Application Insights property that repeats it. ``tags`` are read from the caller's token here,
    once nothing about the call is left to decide.
    """

    keys = [*keys, *append_tags(fragment, tags)]

    # Resource logs keep the message. APIM documents metadata only as Application Insights
    # properties, so the message carries every value and the metadata repeats them there. The
    # message keeps an empty m= or a= for a value the call doesn't have; the metadata can't.
    trace = ET.SubElement(fragment, "trace", {"source": "mosaic", "severity": "information"})
    parts = trace_pairs(
        "attribution",
        [
            ("g", _GRANT),
            ("m", _MEMBER),
            ("a", _CLIENT),
            ("s", _SOURCE),
            ("w", _REASON),
            *((key, expression) for key, expression, _ in keys),
        ],
    )
    # The first pair joins the prefix, as one literal.
    message = f'"{GRANT_ATTRIBUTION_TRACE_PREFIX}{parts[0][1:]}'
    ET.SubElement(trace, "message").text = "@(" + " + ".join([message, *parts[1:]]) + ")"
    append_trace_metadata(trace, "mosaic-grant", _GRANT)
    if any(grant.enabled and grant.is_group_grant for grant in grants):
        append_trace_metadata(trace, "mosaic-member", _MEMBER)
    append_trace_metadata(trace, "mosaic-client", _CLIENT)
    append_trace_metadata(trace, "mosaic-cost-center-source", _SOURCE)
    append_trace_metadata(trace, "mosaic-cost-center-reason", _REASON)
    for _, expression, metadata in keys:
        append_trace_metadata(trace, metadata, expression)


def describe_grant_attribution_trace(
    facet: PolicyFacet,
    *,
    has_group_grants: bool,
    message: str = "",
    tags: Sequence[AppliedTag] = (),
) -> None:
    facet.summary = "Tags each authorized call with its MOSAIC grant so usage can be attributed."
    facet.details = [
        "The message records the grant as versioned key=value text. Resource logs keep it in "
        "TraceRecords when the gateway's Azure Monitor diagnostic logs at Information.",
        "Application Insights records one unsampled trace per call when its diagnostic "
        "verbosity is Information; set it to Error to stop.",
        "Token calls also record the validated client application ID, so usage can be split "
        "by app.",
        "Records whether the call named its cost center, its key decided it, or the gateway chose "
        "it, and why.",
    ]
    if has_group_grants:
        facet.details.append("Security-group grants also record the caller's validated object ID.")
    if tags:
        facet.details += describe_tags(tags)
        facet.details.append("Tags describe a call. They never decide access, a grant or a limit.")
    if '" i=" + ' in message:
        facet.details.append(
            "Records this call's request ID, which the server receives as its reference, and the "
            "application the server calls models as. MOSAIC attributes a model call that brings "
            "the reference to this call's caller only when that application made it."
        )
    elif '" r=" + ' in message:
        facet.details.append(
            f"Records the MCP call an application's model call names in {ON_BEHALF_HEADER}. "
            "MOSAIC attributes the call to that MCP call's caller only when the MCP server "
            "names this application as its model caller. It never decides access."
        )
    facet.details.append(
        "The trace's Application Insights properties repeat these values, with "
        f"{TRACE_METADATA_ABSENT} for any value the call doesn't have."
    )


def describe_on_behalf_removal(facet: PolicyFacet, backend: Literal["model", "MCP"]) -> None:
    """Word the on-behalf header's removal. See ADR 0025."""

    if backend == "model":
        facet.summary = f"Removes {ON_BEHALF_HEADER} before the call reaches the model."
        facet.details = [
            "An MCP server's application sends it to name the MCP call it's serving. The trace "
            "records it first, and it grants nothing.",
        ]
    else:
        facet.summary = f"Removes any {ON_BEHALF_HEADER} the caller sent."
        facet.details = [
            "The MCP server receives only a reference the gateway set, and only when the server "
            "has a model caller.",
        ]


def describe_denial_trace(facet: PolicyFacet) -> None:
    facet.summary = "Records why MOSAIC refused a call, so refused traffic shows in analytics."
    facet.details = [
        "Each refusal records a fixed reason code, never request content.",
        "Refusals after token validation also record the caller's validated object ID and "
        "client application ID.",
        "Resource logs keep it in TraceRecords when the gateway's Azure Monitor diagnostic logs "
        "at Information.",
    ]
    facet.attributes = {"trace": "denial"}


def describe_outcome_trace(facet: PolicyFacet) -> None:
    facet.summary = "Records how each call ended, so a self-hosted gateway's usage can be counted."
    facet.details = [
        "A self-hosted gateway sends no resource logs. MOSAIC counts its calls from these traces, "
        "in the Application Insights resource the gateway reports to.",
        "Each records the call's ID, API and gateway, its status, how long it took, and which "
        "policy ended it if one did. Never request or response content.",
        "The gateway sends them once and keeps none. One lost on the way leaves the call's "
        "outcome unknown.",
    ]
    facet.attributes = {"trace": "outcome"}


def classify_traces(
    fragment: ET.Element,
    facets: Sequence[PolicyFacet],
    *,
    has_group_grants: bool,
    tags: Sequence[AppliedTag] = (),
) -> list[PolicyFacet]:
    """Describe a document's trace facets: one for its refusals, one for attribution, and on a
    self-hosted gateway one for how calls ended.

    ``facets`` are the document's analyzed facets, whose trace entries arrive in document order.
    Every refusal has its own trace, but one facet describes them all.
    """

    traces = iter(element for element in fragment.iter() if element.tag == "trace")
    kept: list[PolicyFacet] = []
    denial_described = outcome_described = exchange_described = False
    for facet in facets:
        if facet.element != "trace":
            kept.append(facet)
            continue
        element = next(traces, None)
        message = "" if element is None else element.findtext("message", "")
        if DENIAL_TRACE_PREFIX in message:
            if denial_described:
                continue
            denial_described = True
            describe_denial_trace(facet)
        elif UNFINISHED_TRACE_PREFIX in message:
            # The facet for the rule that checks the body says when this is logged.
            continue
        elif OUTCOME_TRACE_PREFIX in message:
            if outcome_described:
                continue
            outcome_described = True
            describe_outcome_trace(facet)
        elif EXCHANGE_TRACE_PREFIX in message:
            if exchange_described:
                continue
            exchange_described = True
            describe_exchange_trace(facet)
        else:
            describe_grant_attribution_trace(
                facet, has_group_grants=has_group_grants, message=message, tags=tags
            )
        kept.append(facet)
    return kept


def _validate(publication: Publication, snapshot: ModelAccessSnapshot) -> None:
    if publication.azure_cloud != snapshot.azure_cloud:
        raise ValidationError(
            "The publication and applied access snapshot must use the same cloud."
        )
    if (
        snapshot.azure_cloud == "government"
        and publication.backend_key_name is not None
        and not key_allowed_on_government(publication)
    ):
        raise ValidationError("Government model backends require Government managed identity.")
    validate_cloud_access(
        snapshot.azure_cloud,
        snapshot.settings,
        deny_all=not any(g.enabled for g in snapshot.grants),
    )
    if not all(
        _RESOURCE_NAME.fullmatch(name)
        for name in (publication.backend_name, publication.fragment_name)
    ):
        raise ValidationError("Governed policies require literal APIM backend and fragment names.")
    if publication.backend_key_name is not None:
        named_value_reference(publication.backend_key_name)
    if snapshot.settings.entra_enabled:
        if not _GUID.fullmatch(publication.tenant_id):
            raise ValidationError("Governed Entra access requires a specific tenant GUID.")
        if not snapshot.audience or not _GUID.fullmatch(snapshot.audience):
            raise ValidationError(
                "Governed Entra access requires the runtime application's GUID audience."
            )

    seen: dict[str, set[str]] = {
        "entitlement": set(),
        "subscription": set(),
        "object": set(),
        "subject": set(),
    }
    metered = snapshot.publication_enforcement is not None
    counters = (
        [snapshot.publication_enforcement.counter_key_expression]
        if snapshot.publication_enforcement is not None
        else []
    )
    for grant in snapshot.grants:
        if grant.subject.kind not in {
            EntitlementSubjectKind.USER,
            EntitlementSubjectKind.APPLICATION,
            EntitlementSubjectKind.SECURITY_GROUP,
        }:
            raise ValidationError(
                "Governed policies support only user, application and security-group grants."
            )
        if grant.is_group_grant:
            if not snapshot.settings.entra_enabled:
                raise ValidationError("Security-group grants require governed Entra access.")
            if not _GUID.fullmatch(grant.object_id):
                raise ValidationError("Security-group grants require a GUID object ID.")
        if (
            snapshot.azure_cloud == "government"
            and grant.enabled
            and not grant.is_group_grant
            and grant.subscription_name
            != model_access_subscription_name(
                publication.tenant_id, publication.id, grant.entitlement_id
            )
        ):
            raise ValidationError("Government keys must map to the exact direct grant.")
        if not all(
            value.strip() for value in (grant.entitlement_id, grant.object_id, grant.subject.id)
        ):
            raise ValidationError(
                "Governed access grants must have nonempty, unambiguous identities."
            )
        identities = {
            "entitlement": grant.entitlement_id,
            # A subject holds one grant per cost center, so the same object or subject appears
            # once under each cost center it charges.
            "object": f"{grant.object_id}|{grant.cost_center_id}",
            "subject": f"{grant.subject.id}|{grant.cost_center_id}",
        }
        for kind, identity in identities.items():
            if identity.casefold() in seen[kind]:
                raise ValidationError(
                    "Governed access grants must have nonempty, unambiguous identities."
                )
            seen[kind].add(identity.casefold())
        if grant.enabled:
            # Only enabled grants are compiled. A disabled grant carried forward from an earlier
            # apply may keep a code its cost center has since changed, or one a deleted cost
            # center gave up, and must not stop the plan that removes it.
            _validate_cost_center(grant.cost_center_id, grant.cost_center_code, seen)
        if grant.subscription_name is not None:
            if (
                not grant.subscription_name.strip()
                or grant.subscription_name.casefold() in seen["subscription"]
            ):
                raise ValidationError(
                    "Governed access grants must have nonempty, unambiguous identities."
                )
            seen["subscription"].add(grant.subscription_name.casefold())
            if grant.subscription_name.casefold() in {
                "master",
                publication.subscription_name.casefold(),
            }:
                raise ValidationError(
                    "A governed grant cannot use the all-access or publication bootstrap "
                    "subscription."
                )
        if grant.enabled and grant.enforcement:
            if grant.enforcement.tokens:
                if not metered:
                    raise ValidationError(
                        "This publication can't be token-metered on its gateway's tier, so its "
                        "grants can't carry token limits."
                    )
                counters.append(grant.enforcement.tokens.counter_key_expression)
            if grant.enforcement.requests:
                requests = grant.enforcement.requests
                counters.append(requests.counter_key_expression)
                if requests.renewal_period_seconds and requests.renewal_period_seconds > 300:
                    raise ValidationError(
                        "Governed request rate renewal must not exceed 300 seconds."
                    )
    if any(re.sub(r"\s+", "", counter) not in _SUBSCRIPTION_COUNTERS for counter in counters):
        raise ValidationError(
            "Governed access replaces the standard subscription counter with a stable grant "
            "counter; custom counter expressions are not supported."
        )
    _validate_pools(
        snapshot.pools,
        seen,
        tokens_allowed=metered,
        codes={grant.cost_center_code.casefold() for grant in snapshot.grants if grant.enabled},
    )


def _validate_cost_center(cost_center_id: str, code: str, seen: dict[str, set[str]]) -> None:
    """A grant's cost center code must be one the header can name, and name only one cost center.

    A grant without a code is one the header can't select; a call naming no cost center still
    reaches it.
    """

    if not code:
        return
    if not COST_CENTER_CODE_PATTERN.fullmatch(code):
        raise ValidationError("A cost center's code must be 1 to 64 letters, digits, . - or _.")
    pair = f"{code.casefold()}|{cost_center_id}"
    codes = seen.setdefault("code", set())
    if pair not in codes:
        for item in codes:
            known_code, known_id = item.split("|", 1)
            if known_code == code.casefold() or known_id == cost_center_id:
                raise ValidationError(
                    "Each cost center needs exactly one code, and no two may share one, so the "
                    "header can tell them apart."
                )
    codes.add(pair)


def _validate_pools(
    pools: Sequence[AppliedCostCenterPool],
    seen: dict[str, set[str]],
    *,
    tokens_allowed: bool,
    codes: set[str],
) -> None:
    """Check each pool; ``codes`` are the enabled grants' codes, the pools the policy compiles."""

    pooled: set[str] = set()
    for pool in pools:
        if not pool.cost_center_code or pool.cost_center_id in pooled:
            raise ValidationError("Each cost center has at most one pooled quota per publication.")
        pooled.add(pool.cost_center_id)
        if pool.cost_center_code.casefold() in codes:
            _validate_cost_center(pool.cost_center_id, pool.cost_center_code, seen)
        if pool.monthly_tokens is not None and not tokens_allowed:
            raise ValidationError(
                "This publication can't be token-metered on its gateway's tier, so a cost "
                "center's pool on it must count calls, not tokens."
            )


def _key_shape_check() -> str:
    return _expression(
        [
            "var headers = context.Request.Headers;",
            "var query = context.Request.Url.Query;",
            "string header = null;",
            "string parameter = null;",
            'if (headers.ContainsKey("Ocp-Apim-Subscription-Key")) {',
            '    var values = headers["Ocp-Apim-Subscription-Key"];',
            "    if (values == null || values.Length != 1 || String.IsNullOrWhiteSpace(values[0]))"
            " { return true; }",
            "    header = values[0];",
            "}",
            'if (query.ContainsKey("subscription-key")) {',
            '    var values = query["subscription-key"];',
            "    if (values == null || values.Length != 1 || String.IsNullOrWhiteSpace(values[0]))"
            " { return true; }",
            "    parameter = values[0];",
            "}",
            "if (header != null && parameter != null &&"
            " !String.Equals(header, parameter, StringComparison.Ordinal)) { return true; }",
            "return context.Subscription == null || String.IsNullOrEmpty(context.Subscription.Id);",
        ]
    )


def _key_lookup(
    publication: AccessPolicyPublication,
    grants: Sequence[ModelAccessGrant | McpAccessGrant],
) -> str:
    """A key's grant, as ``identity|code``; ``-`` for a key its cost center turned off."""

    lines = [
        'if (context.Subscription == null) { return ""; }',
        "var subscription = context.Subscription.Id;",
    ]
    for grant in grants:
        if grant.is_group_grant:
            continue
        assert grant.subscription_name is not None
        answer = _match(publication, grant) if grant.keys_allowed else _KEYS_OFF
        lines.append(
            f"if (String.Equals(subscription, {_literal(grant.subscription_name)}, "
            "StringComparison.OrdinalIgnoreCase)) "
            f"{{ return {_literal(answer)}; }}"
        )
    return _expression([*lines, 'return "";'])


def _token_kind_lines(application_role: str, delegated_scope: str | None = None) -> list[str]:
    """C# that sorts a validated ``jwt``: ``application`` is true for an app-only token.

    A token with a real scope is delegated, and never an application's. With ``delegated_scope``,
    ``delegated`` also says whether the token carries that scope.
    """

    lines = ["bool delegated = false;"] if delegated_scope is not None else []
    lines += [
        "bool application = false;",
        "bool hasRealScopes = false;",
        'if (jwt.Claims.ContainsKey("scp")) {',
        '    var scopes = jwt.Claims["scp"];',
        "    if (scopes != null && scopes.Length == 1 && scopes[0] != null) {",
        "        foreach (var scope in scopes[0].Split(' ')) {",
        '            if (String.IsNullOrWhiteSpace(scope) || scope == "/") { continue; }',
        "            hasRealScopes = true;",
    ]
    if delegated_scope is not None:
        lines.append(
            f"            if (String.Equals(scope, {_literal(delegated_scope)}, "
            "StringComparison.Ordinal)) { delegated = true; }"
        )
    lines += [
        "        }",
        "    }",
        "}",
        'if (!hasRealScopes && jwt.Claims.ContainsKey("roles")) {',
        '    var roles = jwt.Claims["roles"];',
        f"    application = roles != null && roles.Contains({_literal(application_role)});",
        "}",
    ]
    return lines


def mcp_call_reference(application_role: str = "Models.Invoke.Application") -> str:
    """The MCP call an application says its model call was made for. See ADR 0025.

    The lowercased GUID in the on-behalf header, read only from a validated application token: a
    key-only call, a person's token or a call without the header records nothing. An application
    that sends anything but exactly one GUID records ``!``. It never refuses a call, and an error
    reading it records nothing, because the reference is for usage only. MOSAIC checks it against
    the MCP call it names when it reads the logs.
    """

    header = _literal(ON_BEHALF_HEADER)
    malformed = _literal(MCP_CALL_MALFORMED)
    return _expression(
        [
            "try {",
            f'if (!context.Request.Headers.ContainsKey({header})) {{ return ""; }}',
            'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
            ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
            'if (jwt == null || jwt.Claims == null) { return ""; }',
            *_token_kind_lines(application_role),
            'if (!application) { return ""; }',
            f"var values = context.Request.Headers[{header}];",
            "if (values == null || values.Length != 1 || values[0] == null)"
            f" {{ return {malformed}; }}",
            "var reference = values[0].Trim();",
            "if (!System.Text.RegularExpressions.Regex.IsMatch(reference, "
            f"{_literal(_MCP_CALL_PATTERN)})) {{ return {malformed}; }}",
            "return reference.ToLowerInvariant();",
            '} catch { return ""; }',
        ]
    )


def key_mcp_call_reference(
    publication: AccessPolicyPublication,
    grants: Sequence[ModelAccessGrant | PoolAccessGrant],
) -> str:
    """Read a correlation reference only after a direct application's key matched its grant."""

    permitted = [
        _literal(_match(publication, grant).split("|", 1)[0])
        for grant in grants
        if grant.enabled and grant.subject.kind == EntitlementSubjectKind.APPLICATION
    ]
    if not permitted:
        return ""
    eligible = " || ".join(f"{_GRANT} == {identity}" for identity in permitted)
    return _expression(
        [
            f'if (!({eligible})) {{ return ""; }}',
            "var values = context.Request.Headers.GetValueOrDefault("
            f'{_literal(ON_BEHALF_HEADER)}, "");',
            'if (String.IsNullOrEmpty(values)) { return ""; }',
            "if (!System.Text.RegularExpressions.Regex.IsMatch(values, "
            f"{_literal(_MCP_CALL_PATTERN)})) {{ return {_literal(MCP_CALL_MALFORMED)}; }}",
            "return values.ToLowerInvariant();",
        ]
    )


def validate_cloud_access(
    cloud: str, settings: ModelAccessSettings | None, *, deny_all: bool = False
) -> None:
    if (
        deny_all
        and settings is not None
        and not settings.keys_enabled
        and not settings.entra_enabled
    ):
        return
    if cloud == "government" and (
        settings is None or not settings.keys_enabled or settings.entra_enabled
    ):
        raise ValidationError(
            "Azure Government runtime access requires governed subscription keys only; "
            "commercial Microsoft Entra bearer tokens cannot authorize Government offerings."
        )


def _requires_token_group_claims(grants: Sequence[AccessPolicyGrant]) -> bool:
    return any(
        grant.is_group_grant or grant.required_cost_center_group_id is not None for grant in grants
    )


def _has_attribution(grants: Sequence[AccessPolicyGrant]) -> bool:
    return any(grant.attribution is not None for grant in grants)


def _ignores_header(grants: Sequence[AccessPolicyGrant]) -> bool:
    return any(attribution_mode(grant) == "infer-only" for grant in grants)


class _TokenRows:
    """The C# that decides which grants a validated token matches.

    Both lookups build on it, so a grant is matched on exactly the same terms whether the first
    match is returned or every match is listed: the caller's kind and object ID or group, and the
    group a custom cost center requires.
    """

    def __init__(
        self,
        grants: Sequence[AccessPolicyGrant],
        *,
        delegated_scope: str,
        application_role: str,
    ) -> None:
        self._memberships = {
            group_id: f"costCenterMember{index}"
            for index, group_id in enumerate(
                sorted(
                    {
                        grant.required_cost_center_group_id.casefold()
                        for grant in grants
                        if grant.required_cost_center_group_id is not None
                    }
                )
            )
        }
        self.prelude = [
            'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
            ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
            "if (jwt == null || jwt.Claims == null || "
            '!jwt.Claims.ContainsKey("oid")) { return ""; }',
            'var objects = jwt.Claims["oid"];',
            "if (objects == null || objects.Length != 1 || String.IsNullOrWhiteSpace(objects[0]))"
            ' { return ""; }',
            "var oid = objects[0];",
        ]
        self.kinds = _token_kind_lines(application_role, delegated_scope)
        self.groups: list[str] = []
        if self._memberships:
            self.groups += [
                'var groups = jwt.Claims.ContainsKey("groups") ? jwt.Claims["groups"] : null;',
                *(f"var {member} = false;" for member in self._memberships.values()),
                "if (groups != null) {",
                "    foreach (var centerGroup in groups) {",
                *(
                    f"        if (String.Equals(centerGroup, {_literal(group_id)}, "
                    f"StringComparison.OrdinalIgnoreCase)) {{ {member} = true; }}"
                    for group_id, member in self._memberships.items()
                ),
                "    }",
                "}",
            ]
        # Read once, by the center checks when there are any and otherwise by the group grants.
        self.group_claim = (
            []
            if self._memberships or not any(grant.is_group_grant for grant in grants)
            else ['var groups = jwt.Claims.ContainsKey("groups") ? jwt.Claims["groups"] : null;']
        )

    def _membership(self, grant: AccessPolicyGrant) -> str:
        required = grant.required_cost_center_group_id
        return f"{self._memberships[required.casefold()]} && " if required is not None else ""

    def direct(self, grant: AccessPolicyGrant, action: str, extra: str = "") -> str:
        kind = "delegated" if grant.subject.kind == EntitlementSubjectKind.USER else "application"
        return (
            f"if ({kind} && {self._membership(grant)}String.Equals(oid, "
            f"{_literal(grant.object_id)}, StringComparison.OrdinalIgnoreCase){extra}) "
            f"{{ {action} }}"
        )

    def group(self, grant: AccessPolicyGrant, action: str, extra: str = "") -> list[str]:
        """For use inside a check that ``groups`` isn't null."""

        return [
            "    foreach (var group in groups) {",
            f"        if ({self._membership(grant)}String.Equals(group, "
            f"{_literal(grant.object_id.lower())}, "
            f"StringComparison.OrdinalIgnoreCase){extra}) {{ {action} }}",
            "    }",
        ]


def _token_lookup(
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    *,
    delegated_scope: str = "Models.Invoke",
    application_role: str = "Models.Invoke.Application",
    filter_cost_center: bool = True,
) -> str:
    """A token's grant, as ``identity|code|reason``, under the cost center the call names, if any.

    For grants the attribution policy says nothing about. A call that names no cost center gets
    the caller's direct grant under their default cost center, then their other direct grants
    oldest first, then the most generous of their group grants. Without ``filter_cost_center`` the
    named cost center is ignored, which tells whether the caller holds any of ``grants`` at all.
    """

    rows = _TokenRows(grants, delegated_scope=delegated_scope, application_role=application_role)
    ordered = ordered_grants(grants)
    selected = _cost_center_filter()
    lines = [
        *rows.prelude,
        f"var cc = {_SELECTED_COST_CENTER};" if filter_cost_center else 'var cc = "";',
        *rows.kinds,
        *rows.groups,
    ]

    def found(grant: AccessPolicyGrant, reason: str) -> tuple[str, str]:
        return (
            f"return {_literal(f'{_match(publication, grant)}|{reason}')};",
            f" && {selected}{_literal(_code(grant))})",
        )

    direct = [item for item in ordered if not item[0].is_group_grant]
    for grant, reason in sorted(direct, key=lambda item: item[0].object_id.casefold()):
        lines.append(rows.direct(grant, *found(grant, reason)))
    group_grants = [item for item in ordered if item[0].is_group_grant]
    if group_grants:
        lines.extend(rows.group_claim)
        lines.append("if ((delegated || application) && groups != null) {")
        for grant, reason in group_grants:
            lines.extend(rows.group(grant, *found(grant, reason)))
        lines.append("}")
    return _expression([*lines, 'return "";'])


# Each listed grant ends with its mode. A cost center code never holds "=", so a mode can't be
# mistaken for a code.
_MODE_MARKS = {"header-optional": "=o", "header-required": "=r", "infer-only": "=i"}


def _attributed_match(
    parent: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    *,
    delegated_scope: str,
    application_role: str,
    keyed: bool,
) -> None:
    """Match a token to a grant under an attribution policy. See ADR 0038.

    First list every grant the token matches, in the order :func:`ordered_grants` gives, as
    ``;identity|code|reason|=mode``. Everything after reads only that list, so the header, a
    priority or the organization's order can choose among those grants and can never add one.
    The same decision, for explaining it, is :func:`mosaic_api.attribution.resolve`.
    """

    rows = _TokenRows(grants, delegated_scope=delegated_scope, application_role=application_role)
    lines = [*rows.prelude, *rows.kinds, *rows.groups, *rows.group_claim, 'var held = "";']
    for grant, reason in ordered_grants(grants):
        row = _literal(
            f";{_match(publication, grant)}|{reason}|{_MODE_MARKS[attribution_mode(grant)]}"
        )
        if grant.is_group_grant:
            lines.append("if ((delegated || application) && groups != null) {")
            lines.extend(rows.group(grant, f"held = held + {row}; break;"))
            lines.append("}")
        else:
            lines.append(rows.direct(grant, f"held = held + {row};"))
    _variable(parent, "mosaic-held", _expression([*lines, "return held;"]))
    _variable(
        parent,
        "mosaic-held-codes",
        _expression(
            [
                'var codes = "";',
                f"foreach (var row in ({_HELD}).Split(';')) {{",
                "    var parts = row.Split('|');",
                "    if (parts.Length != 4) { continue; }",
                '    if ((", " + codes + ", ").Contains(", " + parts[1] + ", ")) { continue; }',
                '    codes = codes == "" ? parts[1] : codes + ", " + parts[1];',
                "}",
                "return codes;",
            ]
        ),
    )
    _variable(parent, "mosaic-preferred", _preferred_lookup(grants))
    groups_missing = refuses_undecided(grants) and depends_on_groups(grants)
    _variable(
        parent,
        "mosaic-groups-missing",
        _token_groups_overage(unmatched_only=False) if groups_missing else "@(false)",
    )
    _variable(
        parent,
        "mosaic-token-match",
        _expression(_choose_lines(refuse=refuses_undecided(grants), keyed=keyed)),
    )
    _variable(
        parent,
        "mosaic-cost-center-refusal",
        _expression(
            [
                f"var held = {_HELD};",
                'if (held == "" || (string)context.Variables["mosaic-token-match"] != "")'
                ' { return ""; }',
                *([f'if ({_HAS_KEY}) {{ return ""; }}'] if keyed else []),
                f'if ({_COST_CENTER_HEADER} != "" && !held.Contains("|=i"))'
                f" {{ return {_literal(COST_CENTER_REFUSED)}; }}",
                'return held.Contains("|=o") || held.Contains("|=i")'
                f" ? {_literal(COST_CENTER_AMBIGUOUS)} : {_literal(COST_CENTER_REQUIRED)};",
            ]
        ),
    )


def _preferred_lookup(grants: Sequence[AccessPolicyGrant]) -> str:
    """The cost centers an administrator put first for this caller, as ``;code;code``."""

    rules = preferred_codes(grants)
    if not rules:
        return ""
    lines = [
        'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
        ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
        'if (jwt == null || jwt.Claims == null) { return ""; }',
        "var oid = jwt.Claims.ContainsKey(\"oid\") && jwt.Claims[\"oid\"] != null"
        ' && jwt.Claims["oid"].Length == 1 ? jwt.Claims["oid"][0] : "";',
        'var groups = jwt.Claims.ContainsKey("groups") ? jwt.Claims["groups"] : null;',
        'var preferred = "";',
    ]
    for rule, codes in rules:
        value = _literal("".join(f";{code}" for code in codes))
        subject = _literal(rule.object_id.lower())
        if rule.kind == "caller":
            lines.append(
                f"if (String.Equals(oid, {subject}, StringComparison.OrdinalIgnoreCase)) "
                f"{{ preferred = preferred + {value}; }}"
            )
        else:
            lines.extend(
                [
                    "if (groups != null) {",
                    "    foreach (var group in groups) {",
                    f"        if (String.Equals(group, {subject}, "
                    "StringComparison.OrdinalIgnoreCase)) "
                    f"{{ preferred = preferred + {value}; break; }}",
                    "    }",
                    "}",
                ]
            )
    return _expression([*lines, "return preferred;"])


def _choose_lines(*, refuse: bool, keyed: bool) -> list[str]:
    """Choose one held grant, as ``identity|code|reason``; empty when none may be used."""

    def each(condition: str, action: str, indent: str = "") -> list[str]:
        return [
            f"{indent}foreach (var row in rows) {{",
            f"{indent}    var parts = row.Split('|');",
            f"{indent}    if (parts.Length == 4 && {condition}) {{ {action} }}",
            f"{indent}}}",
        ]

    key = _HAS_KEY if keyed else "false"
    lines = [
        f"var held = {_HELD};",
        "var rows = held.Split(';');",
        f"var cc = {_SELECTED_COST_CENTER};",
        # A key's cost center is its own, so no grant's setting overrides it.
        f'if (cc != "" && ({key} || !held.Contains("|=i"))) {{',
        *each("parts[1] == cc", 'return parts[0] + "|" + parts[1] + "|";', "    "),
        '    return "";',
        "}",
        # Before any priority: a group the token leaves out could have put another center first.
        *([f'if ({_GROUPS_MISSING}) {{ return ""; }}'] if refuse else []),
        "foreach (var preferred in "
        "((string)context.Variables[\"mosaic-preferred\"]).Split(';')) {",
        *each(
            'preferred != "" && parts[1] == preferred && parts[3] != "=r"',
            'return parts[0] + "|" + parts[1] + "|priority";',
            "    ",
        ),
        "}",
    ]
    if not refuse:
        return [
            *lines,
            *each('parts[3] != "=r"', 'return parts[0] + "|" + parts[1] + "|" + parts[2];'),
            'return "";',
        ]
    return [
        *lines,
        'var first = "";',
        'var code = "";',
        "var decided = false;",
        "foreach (var row in rows) {",
        "    var parts = row.Split('|');",
        '    if (parts.Length != 4 || parts[3] == "=r") { continue; }',
        '    if (first == "") {',
        '        first = parts[0] + "|" + parts[1] + "|" + parts[2];',
        "        code = parts[1];",
        '        decided = parts[2] == "default" || parts[2] == "order";',
        '    } else if (!decided && parts[1] != code) { return ""; }',
        "}",
        "return first;",
    ]


def _split_token_match(parent: ET.Element, *, attributed: bool) -> None:
    """The token's grant, its cost center, and why the gateway chose it, if it did.

    The lookup for grants with no attribution policy gives its order's reason even for a grant it
    found by the cost center the call, or its key, named. That one wasn't the gateway's choice.
    """

    _split_match(parent, "mosaic-token-match", "mosaic-token-grant", "mosaic-token-cost-center")
    _variable(
        parent,
        "mosaic-cost-center-reason",
        _expression(
            [
                'var parts = ((string)context.Variables["mosaic-token-match"]).Split(\'|\');',
                'if (parts.Length < 3) { return ""; }',
                *(
                    []
                    if attributed
                    else [f'if ({_SELECTED_COST_CENTER} != "") {{ return ""; }}']
                ),
                "return parts[2];",
            ]
        ),
    )


def _reject_undecided(parent: ET.Element) -> None:
    """Refuse a caller who holds grants but whose call can't be charged, naming the fix.

    The bodies list only cost centers whose grants the caller's own token matched.
    """

    for reason, message in (
        (COST_CENTER_REQUIRED, COST_CENTER_REQUIRED_DENIED),
        (COST_CENTER_AMBIGUOUS, COST_CENTER_AMBIGUOUS_DENIED),
        (COST_CENTER_REFUSED, COST_CENTER_UNHELD_DENIED),
    ):
        _reject(
            parent,
            f"@({_REFUSAL} == {_literal(reason)})",
            reason=reason,
            with_caller=True,
            message=message,
            named=True,
        )


def _token_member_lookup(
    publication: AccessPolicyPublication, grants: Sequence[AccessPolicyGrant]
) -> str:
    group_ids = {
        grant_counter_identity(publication, grant) for grant in grants if grant.is_group_grant
    }
    if not group_ids:
        return ""
    lines = [
        "if (",
        "    "
        + " && ".join(f"{_TOKEN_GRANT} != {_literal(identity)}" for identity in sorted(group_ids)),
        ') { return ""; }',
        'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
        ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
        'if (jwt == null || jwt.Claims == null || !jwt.Claims.ContainsKey("oid")) { return ""; }',
        'var objects = jwt.Claims["oid"];',
        "if (objects == null || objects.Length != 1 || String.IsNullOrWhiteSpace(objects[0]))"
        ' { return ""; }',
        "return objects[0].ToLowerInvariant();",
    ]
    return _expression(lines)


def _token_groups_overage(*, unmatched_only: bool = True) -> str:
    """A whole condition: no token grant matched and the token omitted its groups (overage).

    A single multi-statement expression, because APIM can't nest ``@{...}`` inside ``@(...)``.
    Without ``unmatched_only`` it says only whether the token omitted its groups.
    """

    unmatched = f"if (!String.IsNullOrEmpty({_TOKEN_GRANT})) {{ return false; }}"
    return _expression(
        [
            *([unmatched] if unmatched_only else []),
            'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
            ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
            "if (jwt == null || jwt.Claims == null) { return false; }",
            'if (jwt.Claims.ContainsKey("hasgroups")) { return true; }',
            "try {",
            '    if (!jwt.Claims.ContainsKey("_claim_names")) { return false; }',
            '    var values = jwt.Claims["_claim_names"];',
            "    if (values == null) { return false; }",
            "    foreach (var value in values) {",
            "        if (value != null && "
            'value.IndexOf("groups", StringComparison.OrdinalIgnoreCase) >= 0) { return true; }',
            "    }",
            "} catch { return false; }",
            "return false;",
        ]
    )


def _credential_prelude(
    fragment: ET.Element,
    settings: ModelAccessSettings,
    grants: Sequence[AccessPolicyGrant],
) -> None:
    """Note which credentials the call presents, refuse those turned off, and read the header.

    Also clears every variable the key and token branches fill in, so a later step can read them
    whichever branches ran.
    """

    _variable(
        fragment,
        "mosaic-has-key",
        '@(context.Request.Headers.ContainsKey("Ocp-Apim-Subscription-Key")'
        ' || context.Request.Url.Query.ContainsKey("subscription-key"))',
    )
    _variable(
        fragment, "mosaic-has-token", '@(context.Request.Headers.ContainsKey("Authorization"))'
    )
    _initialize_caller(fragment)
    _reject(fragment, f"@(!{_HAS_KEY} && !{_HAS_TOKEN})", reason="no-credential", code=401)
    if not settings.keys_enabled:
        _reject(fragment, f"@({_HAS_KEY})", reason="keys-off", code=401)
    if not settings.entra_enabled:
        _reject(fragment, f"@({_HAS_TOKEN})", reason="tokens-off", code=401)
    _read_cost_center_header(fragment)
    if not _ignores_header(grants):
        _reject(
            fragment,
            f'@({_COST_CENTER_HEADER} == "!")',
            reason="cost-center",
            message=COST_CENTER_DENIED,
            named=True,
        )
    _variable(fragment, "mosaic-key-grant", "")
    _variable(fragment, "mosaic-key-cost-center", "")
    _clear_token_match(fragment)


def _clear_token_match(fragment: ET.Element) -> None:
    for name in (
        "mosaic-token-grant",
        "mosaic-token-cost-center",
        "mosaic-cost-center-reason",
        "mosaic-member",
    ):
        _variable(fragment, name, "")


def _validate_token(parent: ET.Element, *, tenant_id: str, audience: str | None) -> None:
    """Refuse a malformed bearer token, validate it, and record the validated caller."""

    _reject(
        parent,
        _expression(
            [
                'var values = context.Request.Headers["Authorization"];',
                "if (values == null || values.Length != 1) { return true; }",
                "var authorization = values[0];",
                "return String.IsNullOrWhiteSpace(authorization)"
                ' || !authorization.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase)'
                " || String.IsNullOrWhiteSpace(authorization.Substring(7));",
            ]
        ),
        reason="token-malformed",
        code=401,
    )
    validation = ET.SubElement(
        parent,
        "validate-azure-ad-token",
        {
            "tenant-id": tenant_id,
            "header-name": "Authorization",
            "failed-validation-httpcode": "401",
            "failed-validation-error-message": _DENIED,
            "output-token-variable-name": "mosaic-validated-token",
        },
    )
    ET.SubElement(ET.SubElement(validation, "audiences"), "audience").text = audience
    claim = ET.SubElement(
        ET.SubElement(validation, "required-claims"),
        "claim",
        {
            "name": "ver",
            "match": "all",
        },
    )
    ET.SubElement(claim, "value").text = "2.0"
    _record_validated_caller(parent)


def _select_grant(fragment: ET.Element) -> None:
    """The call's grant and cost center: the key's, or else the token's, which must agree."""

    _reject(
        fragment,
        f"@({_HAS_KEY} && {_HAS_TOKEN} && {_KEY_GRANT} != {_TOKEN_GRANT})",
        reason="grant-mismatch",
        with_caller=True,
    )
    _variable(fragment, "mosaic-grant", f"@({_HAS_KEY} ? {_KEY_GRANT} : {_TOKEN_GRANT})")
    _variable(
        fragment,
        "mosaic-cost-center",
        f"@({_HAS_KEY} ? {_KEY_COST_CENTER} : {_TOKEN_COST_CENTER})",
    )
    _record_source(fragment, keyed=True)


def _record_source(fragment: ET.Element, *, keyed: bool) -> None:
    """How the cost center was chosen, for the attribution trace.

    ``header`` when the call named it, ``key`` when its key did, ``inferred`` when the gateway
    chose it, and ``ignored`` when the gateway chose it although the call named one. The reason
    stays only for the last two; a grant found by its cost center's name has none.
    """

    lines = [f'if ({_HAS_KEY}) {{ return "key"; }}'] if keyed else []
    _variable(
        fragment,
        "mosaic-cost-center-source",
        _expression(
            [
                *lines,
                f'if ({_COST_CENTER_HEADER} == "") {{ return "inferred"; }}',
                f'return {_REASON} == "" ? "header" : "ignored";',
            ]
        ),
    )


def _authentication(
    fragment: ET.Element,
    publication: AccessPolicyPublication,
    snapshot: ModelAccessSnapshot | McpAccessSnapshot,
    grants: Sequence[ModelAccessGrant | McpAccessGrant],
    *,
    delegated_scope: str = "Models.Invoke",
    application_role: str = "Models.Invoke.Application",
) -> None:
    _credential_prelude(fragment, snapshot.settings, grants)

    if snapshot.settings.keys_enabled:
        key = ET.SubElement(
            ET.SubElement(fragment, "choose"), "when", {"condition": f"@({_HAS_KEY})"}
        )
        _reject(key, _key_shape_check(), reason="key-malformed", code=401)
        _variable(key, "mosaic-key-match", _key_lookup(publication, grants))
        _split_match(key, "mosaic-key-match", "mosaic-key-grant", "mosaic-key-cost-center")
        if any(not grant.keys_allowed for grant in grants if not grant.is_group_grant):
            _reject(
                key,
                f'@({_KEY_GRANT} == "{_KEYS_OFF}")',
                reason="keys-off",
                code=401,
                message=COST_CENTER_KEYS_OFF_DENIED,
            )
        _reject(key, f"@(String.IsNullOrEmpty({_KEY_GRANT}))", reason="key-unknown")
        _key_cost_center(key, publication, grants)

    if snapshot.settings.entra_enabled:
        token = ET.SubElement(
            ET.SubElement(fragment, "choose"), "when", {"condition": f"@({_HAS_TOKEN})"}
        )
        _validate_token(token, tenant_id=publication.tenant_id, audience=snapshot.audience)
        _resolve_token_grant(
            token,
            publication,
            grants,
            delegated_scope=delegated_scope,
            application_role=application_role,
            overage_message=_GROUPS_OVERAGE_DENIED,
        )

    _select_grant(fragment)
    _cost_center_ids(fragment, grants)
    append_budget_check(fragment, publication, grants)


def _key_cost_center(
    key: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
) -> None:
    """Charge a key's own cost center.

    A key belongs to one grant, or to one pool and cost center. A header naming another is
    refused, unless the key's grant never follows the header. A token sent with the key then
    resolves under the key's cost center.
    """

    followed = "".join(
        f" && {_KEY_GRANT} != {_literal(grant_counter_identity(publication, grant))}"
        for grant in sorted(grants, key=lambda item: item.entitlement_id)
        if not grant.is_group_grant and attribution_mode(grant) == "infer-only"
    )
    if _ignores_header(grants):
        _reject(
            key,
            f'@({_COST_CENTER_HEADER} == "!"{followed})',
            reason="cost-center",
            message=COST_CENTER_DENIED,
            named=True,
        )
    _reject(
        key,
        f'@({_COST_CENTER_HEADER} != "" && {_COST_CENTER_HEADER} != {_KEY_COST_CENTER}{followed})',
        reason="cost-center-mismatch",
        message=COST_CENTER_MISMATCH_DENIED,
        named=True,
    )
    _variable(key, "mosaic-cc", f"@({_KEY_COST_CENTER})")


def _resolve_token_grant(
    parent: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    *,
    delegated_scope: str,
    application_role: str,
    overage_message: str,
    no_grant: Callable[[ET.Element], None] | None = None,
    keyed: bool = True,
) -> None:
    """Match the validated token to a grant under the selected cost center, or refuse the call."""

    attributed = _has_attribution(grants)
    if attributed:
        _attributed_match(
            parent,
            publication,
            grants,
            delegated_scope=delegated_scope,
            application_role=application_role,
            keyed=keyed,
        )
    else:
        _variable(
            parent,
            "mosaic-token-match",
            _token_lookup(
                publication,
                grants,
                delegated_scope=delegated_scope,
                application_role=application_role,
            ),
        )
    _split_token_match(parent, attributed=attributed)
    _variable(parent, "mosaic-member", _token_member_lookup(publication, grants))
    if attributed:
        # Before the overage check: these callers hold a grant, so the fix is the header.
        _reject_undecided(parent)
    if _requires_token_group_claims(grants):
        _reject(
            parent,
            _token_groups_overage(),
            reason="groups-overage",
            with_caller=True,
            message=overage_message,
        )
    # Naming a cost center the caller holds no grant under is refused as such, so the caller
    # learns their header is wrong rather than that they have no access at all.
    _reject(
        parent,
        f'@(String.IsNullOrEmpty({_TOKEN_GRANT}) && {_COST_CENTER_HEADER} != "")',
        reason="cost-center",
        with_caller=True,
        message=COST_CENTER_DENIED,
        named=True,
    )
    if no_grant is not None:
        no_grant(parent)
    else:
        _reject(
            parent,
            f"@(String.IsNullOrEmpty({_TOKEN_GRANT}))",
            reason="no-grant",
            with_caller=True,
        )


def _operation_guard(
    fragment: ET.Element, publication: Publication, operations: tuple[OperationSpec, ...]
) -> None:
    allowed = " || ".join(f"context.Operation.Id == {_literal(op.name)}" for op in operations)
    _reject(
        fragment,
        f'@(context.Operation == null || context.Request.Method != "POST" || !({allowed}))',
        reason="operation",
        with_caller=True,
        message=(
            "This operation is not available through governed access."
            if publication.api_shape == ApiShape.ANTHROPIC_MESSAGES
            else "This operation is not available with governed token limits."
        ),
    )
    if publication.api_shape == ApiShape.VERTEX_GEMINI:
        reject_repeated_names(fragment, with_caller=True)
        bindings = " || ".join(
            f"(context.Operation.Id == {_literal(op.name)} && "
            f"context.Request.OriginalUrl.Path.EndsWith({_literal(op.url_template)}, "
            "StringComparison.Ordinal))"
            for op in operations
        )
        _reject(
            fragment, f"@(!({bindings}))", reason="model", with_caller=True,
            message="The native operation must match this publication's exact model route.",
        )
        _reject(
            fragment,
            _expression([
                "if (context.Request.Body == null) { return true; }",
                "try {",
                "    var body = context.Request.Body.As<JObject>(preserveContent: true);",
                "    if (body == null) { return true; }",
                '    var model = body["model"];',
                "    return model != null && (model.Type != JTokenType.String ||",
                "        !String.Equals((string)model, "
                f"{_literal(publication.deployment_name)}, StringComparison.Ordinal));",
                "} catch { return true; }",
            ]),
            reason="model", with_caller=True,
            message="The request must not override this publication's native model binding.",
        )
        return
    unscoped = [op for op in operations if not op.url_template.startswith("/openai/deployments/")]
    if unscoped:
        needs_model = " || ".join(f"context.Operation.Id == {_literal(op.name)}" for op in unscoped)
        reads_body = fragment
        if len(unscoped) < len(operations):
            # Nothing is decided from the body of a call that names its deployment in the address.
            reads_body = ET.SubElement(
                ET.SubElement(fragment, "choose"), "when", {"condition": f"@({needs_model})"}
            )
        reject_repeated_names(reads_body, with_caller=True)
        _reject(
            fragment,
            _expression(
                [
                    f"if (!({needs_model})) {{ return false; }}",
                    "if (context.Request.Body == null) { return true; }",
                    "try {",
                    "    var body = context.Request.Body.As<JObject>(preserveContent: true);",
                    '    var model = body == null ? null : body["model"];',
                    "    return model == null || model.Type != JTokenType.String ||",
                    "        !String.Equals((string)model, "
                    f"{_literal(publication.deployment_name)}, StringComparison.Ordinal);",
                    "} catch { return true; }",
                ]
            ),
            reason="model",
            with_caller=True,
            message="The request must name this publication's model deployment.",
        )


def _grant_counter_key(
    namespace: str, identity: str, *, per_member: bool, prefix: str = _COUNTER_PREFIX
) -> str:
    key = f"{prefix}{namespace}:{identity}"
    if per_member:
        return f'@("{key}:" + {_MEMBER})'
    return key


def _calendar_counter(
    identity: str,
    period: QuotaPeriod,
    *,
    per_member: bool,
    prefix: str = _COUNTER_PREFIX,
    namespace: str = "grant-request-quota",
) -> str:
    key_prefix = _literal(f"{prefix}{namespace}:{identity}:{period}:")
    if period == "Weekly":
        # Days since Monday: 0001-01-01, where Ticks starts, was a Monday, and a day is
        # 864000000000 ticks. APIM's expression allowlist has DateTime.DayOfWeek but not the
        # System.DayOfWeek enum it returns, so the week start doesn't use it.
        date = "now.Date.AddDays(-(now.Ticks / 864000000000L % 7))"
    else:
        date = "now"
    length = {"Hourly": 13, "Daily": 10, "Weekly": 10, "Monthly": 7, "Yearly": 4}[period]
    suffix = f' + ":" + {_MEMBER}' if per_member else ""
    # "u" is the invariant Gregorian format. CultureInfo is not in APIM's expression allowlist.
    return _expression(
        [
            "var now = DateTime.UtcNow;",
            f'return {key_prefix} + {date}.ToString("u").Substring(0, {length}){suffix};',
        ]
    )


def _grant_limits(
    fragment: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    *,
    prefix: str = _COUNTER_PREFIX,
) -> None:
    limited = [grant for grant in grants if grant.enforcement is not None]
    if not limited:
        return
    choose = ET.SubElement(fragment, "choose")
    for grant in limited:
        identity = grant_counter_identity(publication, grant)
        when = ET.SubElement(choose, "when", {"condition": f"@({_GRANT} == {_literal(identity)})"})
        enforcement = grant.enforcement
        assert enforcement is not None
        if requests := enforcement.requests:
            if requests.calls is not None:
                ET.SubElement(
                    when,
                    "rate-limit-by-key",
                    {
                        "calls": str(requests.calls),
                        "renewal-period": str(requests.renewal_period_seconds),
                        "counter-key": _grant_counter_key(
                            "grant-request-rate",
                            identity,
                            per_member=grant.is_group_grant,
                            prefix=prefix,
                        ),
                        "remaining-calls-header-name": REMAINING_CALLS_HEADER,
                    },
                )
            if requests.call_quota is not None:
                assert requests.call_quota_period is not None
                ET.SubElement(
                    when,
                    "quota-by-key",
                    {
                        "calls": str(requests.call_quota),
                        "renewal-period": "0",
                        "counter-key": _calendar_counter(
                            identity,
                            requests.call_quota_period,
                            per_member=grant.is_group_grant,
                            prefix=prefix,
                        ),
                    },
                )


def _pool_limits(
    fragment: ET.Element,
    publication: AccessPolicyPublication,
    pools: Sequence[AppliedCostCenterPool],
    *,
    estimate_prompt_tokens: bool | None,
    prefix: str = _COUNTER_PREFIX,
) -> None:
    """Each cost center's pooled monthly quota, shared by every grant under it here.

    A second limit beside the grant's own, keyed on the cost center and the publication, so every
    caller charging the cost center draws on the same count. ``estimate_prompt_tokens`` is None
    where the gateway can't meter tokens, and then only call pools apply.
    """

    pooled = [pool for pool in pools if pool.cost_center_code]
    if not pooled:
        return
    choose = ET.SubElement(fragment, "choose")
    for pool in sorted(pooled, key=lambda item: item.cost_center_code.casefold()):
        identity = cost_center_counter_identity(publication, pool.cost_center_id)
        when = ET.SubElement(
            choose,
            "when",
            {
                "condition": (
                    f"@({_GRANT_COST_CENTER} == {_literal(pool.cost_center_code.casefold())})"
                )
            },
        )
        if pool.monthly_tokens is not None and estimate_prompt_tokens is not None:
            ET.SubElement(
                when,
                "llm-token-limit",
                {
                    "counter-key": f"{prefix}cost-center-tokens:{identity}",
                    "estimate-prompt-tokens": "true" if estimate_prompt_tokens else "false",
                    "token-quota": str(pool.monthly_tokens),
                    "token-quota-period": "Monthly",
                    "remaining-quota-tokens-header-name": (
                        COST_CENTER_REMAINING_QUOTA_TOKENS_HEADER
                    ),
                },
            )
        if pool.monthly_calls is not None:
            ET.SubElement(
                when,
                "quota-by-key",
                {
                    "calls": str(pool.monthly_calls),
                    "renewal-period": "0",
                    "counter-key": _calendar_counter(
                        identity,
                        "Monthly",
                        per_member=False,
                        prefix=prefix,
                        namespace="cost-center-request-quota",
                    ),
                },
            )


def _grant_token_limits(
    fragment: ET.Element,
    publication: AccessPolicyPublication,
    grants: Sequence[AccessPolicyGrant],
    *,
    prefix: str = _COUNTER_PREFIX,
) -> None:
    """Each grant's own token limit, in the grant's ``when`` beside its request limits."""

    token_limited = [grant for grant in grants if grant.enforcement is not None]
    if not token_limited:
        return
    choose = next(
        (
            element
            for element in fragment.findall("choose")
            if any(
                child.get("condition", "").startswith(f"@({_GRANT} ==")
                for child in element.findall("when")
            )
        ),
        None,
    )
    if choose is None:
        choose = ET.SubElement(fragment, "choose")
    for grant in token_limited:
        enforcement = grant.enforcement
        assert enforcement is not None
        if tokens := enforcement.tokens:
            identity = grant_counter_identity(publication, grant)
            condition = f"@({_GRANT} == {_literal(identity)})"
            when = next(
                (child for child in choose.findall("when") if child.get("condition") == condition),
                None,
            )
            if when is None:
                when = ET.SubElement(choose, "when", {"condition": condition})
            headers: dict[str, str] = {}
            if tokens.tokens_per_minute:
                headers["remaining-tokens-header-name"] = REMAINING_TOKENS_HEADER
            if tokens.token_quota:
                headers["remaining-quota-tokens-header-name"] = REMAINING_QUOTA_TOKENS_HEADER
            ET.SubElement(
                when,
                "llm-token-limit",
                {
                    **_token_limit_attributes(tokens),
                    "counter-key": _grant_counter_key(
                        "grant-tokens",
                        identity,
                        per_member=grant.is_group_grant,
                        prefix=prefix,
                    ),
                    **headers,
                },
            )


def _limits(
    fragment: ET.Element,
    publication: Publication,
    snapshot: ModelAccessSnapshot,
    grants: list[ModelAccessGrant],
) -> None:
    _grant_limits(fragment, publication, grants)
    _grant_token_limits(fragment, publication, grants)
    enabled_codes = {_code(grant) for grant in grants}
    _pool_limits(
        fragment,
        publication,
        [pool for pool in snapshot.pools if pool.cost_center_code.casefold() in enabled_codes],
        estimate_prompt_tokens=(
            snapshot.publication_enforcement.estimate_prompt_tokens
            if snapshot.publication_enforcement is not None
            else None
        ),
    )
    if snapshot.publication_enforcement is not None:
        counter = f'@("{_COUNTER_PREFIX}publication-tokens:" + {_GRANT})'
        if any(grant.is_group_grant for grant in grants):
            counter = (
                f'@("{_COUNTER_PREFIX}publication-tokens:" + {_GRANT} + '
                f'(String.IsNullOrEmpty({_MEMBER}) ? "" : ":" + {_MEMBER}))'
            )
        ET.SubElement(
            fragment,
            "llm-token-limit",
            {
                **_token_limit_attributes(snapshot.publication_enforcement),
                "counter-key": counter,
            },
        )


_COUNTER_NAMESPACES = (
    "publication-tokens",
    "grant-tokens",
    "grant-request-rate",
    "grant-request-quota",
    "cost-center-tokens",
    "cost-center-request-quota",
)


def cost_center_group_details(grants: Sequence[AccessPolicyGrant]) -> list[str]:
    if not any(
        grant.enabled and grant.required_cost_center_group_id is not None for grant in grants
    ):
        return []
    return [
        "Token access also requires the cost center's security-group ID in the validated "
        "groups claim, including for individual user and application grants.",
        "Membership changes do not invalidate already-issued tokens. No directory lookup "
        "is performed during a call.",
    ]


def cost_center_details(grants: Sequence[AccessPolicyGrant]) -> list[str]:
    """How the policy picks a call's cost center, for the authorization facet."""

    enabled = [grant for grant in grants if grant.enabled]
    chosen = (
        [
            "Without the header, the gateway chooses among the caller's grants: an administrator's "
            "priority, the caller's own default cost center, the organization's order, the "
            "organization's default, then the oldest direct grant and the most generous group "
            "grant.",
        ]
        if _has_attribution(enabled)
        else [
            "Without the header, the caller's direct grant under their default cost center "
            "applies, then their other direct grants oldest first, then their group grants by "
            "precedence.",
        ]
    )
    required = sum(attribution_mode(grant) == "header-required" for grant in enabled)
    if required:
        chosen.append(
            f"{required} of {len(enabled)} grants are charged only when the call names their cost "
            "center. A caller who holds nothing else is refused with 403 without the header."
        )
    if _ignores_header(enabled):
        chosen.append("The header is ignored for anyone who holds a grant that says to ignore it.")
    if refuses_undecided(enabled):
        chosen.append(
            "A call that nothing decides between two cost centers is refused with 403, naming the "
            "header, rather than charged by age or limits."
        )
    return [
        f"A call names the cost center it charges with the {COST_CENTER_HEADER} header, "
        "compared without case. It selects among the caller's grants under that cost center "
        "and is removed before the call reaches the backend.",
        *chosen,
        "A malformed header, or one naming a cost center the caller holds no grant under, is "
        "refused with 403; so is a key presented with a different cost center's header.",
    ]


def describe_limit_facet(
    facet: PolicyFacet,
    element: ET.Element,
    prefix: str,
    *,
    owner: str = "publication",
    pooled_owner: str | None = None,
) -> None:
    """Explain a limit by what it counts: a grant, a cost center's pool, or the publication.

    ``owner`` names what the grants belong to, and ``pooled_owner`` what a cost center's pooled
    quota is counted on, when that differs: a model pool counts it per pool model.
    """

    counter = element.get("counter-key", "")
    namespace = next(name for name in _COUNTER_NAMESPACES if f"{prefix}{name}:" in counter)
    pooled = namespace.startswith("cost-center")
    pooled_scope = pooled_owner or owner
    counted = (
        f"counted per cost center on this {pooled_scope}."
        if pooled
        else f"counted per stable tenant/{owner}/entitlement grant."
    )
    facet.summary = re.sub(r"counted .+\.$", counted, facet.summary)
    facet.attributes.update(
        {
            "counter-scope": "cost-center-pool" if pooled else "stable-grant",
            "counter-namespace": namespace,
        }
    )
    if pooled:
        facet.details.extend(
            [
                f"Every grant under the cost center on this {pooled_scope} shares this monthly "
                "pool, whoever calls, beside each grant's own limits.",
                "Native APIM limits are distributed/per gateway, not exact global or "
                "billing totals.",
            ]
        )
    else:
        facet.details.extend(
            [
                "Primary and secondary subscription keys and Entra tokens share this "
                "grant counter.",
                "Counter identity is independent of key rotation, access method and "
                "snapshot revision.",
                "Native APIM limits are distributed/per gateway, not exact global or "
                "billing totals.",
            ]
        )
        if namespace == "publication-tokens":
            facet.details.append(
                "Publication token safeguards apply even to grants without limits."
            )
        else:
            facet.details.append("Applies only to the matching enabled grant.")
    headers = [
        value for name, value in sorted(element.attrib.items()) if name.endswith("-header-name")
    ]
    if headers:
        facet.details.append(f"Reports what remains in the {', '.join(headers)} response header.")
    if facet.element == "quota-by-key":
        period = next(period for period in _PERIOD_LABELS if f":{period}:" in counter)
        facet.summary = (
            f"Caps requests at {element.get('calls')} per UTC calendar "
            f"{_PERIOD_LABELS[period]}, {counted}"
        )
        facet.attributes["calendar-period"] = period
        facet.details.append("A period-qualified key resets the quota at UTC calendar boundaries.")


def _operations_facet(
    publication: Publication, operations: tuple[OperationSpec, ...]
) -> PolicyFacet:
    allowed = "Allowed curated operation IDs: " + ", ".join(op.name for op in operations) + "."
    pinned = (
        "Routes not scoped to a deployment require the request model to equal this "
        "publication's deployment; malformed or missing model values are denied "
        "without forwarding."
    )
    if publication.api_shape == ApiShape.ANTHROPIC_MESSAGES:
        summary = "Governed access permits only the Anthropic Messages operation."
        denied = "All other operations, including token counting, are denied."
    elif is_vertex(publication):
        summary = "Governed access permits only Gemini's two generate operations."
        denied = (
            "Requests with fields outside the declared contract, remote media, audio, files or "
            "tools Google runs are denied."
        )
        pinned = "The route names the model, and a different model in the request is denied."
    elif is_external_chat(publication):
        summary = "Governed access permits only chat completions within the declared contract."
        denied = (
            "Requests with fields outside standard Chat Completions, remote images, audio, files "
            "or tools the provider runs are denied."
        )
    else:
        summary = (
            "Governed token limits permit only supported chat-completions and responses operations."
        )
        denied = (
            "All other operations, including embeddings, image, audio and legacy completions, "
            "are denied."
        )
    return PolicyFacet(
        kind=PolicyFacetKind.AUTHORIZATION,
        element="choose",
        section=PolicySection.INBOUND,
        summary=summary,
        details=[allowed, denied, pinned],
        attributes={"allowed-operations": ",".join(op.name for op in operations)},
        managed_by_mosaic=True,
    )


def _facets(
    publication: Publication,
    snapshot: ModelAccessSnapshot,
    fragment: ET.Element,
    api: ET.Element,
    operations: tuple[OperationSpec, ...],
) -> tuple[list[PolicyFacet], list[str]]:
    fragment_analysis = analyze_policy(_serialize(fragment))
    api_analysis = analyze_policy(_serialize(api))
    methods = []
    if snapshot.settings.keys_enabled:
        methods.append("an allowlisted APIM subscription key")
    if snapshot.settings.entra_enabled:
        methods.append("a validated Microsoft Entra bearer token")
    enabled_group_grants = sum(grant.enabled and grant.is_group_grant for grant in snapshot.grants)
    auth_details = [
        "Every presented credential must be enabled and valid; there is no fallback.",
        "When a key and a token are both presented, they must resolve to the same enabled grant.",
        "Keys in both header and query must be identical; ambiguous or empty credentials "
        "are denied.",
        "User tokens require Models.Invoke in scp; application tokens require "
        "Models.Invoke.Application in roles with no scp claim. Claims are read only "
        "after signature, tenant,"
        " audience and expiry validation.",
        "Only enabled direct grants are allowlisted; all-access, bootstrap and unrelated "
        "subscriptions are denied. No caller identity header or control-plane callback "
        "is used.",
        "Legacy subscription ID/key counter defaults are replaced by shared grant "
        "counters in this reviewed policy; saved grant inputs are not silently rewritten.",
    ]
    auth_attributes = {
        "keys-enabled": str(snapshot.settings.keys_enabled).lower(),
        "entra-enabled": str(snapshot.settings.entra_enabled).lower(),
        "enabled-grants": str(sum(grant.enabled for grant in snapshot.grants)),
    }
    if enabled_group_grants:
        auth_details.extend(
            [
                f"{enabled_group_grants} enabled security-group grant"
                f"{'' if enabled_group_grants == 1 else 's'} match the validated token's "
                "groups claim.",
                "Security-group grants accept Microsoft Entra tokens only; they have no "
                "APIM subscription key path.",
                "Security-group grant limits apply separately to each validated member object ID.",
                "Under one cost center, a direct user or application grant to the caller wins "
                "before any group grant is considered.",
            ]
        )
        auth_attributes["security-group-grants"] = str(enabled_group_grants)
    if snapshot.settings.entra_enabled:
        auth_details.extend(cost_center_group_details(snapshot.grants))
    auth_details.extend(cost_center_details(snapshot.grants))
    cost_centers = {grant.cost_center_id for grant in snapshot.grants if grant.enabled}
    auth_attributes["cost-centers"] = str(len(cost_centers))
    facets = [
        PolicyFacet(
            kind=PolicyFacetKind.AUTHORIZATION,
            element="choose",
            section=PolicySection.INBOUND,
            summary=f"Requires {' or '.join(methods)}."
            if methods
            else "All model access is denied.",
            details=auth_details,
            attributes=auth_attributes,
            managed_by_mosaic=True,
        ),
        _operations_facet(publication, operations),
    ]
    if scans_body(fragment):
        facets.append(scan_facet(PolicySection.INBOUND))
    limit_elements = iter(
        element
        for element in fragment.iter()
        if element.tag in {"llm-token-limit", "rate-limit-by-key", "quota-by-key"}
    )
    fragment_facets = classify_traces(
        fragment,
        fragment_analysis.facets,
        has_group_grants=enabled_group_grants > 0,
        tags=snapshot.tags,
    )
    api_facets = classify_traces(api, api_analysis.facets, has_group_grants=False)
    for facet in [*fragment_facets, *api_facets]:
        facet.managed_by_mosaic = True
        if facet.section == PolicySection.UNKNOWN:
            facet.section = PolicySection.INBOUND
        if facet.element in {"llm-token-limit", "rate-limit-by-key", "quota-by-key"}:
            element = next(limit_elements)
            describe_limit_facet(facet, element, _COUNTER_PREFIX)
        elif facet.element == "set-backend-service":
            facet.summary = "Routes authorized requests to the publication's configured backend."
            facet.attributes = {"backend-id": "[redacted]"}
        elif facet.element == "include-fragment":
            facet.summary = "Applies the MOSAIC-managed governed model access rule set."
            facet.attributes = {"fragment-id": "[redacted]"}
        elif facet.element == "set-query-parameter":
            name = facet.attributes.get("name", "subscription-key")
            facet.summary = f"Removes the {name} query parameter before forwarding."
        elif (
            facet.element == "set-header"
            and facet.attributes.get("name", "").casefold() == ON_BEHALF_HEADER
        ):
            describe_on_behalf_removal(facet, "model")
        elif (
            facet.element == "set-header"
            and is_backend_key_facet(facet, publication.api_shape)
            and publication.backend_key_name is not None
        ):
            describe_backend_key(facet)
        facets.append(facet)
    return facets, sorted(
        set(fragment_analysis.unrecognized_elements + api_analysis.unrecognized_elements)
    )


def governed_operations(publication: Publication) -> tuple[OperationSpec, ...]:
    supported = (
        {"generate-content", "stream-generate-content"}
        if publication.api_shape == ApiShape.VERTEX_GEMINI
        else _ANTHROPIC_OPERATIONS
        if publication.api_shape == ApiShape.ANTHROPIC_MESSAGES
        else _SUPPORTED_OPERATIONS
    )
    if publication.is_self_hosted():
        supported = frozenset({"chat-completions"})
    operations = tuple(
        op for op in operations_for(publication) if op.name in supported and op.method == "POST"
    )
    if not operations:
        raise ValidationError("This API shape has no operations supported by governed access.")
    return operations


def _bedrock_request_guard(fragment: ET.Element, contract: StandaloneContract) -> None:
    # The model's documented provider bound is not a MOSAIC generation default.
    maximum, thinking = contract.max_output_tokens, contract.thinking
    _reject(
        fragment,
        _expression([
            'var version = context.Request.Headers.GetValueOrDefault("anthropic-version", "");',
            'if (version != "" && version != "2023-06-01") { return true; }',
            'if (context.Request.Headers.ContainsKey("anthropic-beta")) { return true; }',
            "try {",
            "var body = context.Request.Body.As<JObject>(preserveContent: true);",
            'if (body["anthropic_beta"] != null || body["anthropic_version"] != null) '
            "{ return true; }",
            'var maximum = body["max_tokens"];',
            "if (maximum == null || maximum.Type != JTokenType.Integer ||",
            f"    (decimal)maximum <= 0 || (decimal)maximum > {maximum}) {{ return true; }}",
            'var stream = body["stream"];',
            "if (stream != null && stream.Type != JTokenType.Boolean) { return true; }",
            'var thinking = body["thinking"];',
            'if (thinking != null && (!(thinking is JObject) || '
            f'((string)thinking["type"] != "{thinking[0]}" && '
            f'(string)thinking["type"] != "{thinking[1]}") || '
            'thinking["budget_tokens"] != null)) { return true; }',
            'var tier = body["service_tier"];',
            'if (tier != null) { return true; }',
            'var messages = body["messages"] as JArray;',
            "if (messages == null || messages.Count == 0) { return true; }",
            'var tools = body["tools"] as JArray;',
            'if (body["tools"] != null && tools == null) { return true; }',
            "if (tools != null) { foreach (var tool in tools) {",
            'if (!(tool is JObject)) { return true; }',
            'var type = (string)tool["type"];',
            'if (type == null || type == "custom") {',
            'if (!(tool["input_schema"] is JObject)) { return true; }',
            '} else if (type != "computer_toolset_20260801" && '
            'type != "browser_toolset_20260801" && type != "bash_20250124" && '
            'type != "text_editor_20250728" && type != "memory_20250818") { return true; }',
            "} }",
            "return false;",
            "} catch { return true; }",
        ]),
        reason="request",
        code=400,
        with_caller=True,
        message=(
            "Invalid or unsupported Bedrock Messages request. Use max_tokens from 1 to "
            f"{maximum}, native client tools, {'/'.join(thinking)} thinking, omit service_tier "
            "and anthropic-version 2023-06-01 without beta headers."
        ),
    )


def render_governed_policy(
    publication: Publication,
    snapshot: ModelAccessSnapshot,
    *,
    delegated_scope: str = "Models.Invoke",
    application_role: str = "Models.Invoke.Application",
    self_hosted_gateway: str | None = None,
    endpoint_name: str | None = None,
    backend_url: str | None = None,
) -> PublicationPolicy:
    """Return in-process XML and redacted facets; reject unsafe intent with ValidationError.

    The supplied snapshot, rather than mutable publication access settings or grants, is the
    authority for this rendering. Only the publication's identity and routing metadata are used.
    ``endpoint_name`` and ``backend_url`` are its endpoint's, where the caller has them.
    """
    vertex = is_vertex(publication)
    if vertex and publication.backend_key_name is not None:
        raise ValidationError("MOSAIC signs in to Google without a key and never sends one.")
    anthropic_sign_in = keyless_sign_in(publication)
    external_chat = is_external_chat(publication)
    private = publication.private_backend
    if private is not None and (not external_chat or self_hosted_gateway is None):
        raise ValidationError(
            "A self-hosted model server is called only through the self-hosted gateway it was "
            "approved for."
        )
    if (private is not None and private.protection == "apiKey") != (
        private is not None and publication.backend_key_name is not None
    ):
        raise ValidationError(
            "This model server's sign-in changed after the model was published. Remove the "
            "publication and publish the model again."
        )
    _validate(publication, snapshot)
    if publication.is_self_hosted() != (self_hosted_gateway is not None):
        raise ValidationError("The reviewed policy must name the exact self-hosted runtime.")
    operations = governed_operations(publication)
    grants = sorted(
        (grant for grant in snapshot.grants if grant.enabled),
        key=lambda grant: grant.entitlement_id,
    )
    fragment = ET.Element("fragment")
    if not (snapshot.settings.keys_enabled or snapshot.settings.entra_enabled):
        _deny(fragment, reason="access-off")
    else:
        _authentication(
            fragment,
            publication,
            snapshot,
            grants,
            delegated_scope=delegated_scope,
            application_role=application_role,
        )
        _operation_guard(fragment, publication, operations)
        if is_standalone(publication):
            _bedrock_request_guard(fragment, standalone_contract(publication.deployment_name))
        if external_chat or vertex:
            _reject(
                fragment,
                _expression(chat_request_guard() if external_chat else vertex_request_guard()),
                reason="request",
                code=400,
                with_caller=True,
                message=CHAT_REQUEST_REFUSED if external_chat else VERTEX_REQUEST_REFUSED,
            )
        if asks_for_stream_usage(publication):
            _variable(fragment, STREAM_BODY_VARIABLE, _expression(stream_usage_body()))
            _reject(
                fragment,
                stream_usage_refused(),
                reason="request",
                code=400,
                with_caller=True,
                message=STREAM_USAGE_REFUSED,
            )
            stopped = ET.SubElement(
                ET.SubElement(fragment, "choose"),
                "when",
                {"condition": stream_usage_unfinished()},
            )
            append_unfinished_trace(stopped, stream_usage_result())
            _deny(
                stopped, reason="unfinished", with_caller=True, code=500, message=UNFINISHED_BODY
            )
        _variable(
            fragment,
            "mosaic-mcp-call",
            (
                key_mcp_call_reference(publication, grants)
                if snapshot.azure_cloud == "government"
                else mcp_call_reference(application_role)
                if snapshot.settings.entra_enabled
                else ""
            ),
        )
        append_grant_attribution_trace(
            fragment,
            grants,
            keys=[("r", MCP_CALL, "mosaic-mcp-call")],
            tags=snapshot.tags,
        )
        _limits(fragment, publication, snapshot, grants)
        removed_headers = (
            "Ocp-Apim-Subscription-Key",
            "api-key",
            "Authorization",
            COST_CENTER_HEADER,
            ON_BEHALF_HEADER,
        )
        for name in removed_headers:
            ET.SubElement(fragment, "set-header", {"name": name, "exists-action": "delete"})
        ET.SubElement(
            fragment,
            "set-query-parameter",
            {
                "name": "subscription-key",
                "exists-action": "delete",
            },
        )
        key_name = publication.backend_key_name
        if (
            key_name is not None or private is not None or vertex or anthropic_sign_in is not None
        ):
            # A key-authenticated backend could honour a credential the managed identity path
            # never had to remove, so every one goes before the gateway's key is set (ADR 0018).
            strip_caller_credentials(
                fragment,
                removed_headers=(*removed_headers, *shape_removed_headers(publication.api_shape)),
                removed_query_parameters=("subscription-key",),
            )
        add_shape_headers(fragment, publication.api_shape)
        if is_standalone(publication):
            for header in fragment.findall("set-header[@name='anthropic-version']"):
                header.set("exists-action", "override")
            for name in (
                "X-Amz-Security-Token", "X-Amz-Date", "X-Amz-Content-Sha256",
                "X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Signature",
                "X-Amz-SignedHeaders", "X-Amz-Expires", "Host",
                "X-Amzn-Bedrock-GuardrailIdentifier", "X-Amzn-Bedrock-GuardrailVersion",
                "X-Amzn-Bedrock-Trace", "X-Amzn-Bedrock-PerformanceConfig-Latency",
                "X-Amzn-Bedrock-Service-Tier", "anthropic-workspace-id",
            ):
                ET.SubElement(fragment, "set-header", {"name": name, "exists-action": "delete"})
            ET.SubElement(
                fragment, "rewrite-uri",
                {"template": MESSAGES_PATH, "copy-unmatched-params": "false"},
            )
        append_publication_route(fragment, publication)
        if external_chat:
            append_chat_route(fragment)
        if asks_for_stream_usage(publication):
            append_stream_usage(fragment)
        if vertex:
            append_vertex_route(fragment, publication)
        if key_name is not None:
            set_backend_key(fragment, shape=publication.api_shape, named_value=key_name)
        elif private is not None:
            # Never the gateway's Azure identity: the server isn't Azure's.
            append_client_certificate(fragment, private)
        elif publication.vertex is None and anthropic_sign_in is None:
            append_azure_identity(
                fragment,
                [publication_backend(publication, endpoint_name, backend_url)],
                shape=publication.api_shape,
                azure_cloud=snapshot.azure_cloud,
                self_hosted=self_hosted_gateway is not None,
            )
        ET.SubElement(fragment, "set-backend-service", {"backend-id": publication.backend_name})
        # A self-hosted gateway's tokens are only ever in this metric. The managed gateway's are in
        # its resource logs too, so there it's needed only to enforce the publication's limits.
        if snapshot.publication_enforcement is not None or self_hosted_gateway is not None:
            metric = ET.SubElement(
                fragment, "llm-emit-token-metric", {"namespace": METRIC_NAMESPACE}
            )
            for name, value in (
                ("Publication", publication.id),
                ("Deployment", publication.deployment_name),
            ):
                ET.SubElement(metric, "dimension", {"name": name, "value": f"@({_literal(value)})"})
            if self_hosted_gateway is not None:
                add_token_dimensions(metric, publication.api_name, publication.gateway_id)
    if self_hosted_gateway is not None:
        place_traces(fragment, publication.api_name, publication.gateway_id)
    fragment_xml = _serialize(fragment)
    if len(fragment_xml.encode("utf-8")) > MAX_FRAGMENT_BYTES:
        raise ValidationError(
            "The governed policy fragment exceeds APIM's 512 KB UTF-8 size limit."
        )

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    if self_hosted_gateway is not None:
        _reject(
            inbound,
            "@(context.Deployment.Gateway == null || context.Deployment.Gateway.IsManaged"
            f" || context.Deployment.Gateway.Id != {_literal(self_hosted_gateway)})",
            reason="wrong-runtime",
            message="This API is not available on this gateway.",
        )
    # An Azure OpenAI client always sends api-version. OpenAI clients, which private model servers
    # are called with, never do.
    if self_hosted_gateway is not None and not external_chat:
        _reject(
            inbound,
            _expression([
                "var query = context.Request.OriginalUrl.Query;",
                'var names = query.Keys.Where(name => String.Equals(name, "api-version", '
                "StringComparison.OrdinalIgnoreCase)).ToArray();",
                'if (names.Length != 1 || names[0] != "api-version") { return true; }',
                "var values = query[names[0]];",
                "return values == null || values.Length != 1"
                f" || values[0] != {_literal(SELF_HOSTED_CHAT_API_VERSION)};",
            ]),
            reason="api-version",
            code=400,
            message=f"Send one api-version parameter with value {SELF_HOSTED_CHAT_API_VERSION}.",
        )
    ET.SubElement(inbound, "base")
    ET.SubElement(inbound, "include-fragment", {"fragment-id": publication.fragment_name})
    if publication.vertex is not None:
        # Not in the fragment, which can't look up a cached token. The fragment has already
        # refused the call or removed the caller's credentials by the time this runs.
        append_token_exchange(inbound, google_token_exchange(publication.vertex))
    elif anthropic_sign_in is not None:
        append_anthropic_sign_in(inbound, anthropic_sign_in)
    if is_standalone(publication):
        append_owned_forward(
            policies,
            removed_headers=BEDROCK_REMOVED_RESPONSE_HEADERS,
            redirect_body=BEDROCK_REDIRECT_BODY,
        )
    elif external_chat:
        append_owned_forward(
            policies,
            removed_headers=CHAT_REMOVED_RESPONSE_HEADERS,
            redirect_body=CHAT_REDIRECT_BODY,
        )
    elif vertex:
        append_owned_forward(
            policies,
            removed_headers=VERTEX_REMOVED_RESPONSE_HEADERS,
            redirect_body=VERTEX_REDIRECT_BODY,
        )
    else:
        backend = ET.SubElement(policies, "backend")
        if self_hosted_gateway is None:
            ET.SubElement(backend, "base")
        else:
            # The self-hosted profile refuses custom inherited policy before replacing
            # the backend forward, so SSE can stream without dropping customer policy.
            ET.SubElement(backend, "forward-request", {"buffer-response": "false"})
        for section in ("outbound", "on-error"):
            ET.SubElement(ET.SubElement(policies, section), "base")
    if self_hosted_gateway is not None:
        place_traces(policies, publication.api_name, publication.gateway_id)
        add_outcome_traces(policies, publication.api_name, publication.gateway_id)
    api_policy_xml = _serialize(policies)
    facets, unrecognized = _facets(publication, snapshot, fragment, policies, operations)
    facets = publication_facets(facets, publication)
    if asks_for_stream_usage(publication):
        facets = [
            *(facet for facet in facets if facet.element != "set-body"), stream_usage_facet()
        ]
    if vertex:
        facets.append(PolicyFacet(
            kind=PolicyFacetKind.AUTHENTICATION,
            element="send-request",
            section=PolicySection.INBOUND,
            summary="Signs in to Google with the gateway's own identity. No Google key is stored.",
            details=[
                "Asks Microsoft Entra for a token, trades it at Google's token service, then for "
                "a one-hour token of the endpoint's service account.",
                "Keeps that token in the gateway's own memory until shortly before it expires.",
                "If any step fails the call ends with a 502. There is no other way to sign in.",
            ],
            managed_by_mosaic=True,
        ))
    if anthropic_sign_in is not None:
        facets.append(sign_in_facet())
    if is_standalone(publication) or external_chat or vertex:
        facets.append(PolicyFacet(
            kind=PolicyFacetKind.AUTHORIZATION,
            element="forward-request",
            section=PolicySection.BACKEND,
            summary=(
                "Forwards each call once to the approved address, unbuffered. Redirects are "
                "refused."
                if external_chat or vertex
                else "Owns one unbuffered Bedrock inference forward; redirects are refused."
            ),
            details=list(
                chat_forward_notes(publication) if external_chat
                else VERTEX_FORWARD_NOTES if vertex
                else standalone_notes(publication)
            ),
            attributes={"buffer-response": "false", "follow-redirects": "false",
                        "inherited-backend": "intentionally replaced"},
            managed_by_mosaic=True,
        ))
    if private is not None and (sign_in := describe_private_sign_in(private)) is not None:
        facets.append(sign_in)
    return PublicationPolicy(
        fragment_xml=fragment_xml,
        api_policy_xml=api_policy_xml,
        content_sha256=hashlib.sha256(f"{fragment_xml}\n{api_policy_xml}".encode()).hexdigest(),
        facets=facets,
        unrecognized_elements=unrecognized,
    )
