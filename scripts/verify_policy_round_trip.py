"""Check that API Management takes back, unchanged, the policy text it returned.

If an apply fails, MOSAIC could put back the policy that was live by writing the text it read before
it started. That works only if API Management accepts its own text and then returns the same text
again. This writes two throwaway APIs with MOSAIC's own policies, one for a governed model and one
for a governed pool, and does to each what a failed apply would: read, refuse every call, put back,
read again. It also writes a policy that can't compile, to see what a refusal leaves behind, and
does the same round trip with a pool member's circuit breaker and share of the calls.

No model or API is called. The throwaway APIs have no operations and no subscription, so nobody can
call them, and their backends point at an address that can't exist. Every resource's name starts
with ``mosaic-proof-recovery``. The script refuses to start if one of them exists, or while another
proof run holds the gateway (``proof_guard.py``), and removes them all when it ends. If it's killed
before then, run it again with ``--remove`` and the ID it printed.

The report holds results only: no policy text, no address and no tenant or resource ID. See "Putting
a policy back" in docs/verification.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from azure.identity.aio import AzureCliCredential
from mosaic_api.budgets import NONE_BLOCKED
from mosaic_api.domain import (
    ApimResourceId,
    ApiShape,
    EntitlementEnforcement,
    EntitlementSubject,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelProvider,
    Publication,
    RequestEnforcement,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.apim.policy_semantics import content_digest
from mosaic_api.integrations.policy import IdentityBackend, PublicationPolicy
from mosaic_api.integrations.pool_policy import PoolRoute, PoolTarget, render_governed_pool_policy
from mosaic_api.model_pools import (
    BreakerPreset,
    ModelPool,
    PoolAccessGrant,
    PoolAccessSnapshot,
    circuit_breaker,
    pool_key_name,
)
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from mosaic_api.services.model_pools import _shares
from mosaic_api.services.publishing import DENY_ALL_POLICY
from mosaic_api.services.self_hosted import same_policy

try:
    from scripts.proof_guard import GatewayBusy, RunGuard, new_run, run_id
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from proof_guard import GatewayBusy, RunGuard, new_run, run_id  # type: ignore[no-redef]

NAME = "mosaic-proof-recovery"
MODEL, POOL, REFUSED = f"{NAME}-model", f"{NAME}-pool", f"{NAME}-refused"
MODEL_BACKEND = f"{NAME}-model"
POOL_BACKENDS = (f"{NAME}-pool-a", f"{NAME}-pool-b")
# A pool member with a circuit breaker, and the backend pool that shares calls with it.
MEMBER, SHARED = f"{NAME}-member", f"{NAME}-shared"
FRAGMENTS = (MODEL, POOL, REFUSED)
# In the order they're removed: a backend can't go while a pool names it.
BACKENDS = (SHARED, MEMBER, MODEL_BACKEND, *POOL_BACKENDS)
# RFC 2606 reserves .invalid, so this name never resolves.
NOWHERE = "https://mosaic-proof-recovery.invalid"
AUDIENCE = "00000000-0000-4000-8000-000000000001"
# API Management compiles this as Razor, which refuses an `if` whose body has no braces.
UNCOMPILABLE = (
    '<fragment><set-variable name="mosaic-proof" '
    'value="@{ if (true) return &quot;a&quot;; return &quot;b&quot;; }" /></fragment>'
)
CHECKS = ("modelRoundTrip", "poolRoundTrip", "refusal", "memberRoundTrip")
TITLE = "MOSAIC recovery proof"
REMOVAL_ROUNDS = 4
REMOVAL_WAIT_SECONDS = 15


class ProofFailed(Exception):
    """API Management did something other than what the check requires."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProofFailed(message)


@dataclass
class Report:
    steps: list[dict[str, str]] = field(default_factory=list)

    async def step(self, check: str, label: str, action: Callable[[], Awaitable[str]]) -> bool:
        """Run one step. A request that got no usable answer is neither a pass nor a failure."""

        try:
            detail, result = await action(), "confirmed"
        except ProofFailed as error:
            detail, result = str(error), "failed"
        except DomainError as error:
            # Azure's reason can name resources, so it's for the person running this only.
            print(f"Azure said: {error.message}", file=sys.stderr)
            detail, result = type(error).__name__, "notRun"
        self.add(check, label, result, detail)
        return result == "confirmed"

    def add(self, check: str, label: str, result: str, detail: str) -> None:
        self.steps.append({"check": check, "step": label, "result": result, "detail": detail})
        print(f"{result:>9}  {check}: {label}. {detail}", flush=True)

    def result(self, check: str) -> str:
        results = {step["result"] for step in self.steps if step["check"] == check}
        if "failed" in results:
            return "failed"
        return "confirmed" if results == {"confirmed"} else "notRun"


