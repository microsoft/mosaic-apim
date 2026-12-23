"""Catalog events, onboarding policies, and onboarding plans (ADR 0042).

A *catalog event* says a provider newly lists something on one registered endpoint. An *onboarding
policy* says what MOSAIC does about events like it. An *onboarding plan* is what that comes to for
one event: the exact deployment, how it is exposed, and every check behind it. A plan runs only
after an administrator approves it, or after an automatic policy's every limit is met.

Nothing here knows a provider. Reading one belongs to
:class:`~mosaic_api.model_lifecycle.LifecycleSource`, and creating a deployment on one belongs to
:class:`DeploymentExecutor`.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, Self

from pydantic import Field, field_validator, model_validator

from mosaic_api.deployment_capacity import CapacityType, classify_sku
from mosaic_api.domain import (
    Entity,
    ModelAccessSettings,
    ModelEndpoint,
    ModelProvider,
    MosaicModel,
    QuotaPeriod,
    TokenEnforcement,
)
from mosaic_api.model_deployments import (
    DeploymentCatalogue,
    DeploymentModelRef,
    DeploymentQuota,
    ModelDeploymentCreate,
    ModelDeploymentPlan,
    ModelDeploymentRun,
)
from mosaic_api.model_lifecycle import DiscoveryPath
from mosaic_api.scheduling import UtcInstant, WeeklySchedule

if TYPE_CHECKING:
    from mosaic_api.services.directory import Actor

ONBOARDING_SYSTEM_ACTOR = "system:model-onboarding"
ONBOARDING_RULES_REVISION = "model-onboarding/1"
# The only discovery paths that scheduled reads, catalog events and policies use. An administrator
# can read an endpoint on any other path, and nothing follows from it. A new source or cloud stays
# out until someone adds it here, because what follows can end in a billed deployment.
WATCHED_PATHS = frozenset({DiscoveryPath("azureAccount", "commercial")})
# The per-subscription limit the console's publish dialog starts from.
DEFAULT_TOKENS_PER_MINUTE = 12_000
COUNTER_KEY = "@(context.Subscription.Id)"
# An event older than this is history: a new policy doesn't act on it.
OPEN_EVENT_DAYS = 30
AUTOMATIC_WINDOW_DAYS = 30
MAX_HISTORY = 60
HOURS_PER_MONTH = 730

RecordId = Annotated[str, Field(min_length=1, max_length=256)]
Label = Annotated[str, Field(min_length=1, max_length=120)]

CatalogEventKind = Literal["newModel", "newVersion", "newDeploymentType"]
PolicyMode = Literal["stageForApproval", "autoApply"]


class PlanStatus(StrEnum):
    """``waiting`` is an automatic plan whose time hasn't come. ``staged`` waits for a person."""

    STAGED = "staged"
    WAITING = "waiting"
    APPLYING = "applying"
    APPLIED = "applied"
    FAILED = "failed"
    NEEDS_ATTENTION = "needsAttention"
    DISMISSED = "dismissed"
    SUPERSEDED = "superseded"


OPEN_PLAN_STATUSES = frozenset({PlanStatus.STAGED, PlanStatus.WAITING})


class CatalogEvent(Entity):
    """One thing a provider newly lists on one endpoint. Its ID makes detection repeat-safe."""

    entity_type: Literal["modelCatalogEvent"] = "modelCatalogEvent"
    kind: CatalogEventKind
    endpoint_id: RecordId
    endpoint_name: str
    provider: ModelProvider
    location: str | None = None
    model: DeploymentModelRef
    lifecycle_status: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    sku_names: list[str] = Field(default_factory=list)
    is_default_version: bool = False
    added_sku_name: str | None = None
    proposal_id: RecordId
    run_id: RecordId
    detected_at: UtcInstant
    detected_by: Literal["schedule", "administrator"]
    acknowledged_at: UtcInstant | None = None
    acknowledged_by: str | None = None


