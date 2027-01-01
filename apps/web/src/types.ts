import type { AdminCostCenterChangeRequest } from './cost-center-changes'
export type AzureCloud = 'commercial' | 'government'

export interface AzureConnection {
  id: string
  name: string
  azureCloud: AzureCloud
  azureTenantId: string
  authentication: 'managedIdentity' | 'clientSecret'
  clientId: string | null
  status: 'untested' | 'ready' | 'failed'
  statusMessage: string | null
  revision: number
  inUse: boolean
}

export type PrincipalKind =
  | 'user'
  | 'servicePrincipal'
  | 'managedIdentity'
  | 'agentIdentity'
  | 'agentUser'
  | 'securityGroup'

/** The caller's MOSAIC roles, from `GET /api/v1/console/me`. Only a caller with a MOSAIC role gets
 * one, so `isAdmin` false means the caller holds the User role alone. */
export interface ConsoleAccess {
  roles: string[]
  isAdmin: boolean
}

export interface Principal {
  id: string
  tenantId: string
  objectId: string
  kind: PrincipalKind
  label?: string
  detail?: string | null
  identityParentId?: string | null
  blueprintId?: string | null
  defaultCostCenterId?: string | null
  directoryVerifiedAt?: string | null
  createdAt: string
  updatedAt: string
}

export interface Group {
  id: string
  tenantId: string
  name: string
  description?: string
  purpose?: 'local' | 'costCenter'
  costCenterId?: string | null
  createdAt: string
  updatedAt: string
}

export interface GroupMembership {
  id: string
  tenantId: string
  groupId: string
  principalId: string
  createdAt: string
  updatedAt: string
}

export interface TokenEnforcement {
  counterKeyExpression: string
  tokensPerMinute?: number
  tokenQuota?: number
  tokenQuotaPeriod?: QuotaPeriod
  estimatePromptTokens: boolean
}

export type QuotaPeriod = 'Hourly' | 'Daily' | 'Weekly' | 'Monthly' | 'Yearly'

export interface CostCenterRef {
  id: string
  name: string
  code: string
}

export interface PersonLimits {
  tokensPerMinute: number | null
  tokenQuota: number | null
  tokenQuotaPeriod: QuotaPeriod | null
  callsPerMinute: number | null
  callQuota: number | null
  callQuotaPeriod: QuotaPeriod | null
}

export interface PooledQuota {
  monthlyTokens: number | null
  monthlyCalls: number | null
}

export interface CostCenterLimit {
  /** A pool model's `scopeId` names its pool. */
  resource: { kind: 'modelApi' | 'mcpServer' | 'poolModel'; id: string; scopeId?: string | null }
  person: PersonLimits | null
  pool: PooledQuota | null
}

export interface CostCenterMember {
  principalId: string
  addedAt: string
  addedBy: string | null
}

export interface CostCenterMemberView {
  principalId: string
  objectId: string | null
  label: string | null
  kind: PrincipalKind | null
  explicit: boolean
  isDefault: boolean
  addedAt: string | null
}

/**
 * Grants under a cost center that MOSAIC hasn't finished checking after a change that may have
 * stopped their subjects charging it. Applies leave the grants it covers out until it's settled.
 */
export interface PendingRecheck {
  id: string
  reason: 'memberRemoved' | 'defaultChanged' | 'tenantDefaultChanged'
  /** The principal whose grants to check, or null for every grant under the cost center. */
  subjectId: string | null
  /** The grants it has left, once a check couldn't finish. */
  entitlementIds: string[] | null
  requestedAt: string
  requestedBy: string | null
  lastCheckedAt?: string | null
  verificationError?: string | null
}

export type CostCenterSetupState = 'setupRequired' | 'ready' | 'exempt'
export type DirectoryOperationState = 'pending' | 'succeeded' | 'failed' | 'unknown'
export type CostCenterResourceAccessMode = 'automatic' | 'requestOnly' | 'notAvailable'

export interface EntraGroupBinding {
  directoryTenantId: string
  groupObjectId: string
  provenance: 'attached' | 'created'
  verificationState: 'unverified' | 'verified' | 'failed'
  verifiedAt: string | null
  verificationError?: string | null
}

export type CostCenterGroupSetup =
  | { mode: 'attach'; groupObjectId: string; acknowledgeMembershipChanges: true }
  | { mode: 'create'; displayName?: string | null }

export interface CostCenterResourceAccess {
  resource: CostCenterLimit['resource']
  mode: CostCenterResourceAccessMode
}

export interface CostCenterCreate {
  name: string
  code: string
  description?: string | null
  owners?: string[]
  keysAllowed?: boolean
  groupSetup?: CostCenterGroupSetup | null
  resourceAccess?: CostCenterResourceAccess[]
  pocSelections?: PocSelection[]
}

export type PocRole = 'technical' | 'billing'
export interface PocSelection { role: PocRole; objectId: string }
export interface CostCenterPoc extends PocSelection { displayName: string; approvedBy: string; approvedAt: string }
export interface PocAssignmentsUpdate { assignments: PocSelection[]; revision: string; reason: string }

export type CostCenterUpdate = Partial<Omit<CostCenterCreate, 'pocSelections'>> & {
  discoverable?: boolean
  publicPurpose?: string | null
  acknowledgeMembershipChanges?: true
  expectedResourceAccessVersion?: string
}

export interface CostCenterGroupCapabilities {
  available: boolean
  directoryTenantId: string | null
  canReadGroups: boolean
  canCreateGroups: boolean
  canAddUsers: boolean
  canAddServicePrincipals: boolean
  canRemoveMembers: boolean
  applicationPermissions: string[]
  advisory: true
  memberListingApi: 'beta'
  memberListingNotice: string
  message?: string | null
  errorCode?: string | null
}

export interface CostCenterDirectoryOperationView {
  id: string
  tenantId: string
  entityType: 'costCenterDirectoryOperation'
  costCenterId: string
  kind: 'createGroup' | 'addMember' | 'removeMember'
  directoryTenantId: string
  groupObjectId: string | null
  memberObjectId: string | null
  memberKind: PrincipalKind | null
  displayName: string | null
  description: string | null
  requestedBy: string
  state: DirectoryOperationState
  errorCode?: string | null
  errorMessage?: string | null
  errorDetails?: {
    httpStatus?: number | null
    graphCode?: string | null
    graphMessage?: string | null
    requestId?: string | null
    clientRequestId?: string | null
    retryAfter?: number | null
  } | null
  directoryUpdated: boolean
  canRetry: boolean
  propagationNotice?: string | null
  keyRevocationNotice?: string | null
  recoveryNotice?: string | null
  createdAt: string
  updatedAt: string
}

export interface CostCenterDirectMember {
  objectId: string
  kind: PrincipalKind | null
  odataType: string
  displayName: string | null
  detail: string | null
  appId: string | null
  membershipType: 'direct'
}

export interface CostCenterDirectoryMembers {
  directoryTenantId: string
  groupObjectId: string
  members: CostCenterDirectMember[]
  nextCursor: string | null
  apiVersion: 'beta'
  previewNotice: string
}

export interface CostCenter {
  id: string
  tenantId: string
  entityType: 'costCenter'
  name: string
  code: string
  description: string | null
  discoverable?: boolean
  publicPurpose?: string | null
  owners: string[]
  pocs?: CostCenterPoc[]
  pocRevision?: string | null
  /** What each list holds. A save sends back the one it started from, so it can't undo a newer change. */
  limitsVersion?: string | null
  resourceAccessVersion?: string | null
  entraBinding?: EntraGroupBinding | null
  /** Derived by the server from the stable General identity, never from its editable name. */
  setupState: CostCenterSetupState
  resourceAccess: CostCenterResourceAccess[]
  directoryOperations?: CostCenterDirectoryOperationView[]
  /** Legacy records only; never an editable roster for Entra-backed centers. */
  members: CostCenterMember[]
  groupId?: string | null
  /** Saved roster revision, not an APIM synchronization status. */
  membershipRevision?: number
  keysAllowed: boolean
  limits: CostCenterLimit[]
  builtIn: boolean
  pendingRechecks?: PendingRecheck[]
  createdAt: string
  updatedAt: string
  isTenantDefault: boolean
  memberDetails: CostCenterMemberView[]
  grantCount: number
  enabledGrantCount: number
  defaultFor: number
}

/** How a grant treats the cost-center header on a token call. See ADR 0038. */
export type AttributionMode = 'header-optional' | 'header-required' | 'infer-only'
export type AttributionReason = 'priority' | 'default' | 'order' | 'oldest' | 'generous'

/** What the gateway does with a token call that names no cost center, for one caller. */
export interface ConnectionAttribution {
  mode: AttributionMode
  header: 'optional' | 'required' | 'ignored'
  /** Which setting decided the mode; null while a changed setting waits for an apply. */
  modeScope?: 'organization' | 'resource' | 'costCenter' | 'entitlement' | null
  /** Null when such a call is refused, or when it depends on who calls. */
  withoutHeader?: CostCenterRef | null
  reason?: AttributionReason | null
  refusal?: string | null
  /** The cost centers this caller can name. */
  costCenters: CostCenterRef[]
  groupsKnown: boolean
}

/** The cost centers charged first for one caller, or for every member of a security group. */
export interface AttributionPriority {
  principalId: string
  objectId: string
  kind: 'user' | 'application' | 'securityGroup'
  displayName: string
  costCenterIds: string[]
}

/** A mode for one grant, one cost center, or one model or MCP server. */
export interface AttributionException {
  scope: 'resource' | 'costCenter' | 'entitlement'
  costCenterId?: string | null
  resource?: EntitlementResource | null
  entitlementId?: string | null
  mode: AttributionMode
  setBy?: string | null
  setAt?: string | null
}

export interface AttributionPolicy {
  revision: string | null
  mode: AttributionMode
  undecided: 'pick' | 'refuse'
  /** Cost center IDs, the one charged first at the start. Any not listed come after them. */
  order: string[]
  priorities: AttributionPriority[]
  exceptions: AttributionException[]
  headerConflict: boolean
}

/** One cost center, model or MCP server a tag is on, with the value a static tag has there. */
export interface TagUse {
  costCenterId?: string | null
  resource?: EntitlementResource | null
  value?: string | null
}

export interface TagAllowedValue {
  /** The text the claim must hold, compared without case. */
  match: string
  value: string
}

export interface TagDefinition {
  key: string
  label: string
  source: 'static' | 'claim'
  /** On every governed call, not only the uses below. Claim tags only. */
  everywhere: boolean
  uses: TagUse[]
  claim?: string | null
  fallback: string
  maxLength: number
  /** Empty when any value is allowed, once cleaned. */
  values: TagAllowedValue[]
}

export interface TagPreview {
  value: string
  /** The claim is one known to identify a person. */
  personal: boolean
}

/** A published model, pool or MCP server that records a tag, or will once it's applied. */
export interface TagPublication {
  kind: 'model' | 'pool' | 'mcp'
  id: string
  name: string
  gatewayId: string
  appliedKeys: string[]
  /** Tags an apply would add, change or stop recording. */
  waitingKeys: string[]
}

export interface TagSettingsUpdate {
  revision: string | null
  enabled: boolean
  personalClaimsAllowed: boolean
  definitions: TagDefinition[]
}

export interface TagSettings extends TagSettingsUpdate {
  /** Tags whose claim is known to identify a person. */
  personalKeys: string[]
  policyBytes: number
  policyLimitBytes: number
  publications: TagPublication[]
}

export interface AttributionPolicyUpdate {
  revision: string | null
  mode: AttributionMode
  undecided: 'pick' | 'refuse'
  order: string[]
  priorities: Pick<AttributionPriority, 'principalId' | 'costCenterIds'>[]
  exceptions: Pick<AttributionException, 'scope' | 'costCenterId' | 'resource' | 'entitlementId' | 'mode'>[]
}

export interface AttributionCheckCostCenter extends CostCenterRef {
  mode: AttributionMode
  viaGroupName?: string | null
}

/** Who pays when a caller names no cost center, from the last applied policy. */
export interface AttributionCheckResult {
  charged?: AttributionCheckCostCenter | null
  reason?: AttributionReason | null
  refusal?: string | null
  headerIgnored: boolean
  held: AttributionCheckCostCenter[]
  groupsKnown: boolean
  applied: boolean
  /** False when the resource takes keys only. */
  tokensAccepted: boolean
}

export interface CostCenterSettings {
  creationRequestsEnabled?: boolean
  membershipRequestsEnabled?: boolean
  id: string
  tenantId: string
  defaultCostCenterId: string
  createdAt?: string
  updatedAt?: string
}

/** What happens when a cost center has spent all its monthly budget. See ADR 0023. */
export type BudgetAction = 'block' | 'continue'
export type BudgetLevel = 'ok' | 'warning' | 'exceeded' | 'blocked'
export type BudgetUnblockReason = 'newMonth' | 'budgetRaised' | 'blockingOff' | 'budgetRemoved'

export interface BudgetNotification {
  id: string
  kind: 'threshold' | 'blocked' | 'unblocked'
  threshold: number | null
  reason: 'budgetUsed' | BudgetUnblockReason | null
  status: 'sending' | 'sent' | 'failed' | 'skipped'
  recipients: number
  attempts: number
  createdAt: string
  firstAttemptAt: string | null
  sentAt: string | null
  error: string | null
}

/** Whether one managed gateway is refusing a blocked cost center's calls yet. */
export interface BudgetGateway {
  gatewayId: string
  name: string
  enforcing: boolean
  syncedAt: string | null
  error: string | null
}

export interface BudgetStatus {
  level: BudgetLevel
  month: string
  monthToDate: number | null
  forecast: number | null
  /** Spend so far as a share of the amount: 0.5 is half the budget. */
  used: number | null
  forecastUsed: number | null
  through: string | null
  unpricedTokens: number
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
  crossed: number[]
  blocked: boolean
  blockedAt: string | null
  unblockedAt: string | null
  unblockReason: BudgetUnblockReason | null
  notifications: BudgetNotification[]
  evaluatedAt: string | null
  error: string | null
  gateways: BudgetGateway[]
}

export interface BudgetView {
  id: string
  scope: 'costCenter' | 'organization'
  costCenter: CostCenterRef | null
  amount: number
  currency: 'USD'
  thresholds: number[]
  recipients: string[]
  notifyOwners: boolean
  owners: string[]
  action: BudgetAction
  updatedAt: string
  updatedBy: string | null
  status: BudgetStatus
}

export type BudgetUnit = 'usd' | 'tokens'
/** UTC. Weeks start on Monday. */
export type BudgetPeriod = 'day' | 'week' | 'month'

export interface RoleLimit {
  unit: BudgetUnit
  period: BudgetPeriod
  amount: number
}

export interface RoleMember {
  kind: 'group' | 'person'
  objectId: string
  name: string
}

/** What each person who holds a role may use under one cost center. See ADR 0033. */
export interface BudgetRole {
  id: string
  name: string
  /** Held by everyone whom no other role covers. */
  default: boolean
  members: RoleMember[]
  limits: RoleLimit[]
}

export interface RoleBudgetsUpdate {
  roles: BudgetRole[]
  action: BudgetAction
}

export interface RoleLimitStatus extends RoleLimit {
  used: number | null
  share: number | null
  /** Some of their usage has no price, so they used at least `used`, or an unknown amount. */
  lowerBound: boolean
  /** Some of their calls may not have been reported, so they used at least `used`. */
  bestEffort?: boolean
  resetsAt: string
}

export interface RolePerson {
  objectId: string
  name: string
  detail: string | null
  roleId: string
  roleName: string
  level: BudgetLevel
  blockedAt: string | null
  limits: RoleLimitStatus[]
}

export interface RoleBudgetsView {
  costCenter: CostCenterRef
  roles: BudgetRole[]
  action: BudgetAction
  updatedAt: string | null
  updatedBy: string | null
  people: RolePerson[]
  peopleTotal: number
  near: number
  over: number
  blocked: number
  uncovered: number
  unresolved: number
  evaluatedAt: string | null
  gateways: BudgetGateway[]
  notes: string[]
}

export interface BudgetUpdate {
  amount: number
  thresholds: number[]
  recipients: string[]
  notifyOwners: boolean
  action: BudgetAction
}

export interface BudgetOverview {
  month: string
  organization: BudgetView | null
  costCenters: BudgetView[]
  unbudgeted: number
  email: { enabled: boolean; ready: boolean }
  priced: boolean
  notes: string[]
}

/** Saved Graph sender and revision-bound test evidence. */
export interface EmailSettings {
  enabled: boolean
  provider: 'graph' | 'acs'
  senderMailboxId: string | null
  sender: string | null
  configured: boolean
  migrationRequired: boolean
  revision: number
  ready: boolean
  updatedAt: string | null
  updatedBy: string | null
  lastTestAt: string | null
  lastTestError: string | null
  lastTestRevision: number | null
  lastTestOutcome: string | null
  lastTestRequestId: string | null
}

export interface EmailSettingsUpdate {
  enabled: boolean
  senderMailboxId: string | null
  sender: string | null
  expectedRevision?: number
}

export interface EmailTestResult {
  sent: boolean
  evidenceRecorded?: boolean
  to: string
  operationId: string | null
  error: string | null
  outcome: 'providerAccepted' | 'retryableFailure' | 'permanentFailure' | 'unknownOutcome'
  testedAt: string
  configurationRevision: number
  requestId: string | null
  errorCode: string | null
}

export interface GrantKey {
  entitlementId: string
  subscriptionName: string
  exists: boolean
  costCenter: CostCenterRef | null
  rotated: KeySlot | null
  /** A pool model grant's pool. */
  poolId?: string | null
  /** The other pool models the same key serves, so a change to it changes their access too. */
  keySharedWith?: KeySharedModel[]
}

export interface GrantRevocation {
  reason: 'costCenterMembership'
  costCenterId: string
  revokedAt: string
  revokedBy: string
}

export type CatalogVisibility = 'catalog' | 'private'

export interface RequestEnforcement {
  counterKeyExpression: string
  calls?: number
  renewalPeriodSeconds?: number
  callQuota?: number
  callQuotaPeriod?: QuotaPeriod
}

export interface EntitlementEnforcement {
  tokens?: TokenEnforcement | null
  requests?: RequestEnforcement | null
}

export type EntitlementSubjectKind = 'user' | 'group' | 'application' | 'securityGroup'

export type EntitlementResourceKind =
  | 'modelApi'
  | 'mcpServer'
  | 'modelDeployment'
  | 'product'
  | 'poolModel'

export interface EntitlementSubject {
  kind: EntitlementSubjectKind
  id: string
}

export interface EntitlementResource {
  kind: EntitlementResourceKind
  id: string
  /** The gateway or model endpoint an observed resource was read from, or a pool model's pool. */
  scopeId?: string | null
}


