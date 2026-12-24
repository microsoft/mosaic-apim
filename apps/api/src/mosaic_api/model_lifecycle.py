"""Records for read-only model discovery; none authorize an onboarding action.

A :class:`LifecycleSource` reads one kind of provider account and returns a
:class:`SourceReading`. Everything after that, comparing reads and saving drafts, is the same for
every provider.
"""

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal, NamedTuple, Protocol, Self
from uuid import UUID

from pydantic import Field, model_validator

from mosaic_api.clouds import AzureCloud
from mosaic_api.domain import Entity, ModelEndpoint, ModelProvider, MosaicModel, _unset
from mosaic_api.model_deployments import DeploymentModelRef

if TYPE_CHECKING:
    from mosaic_api.services.directory import Actor

DISCOVERY_RULES_REVISION = "model-lifecycle/1"
DiscoveryStatus = Literal["running", "complete", "partial", "failed", "interrupted"]
CatalogChange = Literal["baseline", "new", "changed", "unchanged", "unlisted", "deploymentOnly"]


class DiscoverySource(MosaicModel):
    registration_at: datetime
    account_scope: str
    provider: ModelProvider
    cloud: AzureCloud = "commercial"
    connection_id: str | None = None
    location: str | None = None
    api_version: str
    # The AWS role a list was read with. Another can belong to another account, so its first list is
    # a baseline. It doesn't tell sources apart, so the earlier role's list stays until then.
    read_as: str | None = Field(default=None, exclude_if=_unset)


class CatalogListing(MosaicModel):
    """One exact version a provider lists. ``facts_digest`` changes when its facts do."""

    model: DeploymentModelRef
    lifecycle_status: str | None = None
    facts_digest: str
    # What onboarding policies match on. ``sku_names`` is unset when the provider didn't say.
    capabilities: list[str] = Field(default_factory=list)
    sku_names: list[str] | None = None
    is_default_version: bool = False
    # What a keyed provider's list says about a model. Unset where it doesn't say.
    display_name: str | None = None
    released_on: date | None = None
    deprecated_on: date | None = None
    retires_on: date | None = None
    # Other IDs that reach the same model, such as AWS inference profiles.
    profiles: list[str] = Field(default_factory=list)


class ObservedDeployment(MosaicModel):
    """One deployment a provider reports. ``model`` is unset when it names no exact version."""

    name: str
    model: DeploymentModelRef | None = None
    provisioning_state: str | None = None


class SourceReading(MosaicModel):
    """One read of an account. A section that couldn't be read is unset and has an error."""

    source: DiscoverySource
    observed_at: datetime
    catalog: list[CatalogListing] | None = None
    catalog_error: str | None = None
    deployments: list[ObservedDeployment] | None = None
    deployment_error: str | None = None
    # What the reader should know about a complete read.
    notes: list[str] = Field(default_factory=list)
    # Raises ``DomainError`` if the read may no longer be used. Awaited while it's being saved.
    confirm: Callable[[], Awaitable[None]] | None = Field(default=None, exclude=True, repr=False)


class DeletedLists(NamedTuple):
    """How much a removal deleted. Never what it was."""

    reads: int = 0
    drafts: int = 0


class DiscoveryPath(NamedTuple):
    """Which source reads an endpoint, and in which cloud."""

    source: str
    cloud: AzureCloud


class LifecycleSource(Protocol):
    """Reads one kind of provider account for discovery. It must never write to it.

    Supporting an endpoint lets an administrator read it. Scheduled reads and onboarding policies
    use only the paths named in ``WATCHED_PATHS`` in :mod:`mosaic_api.model_onboarding`.
    """

    # Names this kind of source in a :class:`DiscoveryPath`. No two sources share one.
    kind: str

    def supports(self, endpoint: ModelEndpoint) -> bool: ...

    def describe(self, endpoint: ModelEndpoint) -> DiscoverySource:
        """The account a supported endpoint points at, without reading the provider."""
        ...

    def admit(self, actor: "Actor", endpoint: ModelEndpoint) -> None:
        """Raise ``DomainError`` if this actor may not have this endpoint read now."""
        ...

    async def read(self, actor: "Actor", endpoint: ModelEndpoint) -> SourceReading:
        """Read the catalog and deployments. Raise ``DomainError`` if the account is unusable."""
        ...


class DiscoveryRequest(MosaicModel):
    request_id: UUID


class DiscoveryRun(Entity):
    entity_type: Literal["modelDiscoveryRun"] = "modelDiscoveryRun"
    endpoint_id: str
    request_id: UUID | None = Field(default=None, exclude_if=_unset)
    actor_object_id: str
    source: DiscoverySource
    rules_revision: str = DISCOVERY_RULES_REVISION
    status: DiscoveryStatus = "running"
    started_at: datetime
    completed_at: datetime | None = None
    catalog_observed_at: datetime | None = None
    deployments_observed_at: datetime | None = None
    findings: list[str] = Field(default_factory=list)


