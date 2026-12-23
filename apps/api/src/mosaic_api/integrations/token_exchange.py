"""Sign the gateway in to another cloud by exchanging its Azure identity's token (ADR 0043).

Google, OpenAI and Anthropic each let a workload swap a Microsoft Entra token for a short-lived
token of their own, so nobody stores a key. The steps are the same for each: ask Entra for a token
with an agreed audience, post it to one or two fixed addresses, and send the token that comes back
as a bearer token. A :class:`TokenExchange` describes one provider's version, and
:func:`append_token_exchange` writes the policy for any of them.

There is one way to sign in and no fallback. If any step fails, the call ends with a 502 that says
only that sign-in failed; what the provider answered never reaches the caller.

Where it goes: in the API policy's own ``<inbound>``, straight after the ``include-fragment`` that
runs MOSAIC's authorization and limits. It can't go in the fragment. API Management doesn't support
``cache-lookup-value`` inside a policy fragment, and the matching ``cache-store-value`` stays beside
it. API Management also allows each of the two only once in a policy section, so an API signs in to
one provider. :func:`append_token_exchange` refuses any other parent.
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from mosaic_api.domain import PolicyFacet
from mosaic_api.integrations.entra_audiences import require_federation_audience

SUBJECT_VARIABLE = "mosaic-exchange-subject"
TOKEN_VARIABLE = "mosaic-exchange-token"
_REPLY_VARIABLE = "mosaic-exchange-reply"
_KEEP_VARIABLE = "mosaic-exchange-keep"
CACHE_KEY_PREFIX = "mosaic-exchange:"
EXCHANGE_TRACE_PREFIX = "mosaic-exchange v=1"
CALL_TIMEOUT_SECONDS = 10
# A cached token is dropped this long before it expires, so a slow call never carries a dead one.
EXPIRY_MARGIN_SECONDS = 300
# How long a token is kept when its reply doesn't say how long it lasts, and the least it's ever
# kept, so a provider that hands out short tokens isn't asked for one on every call.
SHORTEST_CACHE_SECONDS = 30
NO_CACHE_MESSAGE = (
    "A gateway on the Consumption tier has no built-in cache to keep the token in, so it can't "
    "sign in without a key. Use a gateway on another tier, or an endpoint with an API key."
)

# How an expression reads the gateway's Entra token, and the token the step before returned.
SUBJECT = f'context.Variables.GetValueOrDefault<string>("{SUBJECT_VARIABLE}", "")'
PREVIOUS = f'context.Variables.GetValueOrDefault<string>("{TOKEN_VARIABLE}", "")'

_AUDIENCE = re.compile(r"api://[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_FIELD = re.compile(r"[A-Za-z][A-Za-z_]{0,63}")


@dataclass(frozen=True)
class ExchangeStep:
    """One HTTPS call. ``body`` is policy text, built by one of the helpers below."""

    url: str
    content_type: str
    body: str
    token_field: str
    sends_previous_token: bool = False


@dataclass(frozen=True)
class TokenExchange:
    """How one provider turns the gateway's Entra token into its own.

    ``lifetime_seconds`` is how long the last token lasts. Where the provider's administrator
    chooses that, ``lifetime_field`` names the field of the last reply that says it in seconds, and
    ``lifetime_seconds`` is only the most MOSAIC believes.
    """

    provider: str
    entra_audience: str
    steps: tuple[ExchangeStep, ...]
    lifetime_seconds: int
    failure_body: str
    lifetime_field: str | None = None

    @property
    def cache_key(self) -> str:
        """Names this exact configuration, so two endpoints share a token only if they'd get the
        same one."""

        identity = json.dumps(
            [self.provider, self.entra_audience, [(s.url, s.body) for s in self.steps]]
        )
        return CACHE_KEY_PREFIX + hashlib.sha256(identity.encode()).hexdigest()[:32]


def form_body(fields: Mapping[str, str], *, token_field: str) -> str:
    """A form-encoded body whose last field is the gateway's Entra token."""

    fixed = json.dumps(urlencode(fields) + f"&{token_field}=")
    return f"@({fixed} + System.Net.WebUtility.UrlEncode({SUBJECT}))"