@dataclass(frozen=True)
class Policies:
    """An API's policy and the fragment it includes, as text."""

    api: str
    fragment: str

    @property
    def digests(self) -> tuple[str, str]:
        return content_digest(self.api), content_digest(self.fragment)


@dataclass(frozen=True)
class Member:
    """Where a pool member is, when it stops taking calls, and its share of them."""

    url: str
    breaker: dict[str, Any] | None
    # Each member's name, priority and weight.
    shares: list[tuple[str, int, int]]


def _object_id(number: int) -> str:
    return f"{number:08d}-0000-4000-8000-000000000000"


def _calls(per_minute: int) -> EntitlementEnforcement:
    return EntitlementEnforcement(
        requests=RequestEnforcement(
            counter_key_expression="@(context.Subscription.Id)",
            calls=per_minute,
            renewal_period_seconds=60,
        )
    )


def model_policy(tenant_id: str) -> PublicationPolicy:
    """A governed model's policy, for two people, by key or by token."""

    publication = Publication(
        id="proof",
        tenant_id=tenant_id,
        gateway_id="proof",
        model_endpoint_id="proof",
        deployment_name="proof",
        provider=ModelProvider.AZURE_OPENAI,
        shape_version="1.0",
        display_name="MOSAIC recovery proof",
        api_name=MODEL,
        api_path=MODEL,
        backend_name=MODEL_BACKEND,
        fragment_name=MODEL,
        product_name=MODEL,
        subscription_name=MODEL,
    )
    grants = [
        ModelAccessGrant(
            entitlement_id=f"proof-{number}",
            subject=EntitlementSubject(kind="user", id=f"proof-{number}"),
            object_id=_object_id(number),
            display_name=f"proof-{number}",
            enabled=True,
            intent_digest="proof",
            subscription_name=f"{NAME}-key-{number}",
            cost_center_id=f"proof-{number}",
            cost_center_code=f"PROOF-{number}",
            enforcement=_calls(60),
        )
        for number in (1, 2)
    ]
    return render_governed_policy(
        publication,
        ModelAccessSnapshot(
            version=1,
            settings=ModelAccessSettings(keys_enabled=True, entra_enabled=True),
            audience=AUDIENCE,
            grants=grants,
        ),
    )


def pool_policy(tenant_id: str) -> PublicationPolicy:
    """A governed pool's policy, whose one model has two members and so retries."""

    pool = ModelPool(
        id="proof",
        tenant_id=tenant_id,
        gateway_id="proof",
        display_name="MOSAIC recovery proof",
        api_name=POOL,
        api_path=POOL,
        fragment_name=POOL,
        product_name=POOL,
        subscription_name=POOL,
    )
    grant = PoolAccessGrant(
        entitlement_id="proof-1",
        pool_model_id="proof-model",
        subject=EntitlementSubject(kind="user", id="proof-1"),
        object_id=_object_id(1),
        display_name="proof-1",
        key_name=pool_key_name(tenant_id, pool.id, "proof-1", "proof-1"),
        enabled=True,
        intent_digest="proof",
        cost_center_id="proof-1",
        cost_center_code="PROOF-1",
        enforcement=_calls(60),
    )
    targets = tuple(
        PoolTarget(
            name, "proof", identity=(IdentityBackend(name, ModelProvider.AZURE_AI_FOUNDRY),)
        )
        for name in POOL_BACKENDS
    )
    return render_governed_pool_policy(
        pool=pool,
        snapshot=PoolAccessSnapshot(
            version=1,
            settings=ModelAccessSettings(keys_enabled=True, entra_enabled=True),
            audience=AUDIENCE,
            grants=[grant],
        ),
        shape=ApiShape.AZURE_OPENAI,
        routes=[PoolRoute("proof-model", "proof", targets, len(targets))],
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )


