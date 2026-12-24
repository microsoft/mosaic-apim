"""Prove on a real API Management gateway that it signs in to the Anthropic API without a key.

The gateway trades its own Azure identity's token for a short-lived one of Anthropic's (ADR 0043).
This writes temporary models with MOSAIC's own policy renderer and writer, calls them, and removes
everything it wrote. See "Signing in to Anthropic without a key" in docs/verification.md.

It needs an Anthropic organization with a sign-in rule that covers this gateway. **It calls
Anthropic, and two short messages are billed.** Its other calls to Anthropic are free: they count
tokens or sign in.

Up to three temporary models are written:

- one exactly as MOSAIC publishes it, which calls Anthropic;
- one with the same sign-in in front of an API on this gateway, which answers with what arrived. A
  credential comes back only as its kind and its SHA-256, so none leaves the gateway;
- with ``--other-rule-id``, one whose rule doesn't cover this gateway.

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
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from mosaic_api.budgets import NONE_BLOCKED
from mosaic_api.domain import (
    AnthropicSignIn,
    ApimResourceId,
    ApiShape,
    EntitlementSubject,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelProvider,
    Publication,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN, prefixed_backend_url
from mosaic_api.integrations.anthropic_federation import SIGN_IN_REFUSED_BODY
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import APIM_API_VERSION, ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.apim.model_apis import operations_for
from mosaic_api.integrations.token_exchange import (
    EXPIRY_MARGIN_SECONDS,
    KEEP_VARIABLE,
    SUBJECT_VARIABLE,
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
MESSAGES = "/anthropic/v1/messages"
COUNT = f"{MESSAGES}/count_tokens"
WITNESS = "x-mosaic-proof-witness"
SETTLE_SECONDS = 180
REMOVAL_ATTEMPTS = 4
# The longest this waits for one of Anthropic's tokens to expire. A rule can give one minute.
LONGEST_WAIT_SECONDS = 600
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
# Sent by the caller, and none may arrive. The gateway takes its own key in another header.
CALLER_HEADERS = {
    "x-api-key": "caller-key",
    "api-key": "caller-azure-key",
    "anthropic-workspace-id": "caller-workspace",
}
FORBIDDEN = {*CALLER_HEADERS, "ocp-apim-subscription-key"}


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
    """What to sign in with, and the Claude model to call."""

    model: str
    covered: AnthropicSignIn
    other: AnthropicSignIn | None = None

    @property
    def kinds(self) -> tuple[str, ...]:
        return (REAL, SEEN) if self.other is None else (REAL, SEEN, OUTSIDE)

    def sign_in(self, kind: str) -> AnthropicSignIn:
        if kind != OUTSIDE:
            return self.covered
        assert self.other is not None
        return self.other


def published(names: Names, settings: Settings, kind: str) -> Publication:
    name = names.model(kind)
    return Publication(
        id="proof",
        tenant_id="proof",
        gateway_id="proof",
        model_endpoint_id="proof",
        deployment_name=settings.model,
        provider=ModelProvider.ANTHROPIC,
        api_shape=ApiShape.ANTHROPIC_MESSAGES,
        shape_version="1.0",
        display_name=name,
        api_name=name,
        api_path=name,
        backend_name=name,
        backend_key_name=None,
        fragment_name=name,
        product_name=name,
        subscription_name=name,
        anthropic_sign_in=settings.sign_in(kind),
    )


def policies(names: Names, settings: Settings, kind: str) -> tuple[str, str]:
    """MOSAIC's own policy for one caller, with an empty budget list in place of each shared one.

    API Management puts a named value's text in a policy before it compiles it, so this is what a
    gateway with nobody blocked runs. The model that shows what arrived also says how it signed in.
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
    api_policy = policy.api_policy_xml
    return fragment, with_witness(api_policy) if kind == SEEN else api_policy


# Runs after the answer has come back, so it can't change what was sent. A call that reused the
# gateway's stored token never asked Entra for one, so it says only that.
WITNESS_EXPRESSION = (
    "@{"
    f' var token = context.Variables.GetValueOrDefault<string>("{SUBJECT_VARIABLE}", "");'
    ' if (String.IsNullOrEmpty(token)) { return "{\\"signedIn\\":false}"; }'
    " var parts = token.Split('.');"
    " var body = parts.Length == 3 ? parts[1].Replace('-', '+').Replace('_', '/') : \"\";"
    " body = body.PadRight(body.Length + (4 - body.Length % 4) % 4, '=');"
    ' var holder = "";'
    " try { holder = (string)JObject.Parse(System.Text.Encoding.UTF8.GetString("
    'Convert.FromBase64String(body)))["oid"] ?? ""; } catch { }'
    ' return new JObject(new JProperty("signedIn", true), new JProperty("holder", holder),'
    ' new JProperty("subject", Convert.ToBase64String('
    "System.Security.Cryptography.SHA256.Create().ComputeHash("
    "System.Text.Encoding.UTF8.GetBytes(token)))),"
    f' new JProperty("keep", context.Variables.GetValueOrDefault<int>("{KEEP_VARIABLE}", 0)))'
    ".ToString(Newtonsoft.Json.Formatting.None); }"
)