export type EnvironmentColor =
  'brand' | 'danger' | 'important' | 'informative' | 'severe' | 'subtle' | 'success' | 'warning'
export type EnvironmentResourceKind = 'gateway' | 'modelEndpoint' | 'mcpEndpoint'
export type VerdictLevel = 'allowed' | 'warning' | 'blocked'

export interface EnvironmentDefinition {
  key: string
  displayName: string
  description?: string | null
  color: EnvironmentColor
  production: boolean
  aliases: string[]
  acceptsEndpointsFrom: string[]
  order: number
  builtIn: boolean
}

export interface EnvironmentUsage {
  gateways: number
  modelEndpoints: number
  mcpEndpoints: number
}

export interface EnvironmentWithUsage extends EnvironmentDefinition {
  usage: EnvironmentUsage
}

export interface EnvironmentVerdict {
  level: VerdictLevel
  reason: string
  gatewayEnvironment: string | null
  endpointEnvironment: string | null
  viaException: boolean
}

export interface EnvironmentCompatibilityCell extends EnvironmentVerdict {}

export interface EnvironmentCatalogView {
  environments: EnvironmentWithUsage[]
  requireClassification: boolean
  unclassified: EnvironmentUsage
  compatibility: EnvironmentCompatibilityCell[]
  updatedAt?: string | null
}

export interface EnvironmentCreate {
  key: string
  displayName: string
  description?: string | null
  color: EnvironmentColor
  production?: boolean
  aliases?: string[]
  acceptsEndpointsFrom?: string[]
  order?: number
}

export interface EnvironmentUpdate {
  displayName?: string
  description?: string | null
  color?: EnvironmentColor
  production?: boolean
  aliases?: string[]
  acceptsEndpointsFrom?: string[]
  order?: number
}

export interface EnvironmentSettingsUpdate {
  requireClassification: boolean
}

export interface EnvironmentSuggestion {
  resourceKind: EnvironmentResourceKind
  resourceId: string
  resourceName: string
  suggestedEnvironment: string | null
  source: 'azureTag' | 'legacyLabel' | null
  evidence: string | null
}

export interface EnvironmentSuggestionList {
  items: EnvironmentSuggestion[]
}

export interface EnvironmentAssignment {
  resourceKind: EnvironmentResourceKind
  resourceId: string
  environment: string | null
}

export interface EnvironmentAssignmentRequest {
  assignments: EnvironmentAssignment[]
  acknowledgeGrants?: boolean
}

export interface EnvironmentAssignmentOutcome extends EnvironmentAssignment {
  resourceName: string
  previousEnvironment: string | null
  status: 'applied' | 'unchanged' | 'failed'
  message?: string | null
}

export interface EnvironmentAssignmentResult {
  results: EnvironmentAssignmentOutcome[]
  grantsCarried: number
  warnings: string[]
}

export interface BlockedPublication {
  kind?: 'model' | 'mcp' | 'pool'
  publicationId: string
  displayName?: string | null
  status: string
  gatewayId: string
  gatewayName: string
  gatewayEnvironment: string | null
  modelEndpointId?: string | null
  modelEndpointName?: string | null
  deploymentName?: string | null
  mcpEndpointId?: string | null
  mcpEndpointName?: string | null
  endpointEnvironment: string | null
  verdict: EnvironmentVerdict
}

export interface PublicationsBlockedDetails {
  reason: 'publicationsBlocked'
  publications: BlockedPublication[]
  suggestedAssignments: EnvironmentAssignment[]
}

export interface AffectedGrant {
  entitlementId: string
  subject: EntitlementSubject
  subjectLabel?: string | null
  resource: EntitlementResource
  resourceName?: string | null
  movedResource: {
    resourceKind: EnvironmentResourceKind
    resourceId: string
    resourceName: string
  }
  fromEnvironment: string | null
  toEnvironment: string | null
}

export interface GrantsAcknowledgmentRequiredDetails {
  reason: 'grantsAcknowledgmentRequired'
  grants: AffectedGrant[]
  grantCount: number
  principalCount: number
  truncated: boolean
}

export interface EnvironmentInUseDetails {
  reason: 'environmentInUse'
  environment: string
  usage: EnvironmentUsage
  resources: Array<{ resourceKind: EnvironmentResourceKind; resourceId: string; resourceName: string }>
  referencedBy: string[]
}

export interface EnvironmentChangedDetails {
  reason: 'environmentChanged'
  requestedEnvironment: string | null
  currentEnvironment: string | null
}

export interface EnvironmentFinding {
  id: string
  kind:
    | 'blockedPublication'
    | 'backendCrossesEnvironments'
    | 'apiCrossesEnvironments'
    | 'mcpServerCrossesEnvironments'
  confidence: 'certain' | 'high' | 'medium'
  gatewayId: string
  gatewayName: string
  gatewayEnvironment: string | null
  subject: {
    kind: 'publication' | 'backend' | 'api' | 'mcpServer'
    id: string
    name: string
    apiName: string | null
  }
  target: {
    resourceKind: EnvironmentResourceKind
    resourceId: string
    resourceName: string
    environment: string | null
  }
  verdict: EnvironmentVerdict
  evidence: string
  message: string
}

export interface EnvironmentFindingList {
  items: EnvironmentFinding[]
  limitations: string[]
  generatedAt: string
}

export interface ResourceSummary {
  azureCloud?: AzureCloud
  kind: EntitlementResourceKind
  id: string
  scopeId?: string | null
  displayName: string | null
  gatewayId: string | null
  gatewayName: string | null
  environment: string | null
  available: boolean
}

export interface AccessRequestResourceSnapshot {
  azureCloud?: AzureCloud
  displayName: string | null
  gatewayId: string | null
  gatewayName: string | null
}

export type BindingSource = 'inferred' | 'manual' | 'orchestrated'

export interface EntitlementBinding {
  gatewayId: string
  apimProductName?: string | null
  apimSubscriptionName?: string | null
  attributionKey?: string | null
  attributionPerMember?: boolean
  counterKeyExpression?: string | null
  source: BindingSource
  boundAt?: string | null
}

export interface ModelAccessSettings {
  keysEnabled: boolean
  entraEnabled: boolean
}

export interface EntitlementRuntime {
  keyState?: 'pending' | 'preparing' | 'ready' | 'failed' | 'deleted' | 'ineligible' | null
  keyError?: string | null
  publicationId: string
  status: 'pending' | 'applying' | 'applied' | 'revocationPending' | 'revoked' | 'failed' | 'unknown'
  appliedMethods?: ModelAccessSettings | null
  subscriptionName?: string | null
  keyExists?: boolean
  appliedAt?: string | null
  error?: string | null
  eligibilityRecheckPending?: boolean
  keyRevocationPending?: boolean
}

export interface Entitlement {
  id: string
  tenantId: string
  subject: EntitlementSubject
  resource: EntitlementResource
  costCenterId?: string
  costCenter?: CostCenterRef | null
  managedBy?: 'costCenterAutomatic' | null
  revocation?: GrantRevocation | null
  enabled: boolean
  enforcement?: EntitlementEnforcement | null
  binding?: EntitlementBinding | null
  notes?: string | null
  runtime?: EntitlementRuntime | null
  createdAt: string
  updatedAt: string
}

export interface ResolvedEntitlement {
  entitlement: Entitlement
  via: 'direct' | 'group' | 'securityGroup'
  viaGroupId?: string | null
  viaGroupName?: string | null
  costCenter?: CostCenterRef | null
  effective: boolean
  shadowedBy?: string | null
}

export type AccessRequestState = 'pending' | 'approved' | 'denied' | 'withdrawn'

export type RequestQuestionKind = 'shortText' | 'paragraph' | 'singleChoice' | 'multipleChoice' | 'acknowledgment'
export interface RequestFormScope {
  resourceKinds: ('modelApi' | 'poolModel' | 'mcpServer')[]
  resources: EntitlementResource[]
  environments: string[]
}
interface RequestQuestionBase {
  id: string
  label: string
  helpText: string | null
  required: boolean
  scope: RequestFormScope
}
export type RequestQuestion = RequestQuestionBase & (
  | { kind: 'shortText' | 'paragraph'; maxLength: number }
  | { kind: 'singleChoice' | 'multipleChoice'; options: { id: string; label: string }[]; allowCustomAnswer?: boolean }
  | { kind: 'acknowledgment' }
)
export interface RequestQuestionView {
  id: string
  kind: RequestQuestionKind
  label: string
  helpText: string | null
  required: boolean
  maxLength: number | null
  options: { id: string; label: string }[]
  allowCustomAnswer?: boolean
}
export interface RequestFormDefinition {
  formatVersion: 1 | 2
  enabled: boolean
  questions: RequestQuestion[]
}
export interface RequestFormConfiguration { revision: number; definition: RequestFormDefinition }
export interface RequestFormPublishInput {
  expectedRevision: number
  definition: RequestFormDefinition
  enableConfirmed: boolean
}
export interface RequestFormResolution {
  status: 'configured' | 'notRequired'
  formatVersion: 1 | 2
  revision: number
  contextRevision: string
  environment: string | null
  questions: RequestQuestionView[]
}
export interface RequestChoiceAnswer { optionIds: string[]; customText?: string }
export interface RequestFormAnswer { questionId: string; value: string | boolean | RequestChoiceAnswer }
export interface RequestFormSnapshotView {
  formatVersion: 1 | 2
  revision: number
  questions: RequestQuestionView[]
  answers: RequestFormAnswer[]
}
export interface RequestFormSummary { revision: number; questionCount: number; answerCount: number }

export interface AccessRequest {
  id: string
  tenantId: string
  requesterObjectId: string
  requesterPrincipalId?: string | null
  requesterName?: string | null
  requesterUsername?: string | null
  resource: EntitlementResource
  costCenterId?: string | null
  costCenter?: CostCenterRef | null
  costCenterGroupIds?: string[]
  requestedEnvironment?: string | null
  resourceSnapshot?: AccessRequestResourceSnapshot | null
  resourceSummary?: ResourceSummary | null
  justification?: string | null
  state: AccessRequestState
  decidedByObjectId?: string | null
  decidedAt?: string | null
  decisionNote?: string | null
  grantedEntitlementId?: string | null
  /** How the decision was made. The accepted options come only with the selected request's detail. */
  approvalProvenance?: {
    origin: 'manual' | 'bulk' | 'policy'; policyId?: string | null; policyRevision?: number | null; policyName?: string | null
    answerEvidence?: { formRevision: number; conditions: { questionId: string; operator: string; optionIds: string[] }[] } | null
  } | null
  createdAt: string
  updatedAt: string
  requestFormSummary?: RequestFormSummary | null
  recordedForm?: RequestFormSnapshotView | null
  requestForm?: RequestFormSnapshotView | null
}

/** Approving creates the requester's grant intent with these limits, never an APIM change. */
export interface AccessRequestApproval {
  note?: string | null
  enforcement?: EntitlementEnforcement | null
  confirmedEnvironment?: string
  costCenterId?: string
}

export interface CostCenterRequestApproval {
  costCenter: CostCenterCreate
  addRequester: boolean
  note?: string | null
}

export interface AdminCostCenterRequest {
  id: string
  tenantId: string
  entityType: 'costCenterRequest'
  requestKind: 'costCenter'
  requesterObjectId: string
  name: string
  code?: string | null
  description?: string | null
  justification: string
  proposedPocs?: { technical?: string | null; billing?: string | null } | null
  suggestedGroupObjectId?: string | null
  state: AccessRequestState
  approval?: (CostCenterRequestApproval & {
    costCenterId: string
    decidedByObjectId: string
    startedAt: string
  }) | null
  decidedByObjectId?: string | null
  decidedAt?: string | null
  decisionNote?: string | null
  costCenterId?: string | null
  preparationError?: string | null
  requesterMembershipState?: DirectoryOperationState | null
  requesterMembershipError?: string | null
  createdAt: string
  updatedAt: string
  costCenter?: CostCenterRef | null
  setupState?: CostCenterSetupState | null
  needsAdministratorAttention: boolean
}

export type CostCenterSettingsUpdate = Partial<Pick<CostCenterSettings, 'defaultCostCenterId' | 'creationRequestsEnabled' | 'membershipRequestsEnabled'>>

export interface AdminCostCenterMembershipRequest {
  id: string
  requestKind: 'costCenterMembership'
  requesterObjectId: string
  costCenter: CostCenterRef
  justification: string
  state: AccessRequestState
  createdAt: string
  updatedAt: string
  decidedAt?: string | null
  decisionNote?: string | null
  membershipState?: 'pending' | 'succeeded' | 'failed' | 'unknown' | null
  membershipError: string | null
  operationId: string | null
  needsAdministratorAttention: boolean
}

export interface RequestCounts {
  pendingResourceCount: number
  pendingCostCenterCount: number
  pendingMembershipCount?: number
  pendingChangeCount?: number
  pendingCount: number
}

export type AdminRequest =
  | { requestKind: 'resource'; request: AccessRequest }
  | { requestKind: 'costCenter'; request: AdminCostCenterRequest }
  | { requestKind: 'costCenterMembership'; request: AdminCostCenterMembershipRequest }
  | { requestKind: 'costCenterChange'; request: AdminCostCenterChangeRequest }

export interface PolicyPreview {
  contentSha256: string
  facets: PolicyFacet[]
  unrecognizedElements: string[]
  warnings: string[]
}

export interface ApiErrorBody {
  code?: string
  message?: string
  /** A message, or, when the request itself didn't validate, where and why it didn't. */
  detail?: string | ValidationIssue[]
  details?: Record<string, unknown>
}

/** One reason a request didn't validate. MOSAIC never repeats what the request sent. */
export interface ValidationIssue {
  loc?: Array<string | number>
  msg?: string
  type?: string
}

export type GatewayStatus =
  | 'pending'
  | 'connected'
  | 'degraded'
  | 'unauthorized'
  | 'unreachable'

export type ManagementMode = 'observe' | 'manage'
export type CapabilitySupport = 'available' | 'unavailable' | 'unknown'
export type GatewayPolicyName = 'rate-limit-by-key' | 'quota-by-key' | 'llm-token-limit' | 'llm-emit-token-metric'
export type PolicyCapabilityReason = 'documentedSupport' | 'unsupportedTier' | 'unknownTier' | 'unverifiedSku' | 'unsupportedApiShape' | 'unknownApiShape'
export type PolicyCapabilityNextAction = 'none' | 'checkGatewayAccess' | 'reviewResource' | 'chooseSupportedGateway' | 'reviewLimit'

export interface PolicyCapability {
  policy: GatewayPolicyName
  support: CapabilitySupport
  reason: PolicyCapabilityReason
  message: string
  nextAction: PolicyCapabilityNextAction
  documentationUrl: string
  maximumRenewalPeriodSeconds?: number | null
}

export interface GatewayPolicyCapabilities {
  gatewayId: string | null
  skuName: string | null
  tier: 'classic' | 'v2' | 'consumption' | 'unknown'
  apiShape: ApiShape | null
  observedAt?: string | null
  resource?: EntitlementResource | null
  policies: Record<GatewayPolicyName, PolicyCapability>
}

export interface PolicyCapabilityIssue extends Omit<PolicyCapability, 'reason' | 'maximumRenewalPeriodSeconds'> {
  field: string
  resource: EntitlementResource | null
  gatewayId: string | null
  skuName: string | null
  tier: GatewayPolicyCapabilities['tier']
  apiShape: ApiShape | null
  reason: PolicyCapabilityReason | 'invalidPolicyValue'
  minimum?: number | null
  maximum?: number | null
}

export type AccessEvaluation = 'effectivePermissions' | 'probe' | 'notEvaluated'

export type AiBackendKind =
  | 'azureOpenAi'
  | 'azureAiFoundry'
  | 'azureAiInference'
  | 'openAi'
  | 'anthropic'
  | 'googleVertex'
  | 'awsBedrock'
  | 'otherLlm'
  | 'none'

export type ImportSelection = 'detected' | 'manual'
export type McpTransportType = 'streamable' | 'sse' | 'unknown'
export type McpServerKind = 'restApiBacked' | 'passthrough'

/** One named URI template an API Management MCP server is reachable on. */
export interface McpServerRoute {
  name: string
  uriTemplate: string
}

export interface McpTool {
  name: string
  displayName: string
  description?: string | null
  backingApiName?: string | null
  backingOperationName?: string | null
}

export type PolicyScope = 'global' | 'product' | 'api' | 'operation'
export type PolicySection = 'inbound' | 'backend' | 'outbound' | 'onError' | 'unknown'
export type FacetConfidence = 'recognized' | 'partial' | 'unrecognized'

export type PolicyFacetKind =
  | 'rateLimit'
  | 'tokenLimit'
  | 'quota'
  | 'authentication'
  | 'authorization'
  | 'routing'
  | 'caching'
  | 'contentSafety'
  | 'transformation'
  | 'observability'
  | 'network'
  | 'fragmentInclude'
  | 'unrecognized'

export interface AccessRemediation {
  roleName: string
  roleDefinitionId: string
  scope: string
  principalId?: string | null
  command: string
  customRoleDefinition?: Record<string, unknown> | null
}

export interface GatewayAccess {
  canRead: boolean
  canWrite: boolean
  evaluation: AccessEvaluation
  checkedAt?: string | null
  missingActions: string[]
  remediation?: AccessRemediation | null
  message?: string | null
}

export interface GatewayCapabilities {
  skuName?: string | null
  skuCapacity?: number | null
  provisioningState?: string | null
  location?: string | null
  gatewayUrl?: string | null
  managementApiVersion: string
  aiGatewayPolicies: CapabilitySupport
  mcpServers: CapabilitySupport
  principalId?: string | null
  identityObserved: boolean
  /** Whether `principalId` is the system-assigned identity. Missing when it was read before MOSAIC recorded that. */
  principalSystemAssigned?: boolean | null
  /** `None`, `External`, or `Internal`; absent when MOSAIC has not recorded it. */
  virtualNetworkType?: string | null
  /** Where the gateway's calls to a public endpoint come from; empty when not deterministic. */
  egressIpAddresses?: string[]
  notes: string[]
}

export interface GatewayInventorySummary {
  apis: number
  aiApis: number
  mcpServers: number
  operations: number
  products: number
  subscriptions: number
  users: number
  groups: number
  backends: number
  namedValues: number
  policyDocuments: number
  policyFragments: number
  recognizedFacets: number
  unrecognizedFacets: number
  mosaicManagedFacets: number
}