def json_body(fields: Mapping[str, str], *, token_field: str) -> str:
    """A JSON body of fixed strings and the gateway's Entra token."""

    properties = [
        f"new JProperty({json.dumps(name)}, {json.dumps(value)})" for name, value in fields.items()
    ]
    properties.append(f"new JProperty({json.dumps(token_field)}, {SUBJECT})")
    return f"@(new JObject({', '.join(properties)}).ToString())"


def _validate(exchange: TokenExchange) -> None:
    """Every part is fixed text MOSAIC chose or checked. Nothing in it comes from a request."""

    if not _AUDIENCE.fullmatch(exchange.entra_audience):
        raise ValueError("The Microsoft Entra application ID URI must look like api://<id>")
    # Checked again here, so a record saved before this rule is held to it too.
    require_federation_audience(exchange.entra_audience)
    if not exchange.steps or exchange.lifetime_seconds <= EXPIRY_MARGIN_SECONDS:
        raise ValueError("A token exchange needs a step and a token that outlives its margin")
    for step in exchange.steps:
        parts = urlsplit(step.url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port is not None
            or parts.query
            or parts.fragment
            or "{" in step.url
        ):
            raise ValueError("A token exchange calls only fixed HTTPS addresses")
        if not _FIELD.fullmatch(step.token_field):
            raise ValueError("A token exchange reads its token from a plain JSON field")
    if exchange.lifetime_field is not None and not _FIELD.fullmatch(exchange.lifetime_field):
        raise ValueError("A token exchange reads its token's lifetime from a plain JSON field")


