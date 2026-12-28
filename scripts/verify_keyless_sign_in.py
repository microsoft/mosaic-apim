"""Prove on a real API Management gateway that it signs in to Anthropic or OpenAI without a key.

The gateway trades its own Azure identity's token for a short-lived one of the provider's (ADR 0043,
ADR 0056). This writes temporary models with MOSAIC's own policy renderer and writer, calls them,
and removes everything it wrote. See "Models outside Azure" in docs/verification.md.

It needs an organization at the provider that lets this gateway in: with a sign-in rule at
Anthropic, or, with ``--provider openAi``, with a mapping at OpenAI. **It calls the provider, and
two short calls are billed.** Signing in isn't a call to a model, and every other call ends on the
gateway.

Up to three temporary models are written:

- one that calls the provider;
- one with the same sign-in in front of an API on this gateway, which answers with what arrived. A
  credential comes back only as its kind and its SHA-256, so none leaves the gateway;
- with ``--other-rule-id`` or ``--other-service-account-id``, one that this gateway isn't let in to.
  It's in front of that API too, so if the gateway is let in after all, nothing is billed.

Each has MOSAIC's own policy, with one header added to its answers that says how the gateway signed
in. The script refuses a gateway whose settings for all APIs log the ``Authorization`` header,
because they would write the provider's token to the log. It also refuses one whose own policy for
all APIs does anything in its backend section but forward the call once, without following a
redirect. MOSAIC's policy for Anthropic inherits that section, where a retry could send a billed
message again, and so could a redirect, with the gateway's token. Its policy for OpenAI has its own
forward, so there this is a precaution.

The last step waits until every token the provider gave has expired. That's two minutes with the
right rule at Anthropic, and up to an hour at OpenAI, which documents no way to ask for a shorter
one. The run holds the gateway all that time. It doesn't wait if the provider's first call failed or
came back without text, or if it can't tell when the last token expires.

Every name starts with ``mosaic-proof-signin-`` and the run's ID. The script refuses to start while
another run's items are there, or while another proof run holds the gateway (``proof_guard.py``).
Without ``--run`` it only reads, and ``--remove`` with a run's ID removes what that run left when it
was cut off. It takes no key and no token. The report holds results only: no token, digest, address,
or ID of an account, an identity or a resource.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from mosaic_api.budgets import NONE_BLOCKED
from mosaic_api.domain import (
    AnthropicSignIn,
    ApimResourceId,
    ApiShape,
    DeclaredDeploymentCreate,
    EntitlementSubject,
    GatewayTier,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelProvider,
    OpenAiSignIn,
    Publication,
    gateway_tier,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.anthropic_federation import (
    SIGN_IN_REFUSED_BODY as ANTHROPIC_REFUSED_BODY,
)
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import APIM_API_VERSION, ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.apim.model_apis import operations_for, standalone_backend_url
from mosaic_api.integrations.entra_audiences import require_federation_audience
from mosaic_api.integrations.openai_api import OpenAiEndpointUrl
from mosaic_api.integrations.openai_federation import LONGEST_TOKEN_SECONDS
from mosaic_api.integrations.openai_federation import (
    SIGN_IN_REFUSED_BODY as OPENAI_REFUSED_BODY,
)
from mosaic_api.integrations.token_exchange import (
    EXPIRY_MARGIN_SECONDS,
    KEEP_VARIABLE,
    NO_CACHE_MESSAGE,
    REPLY_VARIABLE,
    SHORTEST_CACHE_SECONDS,
    SUBJECT_VARIABLE,
    TOKEN_VARIABLE,
)
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from pydantic import ValidationError as SchemaError

try:
    from scripts.proof_guard import MARKER, GatewayBusy, RunGuard, new_run, run_id
    from scripts.verify_compatible_chat import (
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )
    from scripts.verify_pool_body import HeldCredential, compared
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from proof_guard import (  # type: ignore[no-redef]
        MARKER,
        GatewayBusy,
        RunGuard,
        new_run,
        run_id,
    )
    from verify_compatible_chat import (  # type: ignore[no-redef]
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )
    from verify_pool_body import HeldCredential, compared  # type: ignore[no-redef]

PREFIX = "mosaic-proof-signin"
WHAT = "verify_keyless_sign_in"
REAL, SEEN, OUTSIDE = "real", "seen", "outside"
WITNESS = "x-mosaic-proof-witness"
SETTLE_SECONDS = 180
REMOVAL_ATTEMPTS = 4
# API Management stores a token in its cache a moment after the call that got it has gone on.
REUSE_CALLS, REUSE_PAUSE_SECONDS = 10, 2
# The most each call may get. A model that reasons first can use that up before it answers.
OUTPUT_TOKENS = 16
# What a streamed message of Anthropic's has at least, in the order it comes. ``text`` is a piece of
# the answer, and the others are the names of events.
STREAM_EVENTS = ("message_start", "text", "message_stop")
SIGNS_IN, ONLY_TOKEN, AGAIN, NOT_COVERED = CHECKS = (
    "signsIn",
    "onlyAnthropicsToken",
    "signsInAgain",
    "ruleNotCovered",
)
LOST = (
    "This run can't show that it held the gateway all along, so another run may have used it at "
    "the same time."
)
# Where a caller may put the gateway's own key. It mustn't arrive either.
KEY_HEADER, KEY_PARAMETER = "Ocp-Apim-Subscription-Key", "subscription-key"
OPENAI_ORIGIN = "https://api.openai.com"
ProviderSignIn = AnthropicSignIn | OpenAiSignIn


@dataclass(frozen=True)
class Names:
    """What one run calls everything it writes. No other run uses the same names."""

    run: str

    @property
    def base(self) -> str:
        return f"{PREFIX}-{self.run}"

    @property
    def echo(self) -> str:
        return f"{self.base}-echo"

    def model(self, kind: str) -> str:
        """A temporary model's API, backend and policy fragment."""

        return f"{self.base}-{kind}"

    def caller(self, kind: str) -> str:
        return f"{self.base}-{kind}-caller"

    def owns(self, name: str) -> bool:
        return name.startswith(f"{self.base}-")


@dataclass(frozen=True)
class Settings:
    """Where to sign in, with what, and the model to call there."""

    provider: Provider
    backend: str
    model: str
    covered: ProviderSignIn
    other: ProviderSignIn | None = None
    # The region of its address, where the provider has any. The report holds no address.
    region: str | None = None

    @property
    def kinds(self) -> tuple[str, ...]:
        return (REAL, SEEN) if self.other is None else (REAL, SEEN, OUTSIDE)

    def sign_in(self, kind: str) -> ProviderSignIn:
        if kind != OUTSIDE:
            return self.covered
        assert self.other is not None
        return self.other


def published(names: Names, settings: Settings, kind: str) -> Publication:
    name, sign_in = names.model(kind), settings.sign_in(kind)
    return Publication(
        id="proof",
        tenant_id="proof",
        gateway_id="proof",
        model_endpoint_id="proof",
        deployment_name=settings.model,
        provider=settings.provider.provider,
        api_shape=settings.provider.shape,
        shape_version="1.0",
        display_name=name,
        api_name=name,
        api_path=name,
        backend_name=name,
        backend_key_name=None,
        fragment_name=name,
        product_name=name,
        subscription_name=name,
        anthropic_sign_in=sign_in if isinstance(sign_in, AnthropicSignIn) else None,
        open_ai_sign_in=sign_in if isinstance(sign_in, OpenAiSignIn) else None,
    )