export interface Gateway {
  azureCloud?: AzureCloud
  azureConnectionId?: string | null
  id: string
  tenantId: string
  name: string
  provider: 'apim'
  azureResourceId: string
  subscriptionId: string
  resourceGroup: string
  serviceName: string
  environment: string | null
  azureEnvironmentTag?: string | null
  /** @deprecated Use environment. Legacy display-only data. */
  environmentLabel?: string | null
  managementMode: ManagementMode
  status: GatewayStatus
  access: GatewayAccess
  capabilities: GatewayCapabilities
  inventory: GatewayInventorySummary
  lastSyncedAt?: string | null
  lastSyncError?: string | null
  createdAt: string
  updatedAt: string
}

export type GatewayRuntimeChoice =
  | { kind: 'azureManaged' }
  | { kind: 'selfHosted'; runtimeId: string }

export interface SelfHostedGatewayCandidate {
  gatewayName: string
  resourceId: string
}

export interface SelfHostedGatewayCreate {
  gatewayName: string
  ingressOrigin: string
  imageVersion: string
  imageDigest?: string
}

export interface SelfHostedGateway extends SelfHostedGatewayCreate {
  id: string
  parentGatewayId: string
  parentResourceId: string
  createdAt: string
  /** Set while an administrator's report that it no longer exists stands. */
  gone?: SelfHostedGone | null
}

/** What an administrator says became of a self-hosted gateway. */
export type SelfHostedGoneCause = 'removed' | 'clusterDeleted' | 'lost'

export interface SelfHostedGone {
  cause: SelfHostedGoneCause
  statements: ('noCopyRunning' | 'noInstanceInPortal')[]
  declaredBy: string
  declaredAt: string
  gatewayInApim: boolean
}

export interface SelfHostedGoneCreate {
  gatewayName: string
  cause: SelfHostedGoneCause
  noCopyRunning: true
  noInstanceInPortal?: boolean
}

/** All but `notPublished` may still hold something in API Management. */
export type SelfHostedRetirementState = 'enabled' | 'running' | 'unpublishing' | 'interrupted' | 'answered'
  | 'closed' | 'recovered' | 'notAttached' | 'notPublished'

export interface SelfHostedRetirementPublication {
  publicationId: string
  target: 'model' | 'mcp'
  displayName: string
  state: SelfHostedRetirementState
  /** When it was shut to everyone, so what its wait counts from. */
  since?: string | null
  /** The latest sign after `since` that the gateway still ran. */
  answeredAt?: string | null
  /** When a run that hasn't finished started. Nothing marks one whose process died. */
  runStartedAt?: string | null
  /** Who can call it, or once it's closed, who could. */
  callers: string[]
  /** MOSAIC made nothing in API Management for it, so there's only its saved record to remove. */
  recordOnly: boolean
  /** An MCP server's grants, disabled ones too. They go before its record can. */
  grants: number
  canUnpublish: boolean
  canRemove: boolean
  /** Why MOSAIC would refuse the next of those two now, in the words it would use. */
  blockedReason?: string | null
  blockedMessage?: string | null
}

/** How far a self-hosted gateway is from being forgotten, and what's in the way. */
export interface SelfHostedRetirement {
  runtimeId: string
  gone?: SelfHostedGone | null
  /** Why a standing report no longer counts. */
  voided?: string | null
  /** Null when nothing is left on it, because then MOSAIC doesn't ask Azure, or when Azure couldn't say. */
  gatewayInApim?: boolean | null
  /** Why MOSAIC can't change anything in its API Management service now. */
  readOnly?: string | null
  publications: SelfHostedRetirementPublication[]
  /** When the wait ends, or would if it were reported now. Null while something has nothing to count from. */
  readyAt?: string | null
  quietHours: number
  lastProofRunAt?: string | null
  /** Whether a call would be seen at all. */
  callsCounted: boolean
  lastCountedCallAt?: string | null
  approvedModelServers: string[]
  /** MOSAIC's sign-in API for MCP servers is on record as attached here. */
  mcpSignInAttached: boolean
}

export type SelfHostedCheckName = 'ingress' | 'topology' | 'backend' | 'boundary' | 'policy' | 'telemetry' | 'discovery'
export type SelfHostedOutcome = 'confirmed' | 'failed' | 'notRun'
export type SelfHostedStage = 'closed' | 'qualifying' | 'open'
export type SelfHostedLimitKind = 'callLimit' | 'callQuota' | 'tokenLimit' | 'tokenQuota'

export interface SelfHostedCheckState {
  check: SelfHostedCheckName
  state: 'confirmed' | 'failed' | 'expired' | 'unproven'
  neededFor: 'qualifying' | 'open'
  checkedAt?: string | null
  expiresAt?: string | null
}

export interface SelfHostedEvidenceCreate {
  publicationId: string
  rulesRevision: string
  evidenceScope?: string | null
  checkedAt: string
  results: Partial<Record<SelfHostedCheckName, SelfHostedOutcome>>
  fence: SelfHostedOutcome
  observedLimits: SelfHostedLimitKind[]
  steps: Record<string, SelfHostedOutcome>
  reportSha256: string
  verifierVersion: string
}

export interface SelfHostedEvidence extends SelfHostedEvidenceCreate {
  id: string
  createdAt: string
  expiresAt: string
}

export interface SelfHostedPublicationEvidence {
  publicationId: string
  target: 'model' | 'mcp'
  displayName: string
  apiName: string
  apiPath: string
  operationPath: string
  stage?: SelfHostedStage | null
  checks: SelfHostedCheckState[]
  limits: SelfHostedLimitKind[]
  observedLimits: SelfHostedLimitKind[]
}

export interface SelfHostedEvidenceSummary {
  runtimeId: string
  publications: SelfHostedPublicationEvidence[]
  records: SelfHostedEvidence[]
}

export interface SelfHostedRuntimeReview {
  runtimeId: string
  gatewayName: string
  imageVersion: string
  ingressOrigin: string
  parentName: string
  parentResourceId: string
  parentIngress?: string | null
  apiName: string
  associationId: string
  bindingId: string
  operationPath: string
  apiVersion?: string | null
  discoveryAssociationId?: string | null
  discoveryPath?: string | null
  blockers: string[]
  stage: SelfHostedStage
  appliedStage?: SelfHostedStage | null
  narrowing: boolean
  checks: SelfHostedCheckState[]
  limits: SelfHostedLimitKind[]
  observedLimits: SelfHostedLimitKind[]
  /** Present when calls go to a model server on the customer's own network. */
  privateBackend?: PrivateBackend | null
  clientCertificate?: ClientCertificateState | null
}

export type SelfHostedServer = 'vllm' | 'nim'
/** What keeps anyone but the approved gateway from using a self-hosted model server. */
export type BackendProtection = 'apiKey' | 'mutualTls' | 'networkBoundary'

export interface PrivateBackend {
  server: SelfHostedServer
  /** The exact host and port approved for one gateway. */
  address: string
  protection: BackendProtection
  clientCertificateId?: string | null
}

/** A client certificate in API Management, as read for a review. Never its private key. */
export interface ClientCertificateState {
  certificateId: string
  expiresOn?: string | null
  problem?: string | null
}

/** A model server on the customer's network, reached only through one self-hosted gateway. */
export interface SelfHostedModelSettings {
  gatewayId: string
  runtimeId: string
  runtimeName: string
  server: SelfHostedServer
  protection: BackendProtection
  clientCertificateId?: string | null
  approval: { runtimeId: string; address: string; approvedBy?: string | null; approvedAt: string }
}

export interface SelfHostedModelCreate {
  runtimeId: string
  server: SelfHostedServer
  protection: BackendProtection
  clientCertificateId?: string
  /** The address the administrator ticked, which must match the endpoint's own. */
  approvedAddress: string
}

export interface SelfHostedProtectionUpdate {
  protection: Exclude<BackendProtection, 'apiKey'>
  clientCertificateId?: string
}

export type GatewaySyncStatus = 'running' | 'succeeded' | 'partial' | 'failed'

export interface GatewaySyncRun {
  id: string
  tenantId: string
  gatewayId: string
  status: GatewaySyncStatus
  startedAt: string
  completedAt?: string | null
  durationMs?: number | null
  counts: GatewayInventorySummary
  removed: number
  errors: string[]
}

export interface GatewaySuggestion {
  azureCloud?: AzureCloud
  azureConnectionId?: string | null
  azureResourceId: string
  serviceName: string
  resourceGroup: string
  subscriptionId: string
  alreadyRegistered: boolean
  gatewayId?: string | null
  reason: string
  azureEnvironmentTag?: string | null
  suggestedEnvironment?: string | null
}

export interface ObservedApi {
  id: string
  name: string
  displayName: string
  path: string
  protocols: string[]
  serviceUrl?: string | null
  apiType?: string | null
  apiRevision?: string | null
  apiVersion?: string | null
  isCurrent: boolean
  subscriptionRequired: boolean
  aiKind: AiBackendKind
  aiSignals: string[]
  operationCount: number
  productNames: string[]
}

export interface ObservedOperation {
  id: string
  apiName: string
  name: string
  displayName: string
  method: string
  urlTemplate: string
}

/** What an API on a gateway is governed as. One of these at most. */
export type GovernedAs = 'api' | 'modelApi' | 'mcpServer'

/** An ordinary API an administrator put on record. It keeps what the gateway said at that moment. */
export interface GovernedApi {
  id: string
  tenantId: string
  gatewayId: string
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  protocols: string[]
  apiType?: string | null
  apiRevision?: string | null
  apiVersion?: string | null
  subscriptionRequired: boolean
  operationCount: number
  productNames: string[]
  visibility: CatalogVisibility
  summary?: string | null
  owningTeam?: string | null
  contactUrl?: string | null
  adoptedAt: string
  adoptedBy?: string | null
  createdAt: string
  updatedAt: string
}

export interface GovernedApiCandidate {
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  apiType?: string | null
  subscriptionRequired: boolean
  operationCount: number
  productNames: string[]
  aiKind: AiBackendKind
  governedAs?: GovernedAs | null
  inLatestSync?: boolean | null
}

export interface GovernedApiCandidateList {
  gatewayId: string
  snapshotId?: string | null
  lastSyncedAt?: string | null
  candidates: GovernedApiCandidate[]
}

export interface GovernedApiDetail {
  api: GovernedApi
  /** False once the API is gone from the gateway. Null when the latest sync couldn't say. */
  inLatestSync: boolean | null
  lastSyncedAt?: string | null
  operations: ObservedOperation[]
}

export interface GovernedApiUpdate {
  visibility?: CatalogVisibility
  summary?: string | null
  owningTeam?: string | null
  contactUrl?: string | null
}

export interface ObservedMcpServer {
  id: string
  name: string
  displayName: string
  path: string
  protocols: string[]
  serviceUrl?: string | null
  kind: McpServerKind
  transportType: McpTransportType
  endpoints: McpServerRoute[]
  tools: McpTool[]
  toolCount: number
  subscriptionRequired: boolean
  productNames: string[]
}

interface ModelApiDetails {
  id: string
  tenantId: string
  gatewayId: string
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  protocols: string[]
  aiKind: AiBackendKind
  aiSignals: string[]
  subscriptionRequired: boolean
  operationCount: number
  productNames: string[]
  visibility: CatalogVisibility
  summary?: string | null
  selection: ImportSelection
  importedAt: string
  importedBy?: string | null
  createdAt: string
  updatedAt: string
}

export type ModelApi = ModelApiDetails & (
  | { importedFromSnapshotId: string; publicationId?: string | null }
  | { importedFromSnapshotId: null; publicationId: string }
)

export interface McpServer {
  id: string
  tenantId: string
  gatewayId: string
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  protocols: string[]
  kind: McpServerKind
  transportType: McpTransportType
  endpoints: McpServerRoute[]
  tools: McpTool[]
  toolCount: number
  subscriptionRequired: boolean
  productNames: string[]
  visibility: CatalogVisibility
  summary?: string | null
  selection: ImportSelection
  importedFromSnapshotId?: string | null
  publicationId?: string | null
  importedAt: string
  importedBy?: string | null
  createdAt: string
  updatedAt: string
}

export interface ModelApiCandidate {
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  aiKind: AiBackendKind
  aiSignals: string[]
  operationCount: number
  productNames: string[]
  recommended: boolean
  alreadyImported: boolean
}

export interface McpServerCandidate {
  apiName: string
  displayName: string
  path: string
  serviceUrl?: string | null
  kind: McpServerKind
  transportType: McpTransportType
  toolCount: number
  recommended: boolean
  alreadyImported: boolean
}

export interface ModelApiCandidateList {
  gatewayId: string
  snapshotId?: string | null
  lastSyncedAt?: string | null
  candidates: ModelApiCandidate[]
}

export interface McpServerCandidateList {
  gatewayId: string
  snapshotId?: string | null
  lastSyncedAt?: string | null
  support: CapabilitySupport
  candidates: McpServerCandidate[]
}

export interface ObservedProduct {
  id: string
  name: string
  displayName: string
  description?: string | null
  state?: string | null
  subscriptionRequired: boolean
  approvalRequired: boolean
  subscriptionsLimit?: number | null
  apiNames: string[]
}

export interface ObservedSubscription {
  id: string
  name: string
  displayName?: string | null
  scope: string
  scopeKind: 'allApis' | 'product' | 'api' | 'unknown'
  scopeName?: string | null
  state?: string | null
  ownerLabel?: string | null
  createdDate?: string | null
}

export interface ObservedApimUser {
  id: string
  name: string
  displayName?: string | null
  email?: string | null
  state?: string | null
  identityProviders: string[]
  entraObjectId?: string | null
  groupNames: string[]
}

export interface ObservedApimGroup {
  id: string
  name: string
  displayName: string
  description?: string | null
  groupType?: string | null
  builtIn: boolean
}

export interface ObservedBackend {
  id: string
  name: string
  title?: string | null
  url?: string | null
  protocol?: string | null
  aiKind: AiBackendKind
}

export interface ObservedNamedValue {
  id: string
  name: string
  displayName: string
  secret: boolean
  tags: string[]
  keyVaultSecretIdentifier?: string | null
}

export interface PolicyFacet {
  kind: PolicyFacetKind
  element: string
  section: PolicySection
  summary: string
  details: string[]
  attributes: Record<string, string>
  confidence: FacetConfidence
  managedByMosaic: boolean
}

export interface ObservedPolicyDocument {
  id: string
  scope: PolicyScope
  scopeId: string
  scopeLabel: string
  contentSha256: string
  elementCount: number
  facets: PolicyFacet[]
  unrecognizedElements: string[]
}

export interface ObservedPolicyFragment {
  id: string
  name: string
  description?: string | null
  contentSha256: string
  managedByMosaic: boolean
  facets: PolicyFacet[]
  unrecognizedElements: string[]
}

export interface GatewayPolicyView {
  documents: ObservedPolicyDocument[]
  fragments: ObservedPolicyFragment[]
  recognizedCount: number
  unrecognizedCount: number
  mosaicManagedCount: number
}

export type ModelProvider = 'azureOpenAi' | 'azureAiFoundry' | 'openAiCompatible' | 'awsBedrock' | 'googleVertex' | 'anthropic' | 'openAi'
/** What an administrator decided about an endpoint on the Anthropic API. */
export interface AnthropicSettings {
  /** Every message must be processed in the United States, which costs 10% more. */
  usProcessingOnly: boolean
  /** Present only on an endpoint the gateway signs in to without a key. */
  federation?: AnthropicFederation | null
}
/** A gateway whose identity an administrator says their sign-in rule at Anthropic matches. */
export interface CoveredGateway {
  gatewayId: string
  /** The identity they were shown when they said so. */
  objectId: string
}
/** How gateways sign in to the Anthropic API without a key. None of it is secret. */
export interface AnthropicFederation {
  organizationId: string
  ruleId: string
  /** Required when the rule covers all workspaces, or more than one. */
  workspaceId?: string | null
  entraAudience: string
  gateways: CoveredGateway[]
}
/** What can change on a registered endpoint. A value that's left out stays as it is. */
export interface AnthropicSettingsUpdate {
  usProcessingOnly?: boolean
  gateways?: CoveredGateway[]
}
/** A gateway an administrator says a mapping at OpenAI matches, and who it signs in as. */
export interface OpenAiCoveredGateway extends CoveredGateway {
  serviceAccountId: string
}
/** How gateways sign in to the OpenAI API without a key. None of it is secret. */
export interface OpenAiFederation {
  identityProviderId: string
  entraAudience: string
  gateways: OpenAiCoveredGateway[]
}
/** Present only on an OpenAI API endpoint the gateway signs in to without a key. */
export interface OpenAiSettings {
  federation: OpenAiFederation
}
/** What can change on a registered endpoint: the whole list of gateways. */
export interface OpenAiSettingsUpdate {
  gateways: OpenAiCoveredGateway[]
}
export type EndpointAuthMode = 'managedIdentity' | 'apiKey' | 'none'
export interface VertexConfiguration {
  projectId: string
  location: 'us'
  apiVersion: 'v1'
  authMode: 'workloadIdentityFederation' | 'serviceAccountKey' | 'apiKey'
  serviceAccount?: string | null
  workloadIdentityAudience?: string | null
  /** What the gateway asks Microsoft Entra for a token for. Records saved before it existed lack it. */
  entraAudience?: string | null
}
export type ModelEndpointStatus =
  | 'pending'
  | 'connected'
  | 'degraded'
  | 'unauthorized'
  | 'unreachable'

/**
 * How MOSAIC established whether a gateway can invoke an endpoint.
 *
 * `notEvaluated` is deliberately distinct from a negative answer: MOSAIC not being able to read
 * role assignments is not the same as the gateway lacking the role. It is also used whenever
 * something MOSAIC cannot evaluate stands in the way, such as an ABAC condition.
 */
export type RuntimeAccessEvaluation =
  | 'roleAssignments'
  | 'noGatewayIdentity'
  | 'notApplicable'
  | 'notEvaluated'

/** What the runtime check found. Absent on results recorded before it was introduced. */
export type RuntimeAccessReason =
  | 'granted'
  | 'missingRole'
  | 'narrowerScope'
  | 'conditional'
  | 'roleUnreadable'
  | 'denyAssignment'
  | 'networkUnreachable'
  | 'networkUnverified'
  | 'assignmentsUnreadable'
  | 'noGatewayIdentity'
  | 'identityNotObserved'
  | 'accountKindUnconfirmed'

export type RuntimeRoleFindingKind =
  | 'sufficient'
  | 'insufficient'
  | 'narrowerScope'
  | 'conditional'
  | 'unreadable'

/** One of the gateway's role assignments, and what it does for the published API. */
export interface RuntimeRoleFinding {
  kind: RuntimeRoleFindingKind
  roleName?: string | null
  roleDefinitionId?: string | null
  scope: string
  inherited: boolean
  missingDataActions: string[]
}

export type NetworkReachability = 'reachable' | 'unreachable' | 'unverified' | 'unknown'