class OnboardingMatch(MosaicModel):
    """Which events a policy covers. An empty list means any."""

    events: list[CatalogEventKind] = Field(
        default=["newModel", "newVersion"], min_length=1, max_length=3
    )
    providers: list[ModelProvider] = Field(default_factory=list, max_length=10)
    publishers: list[Label] = Field(default_factory=list, max_length=30)
    name_patterns: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9*][A-Za-z0-9._*-]{0,119}$")]] = (
        Field(default_factory=list, max_length=30)
    )
    capabilities: list[Label] = Field(default_factory=list, max_length=20)
    regions: list[Label] = Field(default_factory=list, max_length=60)
    include_preview: bool = False


class CapacityChoice(MosaicModel):
    """Capacity in the deployment type's own units, as Azure advertises them."""

    strategy: Literal["maxAvailable", "fixed"] = "maxAvailable"
    fixed: int | None = Field(default=None, ge=1, strict=True)
    ceiling: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def _one_strategy(self) -> Self:
        if self.strategy == "fixed" and (self.fixed is None or self.ceiling is not None):
            raise ValueError("A fixed size needs an amount and no ceiling")
        if self.strategy == "maxAvailable" and self.fixed is not None:
            raise ValueError("All free quota takes a ceiling, not a fixed amount")
        return self


class OnboardingDeployment(MosaicModel):
    # The first type that is offered with usable quota wins.
    sku_preference: list[Label] = Field(min_length=1, max_length=10)
    capacity: CapacityChoice = Field(default_factory=CapacityChoice)
    name_template: str = Field(default="{model}-{version}", min_length=1, max_length=120)
    version_upgrade_option: Literal[
        "OnceNewDefaultVersionAvailable", "OnceCurrentVersionExpired", "NoAutoUpgrade"
    ] = "NoAutoUpgrade"

    @field_validator("sku_preference")
    @classmethod
    def _unique_types(cls, value: list[str]) -> list[str]:
        if len({item.casefold() for item in value}) != len(value):
            raise ValueError("Name each deployment type once")
        return value

    @field_validator("name_template")
    @classmethod
    def _known_tokens(cls, value: str) -> str:
        rest = value.replace("{model}", "m").replace("{version}", "v").replace("{sku}", "s")
        if "{" in rest or "}" in rest:
            raise ValueError("A name can use only {model}, {version} and {sku}")
        if "{model}" not in value or "{version}" not in value:
            raise ValueError("A name needs {model} and {version}, so versions never share one")
        return value


class PublicationChoice(MosaicModel):
    """Publish on a gateway. Publishing gives nobody access."""

    gateway_id: RecordId
    tokens_per_minute: int | None = Field(default=DEFAULT_TOKENS_PER_MINUTE, ge=1, strict=True)
    token_quota: int | None = Field(default=None, ge=1, strict=True)
    token_quota_period: QuotaPeriod | None = None
    keys_enabled: bool = True
    entra_enabled: bool = True

    @model_validator(mode="after")
    def _limited(self) -> Self:
        self.enforcement()
        if not (self.keys_enabled or self.entra_enabled):
            raise ValueError("Choose keys, Microsoft Entra, or both")
        return self

    def enforcement(self) -> TokenEnforcement:
        return TokenEnforcement(
            counter_key_expression=COUNTER_KEY,
            tokens_per_minute=self.tokens_per_minute,
            token_quota=self.token_quota,
            token_quota_period=self.token_quota_period,
        )

    def access(self) -> ModelAccessSettings:
        return ModelAccessSettings(
            keys_enabled=self.keys_enabled, entra_enabled=self.entra_enabled
        )


class PoolChoice(MosaicModel):
    """Join a pool. A deployment added to a model the pool already serves gets no traffic."""

    pool_id: RecordId


class OnboardingExposure(MosaicModel):
    kind: Literal["none", "publication", "pool"] = "none"
    publication: PublicationChoice | None = None
    pool: PoolChoice | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if (self.publication is not None) != (self.kind == "publication") or (
            self.pool is not None
        ) != (self.kind == "pool"):
            raise ValueError("Give the details of the exposure you chose, and no other")
        return self


