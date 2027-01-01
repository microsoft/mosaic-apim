"""The billing connections MOSAIC reads Anthropic's own figures with (ADR 0055).

They're records of their own, so each place that means every billing connection, such as the
schedule, asks ``every_billing_connection`` or ``find_billing_connection`` here.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from typing import Any

from mosaic_api.billing_pricing import (
    AnthropicBillingConnection,
    AnthropicBillingConnectionCreate,
    AnthropicBillingConnectionUpdate,
    AnthropicBillingConnectionView,
    AnthropicBillingSignIn,
    AnyBillingConnection,
    BillingAcquisitionRun,
    BillingConnectionCheckResult,
    BillingConnectorStepResult,
    BillingSchedule,
    anthropic_billing_connection_view,
    same_version,
)
from mosaic_api.domain import AuditEvent, new_id
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.integrations.billing_anthropic_connection import (
    GOVERNMENT_NOTICE,
    AnthropicBillingConnector,
)
from mosaic_api.repositories import GatewayRepository, ModelEndpointRepository, PricingRepository
from mosaic_api.services.anthropic_rules import (
    SCOPE_FIRST,
    bounded_save,
    endpoint_with_rule,
    rule_lease,
)
from mosaic_api.services.billing_leases import (
    DEFAULT_BILLING_LEASE_SECONDS,
    LeaseRenewer,
    with_billing_lease_heartbeat,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import scope_lease

FETCH_BUSY = (
    "MOSAIC is already fetching figures with this connection. Wait until it's done, then try again."
)
_CHANGED = "The billing connection changed; reload it and try again"


async def every_billing_connection(
    repository: PricingRepository, tenant_id: str
) -> list[AnyBillingConnection]:
    clouds, anthropic = await asyncio.gather(
        repository.list_billing_connections(tenant_id),
        repository.list_anthropic_billing_connections(tenant_id),
    )
    return [*clouds, *anthropic]


async def find_billing_connection(
    repository: PricingRepository, tenant_id: str, connection_id: str
) -> AnyBillingConnection | None:
    return await repository.get_billing_connection(
        tenant_id, connection_id
    ) or await repository.get_anthropic_billing_connection(tenant_id, connection_id)


class AnthropicBillingService:
    def __init__(
        self,
        repository: PricingRepository,
        *,
        endpoints: ModelEndpointRepository,
        gateways: GatewayRepository,
        clock: Callable[[], datetime],
        connector: AnthropicBillingConnector | None,
    ) -> None:
        self._repository = repository
        self._endpoints = endpoints
        self._gateways = gateways
        self._clock = clock
        self._connector = connector

    @property
    def notice(self) -> str | None:
        """What to say wherever a connection is set up or checked, or None. It refuses nothing."""

        return GOVERNMENT_NOTICE if self._connector and self._connector.in_government else None

    async def list_connections(self, actor: Actor) -> list[AnthropicBillingConnectionView]:
        return [
            anthropic_billing_connection_view(item)
            for item in await self._repository.list_anthropic_billing_connections(actor.tenant_id)
        ]

    async def get(self, actor: Actor, connection_id: str) -> AnthropicBillingConnectionView:
        return anthropic_billing_connection_view(await self.require(actor, connection_id))

    async def require(self, actor: Actor, connection_id: str) -> AnthropicBillingConnection:
        connection = await self._repository.get_anthropic_billing_connection(
            actor.tenant_id, connection_id
        )
        if connection is None:
            raise NotFoundError("Billing connection was not found", details={"id": connection_id})
        return connection

    async def create(
        self, actor: Actor, request: AnthropicBillingConnectionCreate
    ) -> AnthropicBillingConnectionView:
        now = self._clock()
        connection = AnthropicBillingConnection(
            id=new_id("billconn"),
            tenant_id=actor.tenant_id,
            name=request.name,
            sign_in=request.sign_in,
            schedule=BillingSchedule(**request.schedule.model_dump(by_alias=False)),
            created_at=now,
            updated_at=now,
            updated_by=actor.object_id,
        )
        async with self._own_rule(actor.tenant_id, connection.sign_in):
            saved = await self._repository.create_billing_connection(
                connection, self._audit(actor, connection, "Created")
            )
        return anthropic_billing_connection_view(saved)

    async def update(
        self, actor: Actor, connection_id: str, request: AnthropicBillingConnectionUpdate
    ) -> AnthropicBillingConnectionView:
        current = await self._require_version(actor, connection_id, request.version)
        changes: dict[str, Any] = {
            "revision": current.revision + 1,
            "updated_at": self._clock(),
            "updated_by": actor.object_id,
        }
        if request.name is not None:
            changes["name"] = request.name
        if request.schedule is not None:
            # What wasn't sent stays, and so does what the schedule last did.
            changes["schedule"] = current.schedule.model_copy(
                update=request.schedule.model_dump(by_alias=False, exclude_unset=True)
            )
        sign_in = request.sign_in or current.sign_in
        if (sign_in.organization_id, sign_in.workspace_id) != (
            current.sign_in.organization_id, current.sign_in.workspace_id
        ):
            # A month it fetched would then pass for the new workspace's.
            raise ValidationError(
                "A connection stays with its organization and workspace, because the months it "
                "fetched are that workspace's. Add a new connection for another one.",
                details={"field": "signIn.workspaceId"},
            )
        same_sign_in = sign_in == current.sign_in
        if not same_sign_in:
            # The last check was of other settings.
            changes |= {
                "sign_in": sign_in, "status": "untested", "status_message": None, "checked_at": None
            }
        updated = current.model_copy(update=changes)
        # A rule that gateways came to share doesn't stop anyone from turning the schedule off. Each
        # sign-in still looks for that.
        async with bounded_save() if same_sign_in else self._own_rule(actor.tenant_id, sign_in):
            saved = await self._repository.save_billing_connection(
                updated, self._audit(actor, updated, "Updated")
            )
        return anthropic_billing_connection_view(saved)

    async def delete(self, actor: Actor, connection_id: str, *, version: str | None = None) -> None:
        """Forget the connection. What it fetched stays, and so does the rule at Anthropic."""

        current = await self._require_version(actor, connection_id, version)
        await self._repository.delete_billing_connection(
            current, self._audit(actor, current, "Deleted")
        )

    async def check(self, actor: Actor, connection_id: str) -> BillingConnectionCheckResult:
        connection = await self.require(actor, connection_id)
        try:
            connector = await self._ready_connector(connection)
            result = await connector.check(connection.sign_in)
        except DomainError as error:
            result = BillingConnectionCheckResult(
                status="failed", message=error.summary, details=error.details
            )
        checked_at = self._clock()
        notices = [self.notice] if self.notice else []
        result = result.model_copy(
            update={
                "warnings": [*notices, *result.warnings],
                "connection_id": connection.id,
                "scope_summary": f"Workspace {connection.sign_in.workspace_id}",
                "checked_at": checked_at,
            }
        )
        checked = connection.model_copy(
            update={
                "status": result.status,
                "status_message": result.message,
                "checked_at": checked_at,
                "updated_at": checked_at,
                "updated_by": actor.object_id,
            }
        )
        await self._repository.save_billing_connection(
            checked,
            self._audit(actor, checked, "Checked", status=result.status, message=result.message),
        )
        return result

    async def fetch(
        self, connection: AnthropicBillingConnection, run: BillingAcquisitionRun
    ) -> BillingConnectorStepResult:
        connector = await self._ready_connector(connection)
        return await connector.fetch(
            connection.sign_in,
            month=run.source_month,
            scheduled=run.acquisition_kind == "scheduled",
            before_signing_in_again=partial(self._refuse_shared_rule, connection),
        )

    async def one_at_a_time[T](
        self,
        connection: AnthropicBillingConnection,
        operation: Callable[[LeaseRenewer], Awaitable[T]],
    ) -> T:
        """Run a fetch unless this connection has one running, by hand or by schedule."""

        tenant_id, scope = connection.tenant_id, f"billing-fetch:{connection.id}"
        seconds = DEFAULT_BILLING_LEASE_SECONDS
        async with scope_lease(
            self._gateways, tenant_id, scope, busy_message=FETCH_BUSY, attempts=1
        ) as owner:

            async def renew() -> None:
                await self._gateways.renew_scope_lease(
                    tenant_id, scope, owner, lease_seconds=seconds
                )

            return await with_billing_lease_heartbeat(operation, renew, lease_seconds=seconds)

    async def _ready_connector(
        self, connection: AnthropicBillingConnection
    ) -> AnthropicBillingConnector:
        if self._connector is None:
            raise ValidationError("This MOSAIC deployment can't sign in to Anthropic.")
        await self._refuse_shared_rule(connection)
        return self._connector

    async def _refuse_shared_rule(self, connection: AnthropicBillingConnection) -> None:
        problem = await self._shared_rule(
            connection.tenant_id,
            connection.sign_in,
            f"{SCOPE_FIRST} give this connection another rule, one that only MOSAIC's API uses.",
        )
        if problem is not None:
            # Not a conflict, which the schedule would take for a fetch that's still running.
            raise ValidationError(problem, details={"reason": "ruleInUse"})

    async def _shared_rule(
        self, tenant_id: str, sign_in: AnthropicBillingSignIn, instead: str
    ) -> str | None:
        name = await endpoint_with_rule(self._endpoints, tenant_id, sign_in.rule_id)
        if name is None:
            return None
        # An endpoint's name can be empty, and its gateways have the rule all the same.
        endpoint = f"the endpoint {name}" if name.strip() else "an endpoint without a name"
        return (
            f"The gateways of {endpoint} sign in with this rule. A rule that can read "
            f"billing figures can manage the whole Anthropic organization, so {instead}"
        )

    @asynccontextmanager
    async def _own_rule(
        self, tenant_id: str, sign_in: AnthropicBillingSignIn
    ) -> AsyncIterator[None]:
        """Around a save, so no endpoint takes the rule in between."""

        async with rule_lease(self._gateways, tenant_id) as saving:
            problem = await self._shared_rule(
                tenant_id, sign_in, "create one that only MOSAIC's API uses."
            )
            if problem is not None:
                raise ConflictError(
                    problem, details={"field": "signIn.ruleId", "reason": "ruleInUse"}
                )
            async with saving():
                yield

    async def _require_version(
        self, actor: Actor, connection_id: str, version: str | None
    ) -> AnthropicBillingConnection:
        current = await self.require(actor, connection_id)
        if version is not None and not same_version(version, current.etag):
            raise ConflictError(_CHANGED, details={"id": connection_id})
        return current

    @staticmethod
    def _audit(
        actor: Actor, connection: AnthropicBillingConnection, what: str, **details: Any
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=f"pricing.billingConnection{what}",
            resource_type=connection.entity_type,
            resource_id=connection.id,
            actor_object_id=actor.object_id,
            details={
                "name": connection.name,
                "pricingCloud": connection.pricing_cloud,
                **connection.sign_in.model_dump(by_alias=True),
                "revision": connection.revision,
                **details,
            },
        )