export type SuggestionSource = 'bootstrap' | 'gatewayBackend' | 'subscriptionScan'

/** Whether MOSAIC's own identity can enumerate models on an endpoint. */
export type ReadinessFreshness = 'neverChecked' | 'stale' | 'current'

export interface ReadinessCheckEvidence {
  rulesRevision?: string | null
  currentRulesRevision?: string | null
  freshness?: ReadinessFreshness
}

/** One thing a real gateway has to show before Apply opens. */
export interface ExecutionCheck {
  key: string
  label: string
  detail: string
  state: 'confirmed' | 'unproven' | 'failed' | 'expired'
}

export interface EndpointAccess extends ReadinessCheckEvidence {
  canRead: boolean
  evaluation: AccessEvaluation
  checkedAt?: string | null
  missingActions: string[]
  remediation?: AccessRemediation | null
  message?: string | null
  /** What a real gateway still has to show before anything from this endpoint can be applied. */
  unprovenChecks?: string[]
}

/** Whether one gateway's managed identity can call an endpoint at runtime. */
export interface GatewayRuntimeAccess extends ReadinessCheckEvidence {
  gatewayId: string
  gatewayName: string
  apimPrincipalId?: string | null
  canInvoke: boolean
  evaluation: RuntimeAccessEvaluation
  reason?: RuntimeAccessReason | null
  checkedAt?: string | null
  /** The role MOSAIC recommends. Any role covering `requiredDataActions` is accepted. */
  requiredRoleName?: string | null
  requiredRoleDefinitionId?: string | null
  /** The role that satisfied the check, which need not be the recommended one. */
  grantedRoleName?: string | null
  grantedRoleDefinitionId?: string | null
  assignmentScope?: string | null
  inherited: boolean
  /** The scope the published API calls: always the account, even for a Foundry project. */
  evaluatedScope?: string | null
  requiredDataActions?: string[]
  roleFindings?: RuntimeRoleFinding[]
  networkReachability?: NetworkReachability
  remediation?: AccessRemediation | null
  message?: string | null
}

export interface ModelEndpointCapabilities {
  kind?: string | null
  skuName?: string | null
  location?: string | null
  provisioningState?: string | null
  publicNetworkAccess?: string | null
  /** `networkAcls.defaultAction`: `Deny` admits only the listed addresses and networks. */
  networkDefaultAction?: string | null
  networkIpRules?: string[]
  networkVirtualNetworkRuleCount?: number
  localAuthDisabled?: boolean | null
  managementApiVersion: string
  notes: string[]
}

export interface ModelInventorySummary {
  deployments: number
  availableModels: number
  succeededDeployments: number
  deprecatedDeployments: number
}

/**
 * A deployment an administrator declared on an Azure endpoint MOSAIC reaches with an API key. An
 * API key can't list a resource's deployments, so these are declared, never discovered (ADR 0018).
 */
export interface DeclaredDeployment {
  deploymentName: string
  modelName: string
  modelVersion?: string | null
  apiShape: ApiShape
  declaredAt: string
  declaredBy?: string | null
}

export interface DeclaredDeploymentInput {
  deploymentName: string
  modelName: string
  modelVersion?: string
  apiShape: ApiShape
}

export interface EndpointDetailEvidence {
  endpointSource?: 'resourceIdPlaceholder' | 'registeredUrl' | 'account' | null
  endpointConfirmedAt?: string | null
  providerSource?: 'default' | 'registrationHint' | 'urlInference' | 'accountKind' | null
  providerConfirmedAt?: string | null
  accountReadAt?: string | null
}

export interface ModelEndpoint {
  azureCloud?: AzureCloud
  azureConnectionId?: string | null
  id: string
  tenantId: string
  name: string
  provider: ModelProvider
  endpoint: string
  detailEvidence?: EndpointDetailEvidence | null
  azureResourceId?: string | null
  subscriptionId?: string | null
  resourceGroup?: string | null
  accountName?: string | null
  projectName?: string | null
  environment: string | null
  azureEnvironmentTag?: string | null
  /** @deprecated Use environment. Legacy display-only data. */
  environmentLabel?: string | null
  authMode: EndpointAuthMode
  /** Legacy records are read-only until an administrator explicitly opts in. */
  managementMode?: ManagementMode
  credentialReferenceId?: string | null
  vertex?: VertexConfiguration | null
  compatibleChat?: boolean
  /** Present only on an Anthropic API endpoint that requires something. */
  anthropic?: AnthropicSettings | null
  /** Present only on an OpenAI API endpoint the gateway signs in to without a key. */
  openAi?: OpenAiSettings | null
  /** Present only on a model server on the customer's own network. */
  selfHosted?: SelfHostedModelSettings | null
  /** Whether MOSAIC may read this provider's model list. Absent until an administrator decides, which is off. */
  modelList?: {
    enabled: boolean; changedBy: string; changedAt: string
    /** On AWS Bedrock, the role it was turned on for, and which turning-on of key renewal used it. */
    roleArn?: string | null
    renewalId?: string | null
  } | null
  /**
   * True when MOSAIC keeps this endpoint's API key in its own Key Vault, because an administrator
   * gave MOSAIC the key. MOSAIC replaces it on request and deletes it with the endpoint.
   */
  keyStoredByMosaic?: boolean
  /** Present only on an endpoint registered with an API key, on Azure or elsewhere. */
  declaredDeployments?: DeclaredDeployment[]
  status: ModelEndpointStatus
  access: EndpointAccess
  runtimeAccess: GatewayRuntimeAccess[]
  capabilities: ModelEndpointCapabilities
  inventory: ModelInventorySummary
  lastSyncedAt?: string | null
  lastSyncError?: string | null
  createdAt: string
  updatedAt: string
}

export interface DeploymentModelRef {
  modelFormat: string
  modelName: string
  modelVersion: string
  modelPublisher?: string | null
  source?: string | null
  sourceAccount?: string | null
}

export interface ModelDiscoveryRun {
  id: string
  requestId?: string
  status: 'running' | 'complete' | 'partial' | 'failed' | 'interrupted'
  source: {
    provider: ModelProvider
    cloud: AzureCloud
    location: string | null
    accountScope: string
    connectionId: string | null
    /** The ARN of the AWS role a Bedrock endpoint's list was read with. */
    readAs?: string | null
    apiVersion: string
  }
  rulesRevision: string
  startedAt: string
  completedAt: string | null
  catalogObservedAt: string | null
  deploymentsObservedAt: string | null
  findings: string[]
}

export interface ModelProposalSummary {
  id: string
  model: DeploymentModelRef
  listed: boolean
  change: 'baseline' | 'new' | 'changed' | 'unchanged' | 'unlisted' | 'deploymentOnly'
  lifecycleStatus: string | null
  deploymentStatus: 'observed' | 'notObserved' | 'unconfirmed'
  deployments: { name: string; provisioningState: string | null }[]
  publications: {
    gatewayId: string
    deploymentName: string
    status: string
    appliedApiRecorded: boolean
  }[]
  pools: {
    id: string
    displayName: string
    gatewayId: string
    drained: boolean
    /** Whether the gateway serves the model from this deployment through the pool. */
    servesModel: boolean
  }[]
  contextRevision: number
  contextStatus: 'notSaved' | 'incomplete' | 'recorded' | 'outOfDate'
  /** What a keyed provider's own list says about the model. */
  displayName?: string | null
  releasedOn?: string | null
  deprecatedOn?: string | null
  retiresOn?: string | null
  retirementAdded?: boolean
  /** Other IDs that reach the same model: AWS's inference profiles. */
  profiles?: string[]
}

export interface ModelProposalList {
  supported: boolean
  /** Why MOSAIC can't read this endpoint's catalog, when it can't. */
  unsupportedReason?: string | null
  latestAttempt: ModelDiscoveryRun | null
  lastComplete: ModelDiscoveryRun | null
  evidenceCurrent: boolean
  items: ModelProposalSummary[]
}

export interface ModelProposalContext {
  environment: string | null
  gatewayId: string | null
  /** Includes cost centers added later. When set, `costCenterIds` is empty. */
  allCostCenters: boolean
  costCenterIds: string[]
}

export interface ModelProposalContextUpdate extends ModelProposalContext {
  evidenceRunId: string
  evidenceDigest: string
  expectedRevision: number
}

export interface ModelProposalDetail extends ModelProposalSummary {
  evidence: ModelDiscoveryRun
  evidenceDigest: string
  evidenceCurrent: boolean
  savedContext: { context: ModelProposalContext; revision: number; updatedAt: string } | null
  contextNotes: string[]
  runtimeFreshness: string | null
  runtimeCheckedAt: string | null
  runtimeRulesRevision: string | null
}

export interface DeploymentAccess {
  canDeploy: boolean
  evaluation: 'allowed' | 'denied' | 'unknown' | 'unsupported'
  scope?: string | null
  checkedAt: string
  requiredActions: string[]
  missingActions: string[]
  message: string
  quotaStatus?: 'read' | 'denied' | 'empty' | 'unknown' | null
}

export interface DeploymentQuota {
  usageName: string
  currentValue: number
  limit: number
  available: number
  unit?: string | null
  blocked: boolean
}

export interface DeploymentSku {
  name: string
  capacity: {
    minimum?: number | null
    maximum?: number | null
    step?: number | null
    default?: number | null
    allowedValues: number[]
  }
  quota?: DeploymentQuota | null
  deprecationDate?: string | null
}

export interface DeployableModel extends DeploymentModelRef {
  isDefaultVersion: boolean
  lifecycleStatus?: string | null
  deprecationInference?: string | null
  capabilities: Record<string, string>
  skus: DeploymentSku[]
  /** Deployment types Azure listed more than once with conflicting details; left out of skus. */
  ambiguousSkus?: string[]
}

export interface DeploymentTarget {
  endpointId: string
  endpointName: string
  accountScope: string
  azureCloud: AzureCloud
  azureConnectionId?: string | null
  subscriptionId: string
  resourceGroup: string
  accountName: string
  location: string
}

export interface DeploymentCatalogue {
  endpointId: string
  blockingRunId?: string | null
  target?: DeploymentTarget | null
  access: DeploymentAccess
  checkedAt: string
  models: DeployableModel[]
  raiPolicies: string[]
  quotaError?: string | null
  policyError?: string | null
}

export interface ModelDeploymentCreate {
  deploymentName: string
  model: DeploymentModelRef
  skuName: string
  capacity: number
  raiPolicyName?: string | null
  versionUpgradeOption?: 'OnceNewDefaultVersionAvailable' | 'OnceCurrentVersionExpired' | 'NoAutoUpgrade' | null
}

export interface ModelDeploymentPlan {
  id: string
  endpointId: string
  target: DeploymentTarget
  configuration: ModelDeploymentCreate
  checks: { quota: DeploymentQuota; availableCapacity?: number | null; warnings: string[] }
}

export interface ModelDeploymentRun {
  id: string
  endpointId: string
  planId: string
  target: DeploymentTarget
  configuration: ModelDeploymentCreate
  status: 'running' | 'succeeded' | 'failed' | 'interrupted'
  startedAt: string
  completedAt?: string | null
  writeAttempted: boolean
  provisioningState?: string | null
  error?: string | null
  refreshStatus: 'notStarted' | 'running' | 'succeeded' | 'failed'
  refreshError?: string | null
}

export interface DeploymentRecoveryRequest {
  confirmWorkerStopped: boolean
  confirmNoPendingOperation: boolean
}


export type PublicationStatus = 'draft' | 'planned' | 'applying' | 'published' | 'failed' | 'rolledBack'
export type PublishAction = 'create' | 'update' | 'delete' | 'noChange'
export type PublishStepStatus =
  | 'pending'
  | 'succeeded'
  | 'failed'
  | 'skipped'
  | 'rolledBack'
  | 'rollbackFailed'
export type PublishRunStatus = 'running' | 'succeeded' | 'failed' | 'rolledBack' | 'rollbackFailed' | 'interrupted'
export type PublishStage = 'prepare' | 'policy' | 'activate'
export type PublishedResourceKind =
  | 'gatewayApi'
  | 'publicationBinding'
  | 'namedValue'
  | 'policyFragment'
  | 'backend'
  | 'backendPool'
  | 'api'
  | 'apiOperation'
  | 'apiPolicy'
  | 'apiOperationPolicy'
  | 'product'
  | 'productApi'
  | 'subscription'

export interface PublishedResource {
  kind: PublishedResourceKind
  name: string
  resourceId: string
  createdByMosaic: boolean
  appliedAt: string
}

/**
 * The curated operation set, backend host, and runtime auth a published model API uses. A Foundry
 * resource serves Anthropic models through the Anthropic Messages API (ADR 0012).
 */
export type ApiShape = 'azureOpenAi' | 'foundryModels' | 'anthropicMessages' | 'vertexGemini' | 'openAiChat'

export type DeploymentCapability =
  | 'chat'
  | 'responses'
  | 'completion'
  | 'embeddings'
  | 'image'
  | 'transcription'
  | 'speech'
  | 'realtime'
  | 'video'
  | 'rerank'
  | 'unknown'

export interface PublishableModel {
  modelEndpointId: string
  endpointName: string
  provider: ModelProvider
  deploymentName: string
  modelName: string | null
  modelVersion: string | null
  modelFormat?: string | null
  modelPublisher?: string | null
  capability?: DeploymentCapability
  apiShape?: ApiShape | null
  /** False when MOSAIC has no curated shape for this deployment; the reason says why. */
  publishable?: boolean
  /** Allows an offline draft/review without asserting executable publication support. */
  reviewable?: boolean
  unpublishableReason?: string | null
  /** False when the gateway's tier can't meter this shape; the note says why. */
  tokenLimitsSupported?: boolean
  tokenLimitsNote?: string | null
  policyCapabilities?: GatewayPolicyCapabilities | null
  publicationId: string | null
  publicationStatus: PublicationStatus | null
  suggestedApiName: string
  suggestedApiPath: string
  runtimeAccess: GatewayRuntimeAccess | null
  environmentVerdict: EnvironmentVerdict
  /** True when an administrator declared this deployment rather than MOSAIC reading it. */
  declared?: boolean
  /** The only gateway that may call this model, when its server is on the customer's network. */
  selfHostedRuntimeId?: string | null
}

export interface ModelAccessGrant {
  entitlementId: string
  subject: EntitlementSubject
  objectId: string
  displayName: string
  subscriptionName?: string | null
  /** The cost center the grant charges, and its code as the cost-center header names it. */
  costCenterId?: string | null
  costCenterCode?: string | null
  enabled: boolean
  enforcement?: EntitlementEnforcement | null
  limitsSource?: 'grant' | 'costCenter' | null
  intentDigest: string
  /** False when the grant's cost center turned keys off, so its key is suspended. */
  keysAllowed?: boolean
}

export interface ModelAccessSnapshot {
  version: number
  settings: ModelAccessSettings
  audience?: string | null
  /** Null when the publication's shape can't be token-metered on its gateway's tier. */
  publicationEnforcement: TokenEnforcement | null
  grants: ModelAccessGrant[]
}

export interface McpAccessGrant {
  entitlementId: string
  subject: EntitlementSubject
  objectId: string
  displayName: string
  costCenterId?: string | null
  costCenterCode?: string | null
  enabled: boolean
  enforcement?: EntitlementEnforcement | null
  limitsSource?: 'grant' | 'costCenter' | null
  intentDigest: string
}

export interface McpAccessSnapshot {
  azureCloud?: AzureCloud
  settings?: ModelAccessSettings
  version: number
  audience: string
  delegatedScope: string
  applicationRole: string
  modelCaller?: { principalId: string; objectId: string; displayName: string } | null
  grants: McpAccessGrant[]
}

export interface PublicationLockInfo {
  publicationId: string
  ownerId: string | null
}

export interface Publication {
  runtimeTarget?: GatewayRuntimeChoice | null
  azureCloud?: AzureCloud
  id: string
  tenantId: string
  entityType: 'publication'
  gatewayId: string
  modelEndpointId: string
  deploymentName: string
  provider: string
  displayName: string
  apiName: string
  apiPath: string
  backendName: string
  fragmentName: string
  productName: string
  subscriptionName: string
  /** The Key Vault-backed named value a key-authenticated publication's backend key comes from. */
  backendKeyName?: string | null
  subscriptionRequired: boolean
  /** Null when the publication's shape can't be token-metered on its gateway's tier. */
  enforcement: TokenEnforcement | null
  shapeVersion: string
  apiShape?: ApiShape | null
  status: PublicationStatus
  resources: PublishedResource[]
  lastPlanId: string | null
  lastPlanDigest: string | null
  lastRunId: string | null
  lastAppliedAt: string | null
  /** When an unpublish last removed everything MOSAIC created; cleared by the next successful apply. */
  unpublishedAt?: string | null
  lastError: string | null
  modelApiId?: string | null
  governedAccess?: ModelAccessSettings | null
  appliedAccess?: ModelAccessSnapshot | null
  accessState: 'pending' | 'applying' | 'applied' | 'failed' | 'unknown'
  createdAt: string
  updatedAt: string
}

export interface McpPublication {
  runtimeTarget?: GatewayRuntimeChoice | null
  azureCloud?: AzureCloud
  id: string
  tenantId: string
  entityType: 'mcpPublication'
  gatewayId: string
  mcpEndpointId: string
  displayName: string
  apiName: string
  apiPath: string
  backendName: string
  fragmentName: string
  metadataApiName: string
  mcpServerId: string
  status: PublicationStatus
  resources: PublishedResource[]
  lastPlanId: string | null
  lastPlanDigest: string | null
  lastRunId: string | null
  lastAppliedAt: string | null
  /** When an unpublish last removed everything MOSAIC created; cleared by the next successful apply. */
  unpublishedAt?: string | null
  lastError: string | null
  modelCallerId?: string | null
  appliedAccess?: McpAccessSnapshot | null
  accessState: 'pending' | 'applying' | 'applied' | 'failed' | 'unknown'
  createdAt: string
  updatedAt: string
  etag?: string | null
}

export interface McpPublishingCapability {
  gatewayId: string
  supported: boolean
  reasons: string[]
  warnings: string[]
}

export interface McpPublicationCreate {
  runtimeTarget?: GatewayRuntimeChoice
  gatewayId: string
  mcpEndpointId: string
  displayName?: string
  apiName?: string
  apiPath?: string
}

export interface McpPublicationUpdate {
  displayName?: string
}

export interface PublishPlanStep {
  kind: PublishedResourceKind
  name: string
  action: PublishAction
  reason: string
  resourceId: string
  existed: boolean
  entitlementId?: string | null
  subscriptionState?: 'active' | 'suspended' | null
  stage?: PublishStage | null
}

export interface ReviewField {
  key: string
  category: string
  label: string
  value: string
}