class DiscoveryHead(Entity):
    entity_type: Literal["modelDiscoveryHead"] = "modelDiscoveryHead"
    endpoint_id: str
    latest_run_id: str
    complete_run_id: str | None = None


class LifecycleDeployment(MosaicModel):
    name: str
    provisioning_state: str | None = None


class DiscoveryRow(Entity):
    entity_type: Literal["modelDiscoveryRow"] = "modelDiscoveryRow"
    endpoint_id: str
    run_id: str
    proposal_id: str
    model: DeploymentModelRef
    listed: bool
    change: CatalogChange
    catalog_digest: str | None = None
    lifecycle_status: str | None = None
    deployments: list[LifecycleDeployment] = Field(default_factory=list)
    deployment_unconfirmed: bool = False
    capabilities: list[str] = Field(default_factory=list, exclude_if=_unset)
    sku_names: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)
    is_default_version: bool = Field(default=False, exclude_if=_unset)
    # Set while ``change`` is ``new``: whether the model itself is new here, or only this version.
    introduces: Literal["model", "version"] | None = Field(default=None, exclude_if=_unset)
    # Deployment types a version gained since the baseline. Like ``new``, they stay on.
    added_sku_names: list[str] = Field(default_factory=list, exclude_if=_unset)
    display_name: str | None = Field(default=None, exclude_if=_unset)
    released_on: date | None = Field(default=None, exclude_if=_unset)
    deprecated_on: date | None = Field(default=None, exclude_if=_unset)
    retires_on: date | None = Field(default=None, exclude_if=_unset)
    # Whether it gained a retirement date since the first read. Like ``new``, it stays on.
    retirement_added: bool = Field(default=False, exclude_if=_unset)
    profiles: list[str] = Field(default_factory=list, exclude_if=_unset)


class ProposalContext(MosaicModel):
    environment: str | None = Field(default=None, min_length=1, max_length=128)
    gateway_id: str | None = Field(default=None, min_length=1, max_length=128)
    # Publishing needs no cost center, so none is a complete answer. Several may be given access.
    all_cost_centers: bool = False
    cost_center_ids: list[str] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _normalize_cost_centers(self) -> Self:
        if self.all_cost_centers and self.cost_center_ids:
            raise ValueError("Choose all cost centers or a list, not both")
        self.cost_center_ids = sorted(set(self.cost_center_ids))
        return self


class ProposalContextUpdate(ProposalContext):
    evidence_run_id: str = Field(min_length=1, max_length=128)
    evidence_digest: str = Field(min_length=64, max_length=64)
    expected_revision: int = Field(ge=0)


class SavedProposalContext(Entity):
    entity_type: Literal["modelProposalContext"] = "modelProposalContext"
    endpoint_id: str
    actor_object_id: str
    revision: int
    context: ProposalContext
    context_digest: str
    evidence_run_id: str
    evidence_digest: str


class LifecyclePublication(MosaicModel):
    gateway_id: str
    deployment_name: str
    status: str
    applied_api_recorded: bool


class LifecyclePool(MosaicModel):
    """A model pool with a member on one of the version's deployments."""

    id: str
    display_name: str
    gateway_id: str
    drained: bool
    # Whether the gateway serves the model from one of these members, by the last finished apply.
    serves_model: bool


ContextStatus = Literal["notSaved", "incomplete", "recorded", "outOfDate"]


class ProposalSummary(MosaicModel):
    id: str
    model: DeploymentModelRef
    listed: bool
    change: CatalogChange
    lifecycle_status: str | None = None
    deployment_status: Literal["observed", "notObserved", "unconfirmed"]
    deployments: list[LifecycleDeployment] = Field(default_factory=list)
    publications: list[LifecyclePublication] = Field(default_factory=list)
    pools: list[LifecyclePool] = Field(default_factory=list)
    context_revision: int = 0
    context_status: ContextStatus = "notSaved"
    display_name: str | None = None
    released_on: date | None = None
    deprecated_on: date | None = None
    retires_on: date | None = None
    retirement_added: bool = False
    profiles: list[str] = Field(default_factory=list)


class ProposalList(MosaicModel):
    supported: bool
    # Why MOSAIC can't read this endpoint's catalog, when it can't.
    unsupported_reason: str | None = None
    latest_attempt: DiscoveryRun | None = None
    last_complete: DiscoveryRun | None = None
    evidence_current: bool = False
    items: list[ProposalSummary] = Field(default_factory=list)


class ProposalDetail(ProposalSummary):
    evidence: DiscoveryRun
    evidence_digest: str
    evidence_current: bool
    saved_context: SavedProposalContext | None = None
    context_notes: list[str] = Field(default_factory=list)
    runtime_freshness: str | None = None
    runtime_checked_at: datetime | None = None
    runtime_rules_revision: str | None = None


LifecycleRecord = DiscoveryHead | DiscoveryRun | DiscoveryRow | SavedProposalContext
LIFECYCLE_ENTITY_TYPES = (
    "modelDiscoveryHead",
    "modelDiscoveryRun",
    "modelDiscoveryRow",
    "modelProposalContext",
)

