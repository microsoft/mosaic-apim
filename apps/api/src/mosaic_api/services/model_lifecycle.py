"""Compare provider reads, propose exact versions, and save non-executable onboarding drafts.

Reading a provider belongs to a :class:`~mosaic_api.model_lifecycle.LifecycleSource`. Nothing here
parses a provider's response, so another provider needs a new source and no change to this module.
"""

import asyncio
import hashlib
import json
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from itertools import batched
from uuid import UUID

import structlog

from mosaic_api.cost_centers import CostCenterBook
from mosaic_api.domain import (
    AuditEvent,
    Gateway,
    ModelEndpoint,
    ModelProvider,
    Publication,
    VerdictLevel,
    deterministic_id,
    utc_now,
)
from mosaic_api.endpoint_readiness import runtime_access_view
from mosaic_api.environments import EnvironmentCatalog, compatibility_fingerprint, permits
from mosaic_api.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UpstreamError,
    ValidationError,
)
from mosaic_api.integrations.provider_list_source import GOVERNMENT_KEY_MESSAGE, MODEL_LISTS
from mosaic_api.model_deployments import DeploymentModelRef
from mosaic_api.model_lifecycle import (
    DISCOVERY_RULES_REVISION,
    CatalogChange,
    CatalogListing,
    ContextStatus,
    DiscoveryHead,
    DiscoveryPath,
    DiscoveryRow,
    DiscoveryRun,
    DiscoverySource,
    LifecycleDeployment,
    LifecyclePool,
    LifecyclePublication,
    LifecycleRecord,
    LifecycleSource,
    ObservedDeployment,
    ProposalContext,
    ProposalContextUpdate,
    ProposalDetail,
    ProposalList,
    ProposalSummary,
    SavedProposalContext,
)
from mosaic_api.model_pools import ModelPool
from mosaic_api.repositories import (
    CostCenterRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import (
    LEASED_CHECK_SECONDS,
    LEASED_WRITE_SECONDS,
    OUTLAST_LEASE_ATTEMPTS,
    SCOPE_LEASE_ATTEMPTS,
    ScopeBusyError,
    keep_lease,
    model_list_scope,
    scope_lease,
)

logger = structlog.get_logger()

DiscoveryListener = Callable[[ModelEndpoint, DiscoveryRun, list[DiscoveryRow]], Awaitable[None]]

_TIMEOUT = timedelta(minutes=5)
# A publisher that only one side names isn't a conflict. These two must be equal: they say where a
# customer's own model came from, so a missing value means a different model.
_ORIGIN_FIELDS = ("source", "source_account")

_AZURE_KEY_REASON = (
    "MOSAIC reads an Azure account's catalog through its resource ID. This endpoint was registered "
    "with an API key, so its deployments are declared instead."
)
# Why an endpoint no source reads has no discovery.
_UNSUPPORTED_REASONS = {
    ModelProvider.AZURE_OPENAI: _AZURE_KEY_REASON,
    ModelProvider.AZURE_AI_FOUNDRY: _AZURE_KEY_REASON,
    ModelProvider.AWS_BEDROCK: (
        "MOSAIC reads AWS's model list with the AWS role that renews an endpoint's key, and it "
        "can't renew this one's. Declare the model IDs to serve instead."
    ),
    ModelProvider.GOOGLE_VERTEX: (
        "MOSAIC doesn't read Google Vertex AI's model list. Declare the model IDs to serve instead."
    ),
    ModelProvider.OPENAI_COMPATIBLE: (
        "MOSAIC never contacts an OpenAI-compatible endpoint. Declare the model IDs to serve "
        "instead."
    ),
}


def unsupported_reason(endpoint: ModelEndpoint) -> str:
    if (
        endpoint.provider in MODEL_LISTS
        and endpoint.uses_backend_key()
        and endpoint.azure_cloud == "government"
    ):
        return GOVERNMENT_KEY_MESSAGE
    return _UNSUPPORTED_REASONS.get(
        endpoint.provider, "MOSAIC can't read this endpoint's model catalog."
    )


Confirm = Callable[[], Awaitable[None]]


_TIMED_OUT = {
    "status": "interrupted",
    "findings": ["The read timed out. Start a new discovery."],
}


class _ReadOutdated(ConflictError):
    """What was read may no longer be used, because the endpoint changed since."""


def _unaudited(rows: Sequence[DiscoveryRow]) -> tuple[list[LifecycleRecord], None]:
    return list(rows), None


def _not_used(run: DiscoveryRun, outdated: _ReadOutdated) -> DiscoveryRun:
    return run.model_copy(update={"status": "failed", "findings": [outdated.message]})


def _digest(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _triple(model: DeploymentModelRef) -> tuple[str, str, str]:
    return model.model_format, model.model_name, model.model_version


def _model_key(model: DeploymentModelRef) -> tuple[str, str]:
    return model.model_format.casefold(), model.model_name.casefold()


def _added_skus(old: DiscoveryRow, new: DiscoveryRow) -> list[str]:
    """Types this version gained, kept from read to read until it loses them again.

    A read from before MOSAIC recorded types says nothing about them, so it adds none.
    """
    if old.sku_names is None or new.sku_names is None:
        return []
    before = {name.casefold() for name in old.sku_names}
    kept = {name.casefold() for name in old.added_sku_names}
    return [
        name for name in new.sku_names if name.casefold() not in before or name.casefold() in kept
    ]


def _same_model(left: DeploymentModelRef, right: DeploymentModelRef) -> bool:
    return (
        left.model_publisher is None
        or right.model_publisher is None
        or left.model_publisher == right.model_publisher
    ) and all(getattr(left, field) == getattr(right, field) for field in _ORIGIN_FIELDS)


def _could_match(left: DeploymentModelRef, right: DeploymentModelRef) -> bool:
    return all(
        getattr(left, field) is None
        or getattr(right, field) is None
        or getattr(left, field) == getattr(right, field)
        for field in ("model_publisher", *_ORIGIN_FIELDS)
    )


def _with_declarations(endpoint: ModelEndpoint, row: DiscoveryRow) -> DiscoveryRow:
    """The row beside what is declared now. A declaration needs no new read to count."""

    if not endpoint.uses_backend_key():
        return row
    reached_by = {row.model.model_name, *row.profiles}
    return row.model_copy(
        update={
            "deployments": [
                LifecycleDeployment(name=item.deployment_name)
                for item in endpoint.declared_deployments
                if item.deployment_name in reached_by
            ]
        }
    )


def _withdrawn_declaration(endpoint: ModelEndpoint, row: DiscoveryRow) -> bool:
    """Whether a row was only ever a declaration, and an administrator has since removed it."""

    return (
        row.change == "deploymentOnly"
        and endpoint.uses_backend_key()
        and endpoint.declared(row.model.model_name) is None
    )


def _head_id(endpoint: ModelEndpoint, source: DiscoverySource) -> str:
    return deterministic_id(
        "discoveryhead",
        endpoint.tenant_id,
        endpoint.id,
        source.registration_at.isoformat(),
        source.account_scope,
        source.cloud,
        source.connection_id or "",
    )


def _proposal_id(run: DiscoveryRun, model: DeploymentModelRef) -> str:
    return deterministic_id(
        "modelproposal",
        run.tenant_id,
        run.endpoint_id,
        run.source.registration_at.isoformat(),
        run.source.account_scope,
        run.source.cloud,
        str(run.source.provider),
        _digest(model.model_dump(mode="json")),
    )


def compare_reading(
    run: DiscoveryRun,
    catalog: list[CatalogListing],
    deployments: list[ObservedDeployment],
    baseline: list[DiscoveryRow],
    *,
    first: bool,
) -> tuple[list[DiscoveryRow], list[str], bool]:
    """Compare one complete read with the last. Returns rows, findings, and whether it's usable."""
    previous = {row.proposal_id: row for row in baseline}
    known_models = {_model_key(row.model) for row in baseline}
    current: dict[str, DiscoveryRow] = {}
    by_triple: dict[tuple[str, str, str], list[DiscoveryRow]] = defaultdict(list)

    def row(model: DeploymentModelRef, *, listed: bool, change: CatalogChange) -> DiscoveryRow:
        proposal_id = _proposal_id(run, model)
        return DiscoveryRow(
            id=deterministic_id("discoveryrow", run.id, proposal_id),
            tenant_id=run.tenant_id,
            endpoint_id=run.endpoint_id,
            run_id=run.id,
            proposal_id=proposal_id,
            model=model,
            listed=listed,
            change=change,
        )

    for listing in catalog:
        candidate = row(listing.model, listed=True, change="baseline" if first else "new")
        if candidate.proposal_id in current:
            return [], ["The catalog repeated an exact version. Review it manually."], False
        candidate.lifecycle_status = listing.lifecycle_status
        candidate.catalog_digest = listing.facts_digest
        candidate.capabilities = listing.capabilities
        candidate.sku_names = listing.sku_names
        candidate.is_default_version = listing.is_default_version
        candidate.display_name = listing.display_name
        candidate.released_on = listing.released_on
        candidate.deprecated_on = listing.deprecated_on
        candidate.retires_on = listing.retires_on
        candidate.profiles = listing.profiles
        old = previous.get(candidate.proposal_id)
        if old is not None and old.listed:
            if old.catalog_digest != candidate.catalog_digest:
                candidate.change = "changed"
            elif old.change in {"new", "changed"}:
                candidate.change = old.change
            else:
                candidate.change = "unchanged"
            candidate.introduces = old.introduces if candidate.change == "new" else None
            candidate.added_sku_names = _added_skus(old, candidate)
            candidate.retirement_added = candidate.retires_on is not None and (
                old.retires_on is None or old.retirement_added
            )
        elif candidate.change == "new":
            known = _model_key(listing.model) in known_models
            candidate.introduces = "version" if known else "model"
        current[candidate.proposal_id] = candidate
        by_triple[_triple(listing.model)].append(candidate)

    listed_profiles = {profile for listing in catalog for profile in listing.profiles}
    for old in previous.values():
        if old.change == "deploymentOnly" and old.model.model_name in listed_profiles:
            # It was only a declaration, and the list now says which model it reaches.
            continue
        if old.proposal_id not in current:
            missing = row(
                old.model,
                listed=False,
                change="deploymentOnly" if old.change == "deploymentOnly" else "unlisted",
            )
            missing.display_name = old.display_name
            # Still says what a declared profile used to reach, unless the list says it moved.
            missing.profiles = [item for item in old.profiles if item not in listed_profiles]
            current[missing.proposal_id] = missing
            by_triple[_triple(old.model)].append(missing)

    findings: list[str] = []
    unknown_deployment = False
    seen_names: set[str] = set()
    for deployment in deployments:
        if deployment.name.casefold() in seen_names:
            return [], ["The account repeated a deployment name. Review it manually."], False
        seen_names.add(deployment.name.casefold())
        model = deployment.model
        if model is None:
            unknown_deployment = True
            continue
        routed = [item for item in current.values() if deployment.name in item.profiles]
        if routed:
            for item in routed:
                item.deployments.append(LifecycleDeployment(name=deployment.name))
            continue
        possible = [item for item in by_triple[_triple(model)] if _could_match(model, item.model)]
        if len(possible) > 1 or any(not _same_model(model, item.model) for item in possible):
            for item in possible:
                item.deployment_unconfirmed = True
            message = "Some deployments could not be matched to an exact catalog source."
            if message not in findings:
                findings.append(message)
            continue
        match = possible[0] if possible else row(model, listed=False, change="deploymentOnly")
        if not possible:
            current[match.proposal_id] = match
            by_triple[_triple(model)].append(match)
        match.deployments.append(
            LifecycleDeployment(
                name=deployment.name,
                provisioning_state=deployment.provisioning_state,
            )
        )

    if unknown_deployment:
        findings.append(
            "Some deployments lack exact model identity. Review missing matches manually."
        )
        for candidate in current.values():
            candidate.deployment_unconfirmed = True
    for candidate in current.values():
        candidate.deployments.sort(key=lambda item: item.name.casefold())
    return list(current.values()), findings, True


@dataclass(frozen=True)
class _Estate:
    """What drafts and version facts refer to, read once for one response."""

    environments: EnvironmentCatalog
    gateways: dict[str, Gateway]
    cost_centers: CostCenterBook
    publications: list[Publication]
    pools: list[ModelPool]


class ModelLifecycleService:
    def __init__(
        self,
        repository: ModelEndpointRepository,
        *,
        gateways: GatewayRepository,
        environments: EnvironmentRepository,
        cost_centers: CostCenterRepository,
        sources: Sequence[LifecycleSource],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._gateways = gateways
        self._environments = environments
        self._cost_centers = cost_centers
        self._sources = tuple(sources)
        self._clock = clock
        self._listeners: list[DiscoveryListener] = []

    def add_listener(self, listener: DiscoveryListener) -> None:
        """Call ``listener`` after each complete read is saved, whoever asked for the read."""
        self._listeners.append(listener)

    def path(self, endpoint: ModelEndpoint) -> DiscoveryPath | None:
        """How MOSAIC would read this endpoint, or None if it can't."""
        source = self._source(endpoint)
        if source is None:
            return None
        return DiscoveryPath(source.kind, source.describe(endpoint).cloud)

    async def latest_reads(
        self, endpoint: ModelEndpoint
    ) -> tuple[DiscoveryRun | None, DiscoveryRun | None]:
        """The last attempt and the last complete read, without reading the provider."""
        _, latest, complete, _ = await self._snapshot(endpoint)
        return latest, complete

    async def rows(self, endpoint: ModelEndpoint, run: DiscoveryRun) -> list[DiscoveryRow]:
        return await self._repository.list_discovery_rows(endpoint.tenant_id, run.id)

    def _source(self, endpoint: ModelEndpoint) -> LifecycleSource | None:
        return next((item for item in self._sources if item.supports(endpoint)), None)

    def _described(self, endpoint: ModelEndpoint) -> DiscoverySource:
        source = self._source(endpoint)
        if source is None:
            raise NotFoundError("Discovery is not supported for this endpoint")
        return source.describe(endpoint)

    async def _estate(self, endpoint: ModelEndpoint) -> _Estate:
        tenant = endpoint.tenant_id
        environments, gateways, centers, publications, pools = await asyncio.gather(
            load_environment_catalog(self._environments, tenant),
            self._gateways.list_gateways(tenant),
            self._cost_centers.list_cost_centers(tenant),
            self._gateways.list_publications(tenant),
            self._gateways.list_model_pools(tenant),
        )
        return _Estate(
            environments=environments,
            gateways={item.id: item for item in gateways},
            cost_centers=CostCenterBook(tenant, centers, None),
            publications=[item for item in publications if item.model_endpoint_id == endpoint.id],
            pools=[item for item in pools if endpoint.id in item.member_endpoint_ids()],
        )

    async def _endpoint(self, actor: Actor, endpoint_id: str) -> ModelEndpoint:
        endpoint = await self._repository.get_endpoint(actor.tenant_id, endpoint_id)
        if endpoint is None:
            raise NotFoundError("Model endpoint not found")
        return endpoint

    async def _head(self, endpoint: ModelEndpoint) -> DiscoveryHead | None:
        return await self._repository.get_lifecycle(
            DiscoveryHead, endpoint.tenant_id, _head_id(endpoint, self._described(endpoint))
        )

    async def _run(self, endpoint: ModelEndpoint, run_id: str | None) -> DiscoveryRun | None:
        if not run_id or not run_id.startswith("discoveryrun_"):
            return None
        run = await self._repository.get_lifecycle(DiscoveryRun, endpoint.tenant_id, run_id)
        source = self._described(endpoint)
        if (
            run is None
            or run.endpoint_id != endpoint.id
            or run.source.registration_at != source.registration_at
            or run.source.account_scope != source.account_scope
            or run.source.cloud != source.cloud
            or run.source.connection_id != source.connection_id
        ):
            return None
        return run

    def _run_view(self, run: DiscoveryRun | None) -> DiscoveryRun | None:
        if run and run.status == "running" and self._clock() - run.started_at >= _TIMEOUT:
            return run.model_copy(
                update={
                    "status": "interrupted",
                    "findings": ["The read did not finish. Start a new discovery to retry."],
                }
            )
        return run

    async def get_run(self, actor: Actor, endpoint_id: str, run_id: str) -> DiscoveryRun:
        endpoint = await self._endpoint(actor, endpoint_id)
        run = self._run_view(await self._run(endpoint, run_id)) if self._source(endpoint) else None
        if run is None:
            raise NotFoundError("Discovery run not found")
        return run

    @staticmethod
    def _audit(actor: Actor, action: str, resource_id: str, event_key: str) -> AuditEvent:
        return AuditEvent(
            id=deterministic_id("audit", actor.tenant_id, action, event_key),
            tenant_id=actor.tenant_id,
            actor_object_id=actor.object_id,
            action=action,
            resource_type="modelLifecycle",
            resource_id=resource_id,
        )

    async def discover(self, actor: Actor, endpoint_id: str, request_id: UUID) -> DiscoveryRun:
        endpoint = await self._endpoint(actor, endpoint_id)
        reader = self._source(endpoint)
        if reader is None:
            raise ValidationError(unsupported_reason(endpoint))
        reader.admit(actor, endpoint)
        source = reader.describe(endpoint)
        head_id = _head_id(endpoint, source)
        run_id = deterministic_id(
            "discoveryrun",
            actor.tenant_id,
            endpoint.id,
            source.registration_at.isoformat(),
            str(request_id),
        )
        head = await self._head(endpoint)
        existing = await self._repository.get_lifecycle(DiscoveryRun, actor.tenant_id, run_id)
        if existing is not None:
            return await self._retry(endpoint, run_id)
        latest = self._run_view(await self._run(endpoint, head.latest_run_id)) if head else None
        if latest and latest.status == "running":
            raise ConflictError("Discovery is already running for this endpoint")
        run = DiscoveryRun(
            id=run_id,
            tenant_id=actor.tenant_id,
            endpoint_id=endpoint_id,
            request_id=request_id,
            actor_object_id=actor.object_id,
            source=source,
            started_at=self._clock(),
        )
        next_head = DiscoveryHead(
            id=head_id,
            etag=head.etag if head else None,
            tenant_id=actor.tenant_id,
            endpoint_id=endpoint_id,
            latest_run_id=run_id,
            complete_run_id=head.complete_run_id if head else None,
        )
        try:
            await self._save(endpoint, lambda: ([run, next_head], None))
        except ConflictError:
            if await self._repository.get_lifecycle(DiscoveryRun, actor.tenant_id, run_id):
                return await self._retry(endpoint, run_id)
            raise

        # Compare-and-swap the claimed head on completion. A timed-out worker can neither
        # publish its staged rows nor overwrite a newer explicit discovery.
        claimed_head = await self._head(endpoint)
        claimed_run = await self._run(endpoint, run_id)
        if not claimed_head or claimed_head.latest_run_id != run_id or not claimed_run:
            raise ConflictError("Discovery was superseded; reload the endpoint")
        try:
            return await self._read_claimed(
                actor, endpoint, reader, claimed_run.model_copy(), claimed_head
            )
        except DomainError as error:
            closed = (
                await self._close(actor, claimed_run, error)
                if endpoint.uses_backend_key()
                else None
            )
            if closed is not None and isinstance(error, ScopeBusyError):
                return closed
            raise

    async def _close(
        self, actor: Actor, claimed: DiscoveryRun, error: DomainError
    ) -> DiscoveryRun | None:
        """End a run that couldn't be finished, so it doesn't block the next one until its deadline.

        This takes no lease, because it may be the lease that couldn't be had. It only replaces the
        run saved when the read started, and is refused if that changed or is gone. So it can't
        overtake a finished read, or leave anything behind for a removed endpoint.
        """

        now = self._clock()
        run = claimed.model_copy(
            update={
                "status": "interrupted",
                "findings": [
                    "Someone else was changing this endpoint for too long, so MOSAIC saved nothing "
                    "from this read. Start a new discovery."
                    if isinstance(error, ScopeBusyError)
                    else error.message
                ],
                "completed_at": now,
                "updated_at": now,
            }
        )
        audit = self._audit(actor, "modelDiscovery.interrupted", run.endpoint_id, run.id)
        try:
            await self._repository.save_lifecycle([run], audit)
        except DomainError:
            return None
        return run

    async def _read_claimed(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        reader: LifecycleSource,
        run: DiscoveryRun,
        claimed_head: DiscoveryHead,
    ) -> DiscoveryRun:
        """Read the provider for a run that has been claimed, and save how it went."""

        endpoint_id = endpoint.id
        rows: list[DiscoveryRow] = []
        confirm: Confirm | None = None
        try:
            async with asyncio.timeout(_TIMEOUT.total_seconds()):
                run, rows, confirm = await self._collect(
                    actor, reader, endpoint, run, claimed_head.complete_run_id
                )
                for chunk in batched(rows, 40):
                    await self._save(
                        endpoint, partial(_unaudited, chunk), confirm=confirm, started=True
                    )
        except _ReadOutdated as outdated:
            run = _not_used(run, outdated)
        except TimeoutError:
            run = run.model_copy(update=_TIMED_OUT)
        current = await self._endpoint(actor, endpoint_id)
        if (
            self._source(current) is None
            or _head_id(current, self._described(current)) != claimed_head.id
        ):
            raise ConflictError("The endpoint registration or connection changed during discovery")

        async def finish(run: DiscoveryRun, confirm: Confirm | None = None) -> DiscoveryRun:
            finished = run

            def as_of_now() -> tuple[list[LifecycleRecord], AuditEvent]:
                # Decided once it can be saved: waiting for that can take a read past its deadline.
                nonlocal finished
                now = self._clock()
                changes: dict[str, object] = {"completed_at": now, "updated_at": now}
                if run.status == "complete" and now - run.started_at >= _TIMEOUT:
                    changes |= _TIMED_OUT
                finished = run.model_copy(update=changes)
                promoted = {"complete_run_id": run.id} if finished.status == "complete" else {}
                return (
                    [finished, claimed_head.model_copy(update={"updated_at": now, **promoted})],
                    self._audit(actor, f"modelDiscovery.{finished.status}", endpoint_id, run.id),
                )

            await self._save(endpoint, as_of_now, confirm=confirm, started=True)
            return finished

        try:
            run = await finish(run, confirm if run.status == "complete" else None)
        except _ReadOutdated as outdated:
            # The last complete read stays the one that's shown.
            run = await finish(_not_used(run, outdated))
        if run.status == "complete":
            for listener in self._listeners:
                try:
                    await listener(current, run, rows)
                except Exception:
                    # The read stands. A listener works from saved rows, so the next one catches up.
                    logger.exception("model_discovery_listener_failed", run_id=run.id)
        return run

    async def _retry(self, endpoint: ModelEndpoint, run_id: str) -> DiscoveryRun:
        run = self._run_view(await self._run(endpoint, run_id))
        if run is None:
            raise ConflictError("This discovery request belongs to a different source connection")
        return run

    async def _collect(
        self,
        actor: Actor,
        reader: LifecycleSource,
        endpoint: ModelEndpoint,
        run: DiscoveryRun,
        baseline_id: str | None,
    ) -> tuple[DiscoveryRun, list[DiscoveryRow], Confirm | None]:
        try:
            reading = await reader.read(actor, endpoint)
        except DomainError as exc:
            return run.model_copy(update={"status": "failed", "findings": [exc.message]}), [], None
        run.source = reading.source
        catalog, deployments = reading.catalog, reading.deployments
        if catalog is not None:
            run.catalog_observed_at = reading.observed_at
        if deployments is not None:
            run.deployments_observed_at = reading.observed_at
        if catalog is None or deployments is None:
            run.status = "failed" if catalog is None and deployments is None else "partial"
            run.findings = [
                f"{section}: {error}"
                for section, error in (
                    ("Catalog read", reading.catalog_error),
                    ("Deployment read", reading.deployment_error),
                )
                if error
            ]
            return run, [], None
        baseline_run = await self._run(endpoint, baseline_id)
        # Account kind/region changes start a new baseline, not a bulk disappearance.
        same_source = bool(
            baseline_run
            and baseline_run.source.provider == run.source.provider
            and baseline_run.source.location == run.source.location
            and baseline_run.source.read_as == run.source.read_as
            and baseline_run.rules_revision == run.rules_revision
        )
        baseline = (
            await self._repository.list_discovery_rows(endpoint.tenant_id, baseline_id)
            if baseline_id and same_source
            else []
        )
        rows, findings, complete = compare_reading(
            run, catalog, deployments, baseline, first=not same_source
        )
        run.status = "complete" if complete else "partial"
        run.findings = [*reading.notes, *findings]
        return run, rows, reading.confirm

    async def _save(
        self,
        endpoint: ModelEndpoint,
        records: Callable[[], tuple[list[LifecycleRecord], AuditEvent | None]],
        *,
        confirm: Confirm | None = None,
        started: bool = False,
    ) -> None:
        """Save discovery records, unless they'd outlive an endpoint reached with a key.

        Removing such an endpoint holds the same lease while it deletes them. So a save comes before
        that and is deleted, or finds the endpoint gone and saves nothing. Turning its list reading
        on or off holds the lease too, so ``confirm`` can't be overtaken by that before the save.
        Each step has a limit, and the lease is renewed just before the write.

        ``records`` is called once they can be saved. A read that has ``started`` waits longer than
        one lease can last, so it's rarely lost to someone else's change.
        """

        if not endpoint.uses_backend_key():
            await self._repository.save_lifecycle(*records())
            return
        tenant_id, scope = endpoint.tenant_id, model_list_scope(endpoint.id)
        async with scope_lease(
            self._gateways,
            tenant_id,
            scope,
            busy_message="Someone is removing this endpoint or saving its model list. Try again.",
            attempts=OUTLAST_LEASE_ATTEMPTS if started else SCOPE_LEASE_ATTEMPTS,
        ) as owner:
            try:
                async with asyncio.timeout(LEASED_CHECK_SECONDS):
                    current = await self._repository.get_endpoint(tenant_id, endpoint.id)
                    gone = current is None or current.created_at != endpoint.created_at
                    if confirm is not None and not gone:
                        await confirm()
                if not gone:
                    await keep_lease(self._gateways, tenant_id, scope, owner)
            except (DomainError, TimeoutError) as error:
                message = (
                    error.message
                    if isinstance(error, DomainError)
                    else "MOSAIC couldn't check the endpoint in time, so it saved nothing."
                )
                raise (
                    _ReadOutdated(message) if confirm is not None else ConflictError(message)
                ) from None
            if gone:
                raise NotFoundError("The endpoint was removed, so MOSAIC saved nothing more for it")
            try:
                async with asyncio.timeout(LEASED_WRITE_SECONDS):
                    await self._repository.save_lifecycle(*records())
            except TimeoutError:
                raise UpstreamError(
                    "MOSAIC couldn't tell whether this was saved in time. Reload the page."
                ) from None

    async def _snapshot(
        self, endpoint: ModelEndpoint
    ) -> tuple[
        DiscoveryHead | None,
        DiscoveryRun | None,
        DiscoveryRun | None,
        bool,
    ]:
        head = await self._head(endpoint)
        if not head:
            return None, None, None, False
        latest = self._run_view(await self._run(endpoint, head.latest_run_id))
        complete = await self._run(endpoint, head.complete_run_id)
        current = bool(
            latest
            and complete
            and latest.id == complete.id
            and complete.status == "complete"
            and complete.rules_revision == DISCOVERY_RULES_REVISION
            # An earlier AWS role's list is still shown, but nothing new is drafted from it.
            and complete.source.read_as == self._described(endpoint).read_as
        )
        return head, latest, complete, current

    async def _context(self, row: DiscoveryRow) -> SavedProposalContext | None:
        return await self._repository.get_lifecycle(
            SavedProposalContext,
            row.tenant_id,
            row.proposal_id,
        )

    def _summary(
        self,
        endpoint: ModelEndpoint,
        evidence: DiscoveryRun,
        row: DiscoveryRow,
        context: SavedProposalContext | None,
        estate: _Estate,
        *,
        current: bool,
    ) -> ProposalSummary:
        # A draft is judged against what was read, then shown beside what is declared now.
        status = self._context_status(endpoint, evidence, row, context, estate, current=current)
        row = _with_declarations(endpoint, row)
        names = {deployment.name.casefold() for deployment in row.deployments}
        pools = []
        for pool in estate.pools if names else []:
            members = [
                (model, member)
                for model in pool.models
                for member in model.members
                if member.model_endpoint_id == endpoint.id
                and member.deployment_name.casefold() in names
            ]
            if members:
                owned = pool.owned_backends()
                pools.append(
                    LifecyclePool(
                        id=pool.id,
                        display_name=pool.display_name,
                        gateway_id=pool.gateway_id,
                        drained=all(member.drained for _, member in members),
                        # A backend alone isn't enough: an interrupted first apply leaves one.
                        serves_model=any(
                            member.backend_name in owned
                            and not member.drained
                            and pool.serves_model(model.id)
                            for model, member in members
                        ),
                    )
                )
        return ProposalSummary(
            id=row.proposal_id,
            model=row.model,
            listed=row.listed,
            change=row.change,
            lifecycle_status=row.lifecycle_status,
            deployment_status=(
                "observed"
                if row.deployments
                else "unconfirmed"
                if row.deployment_unconfirmed
                else "notObserved"
            ),
            deployments=row.deployments,
            publications=[
                LifecyclePublication(
                    gateway_id=publication.gateway_id,
                    deployment_name=publication.deployment_name,
                    status=str(publication.status),
                    applied_api_recorded=publication.has_applied_api(),
                )
                for publication in estate.publications
                if publication.deployment_name.casefold() in names
            ],
            pools=sorted(pools, key=lambda pool: pool.display_name.casefold()),
            context_revision=context.revision if context else 0,
            context_status=status,
            display_name=row.display_name,
            released_on=row.released_on,
            deprecated_on=row.deprecated_on,
            retires_on=row.retires_on,
            retirement_added=row.retirement_added,
            profiles=row.profiles,
        )

    def _context_status(
        self,
        endpoint: ModelEndpoint,
        evidence: DiscoveryRun,
        row: DiscoveryRow,
        context: SavedProposalContext | None,
        estate: _Estate,
        *,
        current: bool,
    ) -> ContextStatus:
        if context is None:
            return "notSaved"
        _, _, fingerprint = self._context_facts(endpoint, context.context, estate)
        if (
            not current
            or self._evidence_digest(evidence, row) != context.evidence_digest
            or fingerprint != context.context_digest
        ):
            return "outOfDate"
        if None in (context.context.environment, context.context.gateway_id):
            return "incomplete"
        return "recorded"

    async def list_proposals(self, actor: Actor, endpoint_id: str) -> ProposalList:
        endpoint = await self._endpoint(actor, endpoint_id)
        if self._source(endpoint) is None:
            return ProposalList(supported=False, unsupported_reason=unsupported_reason(endpoint))
        _, latest, complete, current = await self._snapshot(endpoint)
        items = []
        if complete:
            rows, contexts, estate = await asyncio.gather(
                self._repository.list_discovery_rows(actor.tenant_id, complete.id),
                self._repository.list_proposal_contexts(actor.tenant_id, endpoint.id),
                self._estate(endpoint),
            )
            by_id = {context.id: context for context in contexts}
            items = [
                self._summary(
                    endpoint, complete, row, by_id.get(row.proposal_id), estate, current=current
                )
                for row in rows
                if not _withdrawn_declaration(endpoint, row)
            ]
            items.sort(
                key=lambda item: (
                    item.change not in {"new", "changed"},
                    item.model.model_name.casefold(),
                    item.model.model_version,
                    item.id,
                )
            )
        return ProposalList(
            supported=True,
            latest_attempt=latest,
            last_complete=complete,
            evidence_current=current,
            items=items,
        )

    async def _exact(
        self,
        actor: Actor,
        endpoint_id: str,
        proposal_id: str,
    ) -> tuple[ModelEndpoint, DiscoveryHead, DiscoveryRun, DiscoveryRow, bool]:
        endpoint = await self._endpoint(actor, endpoint_id)
        if self._source(endpoint) and proposal_id.startswith("modelproposal_"):
            head, _, evidence, current = await self._snapshot(endpoint)
            if head and evidence:
                row = await self._repository.get_lifecycle(
                    DiscoveryRow,
                    actor.tenant_id,
                    deterministic_id("discoveryrow", evidence.id, proposal_id),
                )
                if row and row.endpoint_id == endpoint.id and row.run_id == evidence.id:
                    return endpoint, head, evidence, row, current
        raise NotFoundError("Model discovery proposal not found")

    @staticmethod
    def _evidence_digest(run: DiscoveryRun, row: DiscoveryRow) -> str:
        return _digest(
            {
                "source": run.source.model_dump(mode="json"),
                "rules": run.rules_revision,
                "catalog": row.catalog_digest,
                "listed": row.listed,
                "deployments": [item.model_dump(mode="json") for item in row.deployments],
                "deploymentUnconfirmed": row.deployment_unconfirmed,
            }
        )

    @staticmethod
    def _context_facts(
        endpoint: ModelEndpoint, context: ProposalContext, estate: _Estate
    ) -> tuple[list[str], list[str], str]:
        catalog = estate.environments
        environment = next((e for e in catalog.environments if e.key == context.environment), None)
        gateway = estate.gateways.get(context.gateway_id or "")
        centers = [estate.cost_centers.get(item) for item in context.cost_center_ids]
        notes: list[str] = []
        blockers: list[str] = []
        if context.environment is not None and environment is None:
            blockers.append("The intended environment no longer exists.")
        if context.gateway_id and (gateway is None or gateway.azure_cloud != endpoint.azure_cloud):
            blockers.append("The intended gateway is missing or in a different Azure cloud.")
        if None in centers:
            blockers.append("An intended cost center no longer exists.")
        if gateway is not None:
            if context.environment and gateway.environment != context.environment:
                blockers.append("The gateway is not classified in the intended environment.")
            verdict = permits(catalog, gateway.environment, endpoint.environment)
            (blockers if verdict.level == VerdictLevel.BLOCKED else notes).append(
                f"Gateway and endpoint environments: {verdict.reason}"
            )
        if environment and environment.production:
            notes.append("Production controls still apply in any future reviewed workflow.")
        setup = {item.id: str(item.setup_state) for item in centers if item is not None}
        fingerprint = _digest(
            {
                "input": context.model_dump(mode="json"),
                "endpointEnvironment": endpoint.environment,
                "compatibility": (
                    compatibility_fingerprint(catalog, gateway.environment, endpoint.environment)
                    if gateway
                    else None
                ),
                "costCenterSetup": setup,
                "notes": notes,
                "blockers": blockers,
            }
        )
        # Outside the fingerprint: a draft for every cost center stays current when one is added.
        chosen = estate.cost_centers.by_id.values() if context.all_cost_centers else centers
        waiting = sorted(
            item.name
            for item in chosen
            if item is not None and item.setup_state == "setupRequired"
        )
        if waiting:
            notes = [*notes, f"Still needs setup before anyone gets access: {', '.join(waiting)}."]
        return notes, blockers, fingerprint

    async def get_proposal(
        self, actor: Actor, endpoint_id: str, proposal_id: str
    ) -> ProposalDetail:
        endpoint, _, evidence, row, current = await self._exact(actor, endpoint_id, proposal_id)
        context, estate = await asyncio.gather(self._context(row), self._estate(endpoint))
        detail = ProposalDetail(
            **self._summary(
                endpoint, evidence, row, context, estate, current=current
            ).model_dump(),
            evidence=evidence,
            evidence_digest=self._evidence_digest(evidence, row),
            evidence_current=current,
            saved_context=context,
        )
        if context:
            notes, blockers, _ = self._context_facts(endpoint, context.context, estate)
            detail.context_notes = [*blockers, *notes]
            runtime = next(
                (
                    item
                    for item in endpoint.runtime_access
                    if item.gateway_id == context.context.gateway_id
                ),
                None,
            )
            if runtime is not None:
                view = runtime_access_view(runtime)
                detail.runtime_freshness = str(view.freshness)
                detail.runtime_checked_at = view.checked_at
                detail.runtime_rules_revision = view.rules_revision
        return detail

    async def save_context(
        self,
        actor: Actor,
        endpoint_id: str,
        proposal_id: str,
        payload: ProposalContextUpdate,
    ) -> ProposalDetail:
        endpoint, head, evidence, row, current = await self._exact(actor, endpoint_id, proposal_id)
        old = await self._context(row)
        context = ProposalContext(
            environment=payload.environment,
            gateway_id=payload.gateway_id,
            all_cost_centers=payload.all_cost_centers,
            cost_center_ids=payload.cost_center_ids,
        )
        digest = self._evidence_digest(evidence, row)
        if (
            not current
            or payload.evidence_run_id != evidence.id
            or payload.evidence_digest != digest
        ):
            raise ConflictError("Evidence changed or is incomplete; refresh and review it again")
        _, blockers, fingerprint = self._context_facts(
            endpoint, context, await self._estate(endpoint)
        )
        if blockers:
            raise ValidationError(" ".join(blockers))
        revision = old.revision if old else 0
        if old and (
            old.context == context
            and old.context_digest == fingerprint
            and old.evidence_digest == digest
        ):
            if payload.expected_revision in {revision, revision - 1}:
                return await self.get_proposal(actor, endpoint_id, proposal_id)
        if payload.expected_revision != revision:
            raise ConflictError("Someone changed this proposal context; reload before saving")
        saved = SavedProposalContext(
            id=row.proposal_id,
            tenant_id=actor.tenant_id,
            endpoint_id=endpoint_id,
            etag=old.etag if old else None,
            actor_object_id=actor.object_id,
            revision=revision + 1,
            context=context,
            context_digest=fingerprint,
            evidence_run_id=evidence.id,
            evidence_digest=digest,
        )
        audit = self._audit(
            actor, "modelProposal.contextSaved", saved.id, f"{saved.id}:{saved.revision}"
        )

        async def still_current() -> None:
            """Under the lease, because reading can be turned on for another role until then."""

            now = await self._endpoint(actor, endpoint_id)
            _, _, complete, usable = await self._snapshot(now)
            if not usable or complete is None or complete.id != evidence.id:
                raise ConflictError(
                    "Evidence changed or is incomplete; refresh and review it again"
                )

        await self._save(endpoint, lambda: ([saved, head], audit), confirm=still_current)
        return await self.get_proposal(actor, endpoint_id, proposal_id)