export interface ReviewSnapshot {
  version: 1
  fields: ReviewField[]
}

export interface ReviewChange {
  key: string
  category: string
  label: string
  before: string | null
  after: string | null
  previousKnown: boolean
}

export interface PlanReview {
  version: 1
  baseline: 'applied' | 'new' | 'partial' | 'unavailable'
  appliedAt: string | null
  changes: ReviewChange[]
  target: ReviewSnapshot
  impact: string[]
}

export interface PublishPlan {
  runtimeReview?: SelfHostedRuntimeReview | null
  id: string
  tenantId: string
  entityType: 'publishPlan'
  publicationId: string
  gatewayId: string
  digest: string
  steps: PublishPlanStep[]
  facets: PolicyFacet[]
  policyContentSha256: string | null
  warnings: string[]
  executable?: boolean
  executionBlockedReasons?: string[]
  /** What Apply waits for on a model outside Azure. Absent for every other plan. */
  executionChecks?: ExecutionCheck[]
  target?: 'model' | 'mcp' | 'pool'
  /** Publish plans are applied; unpublish plans delete what MOSAIC created. Older plans omit it. */
  operation?: 'publish' | 'unpublish'
  accessSnapshot?: ModelAccessSnapshot | null
  mcpAccessSnapshot?: McpAccessSnapshot | null
  poolAccessSnapshot?: PoolAccessSnapshot | null
  previousAccessVersion?: number | null
  review?: PlanReview | null
  createdAt: string
  updatedAt: string
}

export interface PublishStepResult {
  kind: PublishedResourceKind
  name: string
  action: PublishAction
  status: PublishStepStatus
  resourceId: string
  createdByMosaic: boolean
  error: string | null
  stage?: PublishStage | null
}

export interface PublishRun {
  id: string
  tenantId: string
  entityType: 'publishRun'
  publicationId: string
  gatewayId: string
  planId: string
  planDigest: string
  status: PublishRunStatus
  startedAt: string
  completedAt: string | null
  durationMs: number | null
  steps: PublishStepResult[]
  rolledBack: boolean
  orphanedResources: PublishedResource[]
  errors: string[]
  target?: 'model' | 'mcp' | 'pool'
  accessSnapshot?: ModelAccessSnapshot | null
  mcpAccessSnapshot?: McpAccessSnapshot | null
  poolAccessSnapshot?: PoolAccessSnapshot | null
  createdAt: string
  updatedAt: string
}

/**
 * One grant a model pool's policy enforces: a subject's access to one pool model. A direct grant's
 * key is shared: there's one per subject, pool, and cost center, serving every model the subject
 * holds directly in the pool under that cost center.
 */
export interface PoolAccessGrant {
  entitlementId: string
  poolModelId: string
  subject: EntitlementSubject
  objectId: string
  displayName: string
  /** The subscription that is the grant's key. Null exactly for a security group, which uses Entra tokens. */
  keyName?: string | null
  enabled: boolean
  enforcement?: EntitlementEnforcement | null
  limitsSource?: 'grant' | 'costCenter' | null
  intentDigest: string
  costCenterId?: string
  costCenterCode?: string
  /** A direct grant under its subject's default cost center, used when a call names none. */
  defaultCostCenter?: boolean
  grantedAt?: string | null
  /** False when the grant's cost center turned keys off, so the key is refused for this model. */
  keysAllowed?: boolean
  /** True when the grant was revoked because its subject left the cost center. */
  revoked?: boolean
}

/** A cost center's pooled monthly quota on one pool model, as an apply compiled it. */
export interface PoolModelQuota {
  poolModelId: string
  costCenterId: string
  costCenterCode: string
  monthlyTokens?: number | null
  monthlyCalls?: number | null
}

/** The grants a model pool's policy enforces, exactly as an apply compiled them. */
export interface PoolAccessSnapshot {
  version: number
  settings: ModelAccessSettings
  audience?: string | null
  /** False when the gateway's tier can't count the pool's tokens, so no grant carries token limits. */
  tokenMetering?: boolean
  grants: PoolAccessGrant[]
  quotas?: PoolModelQuota[]
}

/**
 * How a pool model spreads requests over its members (ADR 0024). A breaker pool balances by weight
 * and skips a member that throttles; a preferential pool sends everything to provisioned members
 * first; a linear pool tries members in order. A fallback pool chains tiers that each serve a
 * different model through the same API, tried in order (ADR 0032).
 */
export type ModelPoolType = 'breaker' | 'preferential' | 'linear' | 'fallback'

/** Which failures move a request on to another member and trip that member's breaker. */
export type BreakerPreset = 'throttling' | 'throttlingAndErrors'

export type ModelPoolVisibility = 'listed' | 'hidden'

/** Whether a pool member can serve requests, as far as MOSAIC can tell before it publishes. */
export type PoolReadiness = 'ready' | 'notConfirmed' | 'cannotInvoke'

/** What a pool model's members' capacity adds up to, as users are told it. */
export type PoolCapacityBadge = 'provisioned' | 'payAsYouGo' | 'provisionedWithOverflow' | 'unknown'

/** A token limit every caller of one pool model shares, counted per pool model. */
export interface PoolSafeguard {
  tokensPerMinute?: number | null
  tokenQuota?: number | null
  tokenQuotaPeriod?: QuotaPeriod | null
}

export interface PoolMember {
  modelEndpointId: string
  deploymentName: string
  weight: number
  drained: boolean
  backendName: string
  /** Fallback pools: the tier the member serves, from 1. Every other pool keeps members in tier 1. */
  tier?: number
}

/** The model one tier of a fallback pool model serves. */
export interface PoolTierModel {
  tier: number
  modelName: string
  expectedVersion?: string | null
}

export interface PoolModel {
  id: string
  publicName: string
  displayName: string
  summary?: string | null
  modelName?: string | null
  modelFormat?: string | null
  expectedVersion?: string | null
  allowMixedVersions: boolean
  listed: boolean
  backendPoolName: string
  members: PoolMember[]
  /** Fallback pools: the model each tier serves, in tier order. Tier 1's is `modelName`. */
  tierModels?: PoolTierModel[]
}

/** One vendor's deployments, on many endpoints, served through one API on one gateway. */
export interface ModelPool {
  azureCloud?: AzureCloud
  id: string
  tenantId: string
  entityType: 'modelPool'
  gatewayId: string
  displayName: string
  description?: string | null
  visibility: ModelPoolVisibility
  showCapacity: boolean
  poolType: ModelPoolType
  breakerPreset: BreakerPreset
  maxRetries: number
  apiShape?: ApiShape | null
  vendor?: string | null
  apiName: string
  apiPath: string
  fragmentName: string
  productName: string
  subscriptionName: string
  safeguard?: PoolSafeguard | null
  models: PoolModel[]
  status: PublicationStatus
  resources: PublishedResource[]
  lastPlanId: string | null
  lastPlanDigest: string | null
  lastRunId: string | null
  lastAppliedAt: string | null
  /** What the gateway was asked to run when an apply last succeeded. */
  appliedIntentDigest?: string | null
  unpublishedAt?: string | null
  lastError: string | null
  /**
   * Governed access. Null until an administrator opts the pool in; then its policy authorizes every
   * call against grants on its models and its bootstrap key is suspended. A pool can't go back.
   */
  governedAccess?: ModelAccessSettings | null
  appliedAccess?: PoolAccessSnapshot | null
  accessState?: 'pending' | 'applying' | 'applied' | 'failed' | 'unknown'
  /** The models the gateway serves, as of the last successful apply. */
  appliedModelIds?: string[]
  createdAt: string
  updatedAt: string
}

export interface PoolMemberSpec {
  modelEndpointId: string
  deploymentName: string
  weight?: number
  drained?: boolean
  /** Fallback pools only. Each tier serves one model, and requests try tier 1 first. */
  tier?: number
}

export interface PoolModelSpec {
  /** Defaults to the members' shared deployment name. Required when they don't share one. */
  publicName?: string | null
  displayName?: string | null
  listed?: boolean
  allowMixedVersions?: boolean
  members: PoolMemberSpec[]
}

export interface ModelPoolCreate {
  gatewayId: string
  displayName: string
  description?: string | null
  visibility?: ModelPoolVisibility
  showCapacity?: boolean
  poolType?: ModelPoolType
  breakerPreset?: BreakerPreset
  maxRetries?: number
  apiName?: string
  apiPath?: string
  productName?: string
  safeguard?: PoolSafeguard | null
  models?: PoolModelSpec[]
}

/** A change to a pool's intent. `models` replaces the whole list when it's given. */
export interface ModelPoolUpdate {
  displayName?: string
  description?: string | null
  visibility?: ModelPoolVisibility
  showCapacity?: boolean
  poolType?: ModelPoolType
  breakerPreset?: BreakerPreset
  maxRetries?: number
  safeguard?: PoolSafeguard | null
  models?: PoolModelSpec[]
  /** Opting in is one-way: once set, the methods can change but governed access can't be cleared. */
  governedAccess?: ModelAccessSettings
}

export interface PoolMemberView {
  azureCloud?: AzureCloud
  modelEndpointId: string
  endpointName?: string | null
  deploymentName: string
  backendName: string
  weight: number
  drained: boolean
  /**
   * Linear pools: the member's position, from 1. Breaker and preferential pools: for a member
   * reached with an API key, which no backend pool can hold, its position among those the gateway
   * tries after the backend pool.
   */
  order?: number | null
  /** Breaker and preferential pools: the priority group, where 1 is tried first. */
  priority?: number | null
  /** Fallback pools: the tier the member serves. */
  tier?: number
  /** Whether the member's backend has a circuit breaker of its own. */
  circuitBreaker?: boolean
  region?: string | null
  environment?: string | null
  modelName?: string | null
  modelVersion?: string | null
  skuName?: string | null
  skuCapacity?: number | null
  capacityType: CapacityType
  processingScope: ProcessingScope
  spilloverDeploymentName?: string | null
  provisioningState?: string | null
  /** Whether MOSAIC saw the deployment in Azure. */
  observed: boolean
  /** Whether an administrator declared the deployment, on an endpoint an API key can't list. */
  declared: boolean
  /** Whether the gateway reaches the deployment with an API key rather than its managed identity. */
  apiKey: boolean
  /** Who serves the member, such as AWS Bedrock outside Azure. Null once its endpoint is gone. */
  provider?: ModelProvider | null
  readiness: PoolReadiness
  readinessMessage?: string | null
  environmentVerdict?: EnvironmentVerdict | null
}

export interface PoolModelView {
  id: string
  publicName: string
  displayName: string
  summary?: string | null
  modelName?: string | null
  modelFormat?: string | null
  expectedVersion?: string | null
  listed: boolean
  backendPoolName?: string | null
  capacity: PoolCapacityBadge
  /** Fallback pools: the model each tier serves, in the order requests try them. */
  tierModels?: PoolTierModel[]
  members: PoolMemberView[]
}

export interface ModelPoolDetail {
  azureCloud?: AzureCloud
  pool: ModelPool
  gatewayName?: string | null
  gatewayEnvironment?: string | null
  baseUrl?: string | null
  models: PoolModelView[]
  /** What stops the pool being planned now, each a sentence an administrator can act on. */
  problems: string[]
  warnings: string[]
  facets: PolicyFacet[]
  /** Whether saved changes differ from what the pool's last successful apply wrote. */
  unappliedChanges: boolean
}

export type PoolHealthStatus = 'ok' | 'noData' | 'notPublished' | 'notConfigured' | 'accessDenied' | 'error'

/** How one member answered the attempts the gateway sent it over a window. */
export interface PoolMemberHealth {
  modelEndpointId: string
  endpointName?: string | null
  deploymentName: string
  backendName: string
  region?: string | null
  drained: boolean
  apiKey: boolean
  /** Fallback pools: the tier the member serves. */
  tier?: number
  /**
   * Whether it takes requests only once others can't: a later member of a linear pool, a
   * pay-as-you-go member of a preferential pool, a later tier of a fallback pool, or one reached
   * with an API key.
   */
  overflow: boolean
  attempts: number
  succeeded: number
  throttled: number
  /** Server errors, and attempts that got no response. */
  failed: number
  clientErrors: number
  /** Calls whose last attempt it answered, and how many of those it answered successfully. */
  served: number
  servedOk: number
  /** Minutes in which its breaker would have tripped, an estimate. Null when it has no breaker. */
  trippedMinutes?: number | null
  lastSeen?: string | null
}

/** How the calls to one pool model ended, and how its members answered them. */
export interface PoolModelHealth {
  modelId: string
  publicName: string
  displayName: string
  requests: number
  succeeded: number
  /** Calls that ended on a 429, a server error, or no response. */
  unavailable: number
  clientErrors: number
  /** Calls that took more than one attempt. */
  retried: number
  /** Successful calls that an overflow member answered. */
  overflowed: number
  /** Attempts the backend pool answered itself, because none of its members was available. */
  exhausted: number
  /** Attempts MOSAIC couldn't place on a member. */
  unplaced: number
  members: PoolMemberHealth[]
}

/** A pool's health over a window of whole hours, read from its attempt traces. */
export interface PoolHealth {
  status: PoolHealthStatus
  message?: string | null
  /** A command that fixes what stops MOSAIC reading the logs, when there is one. */
  command?: string | null
  hours: number
  start?: string | null
  end?: string | null
  /** Calls the gateway logged with no attempt trace, sent by a policy from before traces. */
  untraced: number
  models: PoolModelHealth[]
}

export interface PoolCandidateDeployment {
  azureCloud?: AzureCloud
  modelEndpointId: string
  endpointName: string
  region?: string | null
  environment?: string | null
  deploymentName: string
  modelVersion?: string | null
  skuName?: string | null
  skuCapacity?: number | null
  capacityType: CapacityType
  processingScope: ProcessingScope
  spilloverDeploymentName?: string | null
  readiness: PoolReadiness
  environmentVerdict: EnvironmentVerdict
  eligible: boolean
  reason?: string | null
  /** The pools on this gateway that already use the deployment. */
  poolIds: string[]
  /** Whether an administrator declared the deployment, on an endpoint an API key can't list. */
  declared: boolean
  /** Whether the gateway would reach the deployment with an API key rather than its managed identity. */
  apiKey: boolean
  /** Who serves the deployment, such as AWS Bedrock outside Azure. */
  provider?: ModelProvider | null
  policyCapabilities?: GatewayPolicyCapabilities | null
}

export interface PoolCandidateModel {
  modelName: string
  modelFormat?: string | null
  apiShape?: ApiShape | null
  policyCapabilities?: GatewayPolicyCapabilities | null
  deployments: PoolCandidateDeployment[]
}

export interface PoolCandidates {
  gatewayId: string
  gatewayEnvironment?: string | null
  /** Each pool type, and why the gateway can't run it, or null when it can. */
  poolTypes: Partial<Record<ModelPoolType, string | null>>
  models: PoolCandidateModel[]
}

/** An active member with a problem, such as a gateway that can't call it. */
export interface PoolMemberProblem {
  poolModelId: string
  modelDisplayName: string
  modelEndpointId: string
  endpointName?: string | null
  deploymentName: string
  region?: string | null
  readiness: PoolReadiness
  /** Each a sentence an administrator can act on, without the member's name. */
  problems: string[]
}

/** A pool as the console's list shows it, with its active members counted. */
export interface ModelPoolSummary {
  azureCloud?: AzureCloud
  pool: ModelPool
  gatewayName?: string | null
  gatewayEnvironment?: string | null
  /** Active members by capacity type. */
  capacity: Partial<Record<CapacityType, number>>
  /** Active members by readiness. */
  readiness: Partial<Record<PoolReadiness, number>>
  problemCount: number
  warningCount: number
  unappliedChanges: boolean
  /** The active members with a problem. A drained member takes no calls, so it's never one. */
  memberProblems?: PoolMemberProblem[]
}

/** One of a pool's deployments on a model endpoint. */
export interface EndpointPoolDeployment {
  deploymentName: string
  poolModelId: string
  publicName: string
  modelDisplayName: string
  drained: boolean
  /** Why portal users would see the model twice, when the deployment is also published on its own. */
  warning?: string | null
}

/** A pool with members on a model endpoint, and the deployments it uses there. */
export interface EndpointPoolUse {
  pool: ModelPool
  gatewayName?: string | null
  deployments: EndpointPoolDeployment[]
}

/** A model a suggested pool would serve, and where it's deployed. */
export interface PoolSuggestionModel {
  modelName: string
  modelFormat?: string | null
  /** The deployments of the model the gateway can use. */
  deploymentCount: number
  endpointCount: number
  regions: string[]
}

export interface PoolReference {
  id: string
  displayName: string
}

/** A pool worth creating on a gateway: one vendor's models deployed on two or more endpoints. */
export interface PoolSuggestion {
  azureCloud?: AzureCloud
  gatewayId: string
  gatewayName: string
  gatewayEnvironment?: string | null
  vendor?: string | null
  apiShape: ApiShape
  models: PoolSuggestionModel[]
  endpointCount: number
  regions: string[]
  /** The gateway's pools that already serve this vendor's models through the same API. */
  familyPools: PoolReference[]
}

/** Another pool model a direct grant's key also serves. */
export interface KeySharedModel {
  poolModelId: string
  displayName: string
  publicName: string
}

export interface ModelConnection {
  selfHosted?: boolean
  apiVersion?: string
  azureCloud?: AzureCloud
  entitlementId: string
  /** A pool model's pool ID. */
  publicationId: string
  gatewayId: string
  endpoint: string
  /** A pool model's public name. */
  deploymentName: string
  /** Set for a pool model. Users never see the pool's name; administrators do. */
  poolId?: string | null
  poolName?: string | null
  poolModelId?: string | null
  /** The subject's other pool models the same key serves, so rotating or deleting it affects them. */
  keySharedWith?: KeySharedModel[]
  /** False when the gateway's tier can't count this model's tokens. */
  tokenMetering?: boolean
  tenantId: string
  costCenter?: CostCenterRef | null
  costCenterHeader?: 'x-mosaic-cost-center'
  /** Null until the grant is applied. */
  attribution?: ConnectionAttribution | null
  keyExists?: boolean
  keysAllowedByCostCenter?: boolean
  runtime?: EntitlementRuntime | null
  appliedMethods?: ModelAccessSettings | null
  entraAudience?: string | null
  entraScope?: string | null
  entraClientId?: string | null
  subscriptionHeader: 'Ocp-Apim-Subscription-Key'
  apiShape?: ApiShape | null
  operations: { name: string; method: string; path: string }[]
  publicationLimits: TokenEnforcement | null
  grantLimits?: EntitlementEnforcement | null
  principalKind?: PrincipalKind | null
  requiredAppRole?: string | null
  entraApplicationScope?: string | null
  keysAvailable: boolean
  viaGroupId?: string | null
  viaGroupName?: string | null
}