class Fixture:
    """The throwaway resources this script writes, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId) -> None:
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        self.budget_lists = "unread"

    async def existing(self) -> list[str]:
        client = self.client
        reads = {
            **{f"API {name}": client.get_api(name) for name in (MODEL, POOL)},
            **{
                f"policy fragment {name}": client.get_policy_fragment_resource(name)
                for name in FRAGMENTS
            },
            **{f"backend {name}": client.get_backend(name) for name in BACKENDS},
        }
        found = await asyncio.gather(*reads.values())
        return [label for label, live in zip(reads, found, strict=True) if live is not None]

    async def require_untouched_gateway(self) -> None:
        found = await self.existing()
        require(not found, f"Already on this gateway: {', '.join(found)}. Nothing was changed.")

    async def documents(self, policy: PublicationPolicy) -> Policies:
        """MOSAIC's policy. It reads the gateway's budget lists if they're there, as it would.

        On a gateway without them it holds an empty list instead, so this script never adds one.
        """

        fragment, missing = policy.fragment_xml, 0
        lists = await asyncio.gather(*(self.client.get_named_value(n) for n in GATE_NAMED_VALUES))
        for name, live in zip(GATE_NAMED_VALUES, lists, strict=True):
            if live is None:
                fragment = fragment.replace("{{" + name + "}}", NONE_BLOCKED)
                missing += 1
        self.budget_lists = (
            "referenced"
            if not missing
            else "absent"
            if missing == len(GATE_NAMED_VALUES)
            else "some"
        )
        return Policies(policy.api_policy_xml, fragment)

    async def create(self, name: str, backends: tuple[str, ...], policies: Policies) -> None:
        for backend in backends:
            await self.writer.put_backend(backend, url=NOWHERE, title="MOSAIC recovery proof")
        await self.writer.put_api(
            name,
            display_name=name,
            path=name,
            subscription_required=True,
            description="Temporary. Removed when the check ends.",
            use_default_subscription_key_names=True,
        )
        await self.put(name, policies)

    async def put(self, name: str, policies: Policies) -> None:
        """The fragment first, then the policy that includes it, as an apply writes them."""

        await self.put_fragment(name, policies.fragment)
        await self.writer.put_api_policy(name, policies.api)

    async def put_fragment(self, name: str, value: str) -> None:
        await self.writer.put_policy_fragment(name, value, description="Temporary proof")

    async def read(self, name: str) -> Policies:
        api, fragment = await asyncio.gather(
            self.client.get_api_policy(name, strict=True),
            self.client.get_policy_fragment(name, strict=True),
        )
        require(api is not None and fragment is not None, "A policy it just wrote isn't there.")
        assert api is not None and fragment is not None
        return Policies(api, fragment)

    async def remove(self) -> list[str]:
        """Delete everything by exact name, APIs first. Returns whatever may still be there.

        API Management can refuse to delete what a policy it's still removing uses, so this tries
        more than once.
        """

        left = ["not known: the gateway couldn't be read"]
        for attempt in range(REMOVAL_ROUNDS):
            if attempt:
                await asyncio.sleep(REMOVAL_WAIT_SECONDS)
            for names, delete in (
                ((MODEL, POOL), self.writer.delete_api),
                (FRAGMENTS, self.writer.delete_policy_fragment),
                (BACKENDS, self.writer.delete_backend),
            ):
                for name in names:
                    try:
                        await delete(name)
                    except DomainError as error:
                        print(f"Removal problem: {error.message}", file=sys.stderr)
            try:
                left = await self.existing()
            except DomainError as error:
                print(f"Removal problem: {error.message}", file=sys.stderr)
                continue
            if not left:
                return []
        return left


class Proof:
    def __init__(self, fixture: Fixture, report: Report) -> None:
        self.fixture, self.report = fixture, report

    async def round_trip(
        self, check: str, name: str, backends: tuple[str, ...], policy: PublicationPolicy
    ) -> Policies | None:
        """What a failed apply would do: read, refuse every call, put back, read again."""

        fixture = self.fixture
        live: list[Policies] = []

        async def save() -> str:
            written = await fixture.documents(policy)
            await fixture.create(name, backends, written)
            live.append(await fixture.read(name))
            require(
                same_policy(live[0].api, written.api)
                and same_policy(live[0].fragment, written.fragment),
                "What it returned differs from what was written in more than layout.",
            )
            exact = live[0].digests == written.digests
            return (
                "It returned exactly the text that was written."
                if exact
                else "It returned the same policy, laid out differently."
            )

        async def put_back() -> str:
            await fixture.writer.put_api_policy(name, DENY_ALL_POLICY)
            require(
                same_policy(await fixture.client.get_api_policy(name), DENY_ALL_POLICY),
                "The policy that refuses every call wasn't in place, so this shows nothing.",
            )
            started = time.monotonic()
            try:
                await fixture.put(name, live[0])
            except DomainError as error:
                if refused(error):
                    raise ProofFailed("API Management refused the text it had returned.") from error
                raise
            return f"Both were accepted, in {time.monotonic() - started:.0f} seconds."

        async def unchanged() -> str:
            again = await fixture.read(name)
            changed = [
                label
                for label, before, after in (
                    ("API policy", live[0].api, again.api),
                    ("fragment", live[0].fragment, again.fragment),
                )
                if content_digest(before) != content_digest(after)
            ]
            if changed:
                same = same_policy(again.api, live[0].api) and same_policy(
                    again.fragment, live[0].fragment
                )
                how = "only in layout" if same else "in more than layout"
                raise ProofFailed(f"The second read differs {how}: {', '.join(changed)}.")
            return "The second read equals the first, character for character."

        for label, action in (
            ("The policy is saved and read", save),
            ("The text it returned is accepted back", put_back),
            ("It returns the same text again", unchanged),
        ):
            if not await self.report.step(check, label, action):
                return None
        return live[0]

    async def member_round_trip(self) -> None:
        """What a failed apply that changed a pool's members would put back."""

        check, client, writer = CHECKS[3], self.fixture.client, self.fixture.writer
        live: list[Member] = []

        async def put(member: Member) -> None:
            await writer.put_backend(
                MEMBER, url=member.url, title=TITLE, circuit_breaker=member.breaker
            )
            await writer.put_backend_pool(SHARED, title=TITLE, services=member.shares)

        async def read() -> Member:
            backend, shared = await asyncio.gather(
                client.get_backend(MEMBER), client.get_backend(SHARED)
            )
            require(backend is not None and shared is not None, "A backend it wrote isn't there.")
            held = (backend or {}).get("properties") or {}
            # Read as recovery reads them, with the same values for what Azure leaves out.
            return Member(
                url=str(held.get("url")),
                breaker=held.get("circuitBreaker"),
                shares=_shares((shared or {}).get("properties") or {}),
            )

        def rules(member: Member) -> list[Any]:
            return (member.breaker or {}).get("rules") or []

        async def save() -> str:
            written = Member(
                NOWHERE, dict(circuit_breaker(BreakerPreset.THROTTLING)), [(MEMBER, 1, 3)]
            )
            await put(written)
            live.append(await read())
            require(bool(rules(live[0])), "It kept no circuit breaker, so this shows nothing.")
            require(live[0].shares == written.shares, "It returned other shares than were written.")
            exact = live[0].breaker == written.breaker
            return (
                "It returned exactly the breaker that was written."
                if exact
                else "It returned the breaker in another form."
            )

        async def put_back() -> str:
            changed = Member(f"{NOWHERE}/changed", None, [(MEMBER, 2, 1)])
            await put(changed)
            now = await read()
            require(
                not rules(now) and (now.url, now.shares) == (changed.url, changed.shares),
                "The change wasn't in place, so this shows nothing.",
            )
            try:
                await put(live[0])
            except DomainError as error:
                if refused(error):
                    raise ProofFailed("API Management refused the settings it returned.") from error
                raise
            return "The address, the breaker and the shares were accepted."

        async def unchanged() -> str:
            require(await read() == live[0], "The second read differs from the first.")
            return "The second read equals the first."

        for label, action in (
            ("A member with a breaker is saved and read", save),
            ("The settings it returned are accepted back", put_back),
            ("It returns the same settings again", unchanged),
        ):
            if not await self.report.step(check, label, action):
                return

    async def refused_under_another_name(self) -> str:
        """What checking a new fragment before an apply would rely on."""

        started = time.monotonic()
        await self.require_refusal(REFUSED)
        require(
            await self.fixture.client.get_policy_fragment_resource(REFUSED) is None,
            "It refused the fragment and kept it.",
        )
        return f"It was refused in {time.monotonic() - started:.0f} seconds, and nothing was kept."

    async def refused_update(self, name: str) -> str:
        before = await self.fixture.read(name)
        await self.require_refusal(name)
        after = await self.fixture.read(name)
        require(after.digests == before.digests, "The refused update changed the policy.")
        return "The update was refused, and the policy that was there is unchanged."

    async def require_refusal(self, name: str) -> None:
        try:
            await self.fixture.put_fragment(name, UNCOMPILABLE)
        except DomainError as error:
            if refused(error):
                return
            raise
        raise ProofFailed("API Management saved a policy that can't compile.")