def policies(names: Names, settings: Settings, kind: str) -> tuple[str, str]:
    """MOSAIC's own policy for one caller, with an empty budget list in place of each shared one.

    API Management puts a named value's text in a policy before it compiles it, so this is what a
    gateway with nobody blocked runs. Its answers also say how the gateway signed in.
    """

    grant = ModelAccessGrant(
        entitlement_id="proof",
        subject=EntitlementSubject(kind="user", id="proof"),
        object_id="00000001-0000-0000-0000-000000000000",
        display_name="proof",
        enabled=True,
        intent_digest="proof",
        subscription_name=names.caller(kind),
        cost_center_id="proof",
        cost_center_code="PROOF",
    )
    policy = render_governed_policy(
        published(names, settings, kind),
        ModelAccessSnapshot(
            version=1,
            settings=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
            grants=[grant],
        ),
    )
    fragment = policy.fragment_xml
    for name in GATE_NAMED_VALUES:
        fragment = fragment.replace("{{" + name + "}}", NONE_BLOCKED)
    return fragment, with_witness(policy.api_policy_xml, settings.provider.witness)


_HASH = (
    "System.Security.Cryptography.SHA256.Create().ComputeHash(System.Text.Encoding.UTF8.GetBytes"
)
# Runs after the answer has come back, so it can't change what was sent. A call that reused the
# gateway's stored token never asked Entra for one, so it says only which token it used.
WITNESS_EXPRESSION = (
    "@{"
    f' var used = context.Variables.GetValueOrDefault<string>("{TOKEN_VARIABLE}", "");'
    f' var token = context.Variables.GetValueOrDefault<string>("{SUBJECT_VARIABLE}", "");'
    ' var said = new JObject(new JProperty("signedIn", !String.IsNullOrEmpty(token)),'
    f' new JProperty("credential", Convert.ToBase64String({_HASH}("Bearer " + used)))));'
    " if (!String.IsNullOrEmpty(token)) {"
    " var parts = token.Split('.');"
    " var body = parts.Length == 3 ? parts[1].Replace('-', '+').Replace('_', '/') : \"\";"
    " body = body.PadRight(body.Length + (4 - body.Length % 4) % 4, '=');"
    ' var holder = "";'
    " try { holder = (string)JObject.Parse(System.Text.Encoding.UTF8.GetString("
    'Convert.FromBase64String(body)))["oid"] ?? ""; } catch { }'
    ' said["holder"] = holder;'
    f' said["subject"] = Convert.ToBase64String({_HASH}(token)));'
    f' said["keep"] = context.Variables.GetValueOrDefault<int>("{KEEP_VARIABLE}", 0); }}'
    " return said.ToString(Newtonsoft.Json.Formatting.None); }"
)
# The same, with how long the Entra token was made to last. Azure's last a day for an identity, and
# OpenAI's pages don't say whether it takes one like that.
OPENAI_WITNESS_EXPRESSION = WITNESS_EXPRESSION.replace(
    ' said["holder"] = holder;',
    ' said["holder"] = holder;'
    " try { var claims = JObject.Parse(System.Text.Encoding.UTF8.GetString("
    "Convert.FromBase64String(body)));"
    ' said["entraLasts"] = (long)claims["exp"] - (long)claims["iat"]; } catch { }',
)
# Which step of the sign-in ended the call, and the status the provider answered it with. It's 0
# when there was no answer.
REFUSED_EXPRESSION = (
    "@{"
    f' var reply = context.Variables.GetValueOrDefault<IResponse>("{REPLY_VARIABLE}", null);'
    ' return new JObject(new JProperty("step", STEP),'
    ' new JProperty("status", reply == null ? 0 : reply.StatusCode))'
    ".ToString(Newtonsoft.Json.Formatting.None); }"
)


def with_witness(api_policy: str, witness: str) -> str:
    """The same policy, with a header on each answer that says how the sign-in went.

    It holds the identity's object ID and the SHA-256 of its Entra token and of the credential that
    was sent, or the step that failed. For OpenAI it also has how long the Entra token was made to
    last. It goes only to this script. What is sent doesn't change.
    """

    policy = ET.fromstring(api_policy)
    inbound, outbound = policy.find("inbound"), policy.find("outbound")
    assert inbound is not None and outbound is not None
    _add_witness(outbound, len(outbound), witness)
    for ended in inbound.iter("when"):
        answer = ended.find("return-response")
        if answer is None:
            continue
        step = (ended.findtext("trace/message") or "").rpartition("step=")[2]
        assert step.isdecimal(), "Each failed sign-in step records its number."
        _add_witness(answer, 1, REFUSED_EXPRESSION.replace("STEP", step))
    return ET.tostring(policy, encoding="unicode")


def _add_witness(parent: ET.Element, position: int, expression: str) -> None:
    header = ET.Element("set-header", {"name": WITNESS, "exists-action": "override"})
    ET.SubElement(header, "value").text = expression
    parent.insert(position, header)


ARRIVED_EXPRESSION = (
    "@{"
    ' var sent = context.Request.Headers.GetValueOrDefault("Authorization", "");'
    ' var kind = sent == "" ? "none" : sent.StartsWith("Bearer sk-ant-oat") ? "anthropic"'
    ' : sent.StartsWith("Bearer eyJ") ? "entra" : "other";'
    ' return new JObject(new JProperty("kind", kind),'
    f' new JProperty("credential", Convert.ToBase64String({_HASH}(sent)))),'
    ' new JProperty("headers", new JArray(context.Request.Headers.Keys.ToArray())),'
    ' new JProperty("query", new JArray(context.Request.Url.Query.Keys.ToArray()))'
    ").ToString(Newtonsoft.Json.Formatting.None); }"
)
# OpenAI documents nothing that its tokens start with, so one can look like Entra's. This gives the
# SHA-256 of the token alone as well, which can be compared with the Entra token's.
OPENAI_ARRIVED_EXPRESSION = (
    "@{"
    ' var sent = context.Request.Headers.GetValueOrDefault("Authorization", "");'
    ' var bearer = sent.StartsWith("Bearer ");'
    ' return new JObject(new JProperty("kind", sent == "" ? "none" : bearer ? "bearer" : "other"),'
    f' new JProperty("credential", Convert.ToBase64String({_HASH}(sent)))),'
    f' new JProperty("token", Convert.ToBase64String({_HASH}(bearer ? sent.Substring(7) : "")))),'
    ' new JProperty("headers", new JArray(context.Request.Headers.Keys.ToArray())),'
    ' new JProperty("query", new JArray(context.Request.Url.Query.Keys.ToArray()))'
    ").ToString(Newtonsoft.Json.Formatting.None); }"
)