def with_witness(api_policy: str) -> str:
    """The same policy, with a response header that says how this call signed in.

    It holds the identity's object ID and the SHA-256 of its Entra token, and goes only to this
    script. Nothing before the answer changes.
    """

    policy = ET.fromstring(api_policy)
    outbound = policy.find("outbound")
    assert outbound is not None
    header = ET.SubElement(outbound, "set-header", {"name": WITNESS, "exists-action": "override"})
    ET.SubElement(header, "value").text = WITNESS_EXPRESSION
    return ET.tostring(policy, encoding="unicode")


ARRIVED_EXPRESSION = (
    "@{"
    ' var sent = context.Request.Headers.GetValueOrDefault("Authorization", "");'
    ' var kind = sent == "" ? "none" : sent.StartsWith("Bearer sk-ant-oat") ? "anthropic"'
    ' : sent.StartsWith("Bearer eyJ") ? "entra" : "other";'
    ' return new JObject(new JProperty("kind", kind),'
    ' new JProperty("credential", Convert.ToBase64String('
    "System.Security.Cryptography.SHA256.Create().ComputeHash("
    "System.Text.Encoding.UTF8.GetBytes(sent)))),"
    ' new JProperty("headers", new JArray(context.Request.Headers.Keys.ToArray())),'
    ' new JProperty("query", context.Request.Url.QueryString)'
    ").ToString(Newtonsoft.Json.Formatting.None); }"
)


