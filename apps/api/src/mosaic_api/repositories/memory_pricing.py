from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

from mosaic_api.billing_pricing import (
    AnthropicBillingConnection,
    AnyBillingConnection,
    BillingAcquisitionRun,
    BillingConnection,
    BillingEvidenceChunk,
    BillingPublication,
)
from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.pricing import EndpointPricing, PriceVersion
from mosaic_api.pricing_catalog import (
    CatalogActivation,
    CatalogChunk,
    CatalogDraft,
    CatalogHead,
    CatalogManifest,
    CatalogUpdateCheck,
    content_hash,
)

ENDPOINT_PRICING_CHANGED = "Pricing for this endpoint changed; reload it and try again"
BILLING_CONNECTION_CHANGED = "The billing connection changed; reload it and try again"
BILLING_RUN_CHANGED = "The billing acquisition run changed; reload it and try again"


class InMemoryPricingRepository:
    """Administrator-authored prices for local runs and tests. Every read returns a copy."""

    def __init__(self) -> None:
        self.versions: dict[tuple[str, str], PriceVersion] = {}
        self.endpoints: dict[tuple[str, str], EndpointPricing] = {}
        self.billing_connections: dict[tuple[str, str], BillingConnection] = {}
        self.anthropic_billing_connections: dict[
            tuple[str, str], AnthropicBillingConnection
        ] = {}
        self.billing_runs: dict[tuple[str, str], BillingAcquisitionRun] = {}
        self.billing_evidence_chunks: dict[tuple[str, str], BillingEvidenceChunk] = {}
        self.billing_publications: dict[tuple[str, str], BillingPublication] = {}
        self.audit_events: dict[str, AuditEvent] = {}
        self.catalog_heads: dict[str, CatalogHead] = {}
        self.catalog_manifests: dict[tuple[str, str], CatalogManifest] = {}
        self.catalog_chunks: dict[tuple[str, str], CatalogChunk] = {}
        self.catalog_drafts: dict[tuple[str, str], CatalogDraft] = {}
        self.catalog_activations: dict[tuple[str, str], CatalogActivation] = {}
        self.catalog_update_checks: dict[str, CatalogUpdateCheck] = {}

    async def ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    async def get_catalog_head(self, tenant_id: str) -> CatalogHead | None:
        head = self.catalog_heads.get(tenant_id)
        return head.model_copy(deep=True) if head else None

    async def has_catalog_activation(self, tenant_id: str) -> bool:
        return any(tenant == tenant_id for tenant, _ in self.catalog_activations)

    async def get_catalog_manifest(
        self, tenant_id: str, manifest_id: str
    ) -> CatalogManifest | None:
        item = self.catalog_manifests.get((tenant_id, manifest_id))
        return item.model_copy(deep=True) if item else None

    async def get_catalog_chunk(self, tenant_id: str, chunk_id: str) -> CatalogChunk | None:
        item = self.catalog_chunks.get((tenant_id, chunk_id))
        return item.model_copy(deep=True) if item else None

    async def prepare_catalog(
        self, manifest: CatalogManifest, chunks: Sequence[CatalogChunk]
    ) -> None:
        for chunk in chunks:
            if chunk.tenant_id != manifest.tenant_id or content_hash(chunk.content) != chunk.digest:
                raise ValueError("Catalog chunk does not match its tenant or content hash")
            key = (chunk.tenant_id, chunk.id)
            existing = self.catalog_chunks.get(key)
            if existing and existing.digest != chunk.digest:
                raise ConflictError("Immutable catalog chunk changed")
            self.catalog_chunks.setdefault(key, chunk.model_copy(deep=True))
        key = (manifest.tenant_id, manifest.id)
        existing_manifest = self.catalog_manifests.get(key)
        if existing_manifest and existing_manifest.digest != manifest.digest:
            raise ConflictError("Immutable catalog manifest changed")
        self.catalog_manifests.setdefault(key, manifest.model_copy(deep=True))

    async def list_catalog_drafts(self, tenant_id: str) -> list[CatalogDraft]:
        return sorted(
            [
                item.model_copy(deep=True)
                for (tenant, _), item in self.catalog_drafts.items()
                if tenant == tenant_id
            ],
            key=lambda item: (item.created_at, item.id),
            reverse=True,
        )

    async def get_catalog_draft(self, tenant_id: str, draft_id: str) -> CatalogDraft | None:
        item = self.catalog_drafts.get((tenant_id, draft_id))
        return item.model_copy(deep=True) if item else None

    async def create_catalog_draft(
        self, draft: CatalogDraft, audit_event: AuditEvent
    ) -> CatalogDraft:
        key = (draft.tenant_id, draft.id)
        if key in self.catalog_drafts:
            raise ConflictError("That catalog draft already exists")
        stored = draft.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.catalog_drafts[key] = stored
        self.audit_events[audit_event.id] = audit_event.model_copy(deep=True)
        return stored.model_copy(deep=True)

    async def list_catalog_activations(self, tenant_id: str) -> list[CatalogActivation]:
        return sorted(
            [
                item.model_copy(deep=True)
                for (tenant, _), item in self.catalog_activations.items()
                if tenant == tenant_id
            ],
            key=lambda item: (item.created_at, item.id),
            reverse=True,
        )

    async def get_catalog_activation(
        self, tenant_id: str, revision: str
    ) -> CatalogActivation | None:
        item = self.catalog_activations.get((tenant_id, revision))
        return item.model_copy(deep=True) if item else None

    async def activate_catalog(
        self,
        head: CatalogHead,
        draft: CatalogDraft,
        activation: CatalogActivation,
        audit_event: AuditEvent,
    ) -> CatalogActivation:
        current_head = self.catalog_heads.get(head.tenant_id)
        current_draft = self.catalog_drafts.get((draft.tenant_id, draft.id))
        if (
            head.tenant_id != draft.tenant_id
            or activation.tenant_id != head.tenant_id
            or activation.draft_id != draft.id
            or activation.id != head.revision
        ):
            raise ValueError("Catalog activation must use one tenant and draft")
        if (
            (current_head.etag if current_head else None) != head.etag
            or current_draft is None
            or current_draft.etag != draft.etag
            or not draft.etag
            or current_draft.status != "readyForReview"
            or (activation.tenant_id, activation.id) in self.catalog_activations
        ):
            raise ConflictError("The catalog or draft changed; reload and review")
        stored = activation.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.catalog_heads[head.tenant_id] = head.model_copy(
            update={"etag": uuid4().hex}, deep=True
        )
        self.catalog_drafts[(draft.tenant_id, draft.id)] = draft.model_copy(
            update={"etag": uuid4().hex}, deep=True
        )
        self.catalog_activations[(activation.tenant_id, activation.id)] = stored
        self.audit_events[audit_event.id] = audit_event.model_copy(deep=True)
        return stored.model_copy(deep=True)

    async def get_catalog_update_check(self, tenant_id: str) -> CatalogUpdateCheck | None:
        check = self.catalog_update_checks.get(tenant_id)
        return check.model_copy(deep=True) if check else None

    async def save_catalog_update_check(
        self, check: CatalogUpdateCheck, audit_event: AuditEvent
    ) -> CatalogUpdateCheck:
        current = self.catalog_update_checks.get(check.tenant_id)
        if (current.etag if current else None) != check.etag:
            raise ConflictError("Another price check or change is in progress; try again")
        stored = check.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.catalog_update_checks[check.tenant_id] = stored
        self.audit_events[audit_event.id] = audit_event.model_copy(deep=True)
        return stored.model_copy(deep=True)

    async def list_price_versions(self, tenant_id: str) -> list[PriceVersion]:
        return [
            version.model_copy(deep=True)
            for (tenant, _), version in sorted(self.versions.items())
            if tenant == tenant_id
        ]

    async def create_price_version(
        self, version: PriceVersion, audit_event: AuditEvent
    ) -> PriceVersion:
        key = (version.tenant_id, version.id)
        if key in self.versions:
            raise ConflictError("That price version already exists")
        stored = version.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.versions[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def list_endpoint_pricing(self, tenant_id: str) -> list[EndpointPricing]:
        return [
            settings.model_copy(deep=True)
            for (tenant, _), settings in sorted(self.endpoints.items())
            if tenant == tenant_id
        ]

    async def get_endpoint_pricing(
        self, tenant_id: str, endpoint_id: str
    ) -> EndpointPricing | None:
        settings = self.endpoints.get((tenant_id, endpoint_id))
        return None if settings is None else settings.model_copy(deep=True)

    async def save_endpoint_pricing(
        self, settings: EndpointPricing, audit_event: AuditEvent
    ) -> EndpointPricing:
        key = (settings.tenant_id, settings.endpoint_id)
        current = self.endpoints.get(key)
        if (current is None) != (settings.etag is None) or (
            current is not None and current.etag != settings.etag
        ):
            raise ConflictError(ENDPOINT_PRICING_CHANGED)
        stored = settings.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.endpoints[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def list_billing_connections(self, tenant_id: str) -> list[BillingConnection]:
        items = [
            connection.model_copy(deep=True)
            for (tenant, _), connection in self.billing_connections.items()
            if tenant == tenant_id
        ]
        return sorted(items, key=lambda item: (item.name.casefold(), item.id))

    async def get_billing_connection(
        self, tenant_id: str, connection_id: str
    ) -> BillingConnection | None:
        connection = self.billing_connections.get((tenant_id, connection_id))
        return None if connection is None else connection.model_copy(deep=True)

    async def list_anthropic_billing_connections(
        self, tenant_id: str
    ) -> list[AnthropicBillingConnection]:
        items = [
            connection.model_copy(deep=True)
            for (tenant, _), connection in self.anthropic_billing_connections.items()
            if tenant == tenant_id
        ]
        return sorted(items, key=lambda item: (item.name.casefold(), item.id))

    async def get_anthropic_billing_connection(
        self, tenant_id: str, connection_id: str
    ) -> AnthropicBillingConnection | None:
        connection = self.anthropic_billing_connections.get((tenant_id, connection_id))
        return None if connection is None else connection.model_copy(deep=True)

    def _connections_like(self, connection: AnyBillingConnection) -> dict[tuple[str, str], Any]:
        if isinstance(connection, AnthropicBillingConnection):
            return self.anthropic_billing_connections
        return self.billing_connections

    async def create_billing_connection[C: AnyBillingConnection](
        self, connection: C, audit_event: AuditEvent
    ) -> C:
        key = (connection.tenant_id, connection.id)
        connections = self._connections_like(connection)
        if key in connections:
            raise ConflictError("A billing connection with this ID already exists")
        stored = cast(C, connection.model_copy(update={"etag": uuid4().hex}, deep=True))
        connections[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return cast(C, stored.model_copy(deep=True))

    async def save_billing_connection[C: AnyBillingConnection](
        self, connection: C, audit_event: AuditEvent
    ) -> C:
        key = (connection.tenant_id, connection.id)
        connections = self._connections_like(connection)
        current = connections.get(key)
        if not connection.etag or current is None or current.etag != connection.etag:
            raise ConflictError(BILLING_CONNECTION_CHANGED)
        stored = cast(C, connection.model_copy(update={"etag": uuid4().hex}, deep=True))
        connections[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return cast(C, stored.model_copy(deep=True))

    async def delete_billing_connection(
        self, connection: AnyBillingConnection, audit_event: AuditEvent
    ) -> None:
        key = (connection.tenant_id, connection.id)
        connections = self._connections_like(connection)
        current = connections.get(key)
        if not connection.etag or current is None or current.etag != connection.etag:
            raise ConflictError(BILLING_CONNECTION_CHANGED)
        del connections[key]
        self.audit_events[audit_event.id] = audit_event

    async def list_billing_runs(
        self, tenant_id: str, *, connection_id: str | None = None
    ) -> list[BillingAcquisitionRun]:
        items = [
            run.model_copy(deep=True)
            for (tenant, _), run in self.billing_runs.items()
            if tenant == tenant_id
            and (connection_id is None or run.connection_id == connection_id)
        ]
        return sorted(items, key=lambda item: (item.started_at, item.id), reverse=True)

    async def get_billing_run(
        self, tenant_id: str, run_id: str
    ) -> BillingAcquisitionRun | None:
        run = self.billing_runs.get((tenant_id, run_id))
        return None if run is None else run.model_copy(deep=True)

    async def create_billing_run(
        self, run: BillingAcquisitionRun, audit_event: AuditEvent
    ) -> BillingAcquisitionRun:
        key = (run.tenant_id, run.id)
        if key in self.billing_runs:
            raise ConflictError("That billing acquisition run already exists")
        stored = run.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.billing_runs[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def save_billing_run(
        self, run: BillingAcquisitionRun, audit_event: AuditEvent
    ) -> BillingAcquisitionRun:
        key = (run.tenant_id, run.id)
        current = self.billing_runs.get(key)
        if not run.etag or current is None or current.etag != run.etag:
            raise ConflictError(BILLING_RUN_CHANGED)
        stored = run.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.billing_runs[key] = stored
        self.audit_events[audit_event.id] = audit_event
        return stored.model_copy(deep=True)

    async def save_billing_evidence_chunks(
        self, tenant_id: str, run_id: str, chunks: Sequence[BillingEvidenceChunk]
    ) -> None:
        for chunk in chunks:
            if chunk.tenant_id != tenant_id or chunk.run_id != run_id:
                raise ValueError("Evidence chunk tenant_id and run_id must match the target run")
        incoming_ids = {chunk.id for chunk in chunks}
        stale_keys = [
            key
            for key, stored in self.billing_evidence_chunks.items()
            if stored.tenant_id == tenant_id
            and stored.run_id == run_id
            and stored.id not in incoming_ids
        ]
        for key in stale_keys:
            del self.billing_evidence_chunks[key]
        for chunk in chunks:
            self.billing_evidence_chunks[(tenant_id, chunk.id)] = chunk.model_copy(
                update={"etag": uuid4().hex}, deep=True
            )

    async def list_billing_evidence_chunks(
        self, tenant_id: str, run_id: str
    ) -> list[BillingEvidenceChunk]:
        items = [
            chunk.model_copy(deep=True)
            for (tenant, _), chunk in self.billing_evidence_chunks.items()
            if tenant == tenant_id and chunk.run_id == run_id
        ]
        return sorted(items, key=lambda item: (item.chunk_index, item.id))

    async def list_billing_publications(self, tenant_id: str) -> list[BillingPublication]:
        items = [
            publication.model_copy(deep=True)
            for (tenant, _), publication in self.billing_publications.items()
            if tenant == tenant_id
        ]
        return sorted(items, key=lambda item: (item.published_at, item.id))

    async def get_billing_publication(
        self, tenant_id: str, publication_id: str
    ) -> BillingPublication | None:
        publication = self.billing_publications.get((tenant_id, publication_id))
        return None if publication is None else publication.model_copy(deep=True)

    async def create_prepared_price_versions(self, versions: Sequence[PriceVersion]) -> None:
        for version in versions:
            if not version.publication_id:
                raise ValueError("Prepared price versions must specify a publication_id")
        for version in versions:
            key = (version.tenant_id, version.id)
            if key not in self.versions:
                self.versions[key] = version.model_copy(update={"etag": uuid4().hex}, deep=True)

    async def create_billing_publication(
        self,
        publication: BillingPublication,
        run: BillingAcquisitionRun,
        audit_event: AuditEvent,
    ) -> BillingPublication:
        if publication.tenant_id != run.tenant_id or publication.run_id != run.id:
            raise ValueError("Publication must match the target billing acquisition run")
        run_key = (run.tenant_id, run.id)
        pub_key = (publication.tenant_id, publication.id)
        current_run = self.billing_runs.get(run_key)
        if (
            not run.etag
            or current_run is None
            or current_run.etag != run.etag
            or pub_key in self.billing_publications
        ):
            raise ConflictError(BILLING_RUN_CHANGED)
        stored_run = run.model_copy(update={"etag": uuid4().hex}, deep=True)
        stored_pub = publication.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.billing_runs[run_key] = stored_run
        self.billing_publications[pub_key] = stored_pub
        self.audit_events[audit_event.id] = audit_event
        return stored_pub.model_copy(deep=True)