def echo_policy(arrived: str) -> str:
    """Answers with what arrived: names of headers and parameters, and the credential's SHA-256."""

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    response = ET.SubElement(inbound, "return-response")
    ET.SubElement(response, "set-status", {"code": "200", "reason": "OK"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = arrived
    for section in ("backend", "outbound", "on-error"):
        ET.SubElement(ET.SubElement(policies, section), "base")
    return ET.tostring(policies, encoding="unicode")


@dataclass(frozen=True)
class Provider:
    """What differs between the providers. The checks, and how they're made, are the same."""

    provider: ModelProvider
    name: str
    # What one billed call is called, what answers it, and what lets the gateway in.
    sent: str
    answer: str
    record: str
    checks: tuple[str, str, str, str]
    shape: ApiShape
    path: str
    limit_field: str
    witness: str
    arrived: str
    # The kind of credential that has to arrive, and whether that alone tells it from Entra's.
    credential: str
    is_told_by_kind: bool
    # Sent by the caller, and none may arrive.
    caller_headers: Mapping[str, str]
    caller_query: Mapping[str, str]
    # What the caller gets when the gateway can't sign in, and headers that would show who refused.
    refused_body: str
    header_prefix: str
    header_names: frozenset[str]
    # The answers that refuse a sign-in, and that in words.
    refusals: frozenset[int]
    refusal: str
    # The longest this waits for a token to expire, and how to get one that expires sooner.
    longest_wait: int
    shorter_token: str
    # What to look at when the gateway isn't let in, and what's known about a refusal's reason.
    compare: str
    why_refused: str
    # What one line of a stream says, whether it's a whole answer, and whether a body is one.
    event: Callable[[str], str | None]
    is_whole: Callable[[tuple[str, ...]], bool]
    is_answer: Callable[[dict[str, Any]], bool]
    # What came instead, for an answer without text. Empty if it has some.
    without_text: Callable[[dict[str, Any]], str]
    # The options that say what to sign in with. The first ones are needed.
    needs: tuple[str, ...]
    takes: tuple[str, ...]
    is_model: Callable[[str], bool]


def _part(said: Any, name: str) -> dict[str, Any]:
    """An object inside another one. Empty if it isn't there, or isn't an object."""

    found = said.get(name) if isinstance(said, dict) else None
    return found if isinstance(found, dict) else {}


def _list(said: dict[str, Any], name: str) -> list[dict[str, Any]]:
    found = said.get(name)
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _instead_of_text(field: str, reason: Any, reasoned: Any, spent: Any) -> str:
    """How an answer without text ended. Only a plain word of the provider's is repeated."""

    if not (isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,40}", reason)):
        reason = "missing or unknown"
    tokens = "it doesn't say how many of its tokens went to reasoning"
    if isinstance(reasoned, int) and isinstance(spent, int):
        tokens = f"{reasoned} of its {spent} output tokens went to reasoning"
    return f"Its {field} is {reason}, and {tokens}."


def _message_event(line: str) -> str | None:
    """The name of an event of a streamed message, or that it holds text."""

    if line.startswith("event:"):
        return line.removeprefix("event:").strip()
    if not line.startswith("data:"):
        return None
    try:
        delta = _part(json.loads(line.removeprefix("data:")), "delta")
    except ValueError:
        return None
    return "text" if delta.get("type") == "text_delta" and _is_text(delta.get("text")) else None


def _is_whole_message(events: tuple[str, ...]) -> bool:
    ends = STREAM_EVENTS[::2]
    return (
        tuple(name for name in events if name in ends) == ends and STREAM_EVENTS[1] in events[1:-1]
    )


def _is_message(said: dict[str, Any]) -> bool:
    return said.get("type") == "message" and bool((said.get("usage") or {}).get("output_tokens"))


def _message_without_text(said: dict[str, Any]) -> str:
    """Claude models since Opus 5 and Sonnet 5 think by default, so this happens there too."""

    if any(
        item.get("type") == "text" and _is_text(item.get("text")) for item in _list(said, "content")
    ):
        return ""
    usage = _part(said, "usage")
    return _instead_of_text(
        "stop reason",
        said.get("stop_reason"),
        _part(usage, "output_tokens_details").get("thinking_tokens"),
        usage.get("output_tokens"),
    )


def _chat_event(line: str) -> str | None:
    """What one line of a streamed chat completion holds. OpenAI doesn't name them.

    Only words of the answer count as ``text``. The first chunk just says who speaks, and one near
    the end just says why the answer ended.
    """

    if not line.startswith("data:"):
        return None
    data = line.removeprefix("data:").strip()
    if data == "[DONE]":
        return "done"
    try:
        said = json.loads(data)
    except ValueError:
        said = None
    if not isinstance(said, dict) or said.get("error") is not None:
        return "error"
    if (said.get("usage") or {}).get("completion_tokens"):
        return "usage"
    has_text = any(
        _is_text(_part(choice, "delta").get("content")) for choice in _list(said, "choices")
    )
    return "text" if has_text else "other"


def _is_whole_chat(events: tuple[str, ...]) -> bool:
    return events[-1:] == ("done",) and {"text", "usage"} <= {*events} and "error" not in events


def _is_chat(said: dict[str, Any]) -> bool:
    return said.get("object") == "chat.completion" and bool(
        (said.get("usage") or {}).get("completion_tokens")
    )


def _chat_without_text(said: dict[str, Any]) -> str:
    choices, usage = _list(said, "choices"), _part(said, "usage")
    if any(_is_text(_part(choice, "message").get("content")) for choice in choices):
        return ""
    return _instead_of_text(
        "finish reason",
        choices[0].get("finish_reason") if choices else None,
        _part(usage, "completion_tokens_details").get("reasoning_tokens"),
        usage.get("completion_tokens"),
    )


def _is_openai_model(text: str) -> bool:
    """What MOSAIC takes as an OpenAI model ID, which could also be one of Anthropic's."""

    try:
        DeclaredDeploymentCreate(
            deployment_name=text, model_name=text, api_shape=ApiShape.OPENAI_CHAT
        )
    except SchemaError:
        return False
    return not text.casefold().startswith("claude-")


ANTHROPIC = Provider(
    provider=ModelProvider.ANTHROPIC,
    name="Anthropic",
    sent="message",
    answer="message",
    record="rule",
    checks=CHECKS,
    shape=ApiShape.ANTHROPIC_MESSAGES,
    path="/anthropic/v1/messages",
    limit_field="max_tokens",
    witness=WITNESS_EXPRESSION,
    arrived=ARRIVED_EXPRESSION,
    credential="anthropic",
    is_told_by_kind=True,
    caller_headers={
        "x-api-key": "caller-key",
        "api-key": "caller-azure-key",
        "anthropic-workspace-id": "caller-workspace",
    },
    caller_query={"api-key": "caller-azure-key"},
    refused_body=ANTHROPIC_REFUSED_BODY,
    header_prefix="anthropic-",
    header_names=frozenset({"request-id", "cf-ray"}),
    refusals=frozenset({401}),
    refusal="the 401 it gives a token its rule doesn't match",
    longest_wait=600,
    shorter_token=" Use a rule whose tokens last two minutes.",
    compare="",
    why_refused=" The sign-in history in the Claude Console says why it was refused.",
    event=_message_event,
    is_whole=_is_whole_message,
    is_answer=_is_message,
    without_text=_message_without_text,
    needs=("organization_id", "rule_id"),
    takes=("other_rule_id", "workspace_id"),
    is_model=lambda text: re.fullmatch(r"claude-[a-z0-9-]{1,80}", text) is not None,
)
OPENAI = Provider(
    provider=ModelProvider.OPENAI,
    name="OpenAI",
    sent="chat call",
    answer="chat completion",
    record="mapping",
    # The last one's name says only what a run shows: not why OpenAI refused the second account.
    checks=(SIGNS_IN, "onlyOpenAisToken", AGAIN, "secondAccountRefused"),
    shape=ApiShape.OPENAI_CHAT,
    path="/v1/chat/completions",
    limit_field="max_completion_tokens",
    witness=OPENAI_WITNESS_EXPRESSION,
    arrived=OPENAI_ARRIVED_EXPRESSION,
    credential="bearer",
    is_told_by_kind=False,
    # Not the caller's own Authorization. With tokens turned off, MOSAIC refuses a call that has it.
    caller_headers={
        "x-api-key": "caller-key",
        "api-key": "caller-azure-key",
        "x-goog-api-key": "caller-google-key",
        "OpenAI-Organization": "caller-organization",
        "OpenAI-Project": "caller-project",
        "Cookie": "session=caller",
        "Proxy-Authorization": "Basic caller",
    },
    # None may arrive, whatever it's called.
    caller_query={"api-key": "caller-azure-key", "beta": "true"},
    refused_body=OPENAI_REFUSED_BODY,
    header_prefix="openai-",
    header_names=frozenset({"x-request-id", "cf-ray"}),
    # OpenAI doesn't document the status. These two say to try again, so they refuse nobody.
    refusals=frozenset(range(400, 500)) - {408, 429},
    refusal="a refusal",
    longest_wait=LONGEST_TOKEN_SECONDS,
    shorter_token="",
    compare=(
        " Compare the issuer, the audience, the object ID and the service account with the mapping "
        "at OpenAI. The audience there is the app registration's client ID, without api://."
    ),
    why_refused=(
        " OpenAI's answer doesn't show why. It would refuse an account that doesn't exist too, so "
        "this doesn't prove that a missing mapping was the reason."
    ),
    event=_chat_event,
    is_whole=_is_whole_chat,
    is_answer=_is_chat,
    without_text=_chat_without_text,
    needs=("identity_provider_id", "service_account_id"),
    takes=("other_service_account_id", "endpoint"),
    is_model=_is_openai_model,
)
PROVIDERS = {str(item.provider): item for item in (ANTHROPIC, OPENAI)}


class Fixture:
    """The temporary models and the API that shows what arrived, and their removal."""

    def __init__(
        self,
        arm: ArmClient,
        resource: ApimResourceId,
        names: Names,
        provider: Provider = ANTHROPIC,
    ) -> None:
        self.arm, self.resource, self.names, self.provider = arm, resource, names, provider
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        # What else was on the gateway, whether it stayed the same, and that in words.
        self.before: dict[str, str] = {}
        self.unchanged, self.others = False, "not compared"

    async def inventory(self) -> dict[str, str]:
        """The gateway's top-level items, each with a digest of how Azure lists it."""

        return {
            f"{kind} {item.get('name')}": hashlib.sha256(
                json.dumps(item, sort_keys=True).encode()
            ).hexdigest()
            for kind, segment in (
                ("API", "apis"),
                ("backend", "backends"),
                ("policy fragment", "policyFragments"),
                ("named value", "namedValues"),
                ("subscription", "subscriptions"),
                ("product", "products"),
            )
            for item in await self.arm.list(
                f"{self.resource.canonical}/{segment}",
                params={"api-version": APIM_API_VERSION},
                require_complete=True,
            )
            if (segment, item.get("name")) != ("namedValues", MARKER)
        }

    async def existing(self) -> list[str]:
        """Everything this run wrote that is still on the gateway."""

        client, names = self.client, self.names
        found = {item for item in await self.inventory() if names.owns(item.split(" ")[-1])}
        # Asked for by name as well, in case a list hasn't caught up with a change.
        reads: list[tuple[str, str, Callable[[str], Awaitable[Any]]]] = [
            ("API", names.echo, client.get_api)
        ]
        for kind in (REAL, SEEN, OUTSIDE):
            reads += [
                ("API", names.model(kind), client.get_api),
                ("backend", names.model(kind), client.get_backend),
                ("policy fragment", names.model(kind), client.get_policy_fragment_resource),
                ("subscription", names.caller(kind), client.get_subscription),
            ]
        for what, name, read in reads:
            if await read(name) is not None:
                found.add(f"{what} {name}")
        return sorted(found)

    async def require_untouched_gateway(self) -> None:
        """Stop if a run that was cut off left its items here."""

        found = sorted(
            item for item in await self.inventory() if item.split(" ")[-1].startswith(PREFIX)
        )
        require(
            not found,
            f"Another run's items are on this gateway: {', '.join(found)}. Nothing was changed. "
            "If that run is over, remove them with --remove and the eight characters after "
            f"{PREFIX}-.",
        )

    async def require_private_logs(self) -> None:
        """Stop if the gateway's settings for all APIs would log the provider's token.

        An API without settings of its own uses those. They name each header they log.
        """

        settings = await self.arm.list(
            f"{self.resource.canonical}/diagnostics",
            params={"api-version": APIM_API_VERSION},
            require_complete=True,
        )
        logging = sorted(str(item.get("name")) for item in settings if _logs_credentials(item))
        require(
            not logging,
            f"This gateway's settings for all APIs ({', '.join(logging)}) log the Authorization "
            f"header, so {self.provider.name}'s token would be written to the log. Use another "
            "gateway, or take that header out of those settings first. Nothing was changed.",
        )

    async def require_one_send(self) -> None:
        """Stop if the gateway's policy for all APIs could send a call to a backend twice.

        MOSAIC's policy for Anthropic inherits that policy's backend section. Only one that forwards
        the call, and does nothing else, is sure to send it once. A gateway with no such policy does
        just that. A forward that follows redirects isn't sure to either: a 307 or a 308 has it send
        the call again, with the gateway's token. MOSAIC's policy for OpenAI has a forward of its
        own, so there this is a precaution.
        """

        found = await self.arm.get(
            f"{self.resource.canonical}/policies/policy",
            # Escaped, so that an expression in it can't break the XML.
            params={"api-version": APIM_API_VERSION, "format": "xml"},
            allow_not_found=True,
        )
        if found is None:
            return
        try:
            backend = ET.fromstring((found.get("properties") or {})["value"]).find("backend")
        except (ET.ParseError, KeyError, TypeError):
            raise ProofFailed(
                "This gateway's policy for all APIs couldn't be read, so it isn't sure that a "
                f"billed {self.provider.sent} is sent only once. Nothing was changed."
            ) from None
        steps = [step.tag for step in backend] if backend is not None else []
        require(
            steps == ["forward-request"],
            "This gateway's policy for all APIs does something else in its backend section than "
            f"forward a call once (it has: {', '.join(map(str, steps)) or 'nothing'}). A billed "
            f"{self.provider.sent} could be sent twice, or not at all. Use another gateway. "
            "Nothing was changed.",
        )
        assert backend is not None
        # Left out, it doesn't. An expression gives its answer only when a call comes.
        require(
            backend[0].get("follow-redirects", "false") == "false",
            "This gateway's policy for all APIs follows redirects, or may do so. One could send a "
            f"billed {self.provider.sent} again, and {self.provider.name}'s token with it. Use "
            "another gateway. Nothing was changed.",
        )

    async def begin(self) -> None:
        """Look at the gateway once this run holds it, so no other run can change what it sees."""

        await self.require_untouched_gateway()
        await self.require_private_logs()
        await self.require_one_send()
        self.before = await self.inventory()

    async def end(self) -> list[str]:
        """Remove this run's items and compare the rest, while it still holds the gateway."""

        left = await self.remove()
        try:
            self.unchanged, self.others = compared(self.before, await self.inventory())
        except DomainError as error:
            self.others = f"items that couldn't be compared: {type(error).__name__}"
        print(f"The gateway's other items, as Azure lists them: {self.others}.", flush=True)
        return left

    async def create_echo(self) -> None:
        """The API that shows what arrived. It needs no key: it only describes a call it gets."""

        writer, name = self.writer, self.names.echo
        await writer.put_api(
            name,
            display_name=name,
            path=name,
            subscription_required=False,
            description="Temporary. Says what arrived. Removed when the proof ends.",
        )
        policy = echo_policy(self.provider.arrived)
        await self.save_policy(lambda: writer.put_api_policy(name, policy))
        await writer.put_api_operation(
            name,
            "echo",
            display_name="Echo",
            method="POST",
            url_template="/*",
            description="Temporary",
        )

    async def create_model(self, origin: str, settings: Settings, kind: str) -> str:
        """Publish one temporary model, as MOSAIC does."""

        writer, name = self.writer, self.names.model(kind)
        publication = published(self.names, settings, kind)
        fragment, api_policy = policies(self.names, settings, kind)
        # Only one can reach the provider, so nothing but its two calls can be billed.
        url = settings.backend if kind == REAL else f"{origin}/{self.names.echo}/v1"
        await writer.put_verified_backend(name, url=url, title="MOSAIC sign-in proof")
        await writer.put_api(
            name,
            display_name=name,
            path=name,
            subscription_required=True,
            description="Temporary. Removed when the proof ends.",
            use_default_subscription_key_names=True,
        )

        async def save() -> None:
            await writer.put_policy_fragment(name, fragment, description="Temporary proof")
            await writer.put_api_policy(name, api_policy)

        await self.save_policy(save)
        for operation in operations_for(publication):
            await writer.put_api_operation(
                name,
                operation.name,
                display_name=operation.display_name,
                method=operation.method,
                url_template=operation.url_template,
                description=operation.description,
            )
        caller = self.names.caller(kind)
        await writer.put_api_subscription(
            caller, display_name=caller, api_name=name, state="active"
        )
        return "API Management saved the fragment and the API policy."

    @staticmethod
    async def save_policy(save: Callable[[], Awaitable[Any]]) -> None:
        """One that API Management won't save is a failed check, not a lost connection."""

        try:
            await save()
        except DomainError as error:
            details = error.details or {}
            if details.get("statusCode") == 400 or details.get("code") == "ValidationError":
                # Its reason can name the resource, so it's for the person here, not the report.
                print(f"API Management's reason: {error.message}", file=sys.stderr)
                raise ProofFailed("API Management refused to save the policy.") from None
            raise

    async def remove(self) -> list[str]:
        """Delete callers' way in first, then what it used. Returns whatever is still there."""

        writer, names = self.writer, self.names
        deletes: list[tuple[Callable[[str], Any], str]] = []
        for kind in (REAL, SEEN, OUTSIDE):
            deletes += [
                (writer.delete_subscription, names.caller(kind)),
                (writer.delete_api_policy, names.model(kind)),
                (writer.delete_api, names.model(kind)),
                (writer.delete_policy_fragment, names.model(kind)),
                (writer.delete_backend, names.model(kind)),
            ]
        deletes += [(writer.delete_api_policy, names.echo), (writer.delete_api, names.echo)]
        left: list[str] = []
        problems: list[str] = []
        for attempt in range(REMOVAL_ATTEMPTS):
            if attempt:
                await asyncio.sleep(15)
            problems = []
            for delete, name in deletes:
                try:
                    await delete(name)
                except DomainError as error:
                    problems.append(f"Removal problem with {name}: {error.message}")
            try:
                left = await self.existing()
            except DomainError as error:
                left = [f"whatever Azure couldn't list ({error.message})"]
            if not left:
                return []
        print("\n".join(problems), file=sys.stderr)
        return left


def _logs_credentials(setting: dict[str, Any]) -> bool:
    """Whether a log setting names the header that carries a token, on either side."""

    properties = setting.get("properties") or {}
    return any(
        str(name).strip().casefold() == "authorization"
        for side in ("frontend", "backend")
        for way in ("request", "response")
        for name in ((properties.get(side) or {}).get(way) or {}).get("headers") or []
    )


@dataclass(frozen=True)
class Identity:
    """The gateway's identities, as far as this proof needs them."""

    system: str
    has_user_assigned: bool

    @classmethod
    def of(cls, service: dict[str, Any]) -> Identity:
        found = service.get("identity") or {}
        return cls(str(found.get("principalId") or ""), bool(found.get("userAssignedIdentities")))


@dataclass(frozen=True)
class SignIn:
    """How the gateway signed in for one call, as its policy said."""

    credential: str
    signed_in: bool
    holder: str = ""
    subject: str = ""
    keep: int = 0
    # How long the Entra token was made to last, where that's asked. 0 if it doesn't say.
    entra_lasts: int = 0

    @property
    def lasts(self) -> int | None:
        """At most how long the provider's token lasts, from how long the gateway keeps it.

        The gateway keeps one for five minutes less than its life, or for half its life when that is
        under ten minutes. The shortest it keeps one says nothing: it does that too when the
        provider doesn't say how long a token lasts.
        """

        margin = EXPIRY_MARGIN_SECONDS
        if self.keep <= SHORTEST_CACHE_SECONDS:
            return None
        return self.keep * 2 + 1 if self.keep < margin else self.keep + margin


@dataclass(frozen=True)
class Arrival:
    """What reached the API behind a temporary model, and how the gateway had signed in."""

    kind: str
    headers: frozenset[str]
    query: frozenset[str]
    sign_in: SignIn


@dataclass(frozen=True)
class Reply:
    """A temporary model's answer. A stream's events are kept in the order they came."""

    status: int
    headers: httpx.Headers
    text: str = ""
    events: tuple[str, ...] = ()

    def witness(self) -> dict[str, Any]:
        """What the policy said about the sign-in. Empty if the call never got that far."""

        try:
            said = json.loads(self.headers.get(WITNESS, "{}"))
        except ValueError:
            said = None
        if not isinstance(said, dict):
            raise ProofFailed("The gateway's answer doesn't say how it signed in.")
        return said

    def sign_in(self) -> SignIn:
        said = self.witness()
        try:
            return SignIn(
                credential=said["credential"],
                signed_in=said["signedIn"],
                holder=said.get("holder", ""),
                subject=said.get("subject", ""),
                keep=said.get("keep", 0),
                entra_lasts=said.get("entraLasts", 0),
            )
        except KeyError:
            raise ProofFailed("The gateway's answer doesn't say how it signed in.") from None


class Proof:
    def __init__(
        self,
        http: httpx.AsyncClient,
        origin: str,
        names: Names,
        settings: Settings,
        identity: Identity,
        keys: dict[str, str],
    ) -> None:
        self.http, self.origin, self.names, self.settings = http, origin, names, settings
        self.provider, self.identity, self.keys = settings.provider, identity, keys
        # The models the gateway has begun to serve.
        self.served: set[str] = set()
        # The first sign-in, which the later steps need, and every credential since.
        self.first: SignIn | None = None
        self.used: set[str] = set()
        # The SHA-256 of each Entra token that the gateway traded for one of the provider's.
        self.subjects: set[str] = set()
        # When each of the provider's tokens has expired, on this computer's clock, and how long it
        # lasts. If one of them isn't known, why not.
        self.expiries: list[tuple[float, int]] = []
        self.unknown_expiry = ""
        # Whether the provider answered the first billed call.
        self.answered = False

    async def _send(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> Reply:
        async with self.http.stream("POST", url, json=body, headers=headers) as reply:
            kind = reply.headers.get("content-type", "")
            if reply.status_code != 200 or not kind.startswith("text/event-stream"):
                await reply.aread()
                return Reply(reply.status_code, reply.headers, reply.text)
            events = [self.provider.event(line) async for line in reply.aiter_lines()]
            return Reply(
                reply.status_code, reply.headers, events=tuple(name for name in events if name)
            )

    async def call(
        self,
        kind: str,
        query: str = "",
        headers: dict[str, str] | None = None,
        **body: Any,
    ) -> Reply:
        """Call a temporary model, waiting the first time until the gateway serves it.

        A new API answers 404 and a new key 401 until the whole gateway has them. Those answers come
        from the gateway itself and don't say how it signed in, so repeating them bills nothing.
        """

        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            try:
                reply = await self._send(
                    f"{self.origin}/{self.names.model(kind)}{self.provider.path}{query}",
                    {
                        "model": self.settings.model,
                        "messages": [{"role": "user", "content": "Reply with the word ready."}],
                        self.provider.limit_field: OUTPUT_TOKENS,
                        **body,
                    },
                    {**(headers or {}), KEY_HEADER: self.keys[kind]},
                )
            except httpx.HTTPError:
                self._lost_sight()
                raise
            waiting = (
                kind not in self.served
                and reply.status in (401, 404)
                and WITNESS not in reply.headers
            )
            if not waiting or time.monotonic() >= deadline:
                self.served.add(kind)
                self._note_sign_in(reply)
                return reply
            await asyncio.sleep(5)

    def _note_sign_in(self, reply: Reply) -> None:
        """Keep the Entra token a call traded, and when the token it got for it has expired.

        The provider gave that token before this answer came, so it can't expire later than this.
        """

        try:
            said = reply.witness()
            # No token came of these: the sign-in failed, or the gateway answered before it.
            if "step" in said or (not said and reply.status in (401, 404)):
                return
            sign_in = reply.sign_in()
        except ProofFailed:
            # The call may have got a token that nothing else tells of. The step that made it reads
            # the same answer next, and fails.
            self._lost_sight()
            return
        if not sign_in.signed_in:
            return
        if sign_in.subject:
            self.subjects.add(sign_in.subject)
        if sign_in.lasts is None:
            self.unknown_expiry = (
                f"The gateway kept a token of {self.provider.name}'s for the shortest time it "
                "can, which doesn't say when the token expires, so this didn't wait for it."
                f"{self.provider.shorter_token}"
            )
        else:
            self.expiries.append((time.monotonic() + sign_in.lasts, sign_in.lasts))

    def _lost_sight(self) -> None:
        self.unknown_expiry = (
            "The answer to one call was lost, or didn't say how the gateway signed in. That call "
            f"may have got a token that expires later than {self.provider.name}'s others, so this "
            "didn't wait for them."
        )

    async def echo_is_served(self) -> None:
        """Before any model calls it, or the first sign-in would be lost to its 404."""

        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            url = f"{self.origin}/{self.names.echo}/v1/messages"
            reply = await self._send(url, {}, {})
            if reply.status == 200:
                return
            require(
                time.monotonic() < deadline,
                f"The API that says what arrived still answers {reply.status}.",
            )
            await asyncio.sleep(5)

    def _why(self, reply: Reply) -> str:
        """Which step of the sign-in ended a call, and what to compare if the provider won't say."""

        provider = self.provider
        # Only a call that couldn't sign in gets this body.
        if not provider.compare or reply.text != provider.refused_body:
            return ""
        said = reply.witness()
        if said.get("step") != 1:
            return (
                " Entra gave the gateway no token. Check that the app registration in --audience "
                "is in the gateway's tenant and has a service principal."
            )
        answered = said.get("status") or "nothing"
        return f" {provider.name} answered the sign-in with {answered}.{provider.compare}"

    async def arrival(self, query: str = "", headers: dict[str, str] | None = None) -> Arrival:
        reply = await self.call(SEEN, query, headers)
        require(reply.status == 200, f"The call ended with {reply.status}.{self._why(reply)}")
        sign_in, seen = reply.sign_in(), _as_object(reply)
        try:
            arrived = Arrival(
                kind=seen["kind"],
                headers=frozenset(name.lower() for name in seen["headers"]),
                query=frozenset(name.lower() for name in seen["query"]),
                sign_in=sign_in,
            )
            credential = seen["credential"]
            token = "" if self.provider.is_told_by_kind else seen["token"]
        except (AttributeError, KeyError, TypeError):
            raise ProofFailed("The gateway's answer doesn't say what arrived.") from None
        require(
            arrived.kind == self.provider.credential,
            f"The model got a credential of kind {arrived.kind}.",
        )
        require(
            token not in self.subjects,
            f"The gateway's Entra token arrived, not one of {self.provider.name}'s.",
        )
        require(credential == sign_in.credential, "Another token arrived than the one it got.")
        return arrived

    # -- signs in -----------------------------------------------------------------------------

    async def the_system_identity_signs_in(self) -> str:
        """Has to be the first call that signs in this way, so the gateway asks Entra."""

        first = (await self.arrival()).sign_in
        if not first.signed_in:
            raise NotMeasured(
                f"The gateway already held a token for this {self.provider.record}, so this call "
                "didn't sign in. Run it again once that token has expired."
            )
        self.first = first
        self.used.add(first.credential)
        require(
            bool(first.holder) and first.holder.casefold() == self.identity.system.casefold(),
            "The gateway signed in with another identity than its system-assigned one.",
        )
        entra = (
            f" Its Entra token was made to last {first.entra_lasts // 60} minutes."
            if first.entra_lasts
            else ""
        )
        if not self.identity.has_user_assigned:
            raise NotMeasured(
                "It signed in with the system-assigned identity, the only one this gateway has. "
                f"That doesn't show which one a gateway with both would use.{entra}"
            )
        return (
            "It used the system-assigned identity, on a gateway that has a user-assigned one."
            f"{entra}"
        )

    async def the_provider_answers(self) -> str:
        """The first of the two billed calls. Without text in it, there's no reason for the second.

        That isn't the gateway's doing, so it's not a failure. But nothing was answered.
        """

        reply, sent = await self.call(REAL), self.provider.sent
        require(reply.status == 200, f"A {sent} got {reply.status}.")
        self.used.add(reply.sign_in().credential)
        said = _as_object(reply)
        require(self.provider.is_answer(said), f"The answer isn't a {self.provider.answer}.")
        instead = self.provider.without_text(said)
        if instead:
            raise NotMeasured(
                f"A {sent} got a 200 without any text, which isn't an answer. {instead} A model "
                f"that reasons first can use up its {OUTPUT_TOKENS} output tokens before it "
                "answers. Use one that doesn't."
            )
        self.answered = True
        return f"A {sent} got an answer."

    # -- what arrives -------------------------------------------------------------------------

    async def only_the_providers_token_arrives(self) -> str:
        """The key goes in both places a caller may put it. They have to match to be let in.

        A gateway can log an address, and this key with it. It opens only this temporary model, and
        is deleted with it.
        """

        name, headers = self.provider.name, dict(self.provider.caller_headers)
        parameters = {KEY_PARAMETER: self.keys[SEEN], **self.provider.caller_query}
        seen = await self.arrival(f"?{urlencode(parameters)}", headers)
        self.used.add(seen.sign_in.credential)
        leaked = sorted({item.lower() for item in (*headers, KEY_HEADER)} & seen.headers)
        require(not leaked, f"Caller headers were forwarded: {', '.join(leaked)}.")
        leaked = sorted(parameters.keys() & seen.query)
        require(not leaked, f"Parameters in the address were forwarded: {', '.join(leaked)}.")
        if not self.provider.is_told_by_kind and not self.subjects:
            raise NotMeasured(
                "None of the caller's keys arrived. But this run never saw the gateway's Entra "
                f"token, so it can't say that the token that did arrive was {name}'s."
            )
        return f"{name}'s token arrived, and none of the caller's keys did."

    async def the_token_is_reused(self) -> str:
        """Repeated for a while, because a token isn't in the cache at once."""

        if self.first is None:
            raise NotMeasured("The first sign-in wasn't measured, so there's nothing to compare.")
        for number in range(REUSE_CALLS):
            if number:
                await asyncio.sleep(REUSE_PAUSE_SECONDS)
            sign_in = (await self.arrival()).sign_in
            if not sign_in.signed_in:
                require(sign_in.credential in self.used, "It used a token this run never got.")
                return "A later call used a token that an earlier one had got."
            self.used.add(sign_in.credential)
        raise ProofFailed(f"{REUSE_CALLS} calls in a row each signed in.")

    # -- signs in again -----------------------------------------------------------------------

    async def signs_in_again(self) -> str:
        """The second of the two billed calls, once every earlier token has expired.

        It's streamed. For OpenAI it leaves out ``stream_options``, as most callers do, so it also
        shows what OpenAI makes of the field that the gateway then adds.
        """

        provider, name = self.provider, self.provider.name
        if self.first is None:
            raise NotMeasured("The first sign-in wasn't measured, so there's nothing to compare.")
        if not self.answered:
            raise NotMeasured(
                f"The first {provider.sent} didn't get an answer, so this didn't wait for the "
                "token to expire and send another."
            )
        if self.unknown_expiry:
            raise NotMeasured(self.unknown_expiry)
        # A later call may have signed in again, and got a token that lasts longer than the first.
        # While the gateway keeps that one, it has no reason to sign in.
        longest = max(lasts for _, lasts in self.expiries)
        if longest > provider.longest_wait:
            raise NotMeasured(
                f"{name}'s token lasts about {longest} seconds. Use a {provider.record} whose "
                f"tokens last {provider.longest_wait // 60} minutes or less."
            )
        last = max(expires for expires, _ in self.expiries)
        wait = max(math.ceil(last - time.monotonic()), 0)
        print(f"Waiting {wait} seconds, until {name}'s last token has expired.", flush=True)
        await asyncio.sleep(wait)
        traded = {*self.subjects}
        reply = await self.call(REAL, stream=True)
        require(
            reply.status == 200, f"After the token expired, a {provider.sent} got {reply.status}."
        )
        # This call's own sign-in, so what the provider accepted is the token compared here.
        again = reply.sign_in()
        require(again.signed_in, "The gateway still used the token it had stored.")
        require(again.credential not in self.used, "An expired token was sent again.")
        require(
            provider.is_whole(reply.events), f"The streamed answer isn't a whole {provider.answer}."
        )
        if again.subject not in traded:
            raise NotMeasured(
                "It signed in again, but Azure had given the gateway a new Entra token by then, so "
                "this doesn't show that one can be used twice."
            )
        return (
            f"The same Entra token got a second {name} token, and {name} streamed an answer to it."
        )

    # -- a gateway that isn't let in ----------------------------------------------------------

    async def an_uncovered_gateway_is_refused(self) -> str:
        reply, provider, name = await self.call(OUTSIDE), self.provider, self.provider.name
        require(reply.status == 502, f"The call got {reply.status}, not 502.")
        require(reply.text == provider.refused_body, "The 502 has another body than MOSAIC's.")
        told = sorted(
            header
            for header in map(str.lower, reply.headers)
            if header.startswith(provider.header_prefix) or header in provider.header_names
        )
        require(not told, f"Headers of {name}'s reached the caller: {', '.join(told)}.")
        said = reply.witness()
        if said.get("step") != 1:
            raise NotMeasured(f"The gateway got no token from Entra, so {name} was never asked.")
        status = said.get("status")
        if status not in provider.refusals:
            raise NotMeasured(
                f"{name} answered the sign-in with {status or 'nothing'}, not with "
                f"{provider.refusal}."
            )
        if self.first is None:
            raise NotMeasured(f"The {provider.record} that covers the gateway didn't work either.")
        return (
            f"{name} refused the sign-in, status {status}. The caller got MOSAIC's 502 and nothing "
            f"of {name}'s.{provider.why_refused}"
        )


def _as_object(reply: Reply) -> dict[str, Any]:
    try:
        said = json.loads(reply.text)
    except ValueError:
        said = None
    if not isinstance(said, dict):
        raise ProofFailed("The answer isn't a JSON object.")
    return said


async def remove_only(args: argparse.Namespace) -> int:
    """Delete what a run that was cut off left."""

    resource, names = ApimResourceId.parse(args.gateway), Names(args.remove)
    async with HeldCredential() as credential, ArmClient(credential) as arm:
        fixture = Fixture(arm, resource, names)
        guard = RunGuard(arm, resource, args.remove, WHAT)
        await guard.take_over()
        print(f"Removing everything named {names.base}, if there is any.")
        left = await guard.finish(fixture.remove, own_names=True)
    print(f"Still there: {', '.join(left)}" if left else "Nothing of it is left.")
    if guard.lost:
        print(LOST)
    return 1 if left or guard.lost else 0


async def measure(
    report: Report, proof: Proof, fixture: Fixture, publish: Callable[[str], Awaitable[str]]
) -> None:
    """Each step in turn. The first sign-in comes before anything else that signs in."""

    step, name = report.step, proof.provider.name
    signs_in, only_token, again, not_covered = proof.provider.checks
    await proof.echo_is_served()
    await step(signs_in, "Saved", lambda: publish(SEEN))
    require(report.result(signs_in) == "confirmed", "The policy isn't on the gateway.")
    await step(signs_in, "System-assigned identity", proof.the_system_identity_signs_in)
    await step(only_token, "Caller's keys stay behind", proof.only_the_providers_token_arrives)
    await step(only_token, "Token is reused", proof.the_token_is_reused)
    if await _worked(report, signs_in, f"Saved for {name}", lambda: publish(REAL)):
        await step(signs_in, f"{name} answers", proof.the_provider_answers)
        await step(again, "After the token expires", proof.signs_in_again)
    if proof.settings.other is not None and await _worked(
        report, not_covered, "Saved", lambda: publish(OUTSIDE)
    ):
        await step(not_covered, "Refused", proof.an_uncovered_gateway_is_refused)


async def _worked(
    report: Report, check: str, label: str, action: Callable[[], Awaitable[str]]
) -> bool:
    await report.step(check, label, action)
    return report.steps[-1]["result"] == "confirmed"


async def run(args: argparse.Namespace) -> int:
    if args.remove:
        return await remove_only(args)
    settings = settings_from(args)
    resource, names = ApimResourceId.parse(args.gateway), Names(new_run())
    report, started = Report(), datetime.now(UTC)
    left: list[str] = []
    async with (
        HeldCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=60) as http,
    ):
        fixture = Fixture(arm, resource, names, settings.provider)
        guard = RunGuard(arm, resource, names.run, WHAT)
        service = await fixture.client.get_service() or {}
        properties = service.get("properties") or {}
        origin = str(properties.get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        sku = (service.get("sku") or {}).get("name")
        require(gateway_tier(sku) != GatewayTier.CONSUMPTION, NO_CACHE_MESSAGE)
        identity = Identity.of(service)
        require(
            bool(identity.system), "The gateway has no system-assigned identity to sign in with."
        )
        await guard.require_free()
        await fixture.require_untouched_gateway()
        await fixture.require_private_logs()
        await fixture.require_one_send()
        if not args.run:
            both = "a user-assigned one too" if identity.has_user_assigned else "no other"
            print(
                f"Ready. Tier {sku}. The gateway has a system-assigned identity and {both}, and "
                "none of this script's items. Nothing was changed."
            )
            return 0
        print(f"This is run {names.run}. If it's cut off, use --remove {names.run}.", flush=True)
        await guard.start(fixture.begin)
        try:
            await fixture.create_echo()
            reader = ApimCredentialClient(arm, resource)
            proof = Proof(http, origin, names, settings, identity, {})

            async def publish(kind: str) -> str:
                said = await fixture.create_model(origin, settings, kind)
                read = await reader.read_key(names.caller(kind), names.model(kind), "primary")
                proof.keys[kind] = read.get_secret_value()
                return said

            await measure(report, proof, fixture, publish)
        except (ProofFailed, DomainError, httpx.HTTPError) as error:
            print(f"Stopped: {error}", file=sys.stderr)
        finally:
            left = await guard.finish(fixture.end, own_names=True)
            print(
                f"Still on the gateway: {', '.join(left)}"
                if left
                else "Everything it wrote is gone.",
                flush=True,
            )
        if guard.lost:
            print(LOST, file=sys.stderr)
    results = {check: report.result(check) for check in settings.provider.checks}
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "provider": str(settings.provider.provider),
                **({"region": settings.region} if settings.region else {}),
                "gatewaySku": sku,
                "checks": results,
                "steps": report.steps,
                "removed": not left,
                "heldTheGateway": not guard.lost,
                # Only what Azure lists: not what is inside an API or a product.
                "otherListedItemsUnchanged": fixture.unchanged,
            },
        )
    print(json.dumps(results))
    passed = set(results.values()) == {"confirmed"}
    return 0 if passed and fixture.unchanged and not left and not guard.lost else 1


def settings_from(args: argparse.Namespace) -> Settings:
    """What to sign in with, held to what MOSAIC itself accepts for an endpoint."""

    provider = PROVIDERS[args.provider]
    try:
        require_federation_audience(args.audience)
        if provider is OPENAI:
            address = args.endpoint or OpenAiEndpointUrl.parse(OPENAI_ORIGIN)
            return Settings(
                provider=provider,
                backend=standalone_backend_url(provider.shape, address.origin),
                model=args.model,
                covered=_openai_sign_in(args, args.service_account_id),
                other=(
                    _openai_sign_in(args, args.other_service_account_id)
                    if args.other_service_account_id
                    else None
                ),
                region=address.region.name if address.region else "Global",
            )
        return Settings(
            provider=provider,
            backend=standalone_backend_url(provider.shape, ANTHROPIC_ORIGIN),
            model=args.model,
            covered=_anthropic_sign_in(args, args.rule_id),
            other=_anthropic_sign_in(args, args.other_rule_id) if args.other_rule_id else None,
        )
    except SchemaError as error:
        wrong = ", ".join(sorted({str(item["loc"][0]) for item in error.errors()}))
        raise ProofFailed(f"These don't look right: {wrong}. Nothing was changed.") from None
    except DomainError as error:
        raise ProofFailed(f"{error.message} Nothing was changed.") from None


def _anthropic_sign_in(args: argparse.Namespace, rule: str) -> AnthropicSignIn:
    return AnthropicSignIn(
        organization_id=args.organization_id,
        rule_id=rule,
        workspace_id=args.workspace_id,
        entra_audience=args.audience,
    )


def _openai_sign_in(args: argparse.Namespace, account: str) -> OpenAiSignIn:
    return OpenAiSignIn(
        identity_provider_id=args.identity_provider_id,
        service_account_id=account,
        entra_audience=args.audience,
    )


def _openai_address(text: str) -> OpenAiEndpointUrl:
    try:
        return OpenAiEndpointUrl.parse(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument(
        "--provider",
        choices=list(PROVIDERS),
        default=str(ANTHROPIC.provider),
        help="Where the gateway signs in. Anthropic if you leave it out",
    )
    anthropic = parser.add_argument_group("for Anthropic")
    anthropic.add_argument("--organization-id", help="Your Anthropic organization's ID")
    anthropic.add_argument(
        "--rule-id", help="The rule (fdrl_...) that covers only the gateway's system identity"
    )
    anthropic.add_argument(
        "--other-rule-id",
        help="A rule that doesn't cover this gateway. Without it, that check counts as not run",
    )
    anthropic.add_argument(
        "--workspace-id", help="The workspace (wrkspc_...), if the rules cover more than one"
    )
    openai = parser.add_argument_group("for OpenAI")
    openai.add_argument("--identity-provider-id", help="The workload identity provider's ID")
    openai.add_argument(
        "--service-account-id",
        help="The service account in the mapping that covers only the gateway's system identity",
    )
    openai.add_argument(
        "--other-service-account-id",
        help="A second service account, which differs only by having no mapping for this gateway. "
        "The run can't tell why OpenAI refuses it. Without it, that check counts as not run",
    )
    openai.add_argument(
        "--endpoint",
        type=_openai_address,
        help=f"OpenAI's address to call: {OPENAI_ORIGIN} if you leave it out, or a region's own",
    )
    parser.add_argument(
        "--audience", help="The Entra application ID URI (api://...) the gateway asks a token for"
    )
    parser.add_argument("--model", help="The provider's ID of the model to call")
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run",
        action="store_true",
        help="Write to the gateway and call the provider, which bills two short calls. Without it, "
        "only read",
    )
    action.add_argument(
        "--remove", type=run_id, metavar="RUN", help="Only delete what the killed run RUN left"
    )
    args = parser.parse_args(argv)
    if args.remove:
        return args
    provider = PROVIDERS[args.provider]
    missing = [
        _option(name) for name in (*provider.needs, "audience", "model") if not getattr(args, name)
    ]
    if missing:
        parser.error(f"{', '.join(missing)} needed, except with --remove")
    others = [
        _option(name)
        for item in PROVIDERS.values()
        if item is not provider
        for name in (*item.needs, *item.takes)
        if getattr(args, name)
    ]
    if others:
        parser.error(f"{', '.join(others)} can't be used with --provider {args.provider}")
    if not provider.is_model(args.model):
        parser.error(f"--model has to be one of {provider.name}'s model IDs")
    return args


def _option(name: str) -> str:
    return f"--{name.replace('_', '-')}"


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy) as error:
        sys.exit(str(error))