def echo_policy() -> str:
    """Answers with what arrived: header names, and the kind and SHA-256 of the credential."""

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    response = ET.SubElement(inbound, "return-response")
    ET.SubElement(response, "set-status", {"code": "200", "reason": "OK"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = ARRIVED_EXPRESSION
    for section in ("backend", "outbound", "on-error"):
        ET.SubElement(ET.SubElement(policies, section), "base")
    return ET.tostring(policies, encoding="unicode")


class Fixture:
    """The temporary models and the API that shows what arrived, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId, names: Names) -> None:
        self.arm, self.resource, self.names = arm, resource, names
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

    async def begin(self) -> None:
        """Look at the gateway once this run holds it, so no other run can change what it sees."""

        await self.require_untouched_gateway()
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
        await self.save_policy(lambda: writer.put_api_policy(name, echo_policy()))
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
        url = (
            f"{origin}/{self.names.echo}/v1"
            if kind == SEEN
            else prefixed_backend_url(ANTHROPIC_ORIGIN)
        )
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
class Arrival:
    """One call to the model that shows what arrived."""

    kind: str
    credential: str
    headers: frozenset[str]
    query: str
    signed_in: bool
    holder: str = ""
    subject: str = ""
    keep: int = 0

    @property
    def lasts(self) -> int:
        """How long Anthropic's token lasts, worked out from how long the gateway keeps it.

        The gateway keeps one for five minutes less than its life, or for half its life when that is
        under ten minutes.
        """

        margin = EXPIRY_MARGIN_SECONDS
        return self.keep * 2 + 1 if self.keep < margin else self.keep + margin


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
        self.identity, self.keys = identity, keys
        # The models the gateway has begun to serve.
        self.served: set[str] = set()
        # The sign-in that the later steps are compared with.
        self.first: Arrival | None = None

    async def call(
        self,
        kind: str,
        path: str = MESSAGES,
        headers: dict[str, str] | None = None,
        **body: Any,
    ) -> httpx.Response:
        """Call a temporary model, waiting the first time until the gateway serves it.

        A new API answers 404 and a new key 401 until the whole gateway has them. Neither reaches a
        model, so repeating them bills nothing.
        """

        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            reply = await self.http.post(
                f"{self.origin}/{self.names.model(kind)}{path}",
                json={
                    "model": self.settings.model,
                    "messages": [{"role": "user", "content": "Reply with the word ready."}],
                    **({} if path.startswith(COUNT) else {"max_tokens": 16}),
                    **body,
                },
                headers={**(headers or {}), "Ocp-Apim-Subscription-Key": self.keys[kind]},
            )
            waiting = kind not in self.served and reply.status_code in (401, 404)
            if not waiting or time.monotonic() >= deadline:
                self.served.add(kind)
                return reply
            await asyncio.sleep(5)

    async def arrival(self, headers: dict[str, str] | None = None, query: str = "") -> Arrival:
        reply = await self.call(SEEN, MESSAGES + query, headers)
        require(reply.status_code == 200, f"The call ended with {reply.status_code}.")
        try:
            seen, witness = reply.json(), json.loads(reply.headers.get(WITNESS, ""))
            return Arrival(
                kind=seen["kind"],
                credential=seen["credential"],
                headers=frozenset(name.lower() for name in seen["headers"]),
                query=seen["query"],
                signed_in=witness["signedIn"],
                holder=witness.get("holder", ""),
                subject=witness.get("subject", ""),
                keep=witness.get("keep", 0),
            )
        except (KeyError, TypeError, ValueError):
            raise ProofFailed("The gateway's answer didn't say what arrived.") from None

    # -- signs in -----------------------------------------------------------------------------

    async def the_system_identity_signs_in(self) -> str:
        """Has to be the first call that signs in with this rule, so the gateway asks Entra."""

        first = await self.arrival()
        if not first.signed_in:
            raise NotMeasured(
                "The gateway already held a token for this rule, so this call didn't sign in. Run "
                "it again once that token has expired."
            )
        self.first = first
        require(first.kind == "anthropic", f"The model got a credential of kind {first.kind}.")
        require(
            bool(first.holder) and first.holder.casefold() == self.identity.system.casefold(),
            "The gateway signed in with another identity than its system-assigned one.",
        )
        if not self.identity.has_user_assigned:
            raise NotMeasured(
                "It signed in with the system-assigned identity, the only one this gateway has. "
                "That doesn't show which one a gateway with both would use."
            )
        return "It used the system-assigned identity, on a gateway that has a user-assigned one."

    async def anthropic_answers(self) -> str:
        counted = await self.call(REAL, COUNT)
        require(counted.status_code == 200, f"Counting tokens got {counted.status_code}.")
        reply = await self.call(REAL)
        require(reply.status_code == 200, f"A message got {reply.status_code}.")
        said = _as_object(reply)
        require(
            said.get("type") == "message" and bool((said.get("usage") or {}).get("output_tokens")),
            "The answer isn't a message.",
        )
        streamed = await self.call(REAL, stream=True)
        require(
            streamed.status_code == 200 and "event: message_stop" in streamed.text,
            f"A streamed message got {streamed.status_code}, or never finished.",
        )
        return "Counting tokens, a message and a streamed message each got an answer."

    # -- what arrives -------------------------------------------------------------------------

    async def only_anthropics_token_arrives(self) -> str:
        seen = await self.arrival(CALLER_HEADERS, "?subscription-key=caller&api-key=caller")
        require(seen.kind == "anthropic", f"The model got a credential of kind {seen.kind}.")
        leaked = sorted(FORBIDDEN & seen.headers)
        require(not leaked, f"Caller headers were forwarded: {', '.join(leaked)}.")
        require("caller" not in seen.query, "A caller's key was forwarded in the address.")
        return "Anthropic's token arrived, and none of the caller's keys did."

    async def the_token_is_reused(self) -> str:
        before, after = await self.arrival(), await self.arrival()
        if after.signed_in and not before.signed_in:
            # The stored token ran out between them, so the second is the first of a new pair.
            before, after = after, await self.arrival()
        require(not after.signed_in, "Two calls in a row each signed in.")
        require(before.credential == after.credential, "Two calls carried different tokens.")
        return "The second of two calls reused the first one's token."

    # -- signs in again -----------------------------------------------------------------------

    async def signs_in_again(self) -> str:
        first = self.first
        if first is None:
            raise NotMeasured("The first sign-in wasn't measured, so there's nothing to compare.")
        if first.lasts > LONGEST_WAIT_SECONDS:
            raise NotMeasured(
                f"Anthropic's token lasts about {first.lasts} seconds. Use a rule whose tokens "
                f"last {LONGEST_WAIT_SECONDS // 60} minutes or less."
            )
        print(f"Waiting {first.lasts} seconds for Anthropic's token to expire.", flush=True)
        await asyncio.sleep(first.lasts)
        again = await self.arrival()
        require(again.signed_in, "The gateway still used the token it had stored.")
        require(again.kind == "anthropic", f"The model got a credential of kind {again.kind}.")
        require(again.credential != first.credential, "Anthropic's expired token arrived again.")
        counted = await self.call(REAL, COUNT)
        require(counted.status_code == 200, f"Anthropic answered {counted.status_code} after it.")
        if again.subject != first.subject:
            raise NotMeasured(
                "It signed in again, but Azure had given the gateway a new Entra token by then, so "
                "this doesn't show that one can be used twice."
            )
        return "The same Entra token got a second Anthropic token, and Anthropic accepted it."

    # -- a rule that doesn't cover the gateway ------------------------------------------------

    async def an_uncovered_gateway_is_refused(self) -> str:
        """The same audience worked just before, so what's refused is the sign-in at Anthropic."""

        reply = await self.call(OUTSIDE)
        require(reply.status_code == 502, f"The call got {reply.status_code}, not 502.")
        require(reply.text == SIGN_IN_REFUSED_BODY, "The 502 has another body than MOSAIC's.")
        told = sorted(
            name
            for name in (header.lower() for header in reply.headers)
            if name.startswith("anthropic-") or name in {"request-id", "cf-ray"}
        )
        require(not told, f"Headers of Anthropic's reached the caller: {', '.join(told)}.")
        again = await self.arrival()
        require(again.kind == "anthropic", "The covered rule stopped working too.")
        return (
            "The caller got MOSAIC's 502 and nothing of Anthropic's. The sign-in history in the "
            "Claude Console says why Anthropic refused it."
        )


def _as_object(reply: httpx.Response) -> dict[str, Any]:
    try:
        said = reply.json()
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

    step, settings = report.step, proof.settings
    await step(SIGNS_IN, "Saved", lambda: publish(SEEN))
    require(report.result(SIGNS_IN) == "confirmed", "The policy isn't on the gateway.")
    await step(SIGNS_IN, "System-assigned identity", proof.the_system_identity_signs_in)
    await step(ONLY_TOKEN, "Caller's keys stay behind", proof.only_anthropics_token_arrives)
    await step(ONLY_TOKEN, "Token is reused", proof.the_token_is_reused)
    if await _worked(report, SIGNS_IN, "Saved as MOSAIC publishes it", lambda: publish(REAL)):
        await step(SIGNS_IN, "Anthropic answers", proof.anthropic_answers)
        await step(AGAIN, "After the token expires", proof.signs_in_again)
    if settings.other is not None and await _worked(
        report, NOT_COVERED, "Saved", lambda: publish(OUTSIDE)
    ):
        await step(NOT_COVERED, "Refused", proof.an_uncovered_gateway_is_refused)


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
        fixture = Fixture(arm, resource, names)
        guard = RunGuard(arm, resource, names.run, WHAT)
        service = await fixture.client.get_service() or {}
        properties = service.get("properties") or {}
        origin = str(properties.get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        sku = (service.get("sku") or {}).get("name")
        identity = Identity.of(service)
        require(
            bool(identity.system), "The gateway has no system-assigned identity to sign in with."
        )
        await guard.require_free()
        await fixture.require_untouched_gateway()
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
    results = {check: report.result(check) for check in CHECKS}
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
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
    """The two rules, held to what MOSAIC itself accepts for an endpoint."""

    def sign_in(rule: str) -> AnthropicSignIn:
        return AnthropicSignIn(
            organization_id=args.organization_id,
            rule_id=rule,
            workspace_id=args.workspace_id,
            entra_audience=args.audience,
        )

    try:
        return Settings(
            model=args.model,
            covered=sign_in(args.rule_id),
            other=sign_in(args.other_rule_id) if args.other_rule_id else None,
        )
    except SchemaError as error:
        wrong = ", ".join(sorted({str(item["loc"][0]) for item in error.errors()}))
        raise ProofFailed(f"These don't look right: {wrong}. Nothing was changed.") from None


def _model(text: str) -> str:
    if not re.fullmatch(r"claude-[a-z0-9-]{1,80}", text):
        raise argparse.ArgumentTypeError("use an Anthropic model ID, such as one from the Console")
    return text


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--organization-id", help="Your Anthropic organization's ID")
    parser.add_argument(
        "--rule-id", help="The rule (fdrl_...) that covers only the gateway's system identity"
    )
    parser.add_argument(
        "--other-rule-id",
        help="A rule that doesn't cover this gateway. Without it, that check counts as not run",
    )
    parser.add_argument(
        "--workspace-id", help="The workspace (wrkspc_...), if the rules cover more than one"
    )
    parser.add_argument("--audience", help="The Entra application ID URI (api://...) in the rules")
    parser.add_argument("--model", type=_model, help="The Anthropic model ID to call")
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run",
        action="store_true",
        help="Write to the gateway and call Anthropic, which bills two short messages. Without it, "
        "only read",
    )
    action.add_argument(
        "--remove", type=run_id, metavar="RUN", help="Only delete what the killed run RUN left"
    )
    args = parser.parse_args(argv)
    needed = ("organization_id", "rule_id", "audience", "model")
    missing = [f"--{name.replace('_', '-')}" for name in needed if not getattr(args, name)]
    if missing and not args.remove:
        parser.error(f"{', '.join(missing)} needed, except with --remove")
    return args


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy) as error:
        sys.exit(str(error))