def refused(error: DomainError) -> bool:
    """Whether API Management read the policy and refused it, by the code Azure gives for that.

    A 400 alone doesn't say so: a request with a bad API version gets one with no policy read.
    """

    return error.details.get("code") == "ValidationError"


def tenant_of(service: dict[str, Any]) -> str:
    """The gateway's own tenant, so the policy names one whose sign-in keys exist."""

    value = str((service.get("identity") or {}).get("tenantId") or "")
    try:
        return str(UUID(value))
    except ValueError:
        raise ProofFailed("The gateway has no managed identity to read a tenant from.") from None


async def measure(
    fixture: Fixture,
    report: Report,
    policies: tuple[PublicationPolicy, PublicationPolicy] | None,
) -> None:
    """Every check, or without policies only the one that needs none."""

    proof = Proof(fixture, report)
    await proof.member_round_trip()
    if policies is None:
        return
    model, pool = policies
    kept = await proof.round_trip(CHECKS[0], MODEL, (MODEL_BACKEND,), model)
    await proof.round_trip(CHECKS[1], POOL, POOL_BACKENDS, pool)
    await report.step(
        CHECKS[2], "A bad fragment under another name", proof.refused_under_another_name
    )
    update = "A bad update to a live fragment"
    if kept is None:
        report.add(CHECKS[2], update, "notRun", "Skipped: the model's round trip didn't pass.")
        return
    await report.step(CHECKS[2], update, lambda: proof.refused_update(MODEL))


