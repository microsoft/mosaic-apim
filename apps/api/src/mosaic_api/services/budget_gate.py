"""Each managed gateway's list of cost centers whose budgets block their calls. See ADR 0023.

The list is the ``mosaic-blocked-cost-centers`` named value. Every governed policy MOSAIC renders
reads it, so a publication's plan creates it before anything that names it, and the budget check
writes what it holds. MOSAIC owns it for the gateway, not for any one publication: a rollback or an
unpublish never deletes it, because the other publications' policies still read it, and API
Management refuses to delete a named value a policy names.

What the list holds is worked out from the budgets' saved state each time it's written, never kept
apart from it, so whoever writes it writes the same thing. Two checks, or a check and a removed
budget, can still write at once, and the one that writes last may have worked out its list first.
So each writer works the list out again after writing, and writes again if it has changed: the
last writer always leaves what the budgets say. These writes are Azure Resource Manager calls, so
they run outside the budget check's lease, which guards only MOSAIC's own records.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog

from mosaic_api.budgets import (
    BLOCKED_COST_CENTERS_NAMED_VALUE,
    NONE_BLOCKED,
    GateState,
    blocked_list,
    budget_key,
    month_of,
    parse_blocked_list,
)
from mosaic_api.domain import (
    ApimResourceId,
    AuditEvent,
    Gateway,
    ManagementMode,
    PublishAction,
    PublishedResourceKind,
    PublishPlanStep,
    new_id,
    utc_now,
)
from mosaic_api.integrations.apim import ApimClient
from mosaic_api.integrations.apim.writer import ApimWriter
from mosaic_api.repositories import BudgetRepository, GatewayRepository
from mosaic_api.role_budgets import (
    BLOCKED_PEOPLE_NAMED_VALUES,
    active_blocks,
    blocked_people_lists,
    person_key,
)

logger = structlog.get_logger()

ClientFactory = Callable[[ApimResourceId], ApimClient]
WriterFactory = Callable[[ApimResourceId], ApimWriter]
CREATE_REASON = (
    "Create the list of cost centers whose budgets block their calls, which the access policy "
    "reads. MOSAIC keeps it for the gateway, and never deletes it with this publication."
)
KEEP_REASON = (
    "Keep the list of cost centers whose budgets block their calls, which the access policy "
    "reads. MOSAIC's budget check keeps it current."
)
CREATE_PEOPLE_REASON = (
    "Create a list of people whose own budgets block their calls, which the access policy reads. "
    "MOSAIC keeps it for the gateway, and never deletes it with this publication."
)
KEEP_PEOPLE_REASON = (
    "Keep a list of people whose own budgets block their calls, which the access policy reads. "
    "MOSAIC's budget check keeps it current."
)
# Every list a governed policy reads, in the order a plan makes them. See ADR 0023 and ADR 0033.
GATE_NAMED_VALUES = (BLOCKED_COST_CENTERS_NAMED_VALUE, *BLOCKED_PEOPLE_NAMED_VALUES)
# How many times one write works the list out again when the budgets change while it writes. The
# next check settles anything still moving.
WRITE_ROUNDS = 3


def is_blocked_list(kind: PublishedResourceKind | str, name: str) -> bool:
    """Whether a plan step or result is one of the gateway's lists, which no publication owns."""

    return kind == PublishedResourceKind.NAMED_VALUE and name in GATE_NAMED_VALUES


def live_value(named_value: dict[str, object] | None) -> str | None:
    if named_value is None:
        return None
    properties = named_value.get("properties")
    value = properties.get("value") if isinstance(properties, dict) else None
    return value if isinstance(value, str) else None


async def ensure_blocked_list(
    gate: BlockedListGate | None, client: ApimClient, writer: ApimWriter, tenant_id: str
) -> bool:
    """Create whichever of a gateway's lists it lacks, before a policy that reads them.

    They hold what's blocked now. Without a gate to say, as in a deployment that doesn't check
    budgets, they hold nothing, and the budget check writes them once it runs. A list already
    there is left alone. Returns whether this created any.
    """

    if gate is not None:
        return await gate.ensure(client, writer, tenant_id)
    created = False
    for name in GATE_NAMED_VALUES:
        if await client.get_named_value(name) is None:
            await writer.put_plain_named_value(name, NONE_BLOCKED)
            created = True
    return created


async def gate_plan_steps(client: ApimClient, resource: ApimResourceId) -> list[PublishPlanStep]:
    """The steps every governed plan starts with, so each list exists before a policy names it."""

    steps: list[PublishPlanStep] = []
    for name in GATE_NAMED_VALUES:
        exists = await client.get_named_value(name) is not None
        people = name != BLOCKED_COST_CENTERS_NAMED_VALUE
        steps.append(
            PublishPlanStep(
                kind=PublishedResourceKind.NAMED_VALUE,
                name=name,
                action=PublishAction.NO_CHANGE if exists else PublishAction.CREATE,
                reason=(KEEP_PEOPLE_REASON if people else KEEP_REASON)
                if exists
                else (CREATE_PEOPLE_REASON if people else CREATE_REASON),
                resource_id=f"{resource.canonical}/namedValues/{name}",
                existed=exists,
                stage="prepare",
            )
        )
    return steps