def append_token_exchange(inbound: ET.Element, exchange: TokenExchange) -> None:
    """Sign in, reusing a cached token, and set the backend's ``Authorization`` header.

    ``inbound`` is the API policy's own section, never a fragment, and must already include the
    fragment that authorizes the call, applies limits and removes every caller credential. So a
    refused call never reaches the provider. The token is cached in the gateway's own memory, never
    in an external cache another system could read.
    """

    if inbound.tag != "inbound" or inbound.find("include-fragment") is None:
        raise ValueError(
            "A token exchange goes in the API policy's inbound section, after the fragment that "
            "authorizes the call. API Management can't look up a cached value inside a fragment."
        )
    if inbound.find(".//cache-lookup-value") is not None:
        raise ValueError("A policy section can hold only one token exchange")
    _validate(exchange)
    ET.SubElement(
        inbound,
        "cache-lookup-value",
        {
            "key": exchange.cache_key,
            "variable-name": TOKEN_VARIABLE,
            "caching-type": "internal",
        },
    )
    miss = ET.SubElement(
        ET.SubElement(inbound, "choose"),
        "when",
        {"condition": f"@(String.IsNullOrEmpty({PREVIOUS}))"},
    )
    ET.SubElement(
        miss,
        "authentication-managed-identity",
        {
            "resource": exchange.entra_audience,
            "output-token-variable-name": SUBJECT_VARIABLE,
            "ignore-error": "true",
        },
    )
    _stop_without(miss, SUBJECT, exchange, step=0)
    for number, step in enumerate(exchange.steps, start=1):
        _append_request(miss, step)
        if exchange.lifetime_field is not None and number == len(exchange.steps):
            # Before the token is read, because reading a reply's body can use it up.
            _append_lifetime(miss, exchange.lifetime_field, exchange.lifetime_seconds)
        _append_token(miss, step)
        _stop_without(miss, PREVIOUS, exchange, step=number)
    ET.SubElement(
        miss,
        "cache-store-value",
        {
            "key": exchange.cache_key,
            "value": f"@({PREVIOUS})",
            "duration": (
                str(exchange.lifetime_seconds - EXPIRY_MARGIN_SECONDS)
                if exchange.lifetime_field is None
                else f'@(context.Variables.GetValueOrDefault<int>("{_KEEP_VARIABLE}", '
                f"{SHORTEST_CACHE_SECONDS}))"
            ),
            "caching-type": "internal",
        },
    )
    header = ET.SubElement(
        inbound, "set-header", {"name": "Authorization", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = f'@("Bearer " + {PREVIOUS})'


def _append_request(parent: ET.Element, step: ExchangeStep) -> None:
    request = ET.SubElement(
        parent,
        "send-request",
        {
            "mode": "new",
            "response-variable-name": _REPLY_VARIABLE,
            "timeout": str(CALL_TIMEOUT_SECONDS),
            "ignore-error": "true",
        },
    )
    ET.SubElement(request, "set-url").text = step.url
    ET.SubElement(request, "set-method").text = "POST"
    headers = {"Content-Type": step.content_type}
    if step.sends_previous_token:
        headers["Authorization"] = f'@("Bearer " + {PREVIOUS})'
    for name, value in headers.items():
        header = ET.SubElement(request, "set-header", {"name": name, "exists-action": "override"})
        ET.SubElement(header, "value").text = value
    ET.SubElement(request, "set-body").text = step.body


def _append_lifetime(parent: ET.Element, field: str, longest: int) -> None:
    """Work out how long to keep the token, from how long its reply says it lasts.

    That's five minutes less than its life, or half its life when it lasts under ten minutes.
    """

    shortest, margin = SHORTEST_CACHE_SECONDS, EXPIRY_MARGIN_SECONDS
    ET.SubElement(
        parent,
        "set-variable",
        {
            "name": _KEEP_VARIABLE,
            "value": "@{"
            f" try {{ var lasts = context.Variables.GetValueOrDefault<IResponse>("
            f'"{_REPLY_VARIABLE}", null).Body.As<JObject>(preserveContent: true)["{field}"];'
            f" if (lasts == null || lasts.Type != JTokenType.Integer) {{ return {shortest}; }}"
            f" var seconds = (int)Math.Max(0L, Math.Min((long)lasts, {longest}L));"
            f" return Math.Max(seconds < {2 * margin} ? seconds / 2 : seconds - {margin},"
            f" {shortest}); }}"
            f" catch {{ return {shortest}; }} }}",
        },
    )


def _append_token(parent: ET.Element, step: ExchangeStep) -> None:
    ET.SubElement(
        parent,
        "set-variable",
        {
            "name": TOKEN_VARIABLE,
            "value": "@{"
            "var reply = context.Variables.GetValueOrDefault<IResponse>("
            f'"{_REPLY_VARIABLE}", null);'
            ' if (reply == null || reply.StatusCode != 200) { return ""; }'
            " try { return (string)reply.Body.As<JObject>()"
            f'["{step.token_field}"] ?? ""; }}'
            ' catch { return ""; } }',
        },
    )


def describe_exchange_trace(facet: PolicyFacet) -> None:
    facet.summary = "Records which sign-in step failed when the gateway can't sign in."
    facet.details = [
        "It holds a fixed step number, never a token or what the provider answered.",
    ]
    facet.attributes = {"trace": "sign-in"}


def _stop_without(parent: ET.Element, token: str, exchange: TokenExchange, *, step: int) -> None:
    """End the call when a step gave no token, recording which step it was for operators."""

    when = ET.SubElement(
        ET.SubElement(parent, "choose"),
        "when",
        {"condition": f"@(String.IsNullOrEmpty({token}))"},
    )
    trace = ET.SubElement(when, "trace", {"source": "mosaic", "severity": "error"})
    ET.SubElement(trace, "message").text = (
        f"{EXCHANGE_TRACE_PREFIX} p={exchange.provider} step={step}"
    )
    response = ET.SubElement(when, "return-response")
    ET.SubElement(response, "set-status", {"code": "502", "reason": "Bad Gateway"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = exchange.failure_body