class OnboardingGuardrails(MosaicModel):
    """What an automatic policy may do without asking. Anything outside waits for a person."""

    production_opt_in: bool = False
    schedule: WeeklySchedule | None = None
    minimum_age_hours: int = Field(default=24, ge=0, le=24 * 60, strict=True)
    max_automatic_deployments: int = Field(default=3, ge=1, le=50, strict=True)
    max_input_price: float | None = Field(default=None, ge=0, le=100_000, allow_inf_nan=False)
    max_output_price: float | None = Field(default=None, ge=0, le=100_000, allow_inf_nan=False)
    max_monthly_cost: float | None = Field(default=None, ge=0, le=100_000_000, allow_inf_nan=False)


class OnboardingPolicyInput(MosaicModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    enabled: bool = False
    mode: PolicyMode = "stageForApproval"
    match: OnboardingMatch = Field(default_factory=OnboardingMatch)
    # Named endpoints only: a policy never reaches one registered after it was reviewed.
    endpoint_ids: list[RecordId] = Field(min_length=1, max_length=50)
    deployment: OnboardingDeployment
    exposure: OnboardingExposure = Field(default_factory=OnboardingExposure)
    guardrails: OnboardingGuardrails = Field(default_factory=OnboardingGuardrails)

    @field_validator("endpoint_ids")
    @classmethod
    def _unique_endpoints(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _servable(self) -> Self:
        if self.exposure.kind != "none" and any(
            classify_sku(name)[0] == CapacityType.BATCH for name in self.deployment.sku_preference
        ):
            raise ValueError("A batch deployment can't be published or join a pool")
        return self


class OnboardingPolicy(OnboardingPolicyInput, Entity):
    entity_type: Literal["modelOnboardingPolicy"] = "modelOnboardingPolicy"
    revision: int = Field(default=1, ge=1)
    created_by: str | None = None
    updated_by: str | None = None


class OnboardingPolicySave(OnboardingPolicyInput):
    expected_revision: int | None = Field(default=None, ge=1)
    # Required to save an enabled policy, so nothing starts from an unread form.
    enable_confirmed: bool = False


class OnboardingPolicyPreview(OnboardingPolicyInput):
    # The saved policy being edited, so its recent automatic deployments count against its limit.
    policy_id: RecordId | None = None


class OnboardingSettings(Entity):
    """Off until an administrator turns it on. Automation has its own switch, also off."""

    entity_type: Literal["modelOnboardingSettings"] = "modelOnboardingSettings"
    revision: int = Field(default=0, ge=0)
    watch_enabled: bool = False
    watch_interval_hours: int = Field(default=24, ge=1, le=24 * 7)
    automation_enabled: bool = False
    updated_by: str | None = None


class OnboardingSettingsUpdate(MosaicModel):
    expected_revision: int = Field(ge=0)
    watch_enabled: bool
    watch_interval_hours: int = Field(default=24, ge=1, le=24 * 7, strict=True)
    automation_enabled: bool


class OnboardingStatus(MosaicModel):
    settings: OnboardingSettings
    supported_endpoints: int = 0
    last_checked_at: datetime | None = None
    failed_endpoints: list[str] = Field(default_factory=list)
    automatic_policies: int = 0
    # Set when automatic deployment can't run even though it's on.
    automation_blocked_reason: str | None = None


CheckResult = Literal["pass", "review", "block"]


class PlanCheck(MosaicModel):
    """``review`` needs a person's judgment. ``block`` stops the plan until it's fixed."""

    code: str
    result: CheckResult
    message: str = Field(max_length=1000)


class PlanPrice(MosaicModel):
    """What the MOSAIC price list says. ``reason`` is set when it has no price."""

    input_per_million: float | None = None
    output_per_million: float | None = None
    monthly_cost: float | None = None
    source: str | None = None
    reason: str | None = None

    @property
    def known(self) -> bool:
        return self.reason is None


class ResolvedExposure(MosaicModel):
    kind: Literal["none", "publication", "pool"] = "none"
    publication: PublicationChoice | None = None
    gateway_id: str | None = None
    gateway_name: str | None = None
    pool_id: str | None = None
    pool_name: str | None = None
    # Joining a model the pool already serves adds a drained member. Otherwise the pool gains a
    # model of its own, which nobody has a grant for.
    pool_model_name: str | None = None
    joins_existing_model: bool = False


class PlanResolution(MosaicModel):
    """What the plan comes to from live facts. ``digest`` is what an approval names."""

    resolved_at: UtcInstant
    digest: str
    endpoint_name: str
    location: str | None = None
    environment: str | None = None
    environment_name: str | None = None
    production: bool | None = None
    configuration: ModelDeploymentCreate | None = None
    quota: DeploymentQuota | None = None
    price: PlanPrice = Field(default_factory=PlanPrice)
    exposure: ResolvedExposure = Field(default_factory=ResolvedExposure)
    existing_deployments: list[str] = Field(default_factory=list)
    checks: list[PlanCheck] = Field(default_factory=list)

    def blocked(self) -> list[PlanCheck]:
        return [check for check in self.checks if check.result == "block"]


StepKind = Literal["deploy", "publish", "joinPool"]
StepStatus = Literal["pending", "running", "succeeded", "failed", "needsAttention"]


class PlanStep(MosaicModel):
    """One step and the records it made. IDs are saved before each write that uses them."""

    kind: StepKind
    status: StepStatus = "pending"
    started_at: UtcInstant | None = None
    completed_at: UtcInstant | None = None
    message: str | None = Field(default=None, max_length=1000)
    # The deployment plan, or the publication's or pool's publish plan.
    reviewed_plan_id: str | None = None
    run_id: str | None = None
    # Publish and pool runs have random IDs. This says an apply was sent before its ID was known.
    apply_sent: bool = False
    target_id: str | None = None
    pool_intent: str | None = None
    refresh_retried: bool = False


class PlanHistoryEntry(MosaicModel):
    at: UtcInstant
    actor: str
    action: str
    note: str | None = Field(default=None, max_length=1000)


class OnboardingPlan(Entity):
    """One event's plan. There is at most one, so an event is never deployed twice."""

    entity_type: Literal["modelOnboardingPlan"] = "modelOnboardingPlan"
    event_id: RecordId
    endpoint_id: RecordId
    model: DeploymentModelRef
    policy_id: RecordId
    policy_revision: int = Field(ge=1)
    # The policy as it was when the plan was made. An approval runs this, not a later edit.
    policy: OnboardingPolicyInput
    status: PlanStatus
    reason: str | None = Field(default=None, max_length=1000)
    not_before: UtcInstant | None = None
    resolution: PlanResolution
    steps: list[PlanStep]
    automatic: bool = False
    decided_by: str | None = None
    decided_at: UtcInstant | None = None
    completed_at: UtcInstant | None = None
    revision: int = Field(default=1, ge=1)
    rules_revision: str = ONBOARDING_RULES_REVISION
    history: list[PlanHistoryEntry] = Field(default_factory=list, max_length=MAX_HISTORY)

    def step(self, kind: StepKind) -> PlanStep | None:
        return next((item for item in self.steps if item.kind == kind), None)


class PlanDecision(MosaicModel):
    expected_digest: str = Field(min_length=64, max_length=64)


EventOutcome = Literal[
    "reported",
    "acknowledged",
    "staged",
    "waiting",
    "applying",
    "applied",
    "failed",
    "needsAttention",
    "dismissed",
    "superseded",
]


class CatalogEventView(MosaicModel):
    event: CatalogEvent
    outcome: EventOutcome
    plan: OnboardingPlan | None = None


class PolicyPreviewItem(MosaicModel):
    event_id: str
    model: DeploymentModelRef
    endpoint_name: str
    outcome: Literal["wouldDeploy", "wouldWait", "wouldPrepare", "blocked", "notCovered"]
    reasons: list[str] = Field(default_factory=list)
    configuration: ModelDeploymentCreate | None = None


class PolicyPreview(MosaicModel):
    items: list[PolicyPreviewItem] = Field(default_factory=list)
    # More events were covered than one preview reads live facts for.
    truncated: bool = False


class EndpointChoice(MosaicModel):
    id: str
    name: str
    provider: ModelProvider
    location: str | None = None
    environment: str | None = None
    production: bool | None = None
    managed: bool = False


class OnboardingChoices(MosaicModel):
    """What the policy editor can offer, from the last read of each endpoint."""

    endpoints: list[EndpointChoice] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    sku_names: list[str] = Field(default_factory=list)


class AdvisorPoint(MosaicModel):
    explanation: str = Field(min_length=1, max_length=600)
    evidence_ids: list[RecordId] = Field(min_length=1, max_length=20)


class ModelAdvisorOutput(MosaicModel):
    """The advisor's strict answer. It carries no decision, action, URL, or recipient."""

    summary: str = Field(min_length=1, max_length=1200)
    points: list[AdvisorPoint] = Field(default_factory=list, max_length=8)
    missing_information: list[Annotated[str, Field(max_length=400)]] = Field(
        default_factory=list, max_length=10
    )


class ModelAdvisory(Entity):
    entity_type: Literal["modelOnboardingAdvisory"] = "modelOnboardingAdvisory"
    event_id: RecordId
    evidence_digest: str
    settings_revision: int = Field(ge=1)
    advisor_name: str | None = None
    generated_at: UtcInstant
    generated_by: str
    output: ModelAdvisorOutput


class ModelAdvisoryView(MosaicModel):
    available: bool = False
    unavailable_reason: str | None = None
    advisory: ModelAdvisory | None = None
    # The facts changed since the summary was written.
    out_of_date: bool = False


OnboardingRecord = (
    CatalogEvent | OnboardingPolicy | OnboardingPlan | OnboardingSettings | ModelAdvisory
)


class DeploymentExecutor(Protocol):
    """Creates deployments on one kind of provider, through a reviewed plan.

    Azure's is :class:`~mosaic_api.services.model_deployments.ModelDeploymentService`. Another
    provider's must keep the same promises: ``plan`` writes nothing to the provider; ``apply`` is
    idempotent for a plan, checks live facts again immediately before the write, and never
    replaces or resizes what exists; and an outcome it can't confirm is ``interrupted``, never
    retried.

    ``authorize`` raises to refuse a write. ``apply`` awaits it as the last thing before the write,
    after its own checks, and ends the run without writing if it raises. It returns a run that
    already exists without asking, because that run may have written.
    """

    def supports(self, endpoint: ModelEndpoint) -> bool: ...

    async def catalogue(self, actor: "Actor", endpoint_id: str) -> DeploymentCatalogue:
        """What this endpoint offers now, with MOSAIC's permission and each type's free quota."""
        ...

    async def name_taken(self, actor: "Actor", endpoint_id: str, name: str) -> bool: ...

    async def plan(
        self, actor: "Actor", endpoint_id: str, configuration: ModelDeploymentCreate
    ) -> ModelDeploymentPlan: ...

    async def apply(
        self,
        actor: "Actor",
        endpoint_id: str,
        plan_id: str,
        *,
        authorize: Callable[[], Awaitable[None]] | None = None,
    ) -> ModelDeploymentRun: ...

    async def get_run(
        self, actor: "Actor", endpoint_id: str, run_id: str
    ) -> ModelDeploymentRun: ...

    async def retry_refresh(
        self, actor: "Actor", endpoint_id: str, run_id: str
    ) -> ModelDeploymentRun: ...