def write_report(path: Path, content: dict[str, Any]) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


async def check(arm: ArmClient, args: argparse.Namespace) -> int:
    resource = ApimResourceId.parse(args.gateway)
    fixture = Fixture(arm, resource)
    guard = RunGuard(arm, resource, args.remove or new_run(), "verify_policy_round_trip")
    if args.remove:
        await guard.take_over()
        left = await guard.finish(fixture.remove)
        print(f"May still be there: {', '.join(left)}" if left else "None of it is there.")
        return 1 if left else 0
    service = await fixture.client.get_service() or {}
    policies = None
    if not args.members:
        tenant_id = tenant_of(service)
        # Before anything is written, so a mistake here can't leave anything behind.
        policies = model_policy(tenant_id), pool_policy(tenant_id)
    await guard.require_free()
    await fixture.require_untouched_gateway()
    if not args.run:
        print("Ready. The gateway has none of this script's resources. Nothing was changed.")
        return 0
    print(f"This is run {guard.run}. If it's cut off, use --remove {guard.run}.", flush=True)
    await guard.start(fixture.require_untouched_gateway)
    report, started = Report(), datetime.now(UTC)
    left = ["not known: the removal didn't finish"]
    try:
        await measure(fixture, report, policies)
    finally:
        left = await guard.finish(fixture.remove)
        print(f"May still be there: {', '.join(left)}" if left else "Everything it wrote is gone.")
    checks = CHECKS[3:] if args.members else CHECKS
    results = {name: report.result(name) for name in checks}
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "gatewaySku": (service.get("sku") or {}).get("name"),
                "budgetLists": fixture.budget_lists,
                "checks": results,
                "steps": report.steps,
                "removed": not left,
            },
        )
    print(json.dumps(results))
    return 0 if not left and set(results.values()) == {"confirmed"} else 1


async def run(args: argparse.Namespace) -> int:
    async with AzureCliCredential() as credential, ArmClient(credential) as arm:
        return await check(arm, args)


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the results to this JSON file")
    parser.add_argument(
        "--members",
        action="store_true",
        help="Check only a pool member's settings. It writes two backends and nothing else",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    action.add_argument(
        "--remove", type=run_id, metavar="RUN", help="Only delete what the killed run RUN left"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy, DomainError) as error:
        sys.exit(str(error))