export interface McpConnection {
  selfHosted?: boolean
  azureCloud?: AzureCloud
  appliedMethods?: ModelAccessSettings | null
  subscriptionHeader?: string
  keysAvailable?: boolean
  keyExists?: boolean
  keysAllowedByCostCenter?: boolean
  entitlementId: string
  mcpServerId: string
  publicationId?: string | null
  gatewayId: string
  displayName: string
  tenantId: string
  costCenter?: CostCenterRef | null
  costCenterHeader?: 'x-mosaic-cost-center'
  /** Null until the grant is applied. */
  attribution?: ConnectionAttribution | null
  serverUrl?: string | null
  transport: McpTransportType
  enforced: boolean
  statusMessage: string
  runtime?: EntitlementRuntime | null
  entraAudience?: string | null
  delegatedScope?: string | null
  applicationScope?: string | null
  requiredAppRole?: string | null
  clientId?: string | null
  principalKind?: PrincipalKind | null
  viaGroupId?: string | null
  viaGroupName?: string | null
  resourceMetadataUrl?: string | null
  limits?: EntitlementEnforcement | null
}

export type DirectorySearchKind = 'user' | 'group' | 'agent' | 'application'

export interface DirectoryObject {
  objectId: string
  kind: PrincipalKind
  displayName?: string | null
  detail?: string | null
  appId?: string | null
  identityParentId?: string | null
  blueprintId?: string | null
  principalId?: string | null
}

export interface DirectoryMemberPage {
  groupObjectId: string
  members: DirectoryObject[]
  truncated: boolean
}

export interface DirectoryApiIdentity {
  displayName?: string | null
  objectId?: string | null
  appId?: string | null
}

export interface DirectoryEntraApplication {
  role: 'api' | 'spa' | 'modelRuntime' | 'modelClient'
  label: string
  displayName?: string | null
  clientId: string
  groupClaimsTarget?: boolean
}

export interface DirectoryStatus {
  lookupEnabled: boolean
  groupClaimsEnabled: boolean
  graphAppId?: string
  apiIdentity?: DirectoryApiIdentity | null
  entraApplications?: DirectoryEntraApplication[]
  permissions: DirectoryPermissionStatus[]
  permissionStatusMessage?: string | null
  message?: string | null
  membershipCheck?: DirectoryVerificationStatus
}

export interface DirectoryVerificationStatus {
  state:
    | 'disabled'
    | 'notChecked'
    | 'checking'
    | 'ready'
    | 'stale'
    | 'forbidden'
    | 'throttled'
    | 'unavailable'
    | 'cancelled'
  groupObjectId?: string | null
  checkedAt?: string | null
  completedAt?: string | null
  lastSuccessfulAt?: string | null
  lastSuccessfulGroupObjectId?: string | null
  freshUntil?: string | null
  retryAt?: string | null
  message?: string | null
}

export interface DirectoryPermissionStatus {
  permission: string
  appRoleId?: string | null
  capability: string
  required: boolean
  granted?: boolean | null
}

export type GrantOverlapKind = 'groups' | 'directAndGroup' | 'multipleGroups'

export interface OverlapGrant {
  entitlementId: string
  subject: EntitlementSubject
  subjectLabel: string
  costCenterId?: string | null
  enabled: boolean
  enforcement?: EntitlementEnforcement | null
}

export interface GrantOverlap {
  kind: GrantOverlapKind
  resource: EntitlementResource
  resourceLabel: string
  costCenterId?: string | null
  principalId?: string | null
  principalLabel?: string | null
  winner: OverlapGrant
  shadowed: OverlapGrant[]
  reason: string
}

export interface GrantOverlapReport {
  overlaps: GrantOverlap[]
  membershipChecked: boolean
  skipped: string[]
  generatedAt: string
}

export type KeySlot = 'primary' | 'secondary'

export interface KeyRevealResult {
  entitlementId: string
  subscriptionName: string
  slot: KeySlot
  key: string
  costCenter?: CostCenterRef | null
}

export interface ModelEndpointSyncRun {
  id: string
  tenantId: string
  endpointId: string
  status: GatewaySyncStatus
  startedAt: string
  completedAt?: string | null
  durationMs?: number | null
  counts: ModelInventorySummary
  removed: number
  errors: string[]
}

/** How a deployment's capacity is bought, read from its SKU (ADR 0024). */
export type CapacityType = 'provisioned' | 'payAsYouGo' | 'batch' | 'unknown'

/** Where Azure may process a deployment's requests, read from its SKU (ADR 0024). */
export type ProcessingScope = 'global' | 'dataZone' | 'regional' | 'unknown'

export interface ObservedModelDeployment {
  id: string
  endpointId: string
  deploymentName: string
  modelName?: string | null
  modelVersion?: string | null
  modelFormat?: string | null
  modelPublisher?: string | null
  skuName?: string | null
  skuCapacity?: number | null
  capacityType?: CapacityType
  processingScope?: ProcessingScope
  /** The standard deployment Azure overflows this provisioned deployment to, if any. */
  spilloverDeploymentName?: string | null
  provisioningState?: string | null
  raiPolicyName?: string | null
  capabilities: Record<string, string>
  requestPaths: string[]
  observedAt: string
}

export interface ObservedAvailableModel {
  id: string
  endpointId: string
  modelName: string
  modelFormat?: string | null
  modelVersion?: string | null
  lifecycleStatus?: string | null
  maxCapacity?: number | null
  capabilities: Record<string, string>
  deprecationInference?: string | null
  deprecationFineTune?: string | null
  observedAt: string
}

export interface ModelEndpointSuggestion {
  azureCloud?: AzureCloud
  azureConnectionId?: string | null
  source: SuggestionSource
  endpoint?: string | null
  azureResourceId?: string | null
  accountName?: string | null
  resourceGroup?: string | null
  subscriptionId?: string | null
  kind?: string | null
  location?: string | null
  provider?: ModelProvider | null
  alreadyRegistered: boolean
  modelEndpointId?: string | null
  reason: string
  azureEnvironmentTag?: string | null
  suggestedEnvironment?: string | null
}

export interface SubscriptionScanIssue {
  subscriptionId: string
  displayName?: string | null
  message: string
  remediation?: AccessRemediation | null
}

export type SubscriptionScanStatus =
  | 'notConfigured'
  | 'listFailed'
  | 'noVisibleSubscriptions'
  | 'scanned'

export interface ModelEndpointSuggestionView {
  suggestions: ModelEndpointSuggestion[]
  /** Subscriptions whose Azure AI resources MOSAIC could not list at all. */
  scanIssues: SubscriptionScanIssue[]
  /**
   * Subscriptions MOSAIC listed without a role that reads every Azure AI resource in them. Azure
   * leaves out what MOSAIC cannot read without saying so, so these still count in
   * `subscriptionsScanned` and whatever they yielded is still in `suggestions`.
   */
  partialScans: SubscriptionScanIssue[]
  subscriptionsScanned: number
  scanStatus: SubscriptionScanStatus
  /** Why MOSAIC could not list subscriptions; set only when `scanStatus` is `listFailed`. */
  scanMessage?: string | null
  /** Reader at subscription scope, offered when the scan could see no subscription at all. */
  scanRemediation: AccessRemediation[]
}

export type McpAuthMode = 'none' | 'apiKey' | 'managedIdentity'

/**
 * `unsupportedProtocol` and `unsupportedTransport` are deliberately distinct from the failure
 * states: the server answered, and the answer is that it speaks something MOSAIC does not. Neither
 * is cleared by retrying.
 */
export type McpEndpointStatus =
  | 'pending'
  | 'connected'
  | 'degraded'
  | 'unauthorized'
  | 'unreachable'
  | 'unsupportedProtocol'
  | 'unsupportedTransport'

export type McpDiscoveryEvaluation = 'handshake' | 'authorizationRequired' | 'notEvaluated'

/** What a 401 asked for, so "needs authorization" never reads as "unreachable". */
export interface McpAuthChallenge {
  scheme?: string | null
  resourceMetadataUrl?: string | null
  scope?: string | null
}

/** Whether MOSAIC can reach and read a registered MCP server. */
export interface McpDiscoveryAccess {
  canDiscover: boolean
  evaluation: McpDiscoveryEvaluation
  checkedAt?: string | null
  challenge?: McpAuthChallenge | null
  message?: string | null
}

export interface McpEndpointCapabilities {
  protocolVersion?: string | null
  offeredProtocolVersion: string
  transportType: McpTransportType
  serverName?: string | null
  serverTitle?: string | null
  serverVersion?: string | null
  instructions?: string | null
  supportsTools: CapabilitySupport
  sessionManaged: boolean
  notes: string[]
}

/**
 * Counts only what a server actually stated. There is no destructive count on purpose:
 * `destructiveHint` defaults to true when absent, so counting it would report silence as a claim.
 */
export interface McpInventorySummary {
  tools: number
  readOnlyTools: number
  unannotatedTools: number
}

export interface McpEndpoint {
  azureCloud?: AzureCloud
  azureConnectionId?: string | null
  id: string
  tenantId: string
  name: string
  endpoint: string
  environment: string | null
  /** @deprecated Use environment. Legacy display-only data. */
  environmentLabel?: string | null
  authMode: McpAuthMode
  credentialReferenceId?: string | null
  resourceAudience?: string | null
  status: McpEndpointStatus
  access: McpDiscoveryAccess
  capabilities: McpEndpointCapabilities
  inventory: McpInventorySummary
  lastSyncedAt?: string | null
  lastSyncError?: string | null
  createdAt: string
  updatedAt: string
}

export interface McpEndpointSyncRun {
  id: string
  tenantId: string
  endpointId: string
  status: GatewaySyncStatus
  startedAt: string
  completedAt?: string | null
  durationMs?: number | null
  counts: McpInventorySummary
  removed: number
  errors: string[]
}

/**
 * A server's own claims about a tool. Every hint is tri-state: `null` means the server said
 * nothing, which is not the same as saying `false`. The MCP specification defaults
 * `destructiveHint` and `openWorldHint` to *true*, and states that clients must treat annotations
 * as untrusted, so these are never rendered as guarantees.
 */
export interface McpToolAnnotations {
  title?: string | null
  readOnlyHint?: boolean | null
  destructiveHint?: boolean | null
  idempotentHint?: boolean | null
  openWorldHint?: boolean | null
}

export interface ObservedMcpTool {
  id: string
  tenantId: string
  endpointId: string
  snapshotId: string
  observedAt: string
  name: string
  displayName: string
  title?: string | null
  description?: string | null
  inputSchema?: Record<string, unknown> | null
  outputSchema?: Record<string, unknown> | null
  annotations?: McpToolAnnotations | null
}

export type AnalyticsRange = '24h' | '7d' | '30d' | '90d' | '12m' | 'custom'
export type AnalyticsDataSource = 'logAnalytics' | 'notConfigured'
export type AnalyticsGranularity = 'hour' | 'day' | 'month'
export type FreshnessStatus = 'current' | 'delayed' | 'failing' | 'pending' | 'notLinked'
export type ExportView =
  | 'trend'
  | 'people'
  | 'applications'
  | 'groups'
  | 'grants'
  | 'clientApps'
  | 'apis'
  | 'models'
  | 'deployments'
  | 'denials'
  | 'limits'
  | 'unusedGrants'
  | 'unusedKeys'
  | 'untrackedGrants'
  | 'unattributed'
  | 'onBehalf'
  | 'costDeployments'
  | 'chargeback'
  | 'costCenters'
  | 'tags'
  | 'tagCostCenters'

export interface AnalyticsFilters {
  azureCloud?: AzureCloud
  range?: AnalyticsRange
  start?: string
  end?: string
  gatewayId?: string
  environment?: string
  resourceId?: string
  subjectKind?: EntitlementSubjectKind
  costCenterId?: string
  /** One value of a tag, as `key:value`. */
  tag?: string
  /** The tag the Tags report splits by. */
  splitBy?: string
}

export interface UsageFreshness {
  status: FreshnessStatus
  updatedAt?: string | null
  dataFrom?: string | null
  gateways: number
  intervalMinutes: number | null
  message?: string | null
}

export interface AnalyticsWindow {
  range: AnalyticsRange
  granularity: AnalyticsGranularity
  start: string
  end: string
  breakdownStart: string
  breakdownEnd: string
  previousStart: string
  previousEnd: string
}

export interface AnalyticsKpis {
  requests: number
  promptTokens: number | null
  completionTokens: number | null
  totalTokens: number
  ok: number
  throttled: number
  quotaRefused: number
  denied: number
  errors: number
  clientErrors: number | null
  serverErrors: number | null
  backendThrottled: number | null
  successRate: number | null
  errorRate: number | null
  throttleRate: number | null
  denialRate: number | null
  p50LatencyMs: number | null
  p95LatencyMs: number | null
  averageLatencyMs: number | null
  averageBackendMs: number | null
  activeCallers: number | null
  activeGrants: number | null
  activeApis: number | null
  unattributedRequests: number | null
  /** US dollars at list prices. Null when nothing could be priced, or the window is by the hour. */
  cost?: number | null
}

export interface AnalyticsTrendPoint {
  start: string
  requests: number | null
  totalTokens: number | null
  throttled: number | null
  quotaRefused: number | null
  denied: number | null
  errors: number | null
  cost?: number | null
}

export interface AnalyticsSeries {
  key: string
  label: string
  values: Array<number | null>
}

export interface AnalyticsRankRow {
  key: string
  label: string
  detail?: string | null
  requests: number
  totalTokens: number
  requestShare: number | null
  tokenShare: number | null
  cost?: number | null
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
}

export interface AnalyticsGatewayHealth {
  azureCloud?: AzureCloud
  gatewayId: string
  name: string
  environment: string | null
  environmentName: string
  status: FreshnessStatus
  governedApis: number
  instrumentedApis: number
  lastRunAt: string | null
  lastSuccessAt: string | null
  queriedThrough: string | null
  lagMinutes: number | null
  dataAvailableFrom: string | null
  lastError: string | null
  lastErrorAt: string | null
  backfillStatus: 'idle' | 'running' | 'done' | 'failed'
  backfillFrom: string | null
  backfillNext: string | null
  unknownTraceVersions: number
  diagnosticsError: string | null
}

export interface AnalyticsReport {
  dataSource: AnalyticsDataSource
  generatedAt: string
  window: AnalyticsWindow
  freshness: UsageFreshness
  notes: string[]
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
}

export interface AnalyticsOverview extends AnalyticsReport {
  kpis: AnalyticsKpis
  previous: AnalyticsKpis | null
  trend: AnalyticsTrendPoint[]
  modelTrend: AnalyticsSeries[]
  topModels: AnalyticsRankRow[]
  topCallers: AnalyticsRankRow[]
  topCostCenters?: AnalyticsRankRow[]
  topApis: AnalyticsRankRow[]
  gateways: AnalyticsGatewayHealth[]
  cost?: AnalyticsCostSummary | null
  spend?: AnalyticsSpend | null
}

export interface AnalyticsUsage {
  requests: number
  promptTokens: number
  completionTokens: number
  totalTokens: number
  throttled: number
  quotaRefused: number
  errors: number
  lastSeen: string | null
  requestShare: number | null
  tokenShare: number | null
  /** US dollars at list prices. Null when the row can't be priced or carries no tokens. */
  cost?: number | null
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
}

export interface AnalyticsConsumerRow extends AnalyticsUsage {
  key: string
  kind: 'person' | 'application' | 'group'
  label: string
  detail?: string | null
  principalId?: string | null
  /** What the Entra object is; agent users are counted with people. */
  principalKind?: PrincipalKind | null
  grants: number
  resources: number
  members?: number | null
}

export interface AnalyticsOnBehalfRow extends AnalyticsUsage {
  azureCloud?: AzureCloud | null
  /** `${person}|${gatewayId}/${mcpApiName}|${application}` */
  key: string
  personObjectId: string
  personLabel: string
  personDetail?: string | null
  personPrincipalId?: string | null
  personPrincipalKind?: PrincipalKind | null
  gatewayId: string
  gatewayName: string
  mcpApiName: string
  mcpLabel: string
  mcpServerId?: string | null
  applicationObjectId: string
  applicationLabel: string
  applicationDetail?: string | null
  applicationPrincipalId?: string | null
  applicationPrincipalKind?: PrincipalKind | null
}

export type OnBehalfUnresolvedReason = 'malformed' | 'missing' | 'late' | 'caller' | 'unknown'

export interface AnalyticsOnBehalfUnresolved {
  reason: OnBehalfUnresolvedReason
  requests: number
  totalTokens: number
}

export interface AnalyticsGrantRow extends AnalyticsUsage {
  azureCloud?: AzureCloud | null
  key: string
  entitlementId: string | null
  state: 'active' | 'disabled' | 'removed'
  subjectKind: EntitlementSubjectKind | null
  subjectLabel: string
  subjectDetail?: string | null
  subjectPrincipalKind?: PrincipalKind | null
  costCenterId?: string | null
  costCenterCode?: string | null
  costCenterName?: string | null
  resourceKind: EntitlementResourceKind | null
  resourceLabel: string
  gatewayId: string | null
  gatewayName: string | null
  callers: number
  keyRequests: number
  /** Calls charged here because the gateway chose the cost center. */
  inferredRequests?: number
  /** Null when a tag from the token narrows the figures. */
  peakMinuteTokens: number | null
  peakMinuteRequests: number | null
}

export interface AnalyticsClientAppRow extends AnalyticsUsage {
  clientAppId: string
  label: string
  principalId?: string | null
  apis: number
}

export interface AnalyticsTagRow extends AnalyticsUsage {
  /** The value, or empty for calls without one. */
  key: string
  label: string
  kind: 'value' | 'fallback' | 'other' | 'notRecorded' | 'notSet'
  costShare: number | null
  grants: number
  costCenters: Array<{ key: string; label: string; code: string } & AnalyticsUsage>
}

export interface AnalyticsTagChoice {
  key: string
  label: string
  source: 'static' | 'claim'
}

export interface AnalyticsTags extends AnalyticsReport {
  tags: AnalyticsTagChoice[]
  tag: AnalyticsTagChoice | null
  linkedRequests: number
  linkedTokens: number
  recordedShare: number | null
  rows: AnalyticsTagRow[]
  truncated: boolean
  cost?: AnalyticsCostSummary | null
}