@dataclass
class GateSync:
    """What one write of the lists did."""

    value: str
    # Blocked cost centers the list had no room for.
    left_out: list[str] = field(default_factory=list)
    # The lists of blocked people, by named value, and how many people had no room.
    people: dict[str, str] = field(default_factory=dict)
    people_left_out: int = 0
    states: list[GateState] = field(default_factory=list)


class BlockedListGate:
    def __init__(
        self,
        repository: BudgetRepository,
        *,
        gateway_repository: GatewayRepository,
        clock: Callable[[], datetime] = utc_now,
        enabled: bool = True,
    ) -> None:
        self._repository = repository
        self._gateways = gateway_repository
        self._clock = clock
        # Off, nothing is blocked: a list written while budget checks are off holds no one.
        self._enabled = enabled
        # One write of the lists at a time in this process. Other processes are settled by the
        # check each write makes after it.
        self._lock = asyncio.Lock()

    async def blocked(self, tenant_id: str) -> list[str]:
        """The cost centers whose budgets block their calls now, oldest block first.

        Only this month's blocks, and only while their budget still exists and still blocks, so
        turning blocking off or removing the budget lifts a block on the very next write.
        """

        if not self._enabled:
            return []
        month = month_of(self._clock())
        budgets = {item.id: item for item in await self._repository.list_budgets(tenant_id)}
        states = [
            state
            for state in await self._repository.list_budget_states(tenant_id)
            if state.blocked
            and state.month == month
            and state.cost_center_id
            and (budget := budgets.get(state.budget_id)) is not None
            and budget.blocks
            and budget.cost_center_id == state.cost_center_id
        ]
        states.sort(
            key=lambda state: (
                state.blocked_at or datetime.min.replace(tzinfo=UTC),
                state.cost_center_id or "",
            )
        )
        return [state.cost_center_id for state in states if state.cost_center_id]

    async def value(self, tenant_id: str) -> tuple[str, list[str]]:
        """The list's content now, and the blocked cost centers it has no room for."""

        blocked = await self.blocked(tenant_id)
        value, left = blocked_list(budget_key(item) for item in blocked)
        left_keys = set(left)
        return value, [item for item in blocked if budget_key(item) in left_keys]

    async def people(self, tenant_id: str) -> tuple[dict[str, str], int]:
        """Each list of blocked people's content now, and how many people have no room.

        A block ends with its day, week or month, or as soon as its cost center has no roles or
        stops blocking, whether or not a check has run since.
        """

        found: list[tuple[datetime, str]] = []
        if self._enabled:
            now = self._clock()
            blocking = {
                item.cost_center_id
                for item in await self._repository.list_role_budgets(tenant_id)
                if item.action == "block"
            }
            for state in await self._repository.list_role_budget_states(tenant_id):
                if state.cost_center_id in blocking:
                    found.extend(
                        (block.blocked_at, person_key(state.cost_center_id, object_id))
                        for object_id, block in active_blocks(state, now).items()
                    )
        values, left = blocked_people_lists(key for _, key in sorted(found))
        return values, len(left)

    async def _lists(self, tenant_id: str) -> GateSync:
        value, left_out = await self.value(tenant_id)
        people, people_left_out = await self.people(tenant_id)
        return GateSync(
            value=value, left_out=left_out, people=people, people_left_out=people_left_out
        )

    # -- publishing -------------------------------------------------------------------------

    async def ensure(self, client: ApimClient, writer: ApimWriter, tenant_id: str) -> bool:
        """Create the lists a gateway lacks, holding what's blocked now.

        A list already there is left alone: the budget check owns what it holds. Returns whether
        this created any.
        """

        missing = [name for name in GATE_NAMED_VALUES if await client.get_named_value(name) is None]
        if not missing:
            return False
        written: dict[str, str] = {}
        # A check may block or lift someone while this writes. Write what's blocked now, as a
        # check's own write does.
        for _ in range(WRITE_ROUNDS):
            lists = await self._lists(tenant_id)
            latest = {BLOCKED_COST_CENTERS_NAMED_VALUE: lists.value, **lists.people}
            changed = [name for name in missing if written.get(name) != latest[name]]
            if not changed:
                break
            for name in changed:
                await writer.put_plain_named_value(name, latest[name])
                written[name] = latest[name]
        logger.info("blocked_list_created", gateway=writer.resource.service_name)
        return True

    # -- the budget check -------------------------------------------------------------------

    async def gateways(self, tenant_id: str) -> list[Gateway]:
        """Managed gateways whose policies read the list.

        That is every gateway with a publication of MOSAIC's, and every gateway with a governed
        model pool. An ungoverned pool's policy charges no cost center, so it never reads it.
        """

        published = (
            {item.gateway_id for item in await self._gateways.list_publications(tenant_id)}
            | {item.gateway_id for item in await self._gateways.list_mcp_publications(tenant_id)}
            | {
                pool.gateway_id
                for pool in await self._gateways.list_model_pools(tenant_id)
                if pool.governed_access is not None or pool.applied_access is not None
            }
        )
        return [
            gateway
            for gateway in await self._gateways.list_gateways(tenant_id)
            if gateway.management_mode == ManagementMode.MANAGE and gateway.id in published
        ]

    async def sync(
        self,
        tenant_id: str,
        client_factory: ClientFactory,
        writer_factory: WriterFactory,
        *,
        audit: Callable[[AuditEvent], Awaitable[None]] | None = None,
        gateways: Sequence[Gateway] | None = None,
    ) -> GateSync:
        """Write the list to every gateway whose copy differs from what's blocked now.

        A gateway that can't be read or written keeps what it had, which the state records, and
        the next check tries again. The content is worked out from the saved budgets just before
        the writes, and again after them: if it changed meanwhile, the writes run again, so a write
        that worked its list out before another's never has the last word.
        """

        async with self._lock:
            targets = list(gateways) if gateways is not None else await self.gateways(tenant_id)
            lists = await self._lists(tenant_id)
            result = lists
            for _ in range(WRITE_ROUNDS):
                result = lists
                for gateway in targets:
                    result.states.append(
                        await self._sync_gateway(
                            tenant_id, gateway, lists, client_factory, writer_factory, audit
                        )
                    )
                latest = await self._lists(tenant_id)
                if (latest.value, latest.people) == (lists.value, lists.people):
                    break
                lists = latest
            else:
                logger.warning("blocked_list_unsettled", tenant_id=tenant_id)
        if result.left_out or result.people_left_out:
            logger.error(
                "blocked_list_full",
                tenant_id=tenant_id,
                left_out=len(result.left_out),
                people_left_out=result.people_left_out,
            )
        return result

    async def _sync_gateway(
        self,
        tenant_id: str,
        gateway: Gateway,
        lists: GateSync,
        client_factory: ClientFactory,
        writer_factory: WriterFactory,
        audit: Callable[[AuditEvent], Awaitable[None]] | None,
    ) -> GateState:
        now = self._clock()
        found: dict[str, object] | None = None
        written = False
        people_before: set[str] = set()
        people_written = False
        value = lists.value
        try:
            resource = gateway.arm_resource()
            client = client_factory(resource)
            found = await client.get_named_value(BLOCKED_COST_CENTERS_NAMED_VALUE)
            if found is None or live_value(found) != value:
                await writer_factory(resource).put_plain_named_value(
                    BLOCKED_COST_CENTERS_NAMED_VALUE, value
                )
                written = True
            for name, wanted in lists.people.items():
                current = await client.get_named_value(name)
                if current is None and wanted == NONE_BLOCKED:
                    # No policy here reads it yet. The plan that applies one creates it.
                    continue
                people_before |= parse_blocked_list(live_value(current)) or set()
                if current is None or live_value(current) != wanted:
                    await writer_factory(resource).put_plain_named_value(name, wanted)
                    people_written = True
        except Exception as error:
            message = str(error)[:300] or type(error).__name__
            logger.warning("blocked_list_write_failed", gateway_id=gateway.id, error=message)
            return await self._repository.update_gate_state(
                tenant_id,
                gateway.id,
                lambda state: state.model_copy(update={"error": message, "error_at": now}),
            )
        if written and audit is not None:
            before = parse_blocked_list(live_value(found)) or set()
            after = parse_blocked_list(value) or set()
            try:
                await audit(
                    AuditEvent(
                        id=new_id("audit"),
                        tenant_id=tenant_id,
                        action="gateway.blockedCostCentersUpdated",
                        resource_type="gateway",
                        resource_id=gateway.id,
                        actor_object_id="system:budgets",
                        details={
                            "created": found is None,
                            "blocked": len(after),
                            "added": len(after - before),
                            "removed": len(before - after),
                        },
                    )
                )
            except Exception:
                logger.exception("blocked_list_audit_failed", gateway_id=gateway.id)
        if people_written and audit is not None:
            people_after = {
                key for item in lists.people.values() for key in parse_blocked_list(item) or set()
            }
            try:
                await audit(
                    AuditEvent(
                        id=new_id("audit"),
                        tenant_id=tenant_id,
                        action="gateway.blockedPeopleUpdated",
                        resource_type="gateway",
                        resource_id=gateway.id,
                        actor_object_id="system:budgets",
                        details={
                            "blocked": len(people_after),
                            "added": len(people_after - people_before),
                            "removed": len(people_before - people_after),
                        },
                    )
                )
            except Exception:
                logger.exception("blocked_list_audit_failed", gateway_id=gateway.id)
        return await self._repository.update_gate_state(
            tenant_id,
            gateway.id,
            lambda state: state.model_copy(
                update={
                    "people": dict(lists.people),
                    "people_left_out": lists.people_left_out,
                    "value": value,
                    "synced_at": now,
                    "error": None,
                    "error_at": None,
                    "left_out": list(lists.left_out),
                }
            ),
        )
