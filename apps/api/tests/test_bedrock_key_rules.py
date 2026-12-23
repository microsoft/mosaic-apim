"""The rules a Bedrock key's record keeps whatever happens at the same time (ADR 0050).

Each run takes a seed, starts several actions at once, and makes every wait take a random while.
Key Vault may be out of reach, refuse a key, lose its answer or store it late, and a lease may run
out under whoever holds it. The rules are checked after every action, and again once all is quiet:

1. Renewal is never on, and no key is stored, because of something that began before renewal was
   turned off.
2. What's recorded about a key belongs to that key: AWS's answer, and a gateway's read.
3. Nothing says "Nothing was changed" about an action whose key reached Key Vault.
4. While leases hold, MOSAIC never stores a key over any but the one it set out to replace.
5. In the end the record names the newest key in Key Vault, and no plan is left over.
6. A gateway is told to apply again only if what's published there can't bring it the newest key,
   and is believed only if it can.
7. No AWS role both makes keys and reads billing data.
8. Each save of the record has a higher revision than the one before, so an older view is known.

A failure prints its seed and what happened, in order. Run that seed alone with
``-k "seed_1234"`` after adding it to ``SEEDS``.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta
from random import Random
from typing import Any, ClassVar

import httpx
import mosaic_api.services.model_access as model_access
import pytest
from mosaic_api.bedrock_key_lifecycle import RenewalOutcome
from mosaic_api.billing_pricing import BillingConnectionCreate
from mosaic_api.domain import KeyVaultSecretId, utc_now
from mosaic_api.errors import DomainError, UpstreamError
from mosaic_api.integrations.key_vault import SecretMaybeStoredError
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.repositories.memory_pricing import InMemoryPricingRepository
from mosaic_api.services.model_access import endpoint_mutation_scope, scope_lease
from mosaic_api.services.pricing import PricingService
from pydantic import SecretStr
from structlog.testing import capture_logs
from test_bedrock_keys import ACTOR, NAMED_VALUE, ROLE, SECRET_URI, TENANT, World

EAST = "endpoint-east"
SEEDS = range(150)
OTHER_ROLE = ROLE.replace("mosaic-bedrock-keys", "second-role")

# Which action a call belongs to. Each action is a task, so each has its own.
_action: ContextVar[int] = ContextVar("action")


class Action:
    def __init__(self, number: int, kind: str, began: int) -> None:
        self.number, self.kind, self.began = number, kind, began
        # When it read the key's record for the last time before it asked AWS for anything, and the
        # key in the vault then. That's what it goes by. Then when it last saved the record.
        self.read: int | None = None
        self.replacing: str | None = None
        self.asked_aws = False
        self.saved: int | None = None
        self.ended: int | None = None
        self.result: Any = None
        self.error: DomainError | None = None


class Chaos(World):
    def __init__(self, seed: int) -> None:
        self.random = Random(seed)
        self.calm = False
        self.moment = 0
        self.actions: list[Action] = []
        self.story: list[str] = []
        self.leases_broke = False
        self.late: list[asyncio.Task[None]] = []
        self.pasted = 0
        # Which action stored each version, and which values AWS was asked about.
        self.stored_by: dict[str, int] = {}
        self.asked_about: set[str] = set()
        # The newest version the gateway ever read, by its place in the vault.
        self.gateway_read = -1
        # The version someone fixed the gateway to, by its place. API Management may name the
        # version it read last instead of what was written. Nothing says which, so both are tried.
        self.fixed: int | None = None
        self.names_what_it_read = self.random.random() < 0.4
        super().__init__()
        answer = self.aws.handler

        async def aws(request: httpx.Request) -> httpx.Response:
            self.actions[_action.get()].asked_aws = True
            await self.pause()
            response = answer(request)
            if not request.url.host.startswith("sts."):
                self.asked_about.add(request.headers["x-api-key"])
            await self.pause()
            return response

        self.http._transport = httpx.MockTransport(aws)
        for owner, names in (
            (self.endpoints, ("get_endpoint",)),
            (self.gateways, ("acquire_scope_lease", "renew_scope_lease", "release_scope_lease",
                             "get_gateway")),
        ):
            for name in names:
                setattr(owner, name, self.slowly(getattr(owner, name)))
        get, save = self.endpoints.get_bedrock_key, self.endpoints.save_bedrock_key
        self.revision, self.looks_older = 0, False

        async def read_record(*args: Any) -> Any:
            await self.pause()
            record = await get(*args)
            if self.actions and not self.actions[_action.get()].asked_aws:
                self.actions[_action.get()].read = self.tick()
            await self.pause()
            return record

        async def save_record(*args: Any) -> Any:
            await self.pause()
            record = await save(*args)
            # Not asserted here, where whatever is saving could swallow it.
            self.looks_older |= record.revision <= self.revision
            self.revision = record.revision
            if self.actions:
                self.actions[_action.get()].saved = self.tick()
            await self.pause()
            return record

        self.endpoints.get_bedrock_key = read_record  # type: ignore[method-assign]
        self.endpoints.save_bedrock_key = save_record  # type: ignore[method-assign]
        self.vault.read_version = self.read  # type: ignore[method-assign]
        self.vault.put = self.put  # type: ignore[method-assign]
        self.apim.get_named_value = self.slowly(self.apim.get_named_value)  # type: ignore[method-assign]
        prices = InMemoryPricingRepository()
        self.connections = prices.billing_connections
        for name in ("list_billing_connections", "create_billing_connection"):
            setattr(prices, name, self.slowly(getattr(prices, name)))
        self.pricing = PricingService(
            prices, endpoint_repository=self.endpoints, gateway_repository=self.gateways,
            clock=self.clock,
        )
        self.apim.refresh_named_value = self.gateway_asked  # type: ignore[method-assign]
        self.service = self.start()

        async def billing_roles(tenant_id: str) -> set[str]:
            return {
                str(item.aws_role_arn) for item in await prices.list_billing_connections(tenant_id)
            }

        self.service._billing_roles = billing_roles

    def tell(self, what: str) -> None:
        self.story.append(f"{len(self.story):3} {self.clock():%H:%M:%S} {what}")

    def tick(self) -> int:
        self.moment += 1
        return self.moment

    async def pause(self) -> None:
        for _ in range(0 if self.calm else self.random.choice((0, 0, 0, 1, 2, 4, 9, 20))):
            await asyncio.sleep(0)
        if not self.calm and self.random.random() < 0.1:
            self.clock.forward(seconds=self.random.choice((0.4, 1, 3)))

    def slowly(self, call: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def run(*args: Any, **kwargs: Any) -> Any:
            await self.pause()
            result = await call(*args, **kwargs)
            await self.pause()
            return result

        return run

    # Key Vault and the gateway.

    async def read(self, uri: str) -> SecretVersion:
        await self.pause()
        if not self.calm and self.random.random() < 0.08:
            raise UpstreamError("Key Vault is out of reach.")
        newest = self.vault.versions[-1]
        if not self.actions[_action.get()].asked_aws:
            self.actions[_action.get()].replacing = newest.version
        await self.pause()
        return newest

    def land(self, value: str, tags: dict[str, str], ends: datetime | None, action: int) -> None:
        self.vault.paste(value, tags=dict(tags), expires_at=ends)
        version = f"{len(self.vault.versions):032x}"
        self.vault.versions[-1] = replace(self.vault.versions[-1], version=version)
        self.stored_by[version] = action
        self.tell(f"   version {len(self.vault.versions)} stored by #{action}")

    async def put(
        self, secret: KeyVaultSecretId, value: SecretStr, *, tags: dict[str, str],
        expires_at: datetime | None = None,
    ) -> None:
        action, text = _action.get(), value.get_secret_value()
        await self.pause()
        fate = "stored" if self.calm else self.random.choices(
            ("stored", "refused", "lost", "late", "never"), (10, 1, 2, 2, 1)
        )[0]
        self.tell(f"   #{action} writes a key: {fate}")
        if fate == "refused":
            raise UpstreamError("Key Vault refused.")
        if fate in {"stored", "lost"}:
            if not self.leases_broke and not self.late:
                assert self.vault.versions[-1].version == self.actions[action].replacing, (
                    "rule 4: over another key"
                )
                assert (self.actions[action].read or 0) > self.turned_off(), "rule 1: stored late"
            self.land(text, tags, expires_at, action)
        if fate == "late":
            async def later() -> None:
                for _ in range(self.random.randrange(5, 120)):
                    await asyncio.sleep(0)
                self.land(text, tags, expires_at, action)

            self.late.append(asyncio.ensure_future(later()))
        await self.pause()
        if fate != "stored":
            raise SecretMaybeStoredError("MOSAIC lost touch with Key Vault.")

    def gateway_reads(self) -> None:
        """Reads the newest version, or the one it's fixed to."""

        if self.apim.plain:
            return
        read = len(self.vault.versions) - 1 if self.fixed is None else self.fixed
        self.gateway_read = max(self.gateway_read, read)
        if self.fixed is not None or self.names_what_it_read:
            self.apim.secret = f"{SECRET_URI}/{self.vault.versions[read].version}"
        self.apim.last_read = self.clock()
        self.tell(f"   the gateway reads version {read + 1}")

    async def gateway_asked(self, name: str) -> None:
        assert name == NAMED_VALUE
        await self.pause()
        if self.random.random() < 0.7:
            self.gateway_reads()
        await self.pause()

    # What people, the worker and time do.

    async def do_worker(self) -> None:
        await self.service.run_once()

    async def do_renew(self) -> Any:
        return await self.service.renew_now(ACTOR, EAST)

    async def do_turn_on(self) -> Any:
        return await self.service.turn_on(ACTOR, EAST, self.random.choice((ROLE, OTHER_ROLE)))

    async def do_turn_off(self) -> Any:
        return await self.service.turn_off(ACTOR, EAST)

    async def do_check(self) -> Any:
        return await self.service.check_key(ACTOR, EAST)

    async def do_look(self) -> Any:
        return await self.service.look(ACTOR, EAST)

    async def do_refresh(self) -> Any:
        return await self.service.refresh(ACTOR, EAST)

    async def do_paste(self) -> None:
        """Replace API key: the write under the endpoint's lease, then a look at the key."""

        endpoint = await self.endpoints.get_endpoint(TENANT, EAST)
        assert endpoint is not None
        async with scope_lease(self.gateways, TENANT, endpoint_mutation_scope(EAST)):
            self.pasted += 1
            await self.pause()
            self.land(f"ABSKfictional-pasted-{self.pasted:04}", {}, None, _action.get())
            await self.pause()
        await self.service.key_changed(endpoint)

    async def do_lease_runs_out(self) -> None:
        await self.pause()
        key = (TENANT, endpoint_mutation_scope(EAST))
        if held := self.gateways.scope_leases.get(key):
            self.leases_broke = True
            self.tell("   the lease runs out")
            self.gateways.scope_leases[key] = (held[0], utc_now() - timedelta(seconds=1))

    async def do_gateway_reads(self) -> None:
        await self.pause()
        self.gateway_reads()

    async def do_gateway_changes(self) -> None:
        """Someone fixes the gateway to today's version or to no secret, or applies again."""

        await self.pause()
        now = self.random.choice(("applied", "fixed", "plain"))
        self.tell(f"   the gateway is {now}")
        self.apim.plain, self.apim.secret = now == "plain", SECRET_URI
        self.fixed = len(self.vault.versions) - 1 if now == "fixed" else None
        self.gateway_reads()

    async def do_billing(self) -> None:
        """Someone gives a billing connection a role, or removes the connections there are."""

        if self.connections and self.random.random() < 0.6:
            self.connections.clear()
            return
        role = self.random.choice((ROLE, OTHER_ROLE))
        await self.pricing.create_billing_connection(ACTOR, BillingConnectionCreate.model_validate({
            "name": "AWS costs", "provider": "aws", "pricingCloud": "aws", "awsRoleArn": role,
            "awsAudience": "api://AzureADTokenExchange", "awsRegion": "us-east-1",
            "awsCurBucket": "contoso-cur", "awsCurPrefix": "cur", "awsExportName": "mosaic",
            "costNoticeAcknowledged": True,
        }))

    KINDS: ClassVar = {
        "worker": 4, "renew": 2, "turn_on": 3, "turn_off": 3, "paste": 3, "check": 2,
        "refresh": 2, "look": 2, "lease_runs_out": 2, "gateway_reads": 1, "gateway_changes": 2,
        "billing": 1,
    }

    async def act(self, kind: str) -> None:
        action = Action(len(self.actions), kind, self.tick())
        self.actions.append(action)
        _action.set(action.number)
        self.tell(f"#{action.number} {kind} begins")
        try:
            action.result = await getattr(self, f"do_{kind}")()
        except DomainError as error:
            action.error = error
        action.ended = self.tick()
        self.tell(f"#{action.number} {kind} ends {action.error or ''}")
        self.check_rules()

    # The rules.

    def index(self, version: str | None) -> int | None:
        return next(
            (i for i, item in enumerate(self.vault.versions) if item.version == version), None
        )

    def turned_off(self) -> int:
        """When a turning-off last took effect."""

        return max(
            (item.saved for item in self.actions if item.kind == "turn_off" and item.saved),
            default=0,
        )

    def check_rules(self) -> None:
        record = self.endpoints.bedrock_keys.get((TENANT, EAST))
        if record is None:
            return
        if record.renews:
            assert any(
                item.kind == "turn_on" and (item.read or 0) > self.turned_off()
                for item in self.actions
            ), "rule 1: renewal is on after it was turned off"
        assert record.failure is None or record.renews, "rule 2: a failure of nothing"
        making = {record.role_arn, record.turning_on.role_arn if record.turning_on else None}
        assert not making & {item.aws_role_arn for item in self.connections.values()} - {None}, (
            "rule 7: one role, two uses"
        )
        at = self.index(record.key.version) if record.key else None
        if record.key is None or at is None:
            return
        value = self.vault.versions[at].value.get_secret_value()
        if record.check is not None:
            assert value in self.asked_about, "rule 2: AWS was never asked about this key"
        for item in record.gateways:
            if item.read_since(record.key.stored_at):
                assert self.gateway_read >= at, "rule 2: the gateway never read this key"

    def check_claims(self) -> None:
        assert not self.looks_older, "rule 8: a later save looks older"
        stored = set(self.stored_by.values())
        for item in self.actions:
            assert "works" not in str(item.error), "rule 3: nobody knows that the key works"
            if item.error is not None and "Nothing was changed" in str(item.error):
                assert item.number not in stored, f"rule 3: #{item.number} did change something"
            if item.kind == "renew" and item.error is None:
                if item.result.outcome == RenewalOutcome.STORED:
                    assert item.number in stored, f"rule 3: #{item.number} stored nothing"

    async def settle(self) -> None:
        await asyncio.gather(*self.late)
        self.calm = True
        self.gateways.scope_leases.clear()
        self.clock.forward(minutes=3)
        self.tell("all is quiet")
        # The worker alone settles what was left halfway, whether or not renewal is on.
        await self.act("worker")
        assert (await self.record()).turning_on is None, "rule 5: a plan is left"
        await self.act("refresh")
        self.check_claims()
        record = await self.record()
        assert record.key is not None
        assert record.key.version == self.vault.versions[-1].version, "rule 5: another key"
        assert record.turning_on is None, "rule 5: a plan is left"
        assert record.observe_error is None
        newest = len(self.vault.versions) - 1
        never = self.apim.plain or (self.fixed is not None and self.fixed != newest)
        for item in record.gateways:
            assert never or not item.needs_apply, "rule 6: apply again for nothing"
            assert not never or not item.read_since(record.key.stored_at), "rule 6: believed"


@pytest.mark.parametrize("seed", SEEDS, ids=lambda seed: f"seed_{seed}")
async def test_the_rules_hold_whatever_overlaps(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_access, "SCOPE_LEASE_BACKOFF_SECONDS", 0)
    chaos = Chaos(seed)
    await chaos.add()
    chaos.land("ABSKfictional-first-key-0001", {}, None, -1)
    if chaos.random.random() < 0.6:
        chaos.calm = True
        await chaos.act("turn_on")
        chaos.calm = False
    kinds, weights = list(chaos.KINDS), list(chaos.KINDS.values())
    try:
        with capture_logs():
            for _ in range(3):
                chaos.clock.forward(minutes=chaos.random.choice((0, 0, 1, 20, 361, 800)))
                await asyncio.gather(*(
                    chaos.act(kind)
                    for kind in chaos.random.choices(
                        kinds, weights, k=chaos.random.randrange(2, 7)
                    )
                ))
            await chaos.settle()
    except Exception as error:
        for task in chaos.late:
            task.cancel()
        raise AssertionError("\n".join([f"seed {seed}: {error!r}", *chaos.story])) from error