export interface AnalyticsConsumers extends AnalyticsReport {
  linkedRequests: number
  linkedTokens: number
  unidentifiedRequests: number
  people: AnalyticsConsumerRow[]
  applications: AnalyticsConsumerRow[]
  groups: AnalyticsConsumerRow[]
  costCenters?: Array<{
    key: string
    label: string
    code: string
    grants: number
    callers: number
  } & AnalyticsUsage>
  grants: AnalyticsGrantRow[]
  clientApps: AnalyticsClientAppRow[]
  onBehalf?: AnalyticsOnBehalfRow[]
  onBehalfUnresolved?: AnalyticsOnBehalfUnresolved[]
  truncated: boolean
  cost?: AnalyticsCostSummary | null
}

export interface AnalyticsApiRow extends AnalyticsUsage {
  azureCloud?: AzureCloud | null
  key: string
  gatewayId: string
  gatewayName: string
  apiName: string
  label: string
  kind: 'model' | 'mcp' | 'pool' | null
  resourceId: string | null
  removed: boolean
  meteredRequests: number
  denied: number
  clientErrors: number
  serverErrors: number
  backendThrottled: number
  p95LatencyMs: number | null
  averageLatencyMs: number | null
  errorRate: number | null
  models: string[] | null
}

export interface AnalyticsModelRow extends AnalyticsUsage {
  model: string
  apis: number
}

export interface AnalyticsDeploymentRow extends AnalyticsUsage {
  azureCloud?: AzureCloud | null
  key: string
  endpointId: string
  endpointName: string | null
  deploymentName: string
  modelName: string | null
  skuName: string | null
  capacityTokensPerMinute: number | null
  backendThrottled: number
  /** Null when a tag from the token narrows the figures, or a filter leaves calls from a model pool. */
  peakMinuteTokens: number | null
  peakMinuteRequests: number | null
  utilization: number | null
  gateways: number
  hourlyPeakTokens: number[] | null
}

export interface AnalyticsBreakdownRow extends AnalyticsUsage {
  key: string
  label: string
  denied: number
}

export interface AnalyticsModels extends AnalyticsReport {
  apis: AnalyticsApiRow[]
  models: AnalyticsModelRow[]
  deployments: AnalyticsDeploymentRow[]
  gateways: AnalyticsBreakdownRow[]
  environments: AnalyticsBreakdownRow[]
  cost?: AnalyticsCostSummary | null
}

export interface AnalyticsStatusMix {
  requests: number
  ok: number
  throttled: number
  quotaRefused: number
  denied: number
  clientErrors: number
  serverErrors: number
  backendThrottled: number
}

export interface AnalyticsLatencyBucket {
  upperMs: number | null
  count: number
}

export interface AnalyticsLatency {
  p50Ms: number | null
  p95Ms: number | null
  p99Ms: number | null
  averageMs: number | null
  averageBackendMs: number | null
  buckets: AnalyticsLatencyBucket[]
}

export interface AnalyticsDenialReason {
  reason: string
  label: string
  requests: number
  share: number | null
}

export interface AnalyticsDenialRow {
  azureCloud?: AzureCloud | null
  reason: string
  reasonLabel: string
  callerObjectId: string | null
  callerLabel: string | null
  clientAppId: string | null
  clientAppLabel: string | null
  gatewayId: string
  gatewayName: string
  apiName: string
  apiLabel: string
  requests: number
  lastSeen: string | null
}

export interface AnalyticsReliability extends AnalyticsReport {
  statusMix: AnalyticsStatusMix
  latency: AnalyticsLatency
  trend: AnalyticsTrendPoint[]
  apis: AnalyticsApiRow[]
  denialReasons: AnalyticsDenialReason[]
  denials: AnalyticsDenialRow[]
}

export interface AnalyticsLimitUse {
  kind: 'quota' | 'rateLimit'
  metric: 'requests' | 'tokens'
  limit: number
  period: QuotaPeriod | null
  windowSeconds: number | null
  windowStart: string | null
  windowEnd: string | null
  used: number | null
  utilization: number | null
  partial: boolean
}

export interface AnalyticsLimitRow {
  key: string
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
  entitlementId: string
  subjectKind: EntitlementSubjectKind
  subjectLabel: string
  subjectDetail: string | null
  subjectPrincipalKind?: PrincipalKind | null
  costCenterCode?: string | null
  costCenterName?: string | null
  memberObjectId: string | null
  memberLabel: string | null
  resourceKind: EntitlementResourceKind
  resourceLabel: string
  gatewayId: string | null
  gatewayName: string | null
  limits: AnalyticsLimitUse[]
  utilization: number | null
  status: 'ok' | 'near' | 'reached' | 'unknown'
  throttled: number
  quotaRefused: number
}

export interface AnalyticsLimits extends AnalyticsReport {
  threshold: number
  near: number
  reached: number
  rows: AnalyticsLimitRow[]
  truncated: boolean
}

export interface AnalyticsGrantRef {
  entitlementId: string
  subjectKind: EntitlementSubjectKind
  subjectLabel: string
  subjectDetail: string | null
  subjectPrincipalKind?: PrincipalKind | null
  costCenterCode?: string | null
  costCenterName?: string | null
  resourceKind: EntitlementResourceKind
  resourceLabel: string
  gatewayId: string | null
  gatewayName: string | null
}

export interface AnalyticsUnusedGrant extends AnalyticsGrantRef {
  grantedAt: string
  lastUsedAt: string | null
}

export interface AnalyticsUnusedKey extends AnalyticsGrantRef {
  subscriptionName: string | null
  tokenRequests: number
}

export interface AnalyticsUntrackedGrant extends AnalyticsGrantRef {
  reason: 'mosaicGroup' | 'notApplied' | 'noLink'
}

export interface AnalyticsHygiene extends AnalyticsReport {
  judgedGrants: number
  unusedGrants: AnalyticsUnusedGrant[]
  unusedKeys: AnalyticsUnusedKey[]
  deniedCallers: AnalyticsDenialRow[]
  untrackedGrants: AnalyticsUntrackedGrant[]
  truncated: boolean
}

export interface AnalyticsUnattributedRow {
  azureCloud?: AzureCloud | null
  gatewayId: string
  gatewayName: string
  apiName: string
  apiLabel: string
  subscription: string | null
  reason: 'noSubscription' | 'unknownSubscription' | 'sharedKey'
  requests: number
  totalTokens: number
  lastSeen: string | null
  share: number | null
  cost?: number | null
}

export interface AnalyticsUnattributed extends AnalyticsReport {
  requests: number
  totalTokens: number
  admittedRequests: number
  share: number | null
  rows: AnalyticsUnattributedRow[]
  truncated: boolean
  cost?: AnalyticsCostSummary | null
}

export interface AnalyticsStatus {
  dataSource: AnalyticsDataSource
  rollupsEnabled: boolean
  generatedAt: string
  freshness: UsageFreshness
  gateways: AnalyticsGatewayHealth[]
}

export interface TelemetryCheck {
  id: 'logger' | 'logRouting' | 'logAccess' | 'apiDiagnostics' | 'rollups'
  status: 'ok' | 'warning' | 'error' | 'unknown'
  title: string
  detail: string
  command?: string | null
}

export type ApiDiagnosticGap = 'missing' | 'logger' | 'verbosity' | 'sampling' | 'llmLogs'

export interface ApiTelemetry {
  apiName: string
  displayName: string
  kind: 'model' | 'mcp' | 'pool'
  published: boolean
  // The API has no diagnostic of its own and logs as the gateway's All APIs setting says.
  allApis: boolean
  gaps: ApiDiagnosticGap[]
}

export interface TelemetryProbe {
  hours: number
  gatewayRows: number
  tracedRows: number
  llmRows: number
  lastSeen: string | null
}

export interface RollupStatus {
  lastRunAt: string | null
  lastSuccessAt: string | null
  lastDurationMs: number | null
  queriedThrough: string | null
  lagMinutes: number | null
  dataAvailableFrom: string | null
  lastError: string | null
  lastErrorAt: string | null
  backfillStatus: 'idle' | 'running' | 'done' | 'failed'
  backfillFrom: string | null
  backfillNext: string | null
  lastRows: number
  lastWritten: number
  unknownTraceVersions: number
  diagnosticsError: string | null
}

export interface GatewayTelemetry {
  gatewayId: string
  gatewayName: string
  managementMode: ManagementMode
  ready: boolean
  canEnable: boolean
  rollupsEnabled: boolean
  checkedAt: string
  workspaceId: string | null
  checks: TelemetryCheck[]
  apis: ApiTelemetry[]
  probe: TelemetryProbe | null
  rollup: RollupStatus | null
}

export type RuntimeUsageState = 'notCounted' | 'waiting' | 'starting' | 'counted' | 'failing'

export interface InsightsResource {
  resourceId: string
  name: string
}

/** Whether a self-hosted gateway's calls are counted, and what it reported lately. */
export interface RuntimeUsage {
  gatewayId: string
  runtimeId: string
  state: RuntimeUsageState
  /** Whether this deployment counts usage from telemetry at all. */
  canCount: boolean
  source: InsightsResource | null
  sourceSetAt: string | null
  historyDays: number
  /** At least this much: the gateway can lose calls. */
  totals: { days: number; requests: number; totalTokens: number; lastCallAt: string | null } | null
  rollup: RollupStatus | null
}

/** The resources API Management sends to, or why MOSAIC found none. */
export interface RuntimeUsageResources {
  resources: InsightsResource[]
  problem: string | null
}

export interface RuntimeUsageCheck {
  id: 'access' | 'calls' | 'tokens' | 'sampling'
  status: 'ok' | 'warning' | 'error' | 'unknown'
  title: string
  detail: string
  command?: string | null
}

export interface RuntimeUsageChecks {
  source: InsightsResource
  ready: boolean
  checkedAt: string
  checks: RuntimeUsageCheck[]
}

export interface AnalyticsUnpricedUse {
  key: string
  kind: 'deployment' | 'api' | 'grant'
  label: string
  detail?: string | null
  reason: string
  message: string
  requests: number
  totalTokens: number
}

export interface AnalyticsCostSummary {
  currency: 'USD'
  /** Null when nothing could be priced. Never zero for usage MOSAIC couldn't price. */
  total: number | null
  reserved?: number | null
  pricedTokens: number
  unpricedTokens: number
  unpricedRequests: number
  unpricedItems: number
  unpriced: AnalyticsUnpricedUse[]
  notes: string[]
  pricingBasis?: PricingBasis | null
}

export interface AnalyticsSpend {
  currency: 'USD'
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
  monthStart: string
  daysInMonth: number
  daysElapsed: number
  through?: string | null
  monthToDate: number | null
  reserved?: number | null
  /** A projection, not a bill. Null until MOSAIC has a day of this month's figures. */
  forecast: number | null
  projected: boolean
  unpricedTokens: number
  unpricedItems: number
  incompleteUsage?: boolean
}

export interface AnalyticsCostTrendPoint {
  start: string
  cost: number | null
  reserved?: number | null
  totalTokens?: number | null
}

export interface AnalyticsCostRow {
  key: string
  label: string
  detail?: string | null
  kind?: string | null
  requests: number
  totalTokens: number
  cost: number | null
  costShare?: number | null
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
}

export interface AnalyticsCostDeploymentRow {
  key: string
  /** A self-hosted gateway is included, so the figures are at least this much. */
  bestEffort?: boolean
  endpointId: string | null
  endpointName: string | null
  deploymentName: string
  modelName: string | null
  modelVersion: string | null
  cloud: string | null
  cloudLabel: string
  deploymentType: string | null
  region: string | null
  pricing: 'tokens' | 'provisioned' | 'unpriced'
  priceId?: string | null
  priceOrigin?: PriceOrigin | null
  inputPerMillion?: number | null
  cachedInputPerMillion?: number | null
  outputPerMillion?: number | null
  /** Why the rates are higher than the price list's, when they are. */
  priceMultiplierReason?: string | null
  ptuHourly?: number | null
  monthlyAmount?: number | null
  capacity?: number | null
  monthCost?: number | null
  utilization?: number | null
  idleCost?: number | null
  unpricedReason?: string | null
  unpricedMessage?: string | null
  requests: number
  promptTokens: number
  completionTokens: number
  totalTokens: number
  cost: number | null
  costShare?: number | null
  gateways: number
}

export interface AnalyticsCost extends AnalyticsReport {
  spend: AnalyticsSpend | null
  cost: AnalyticsCostSummary
  trend: AnalyticsCostTrendPoint[]
  models: AnalyticsCostRow[]
  deployments: AnalyticsCostDeploymentRow[]
  consumers: AnalyticsCostRow[]
  costCenters?: AnalyticsCostRow[]
  apis: AnalyticsCostRow[]
  priced: boolean
}

export type PriceOrigin = 'seed' | 'admin' | 'billing'
export type PriceStatus = 'current' | 'upcoming' | 'past' | 'corrected'
export type UnpricedReason =
  | 'unknownDeployment'
  | 'noCloud'
  | 'noModel'
  | 'noDeploymentType'
  | 'noCapacity'
  | 'noPrice'
  | 'notYetEffective'
  | 'noOutputPrice'
  | 'beforeDeployment'
  | 'incompleteUsage'

export type BillingProvider = 'azure' | 'aws' | 'gcp' | 'mosaicTemplate'
export type ConnectedBillingProvider = 'azure' | 'aws' | 'gcp'
export type BillingCostBasis = 'contractAmortized'
export type BillingConnectionStatus = 'untested' | 'ready' | 'failed'
export type BillingRunStatus =
  | 'queued'
  | 'running'
  | 'readyForReview'
  | 'published'
  | 'failed'
  | 'superseded'
export type BillingAcquisitionKind = 'upload' | 'connected' | 'scheduled'
export type BillingUsageCategory =
  | 'inputTokens'
  | 'cachedInputTokens'
  | 'cacheWriteTokens'
  | 'outputTokens'
  | 'ptuHours'
  | 'monthlyCommitment'
  | 'unsupported'
  | 'excluded'
export type AzureBillingRetrievalMode = 'costDetailsApi' | 'exportManifest'
export type BillingReviewIssueSeverity = 'blocker' | 'warning' | 'info'
export type BillingMappingScope = 'deployment' | 'cloudModel' | 'excluded'
export type BillingMappingConfidence = 'exact' | 'suggested' | 'ambiguous' | 'unmatched'
export type PricingBasis = 'publicSeed' | 'customManual' | 'billingDerived' | 'mixed'

export interface PriceSource {
  title: string
  url?: string | null
  retrievedOn?: string | null
  reference?: string | null
  kind?: 'external' | 'billingRun'
  runId?: string | null
  sourceMonth?: string | null
}

export interface PriceView {
  id: string
  lineId: string
  origin: PriceOrigin
  status: PriceStatus
  cloud: string
  cloudLabel: string
  publisher: string | null
  model: string
  aliases: string[]
  version: string | null
  deploymentType: string | null
  regions: string[] | null
  deployment: string | null
  inputPerMillion: number | null
  cachedInputPerMillion: number | null
  outputPerMillion: number | null
  ptuHourly: number | null
  monthlyAmount: number | null
  effectiveFrom: string
  /** Only a seeded price that a later seed replaced ends. */
  effectiveUntil?: string | null
  recordedAt: string
  recordedBy: string | null
  sources: PriceSource[]
  note: string | null
  overrides: string | null
  billingRunId?: string | null
  publicationId?: string | null
  sourceMonth?: string | null
  billingProvider?: string | null
}

export interface PriceLineView {
  lineId: string
  current: PriceView | null
  upcoming: PriceView | null
  versions: number
}

export interface PriceListView {
  cloud: string
  cloudLabel: string
  currency: 'USD'
  asOf: string
  lines: PriceLineView[]
}

export interface PriceHistoryView {
  lineId: string
  versions: PriceView[]
}

export interface PricingCloud {
  key: string
  label: string
  builtIn: boolean
  prices: number
  endpoints: number
}

export interface PricingOverview {
  currency: 'USD'
  asOf: string
  seedLastUpdated: string
  publicCatalogRevision?: string | null
  publicCatalogUpdatedOn?: string | null
  sources: PriceSource[]
  clouds: PricingCloud[]
  deploymentTypes: string[]
  deployments: number
  pricedDeployments: number
  pricingBasis?: PricingBasis
  billingConnections?: number
  pendingBillingReviews?: number
  lastBillingPublishedAt?: string | null
  lastBillingSourceMonth?: string | null
  billingSchedulerAlwaysOn?: boolean
  /** Set when MOSAIC's API runs in Azure Government, which a sign-in to Anthropic leaves. */
  anthropicBillingNotice?: string | null
}

export interface PublicCatalogRate {
  id: string
  cloud: string
  publisher?: string | null
  model: string
  version?: string | null
  aliases?: string[]
  deploymentType?: string | null
  regions?: string[] | null
  inputPerMillion?: number | null
  cachedInputPerMillion?: number | null
  outputPerMillion?: number | null
  ptuHourly?: number | null
  effectiveFrom: string
  effectiveUntil?: string | null
  sourceIds: string[]
}

export interface PublicCatalogSource {
  id: string
  title: string
  url: string
  retrievedOn: string
  method: 'supplied' | 'retail' | 'packaged' | 'published'
  acquiredAt?: string | null
  ageDays: number
}

export interface PublicCatalogMapping {
  cloud: 'commercial' | 'government'
  publisher: string
  model: string
  version?: string | null
  deploymentType?: string | null
  kind: 'tokens' | 'ptu'
  meters: { product: string; input?: string | null; output?: string | null; cachedInput?: string | null; provisioned?: string | null } | null
  availabilitySource?: { title: string; url: string; retrievedOn: string } | null
}

export interface PublicCatalogEvidence {
  sourceId: string
  cloud: 'commercial' | 'government'
  priceIds: string[]
  excerpt: string
}

/** What a verified MOSAIC signature said about a set of prices. */
export interface PublicCatalogSignature {
  revision: number
  publishedAt: string
  minimumAppVersion: string
  sourceCommit: string
  keyId: string
  sha256: string
}

export interface PublicCatalogUpdates {
  supported: boolean
  onlineEnabled: boolean
  address: string
  appVersion: string
  lastCheckedAt: string | null
  state: 'notChecked' | 'upToDate' | 'available' | 'needsUpgrade' | 'failed'
  message: string | null
  release: PublicCatalogSignature | null
  draftId: string | null
}

export interface PublicCatalogDraft {
  id: string
  version: string
  baseRevision: string | null
  method: 'supplied' | 'retail' | 'recovery'
  status: 'readyForReview' | 'invalid' | 'activated'
  error: string | null
  acquiredAt: string
  activationId: string | null
  signature: PublicCatalogSignature | null
  newerRevision: number | null
  definitions: number
  prices: number
  sources: PublicCatalogSource[]
  evidence: PublicCatalogEvidence[]
  mappings: PublicCatalogMapping[]
  missingPrices: string[]
}

export interface PublicCatalogActivation {
  id: string
  draftId: string
  previousRevision: string | null
  effectiveFrom: string
  createdAt: string
  recordedBy: string
  note: string
  backdated: boolean
  recoveredFrom?: string | null
}

export interface PublicCatalogStatus {
  revision: string | null
  activeSignature: PublicCatalogSignature | null
  updates: PublicCatalogUpdates
  seedLastUpdated: string
  sources: PublicCatalogSource[]
  definitions: number
  mappings: PublicCatalogMapping[]
  deployments: number
  pricedDeployments: number
  drafts: PublicCatalogDraft[]
  history: PublicCatalogActivation[]
  nextOffset: number | null
}

export interface PublicCatalogPreview {
  draft: PublicCatalogDraft
  baseRevision: string | null
  effectiveFrom: string
  previewDigest: string
  changes: Array<{
    price: PublicCatalogRate
    previous: PublicCatalogRate | null
    previousLabel: string
    change: 'added' | 'changed' | 'unchanged'
    effectiveFrom: string
  }>
  totalChanges: number
  added: number
  changed: number
  unchanged: number
  retained: number
  protectedManual: number
  protectedBilling: number
  coverage: Array<{ cloud: string; deployments: number; pricedBefore: number; pricedAfter: number }>
  gaps: Array<{ key: string; cloud: string | null; model: string | null; region: string | null; deploymentType: string | null; reason: string; message: string }>
  totalGaps: number
  backdated: boolean
  sourceDatesPrecedeActivation: boolean
  nextOffset: number | null
}

export interface PublicCatalogApproval {
  draftVersion: string
  baseRevision: string | null
  previewDigest: string
  effectiveFrom: string
  note: string
  acknowledgeSourceAndGaps: boolean
  acknowledgeBackdateImpact: boolean
}

export interface PublicCatalogTemplate {
  schema: Record<string, unknown>
  example: Record<string, unknown>
}

export interface PriceCreate {
  cloud: string
  publisher?: string | null
  model: string
  aliases?: string[]
  version?: string | null
  deploymentType?: string | null
  regions?: string[] | null
  deployment?: string | null
  inputPerMillion?: number | null
  cachedInputPerMillion?: number | null
  outputPerMillion?: number | null
  ptuHourly?: number | null
  monthlyAmount?: number | null
  effectiveFrom: string
  sourceUrl: string
  note: string
  overrides?: string | null
}

export interface UnpricedDeploymentRow {
  key: string
  kind: 'deployment' | 'api'
  label: string
  endpointId?: string | null
  endpointName?: string | null
  deploymentName?: string | null
  gatewayName?: string | null
  model?: string | null
  version?: string | null
  deploymentType?: string | null
  cloud?: string | null
  region?: string | null
  declared: boolean
  reason: UnpricedReason
  message: string
  requests: number
  totalTokens: number
}

export interface UnpricedReport {
  asOf: string
  days: number
  deployments: number
  pricedDeployments: number
  rows: UnpricedDeploymentRow[]
}

export interface DeploymentPricingView {
  deploymentName: string
  model: string | null
  version: string | null
  deploymentType: string | null
  deploymentTypeSource: 'observed' | 'admin' | null
  capacity: number | null
  declared: boolean
  priced: boolean
  priceId?: string | null
  /** Why the provider charges this deployment more than its listed price, when it does. */
  priceMultiplierReason?: string | null
  reason?: UnpricedReason | null
  message?: string | null
}

export interface EndpointPricingView {
  endpointId: string
  name: string
  provider: string
  host: string | null
  detectedCloud: string | null
  cloud: string | null
  cloudLabel: string
  cloudSource: 'detected' | 'override' | null
  region: string | null
  regionSource: 'detected' | 'override' | null
  deployments: DeploymentPricingView[]
  updatedBy?: string | null
  updatedAt?: string | null
  /** The saved facts' version, sent back with an update. Null until any are saved. */
  version?: string | null
}

export interface EndpointPricingUpdate {
  cloud?: string | null
  region?: string | null
  deployments?: Array<{
    deploymentName: string
    deploymentType?: string | null
    capacity?: number | null
  }>
  /** The version the form was opened on. A save over someone else's newer change is refused. */
  version?: string | null
}

export interface BillingSchedule {
  enabled?: boolean
  dayOfMonth?: number
  timeUtc?: string
  timeZone?: string
  lastTriggeredSourceMonth?: string | null
  lastRunId?: string | null
  lastRunAt?: string | null
  lastError?: string | null
}

export interface BillingConnectionView {
  id: string
  name: string
  provider: ConnectedBillingProvider
  pricingCloud: string
  pricingCloudLabel: string
  azureCloud?: AzureCloud | null
  azureConnectionId?: string | null
  azureScope?: string | null
  azureRetrievalMode?: AzureBillingRetrievalMode | null
  azureExportManifestUrl?: string | null
  awsAccountId?: string | null
  awsRoleArn?: string | null
  awsExternalId?: string | null
  awsAudience?: string | null
  awsRegion?: string | null
  awsCurBucket?: string | null
  awsCurPrefix?: string | null
  awsExportName?: string | null
  gcpBillingAccountId?: string | null
  gcpProjectId?: string | null
  gcpDatasetId?: string | null
  gcpTableId?: string | null
  gcpLocation?: string | null
  gcpServiceAccountEmail?: string | null
  gcpWorkloadIdentityAudience?: string | null
  gcpMaxBytesBilled?: number | null
  hasStoredSecret: boolean
  schedule: BillingSchedule
  status: BillingConnectionStatus
  statusMessage?: string | null
  checkedAt?: string | null
  costNoticeAcknowledged: boolean
  revision: number
  createdAt: string
  updatedAt: string
  updatedBy?: string | null
  version?: string | null
}

export interface BillingConnectionCreate {
  name: string
  provider: ConnectedBillingProvider
  pricingCloud: string
  azureCloud?: AzureCloud | null
  azureConnectionId?: string | null
  azureScope?: string | null
  azureRetrievalMode?: AzureBillingRetrievalMode | null
  azureExportManifestUrl?: string | null
  awsAccountId?: string | null
  awsRoleArn?: string | null
  awsExternalId?: string | null
  awsAudience?: string | null
  awsRegion?: string | null
  awsCurBucket?: string | null
  awsCurPrefix?: string | null
  awsExportName?: string | null
  gcpBillingAccountId?: string | null
  gcpProjectId?: string | null
  gcpDatasetId?: string | null
  gcpTableId?: string | null
  gcpLocation?: string | null
  gcpServiceAccountEmail?: string | null
  gcpWorkloadIdentityAudience?: string | null
  gcpMaxBytesBilled?: number | null
  credentialSecret?: string | null
  credentialSecretUri?: string | null
  schedule?: BillingSchedule
  costNoticeAcknowledged?: boolean
}

export interface BillingConnectionUpdate {
  name?: string | null
  pricingCloud?: string | null
  azureCloud?: AzureCloud | null
  azureConnectionId?: string | null
  azureScope?: string | null
  azureRetrievalMode?: AzureBillingRetrievalMode | null
  azureExportManifestUrl?: string | null
  awsAccountId?: string | null
  awsRoleArn?: string | null
  awsExternalId?: string | null
  awsAudience?: string | null
  awsRegion?: string | null
  awsCurBucket?: string | null
  awsCurPrefix?: string | null
  awsExportName?: string | null
  gcpBillingAccountId?: string | null
  gcpProjectId?: string | null
  gcpDatasetId?: string | null
  gcpTableId?: string | null
  gcpLocation?: string | null
  gcpServiceAccountEmail?: string | null
  gcpWorkloadIdentityAudience?: string | null
  gcpMaxBytesBilled?: number | null
  credentialSecret?: string | null
  credentialSecretUri?: string | null
  clearStoredSecret?: boolean
  schedule?: BillingSchedule | null
  costNoticeAcknowledged?: boolean | null
  version?: string | null
}

/** How MOSAIC's API signs in to Anthropic to read one workspace's figures. None of it is secret. */
export interface AnthropicBillingSignIn {
  organizationId: string
  ruleId: string
  workspaceId: string
  entraAudience: string
}

export type AnthropicBillingScheduleSettings = Pick<
  BillingSchedule, 'enabled' | 'dayOfMonth' | 'timeUtc' | 'timeZone'
>

export interface AnthropicBillingConnectionView {
  id: string
  name: string
  pricingCloud: string
  pricingCloudLabel: string
  signIn: AnthropicBillingSignIn
  schedule: BillingSchedule
  status: BillingConnectionStatus
  statusMessage?: string | null
  checkedAt?: string | null
  revision: number
  createdAt: string
  updatedAt: string
  updatedBy?: string | null
  version?: string | null
}

export type AnyBillingConnection = BillingConnectionView | AnthropicBillingConnectionView

export interface AnthropicBillingConnectionCreate {
  name: string
  signIn: AnthropicBillingSignIn
  schedule?: AnthropicBillingScheduleSettings
}

export interface AnthropicBillingConnectionUpdate {
  name?: string
  signIn?: AnthropicBillingSignIn
  schedule?: AnthropicBillingScheduleSettings
  version?: string | null
}

export interface BillingConnectionCheckResult {
  connectionId?: string | null
  provider?: ConnectedBillingProvider | null
  status: BillingConnectionStatus
  message: string
  checkedAt: string
  scopeSummary?: string | null
  hasStoredSecret?: boolean
  supportedSourceMonths: string[]
  warnings: string[]
  details?: Record<string, unknown>
}

export interface BillingNormalizedEvidenceItem {
  lineKey: string
  provider: BillingProvider
  sourceScope?: string | null
  sourceAccountId?: string | null
  sourceResourceId?: string | null
  sourceResourceName?: string | null
  serviceName?: string | null
  meterId?: string | null
  skuId?: string | null
  skuDescription?: string | null
  publisher?: string | null
  model?: string | null
  modelVersion?: string | null
  region?: string | null
  deploymentType?: string | null
  serviceTier?: string | null
  routingMode?: string | null
  usageCategory: BillingUsageCategory
  rawUsageUnit?: string | null
  rawQuantity: number
  normalizedQuantity: number
  normalizedUnit?: string | null
  eligibleCostUsd: number
  amortizedBenefitCostUsd: number
  excludedCostUsd: number
  excludedReason?: string | null
  rowCount: number
  usageStart?: string | null
  usageEnd?: string | null
  invoiceMonth?: string | null
  currency: string
  notes: string[]
}

export interface BillingReviewIssue {
  code: string
  severity: BillingReviewIssueSeverity
  message: string
  model?: string | null
  region?: string | null
  sourceResourceId?: string | null
  details?: Record<string, unknown>
}

export interface BillingCandidateMapping {
  candidateId: string
  scope: BillingMappingScope
  deploymentKey?: string | null
  cloud?: string | null
  confirmed?: boolean
  replaceManualOverride?: boolean
}

export interface BillingCandidateRate {
  candidateId: string
  provider: BillingProvider
  pricingCloud: string
  sourceScope?: string | null
  sourceAccountId?: string | null
  sourceResourceId?: string | null
  sourceResourceName?: string | null
  publisher?: string | null
  model: string
  version?: string | null
  deploymentType?: string | null
  region?: string | null
  serviceTier?: string | null
  routingMode?: string | null
  inputTokens?: number | null
  cachedInputTokens?: number | null
  cacheWriteTokens?: number | null
  outputTokens?: number | null
  ptuHours?: number | null
  commitmentMonths?: number | null
  inputCostUsd?: number | null
  cachedInputCostUsd?: number | null
  cacheWriteCostUsd?: number | null
  outputCostUsd?: number | null
  ptuCostUsd?: number | null
  monthlyCommitmentCostUsd?: number | null
  totalEligibleCostUsd: number
  excludedCostUsd: number
  inputPerMillion?: number | null
  cachedInputPerMillion?: number | null
  outputPerMillion?: number | null
  ptuHourly?: number | null
  monthlyAmount?: number | null
  publishable: boolean
  unpublishableReason?: string | null
  suggestedScope: BillingMappingScope
  suggestedDeploymentKey?: string | null
  ambiguousDeploymentKeys: string[]
  mappingConfidence: BillingMappingConfidence
  existingPriceId?: string | null
  existingLineId?: string | null
  existingOrigin?: PriceOrigin | null
  existingInputPerMillion?: number | null
  existingCachedInputPerMillion?: number | null
  existingOutputPerMillion?: number | null
  existingPtuHourly?: number | null
  existingMonthlyAmount?: number | null
  conflictsWithManualOverride: boolean
  warnings: string[]
  evidenceLineKeys: string[]
}

export interface BillingRunSummaryView {
  id: string
  connectionId?: string | null
  connectionName?: string | null
  provider: BillingProvider
  pricingCloud: string
  pricingCloudLabel: string
  acquisitionKind: BillingAcquisitionKind
  sourceMonth: string
  invoiceMonths: string[]
  costBasis: BillingCostBasis
  currency: string
  derivationVersion: string
  status: BillingRunStatus
  statusMessage?: string | null
  sourceScope?: string | null
  sourceFileName?: string | null
  sourceManifestId?: string | null
  contentFingerprint?: string | null
  duplicateOfRunId?: string | null
  startedAt: string
  completedAt?: string | null
  publishedAt?: string | null
  publicationId?: string | null
  rawRowCount: number
  eligibleRowCount: number
  excludedRowCount: number
  totalReadBytes: number
  totalEligibleCostUsd: number
  totalExcludedCostUsd: number
  evidenceChunkCount: number
  evidenceItemCount: number
  candidateCount: number
  publishableCandidateCount: number
  blockerCount: number
  warningCount: number
  previewRevision: number
  createdBy?: string | null
  publishedBy?: string | null
  version?: string | null
}

export type BillingComparisonFinding =
  | 'noEndpoint'
  | 'mappingFindsNone'
  | 'sharedEndpoint'
  | 'notMeasured'
  | 'partlyMeasured'
  | 'monthIncomplete'
  | 'chargeWithoutTokens'
  | 'tokensWithoutCharge'
  | 'anthropicMore'
  | 'mosaicMore'
  | 'unclear'
  | 'batch'
  | 'cache'
  | 'usProcessing'
  | 'otherPrices'
  | 'priceDiffers'
  | 'noPrice'
  | 'matches'

export type BillingFiguresVerdict = 'same' | 'anthropicMore' | 'mosaicMore' | 'unclear'

export interface BillingReportedFigures {
  uncachedTokens: number
  cacheReadTokens: number
  cacheWriteTokens: number
  outputTokens: number
  /** Tokens at another price, such as long prompts. The file doesn't say which kind they are. */
  otherTokens: number
  /** Tokens Anthropic gave no charge for. The file doesn't say which kind they are either. */
  unchargedTokens: number
  usTokens: number
  chargedUsd: number
  /** Charged for tokens Anthropic gave no count of. In none of the figures above. */
  uncountedChargedUsd: number
  batchTokens: number
  batchChargedUsd: number
}

export interface BillingComparedEndpoint {
  key: string
  name: string
  /** False when MOSAIC has no such endpoint now. */
  current: boolean
}

export interface BillingUncountedGateway {
  /** Null when MOSAIC no longer manages it. */
  name?: string | null
  /** Set only when the tier is why it counted no tokens. */
  tier?: string | null
}

export interface BillingMeasuredFigures {
  endpoints: BillingComparedEndpoint[]
  servedCalls: number
  countedCalls: number
  /** Calls whose end a self-hosted gateway never reported. They're in neither count above. */
  unknownCalls: number
  promptTokens: number
  completionTokens: number
  estimateUsd?: number | null
  estimatePartial: boolean
  priceChanged: boolean
  priceAveraged: boolean
  /** Which of MOSAIC's two records of the month holds less, when a cost report reads that one. */
  behind?: 'month' | 'days' | null
  uncountedGateways: BillingUncountedGateway[]
  /** Model pools of these endpoints with calls MOSAIC couldn't place on any member. */
  unplacedPools: string[]
}

export interface BillingModelComparison {
  model: string
  findings: BillingComparisonFinding[]
  /** Null when nothing can be concluded. */
  tokens?: BillingFiguresVerdict | null
  tokenDifference?: number | null
  tokenDifferenceAtLeast: boolean
  cost?: BillingFiguresVerdict | null
  costDifferenceUsd?: number | null
  /** What the other findings don't explain. Above zero where Anthropic charged more. */
  unexplainedUsd?: number | null
  reported: BillingReportedFigures
  measured?: BillingMeasuredFigures | null
}

/** Anthropic's figures for a month beside MOSAIC's. It explains a difference and changes nothing. */
export interface BillingComparison {
  /** False when MOSAIC holds no measurements for the month, which isn't the same as no usage. */
  monthMeasured: boolean
  marginPercent: number
  models: BillingModelComparison[]
  unnamedTokens: number
  unnamedChargedUsd: number
  /** Endpoints with calls in the month that no model's line reads. `served` when any succeeded. */
  unread: { model: string; name: string; served: boolean }[]
}

export interface BillingRunDetailView extends BillingRunSummaryView {
  effectiveFromDefault?: string | null
  candidates: BillingCandidateRate[]
  mappings: BillingCandidateMapping[]
  issues: BillingReviewIssue[]
  evidenceItems: BillingNormalizedEvidenceItem[]
  /** Only for a run of Anthropic's own figures. */
  comparison?: BillingComparison | null
  /** True when it belongs here and couldn't be worked out. The rest of the run is right. */
  comparisonUnavailable?: boolean
}

export interface BillingRunTriggerRequest {
  sourceMonth?: string | null
  forceRerun?: boolean
}

export interface BillingMappingsUpdateRequest {
  mappings: BillingCandidateMapping[]
  previewRevision?: number | null
  version?: string | null
}

export interface BillingPublishRequest {
  effectiveFrom?: string | null
  acknowledgeBackdateImpact?: boolean
  acknowledgeManualOverrideReplacement?: boolean
  note?: string | null
  previewRevision?: number | null
  version?: string | null
}

export interface BillingPublicationView {
  id: string
  runId: string
  connectionId?: string | null
  provider: BillingProvider
  pricingCloud: string
  pricingCloudLabel: string
  sourceMonth: string
  effectiveFrom: string
  backdated: boolean
  priceVersionIds: string[]
  affectedDeploymentKeys: string[]
  replacedManualOverrideIds: string[]
  note?: string | null
  publishedBy: string
  publishedAt: string
}

export interface BillingSourceTemplateView {
  provider: BillingProvider
  title: string
  schemaVersion: string
  supportedFormats: string[]
  requiredColumns: string[]
  optionalColumns: string[]
  sampleCsv?: string | null
  extractionQuery?: string | null
  notes: string[]
}

export interface BillingImportPayload {
  provider: BillingProvider
  pricingCloud: string
  sourceMonth?: string | null
  fileName: string
  sourceScope?: string | null
  contentBase64?: string | null
  contentText?: string | null
  force?: boolean
}