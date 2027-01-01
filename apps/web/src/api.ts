import type { AdminCostCenterChangeDetail, AdminCostCenterChangeRequest } from './cost-center-changes'
import { useMsal } from '@azure/msal-react'
import { useMemo } from 'react'
import { runtimeConfig } from './runtime-config'
import { adminApi, type AdminApi } from './admin-api'
import { adoptionApi, type AdoptionApi } from './adoption-api'
import { onboardingApi, type OnboardingApi } from './onboarding-api'
import type { CapabilityCheck } from './admin-types'
import { isGatewayPolicyCapabilities } from './policy-capabilities'
import type { OrganizationScheme } from './appearance'
import type { AwsRoleSetup, BedrockKey, RenewedBedrockKey } from './bedrock-keys'
import type { ModelClassSettings, ModelClassSettingsUpdate } from './model-classes'
import type {
  AccessRequest,
  AccessRequestApproval,
  RequestFormConfiguration,
  RequestFormPublishInput,
  RequestFormDefinition,
  RequestFormResolution,
  AzureCloud,
  AzureConnection,
  AnalyticsConsumers,
  AnalyticsCost,
  AnalyticsFilters,
  AnalyticsGatewayHealth,
  AnalyticsHygiene,
  AnalyticsLimits,
  AnalyticsModels,
  AnalyticsOverview,
  AnalyticsReliability,
  AnalyticsStatus,
  AnalyticsTags,
  AnalyticsUnattributed,
  AnthropicBillingConnectionCreate,
  AnthropicBillingConnectionUpdate,
  AnthropicBillingConnectionView,
  ApiErrorBody,
  BillingConnectionCheckResult,
  BillingConnectionCreate,
  BillingConnectionUpdate,
  BillingConnectionView,
  BillingImportPayload,
  BillingMappingsUpdateRequest,
  BillingPublicationView,
  BillingPublishRequest,
  BillingRunDetailView,
  BillingRunSummaryView,
  BillingRunTriggerRequest,
  BillingSourceTemplateView,
  BudgetOverview,
  BudgetUpdate,
  BudgetView,
  RoleBudgetsUpdate,
  RoleBudgetsView,
  CatalogVisibility,
  ConsoleAccess,
  CostCenter,
  CostCenterCreate,
  CostCenterUpdate,
  CostCenterGroupCapabilities,
  CostCenterDirectoryMembers,
  CostCenterDirectoryOperationView,
  AdminCostCenterRequest,
  CostCenterRequestApproval,
  RequestCounts,
  CostCenterLimit,
  AttributionCheckResult,
  AttributionPolicy,
  AttributionPolicyUpdate,
  TagDefinition,
  TagPreview,
  TagSettings,
  TagSettingsUpdate,
  CostCenterSettings,
  CostCenterSettingsUpdate,
  AdminCostCenterMembershipRequest,
  DeclaredDeploymentInput,
  DirectoryMemberPage,
  DirectoryObject,
  DirectorySearchKind,
  DirectoryStatus,
  DirectoryVerificationStatus,
  EmailSettings,
  EmailSettingsUpdate,
  EmailTestResult,
  EndpointPoolUse,
  EndpointPricingUpdate,
  EndpointPricingView,
  Entitlement,
  EntitlementBinding,
  EntitlementEnforcement,
  EntitlementResource,
  GatewayPolicyCapabilities,
  EntitlementSubject,
  EnvironmentAssignmentRequest,
  EnvironmentAssignmentResult,
  EnvironmentCatalogView,
  EnvironmentCreate,
  EnvironmentFindingList,
  EnvironmentSettingsUpdate,
  EnvironmentSuggestionList,
  EnvironmentUpdate,
  ExportView,
  GrantOverlapReport,
  GrantKey,
  Gateway,
  GatewayRuntimeChoice,
  SelfHostedGateway,
  SelfHostedGatewayCandidate,
  SelfHostedGatewayCreate,
  SelfHostedEvidence,
  SelfHostedEvidenceCreate,
  SelfHostedEvidenceSummary,
  SelfHostedGoneCreate,
  SelfHostedRetirement,
  RuntimeUsage,
  RuntimeUsageChecks,
  RuntimeUsageResources,
  GatewayPolicyView,
  GovernedApi,
  GovernedApiCandidateList,
  GovernedApiDetail,
  GovernedApiUpdate,
  GatewayRuntimeAccess,
  GatewaySuggestion,
  GatewaySyncRun,
  GatewayTelemetry,
  Group,
  GroupMembership,
  KeyRevealResult,
  KeySlot,
  ManagementMode,
  McpAuthMode,
  McpConnection,
  McpEndpoint,
  McpEndpointSyncRun,
  McpPublication,
  McpPublicationCreate,
  McpPublicationUpdate,
  McpPublishingCapability,
  McpServer,
  McpServerCandidateList,
  ModelApi,
  ModelApiCandidateList,
  ModelAccessSettings,
  ModelConnection,
  ModelEndpoint,
  ModelEndpointSuggestionView,
  ModelEndpointSyncRun,
  DeploymentAccess,
  DeploymentCatalogue,
  ModelDiscoveryRun,
  ModelProposalContextUpdate,
  ModelProposalDetail,
  ModelProposalList,
  DeploymentRecoveryRequest,
  ModelDeploymentCreate,
  ModelDeploymentPlan,
  ModelDeploymentRun,
  ModelProvider,
  ModelPool,
  ModelPoolCreate,
  ModelPoolDetail,
  ModelPoolSummary,
  ModelPoolUpdate,
  ObservedApi,
  ObservedApimGroup,
  ObservedApimUser,
  ObservedAvailableModel,
  ObservedBackend,
  ObservedMcpServer,
  ObservedMcpTool,
  ObservedModelDeployment,
  ObservedNamedValue,
  ObservedOperation,
  ObservedProduct,
  ObservedSubscription,
  PoolCandidates,
  PoolHealth,
  PoolSuggestion,
  Publication,
  PublicationLockInfo,
  PublishableModel,
  PublishPlan,
  PublishRun,
  PolicyPreview,
  PriceCreate,
  PriceHistoryView,
  PriceListView,
  PriceView,
  PublicCatalogActivation,
  PublicCatalogApproval,
  PublicCatalogDraft,
  PublicCatalogPreview,
  PublicCatalogStatus,
  PublicCatalogTemplate,
  PublicCatalogUpdates,
  PricingOverview,
  Principal,
  PrincipalKind,
  ResolvedEntitlement,
  TokenEnforcement,
  UnpricedReport,
} from './types'

const ANTHROPIC_BILLING = '/api/v1/pricing/billing/anthropic-connections'

export class ApiError extends Error {
  readonly status: number
  readonly body?: ApiErrorBody

  constructor(
    message: string,
    status: number,
    body?: ApiErrorBody,
  ) {
    super(message)
    this.status = status
    this.body = body
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  rawBody?: string
  cache?: RequestCache
  signal?: AbortSignal
  ifMatch?: number
  idempotencyKey?: string
}

export interface DownloadedFile {
  blob: Blob
  /** The name the API gave the file, or null when it named none. */
  filename: string | null
}

function runtimeUsagePath(gatewayId: string, runtimeId: string) {
  return `/api/v1/gateways/${encodeURIComponent(gatewayId)}/self-hosted/${encodeURIComponent(runtimeId)}/usage`
}

function attachmentName(disposition: string | null) {
  return disposition?.match(/filename="([^"]+)"/)?.[1] ?? null
}

function azureContextQuery(context?: { azureCloud?: AzureCloud; azureConnectionId?: string | null }) {
  const params = new URLSearchParams()
  if (context?.azureCloud) params.set('azureCloud', context.azureCloud)
  if (context?.azureConnectionId) params.set('azureConnectionId', context.azureConnectionId)
  return params.size ? `?${params}` : ''
}

/**
 * What a failed request says went wrong. MOSAIC's own refusals carry a message. A request that
 * didn't validate carries where and why, which reads as a sentence once pydantic's prefix is gone.
 */
export function failureMessage(body: ApiErrorBody | undefined, status: number): string {
  if (body?.message) return body.message
  if (typeof body?.detail === 'string' && body.detail) return body.detail
  if (Array.isArray(body?.detail)) {
    const reasons = body.detail
      .map((issue) => (typeof issue?.msg === 'string' ? issue.msg.replace(/^Value error, /, '') : ''))
      .filter(Boolean)
      .map((reason) => (/[.!?]$/.test(reason) ? reason : `${reason}.`))
    if (reasons.length > 0) return reasons.join(' ')
  }
  return `Request failed with status ${status}`
}

/** What an administrator has saved for everyone: optional light and dark palettes, and whether people may use their own. */
export interface AppearanceSettings {
  scheme: OrganizationScheme | null
  allowCustomThemes: boolean
}

export interface MosaicApi extends AdminApi, OnboardingApi, AdoptionApi {
  listAzureConnections(): Promise<AzureConnection[]>
  createAzureConnection(payload: { name: string; azureCloud: AzureCloud; azureTenantId: string; clientId: string; clientSecret: string }): Promise<AzureConnection>
  renameAzureConnection(id: string, payload: { name: string }): Promise<AzureConnection>
  testAzureConnection(id: string): Promise<AzureConnection>
  replaceAzureConnectionSecret(id: string, clientSecret: string): Promise<AzureConnection>
  deleteAzureConnection(id: string): Promise<void>
  getConsoleAccess(): Promise<ConsoleAccess>
  getAnalyticsStatus(): Promise<AnalyticsStatus>
  refreshAnalytics(): Promise<AnalyticsStatus>
  getAnalyticsOverview(filters?: AnalyticsFilters): Promise<AnalyticsOverview>
  getAnalyticsConsumers(filters?: AnalyticsFilters): Promise<AnalyticsConsumers>
  getAnalyticsTags(filters?: AnalyticsFilters): Promise<AnalyticsTags>
  getAnalyticsModels(filters?: AnalyticsFilters): Promise<AnalyticsModels>
  getAnalyticsReliability(filters?: AnalyticsFilters): Promise<AnalyticsReliability>
  getAnalyticsLimits(filters?: AnalyticsFilters): Promise<AnalyticsLimits>
  getAnalyticsHygiene(filters?: AnalyticsFilters): Promise<AnalyticsHygiene>
  getAnalyticsUnattributed(filters?: AnalyticsFilters): Promise<AnalyticsUnattributed>
  getAnalyticsCost(filters?: AnalyticsFilters): Promise<AnalyticsCost>
  exportAnalytics(view: ExportView, filters?: AnalyticsFilters): Promise<DownloadedFile>
  getPricingOverview(): Promise<PricingOverview>
  getPublicCatalog(offset?: number): Promise<PublicCatalogStatus>
  getPublicCatalogTemplate(): Promise<PublicCatalogTemplate>
  importPublicCatalog(content: string, baseRevision: string | null): Promise<PublicCatalogDraft>
  refreshPublicCatalog(baseRevision: string | null, draftId?: string): Promise<PublicCatalogDraft>
  getPublicCatalogDraft(id: string): Promise<PublicCatalogDraft>
  previewPublicCatalog(id: string, effectiveFrom: string, offset?: number): Promise<PublicCatalogPreview>
  activatePublicCatalog(id: string, approval: PublicCatalogApproval): Promise<PublicCatalogActivation>
  recoverPublicCatalog(revision: string): Promise<PublicCatalogDraft>
  setPublicCatalogOnline(onlineEnabled: boolean): Promise<PublicCatalogUpdates>
  checkPublicCatalogUpdates(): Promise<PublicCatalogUpdates>
  listPrices(cloud: string): Promise<PriceListView>
  addPrice(payload: PriceCreate): Promise<PriceView>
  getPriceHistory(lineId: string): Promise<PriceHistoryView>
  getUnpricedDeployments(): Promise<UnpricedReport>
  listEndpointPricing(): Promise<EndpointPricingView[]>
  updateEndpointPricing(endpointId: string, payload: EndpointPricingUpdate): Promise<EndpointPricingView>
  listBillingTemplates(): Promise<BillingSourceTemplateView[]>
  importBillingData(payload: BillingImportPayload): Promise<BillingRunDetailView>
  listBillingRuns(connectionId?: string): Promise<BillingRunSummaryView[]>
  getBillingRun(runId: string): Promise<BillingRunDetailView>
  updateBillingMappings(runId: string, payload: BillingMappingsUpdateRequest): Promise<BillingRunDetailView>
  publishBillingRun(runId: string, payload: BillingPublishRequest): Promise<BillingPublicationView>
  pollBillingRun(runId: string): Promise<BillingRunDetailView>
  listBillingPublications(): Promise<BillingPublicationView[]>
  listBillingConnections(): Promise<BillingConnectionView[]>
  getBillingConnection(connectionId: string): Promise<BillingConnectionView>
  createBillingConnection(payload: BillingConnectionCreate): Promise<BillingConnectionView>
  updateBillingConnection(connectionId: string, payload: BillingConnectionUpdate): Promise<BillingConnectionView>
  deleteBillingConnection(connectionId: string, version?: string | null): Promise<void>
  checkBillingConnection(connectionId: string): Promise<BillingConnectionCheckResult>
  startBillingConnectionRun(connectionId: string, payload?: BillingRunTriggerRequest): Promise<BillingRunDetailView>
  listAnthropicBillingConnections(): Promise<AnthropicBillingConnectionView[]>
  getAnthropicBillingConnection(connectionId: string): Promise<AnthropicBillingConnectionView>
  createAnthropicBillingConnection(payload: AnthropicBillingConnectionCreate): Promise<AnthropicBillingConnectionView>
  updateAnthropicBillingConnection(connectionId: string, payload: AnthropicBillingConnectionUpdate): Promise<AnthropicBillingConnectionView>
  deleteAnthropicBillingConnection(connectionId: string, version?: string | null): Promise<void>
  checkAnthropicBillingConnection(connectionId: string): Promise<BillingConnectionCheckResult>
  startAnthropicBillingRun(connectionId: string, payload?: BillingRunTriggerRequest): Promise<BillingRunDetailView>
  getEnvironmentCatalog(): Promise<EnvironmentCatalogView>
  createEnvironment(payload: EnvironmentCreate): Promise<EnvironmentCatalogView>
  updateEnvironment(key: string, payload: EnvironmentUpdate): Promise<EnvironmentCatalogView>
  deleteEnvironment(key: string): Promise<EnvironmentCatalogView>
  updateEnvironmentSettings(payload: EnvironmentSettingsUpdate): Promise<EnvironmentCatalogView>
  listEnvironmentSuggestions(): Promise<EnvironmentSuggestionList>
  assignEnvironments(payload: EnvironmentAssignmentRequest): Promise<EnvironmentAssignmentResult>
  listEnvironmentFindings(gatewayId?: string): Promise<EnvironmentFindingList>
  listCostCenters(): Promise<CostCenter[]>
  createCostCenter(payload: CostCenterCreate): Promise<CostCenter>
  getCostCenter(costCenterId: string): Promise<CostCenter>
  assignCostCenterPocs(costCenterId: string, payload: PocAssignmentsUpdate): Promise<CostCenter>
  updateCostCenter(
    costCenterId: string,
    payload: CostCenterUpdate,
  ): Promise<CostCenter>
  deleteCostCenter(costCenterId: string): Promise<void>
  addCostCenterMember(costCenterId: string, principalId: string): Promise<CostCenter>
  removeCostCenterMember(costCenterId: string, principalId: string): Promise<CostCenter>
  getCostCenterGroupCapabilities(): Promise<CostCenterGroupCapabilities>
  listCostCenterDirectoryMembers(costCenterId: string, options?: { pageSize?: number; cursor?: string }): Promise<CostCenterDirectoryMembers>
  addCostCenterDirectoryMember(costCenterId: string, objectId: string, memberKind: PrincipalKind, idempotencyKey: string): Promise<CostCenterDirectoryOperationView>
  removeCostCenterDirectoryMember(costCenterId: string, objectId: string, idempotencyKey: string): Promise<CostCenterDirectoryOperationView>
  listCostCenterDirectoryOperations(costCenterId: string): Promise<CostCenterDirectoryOperationView[]>
  getCostCenterDirectoryOperation(costCenterId: string, operationId: string): Promise<CostCenterDirectoryOperationView>
  retryCostCenterDirectoryOperation(costCenterId: string, operationId: string): Promise<CostCenterDirectoryOperationView>
  recoverCostCenterDirectoryOperation(costCenterId: string, operationId: string): Promise<CostCenterDirectoryOperationView>
  updateCostCenterLimits(costCenterId: string, limits: CostCenterLimit[], expectedVersion?: string | null): Promise<CostCenter>
  recheckCostCenter(costCenterId: string): Promise<CostCenter>
  getCostCenterSettings(): Promise<CostCenterSettings>
  /** The organization's colors as every signed-in person's app reads them. */
  getOrganizationAppearance(): Promise<AppearanceSettings>
  getAppearance(): Promise<AppearanceSettings>
  updateAppearance(payload: AppearanceSettings): Promise<AppearanceSettings>
  updateCostCenterSettings(payload: CostCenterSettingsUpdate): Promise<CostCenterSettings>
  listCostCenterChangeRequests(): Promise<AdminCostCenterChangeRequest[]>
  getCostCenterChangeRequest(id: string): Promise<AdminCostCenterChangeDetail>
  approveCostCenterChangeRequest(id: string, payload: { revision: string; note?: string; amount?: number }): Promise<AdminCostCenterChangeDetail>
  denyCostCenterChangeRequest(id: string, payload: { revision: string; note: string }): Promise<AdminCostCenterChangeDetail>
  applyCostCenterChangeRequest(id: string, payload: { revision: string }): Promise<AdminCostCenterChangeDetail>
  closeCostCenterChangeRequest(id: string, payload: { revision: string }): Promise<AdminCostCenterChangeDetail>
  getAttributionPolicy(): Promise<AttributionPolicy>
  updateAttributionPolicy(payload: AttributionPolicyUpdate): Promise<AttributionPolicy>
  checkAttribution(payload: { principalId: string; resource: EntitlementResource }): Promise<AttributionCheckResult>
  getModelClasses(): Promise<ModelClassSettings>
  /** Replaces every class and every model's class. */
  updateModelClasses(payload: ModelClassSettingsUpdate): Promise<ModelClassSettings>
  getTags(): Promise<TagSettings>
  updateTags(payload: TagSettingsUpdate): Promise<TagSettings>
  /** What a claim's text would be recorded as. Nothing is stored. */
  previewTag(payload: { definition: TagDefinition; text: string }): Promise<TagPreview>
  listCostCenterMembershipRequests(state?: string): Promise<AdminCostCenterMembershipRequest[]>
  getCostCenterMembershipRequest(id: string): Promise<AdminCostCenterMembershipRequest>
  approveCostCenterMembershipRequest(id: string, payload: { note?: string; acknowledgeMembershipChanges: true }): Promise<AdminCostCenterMembershipRequest>
  denyCostCenterMembershipRequest(id: string, payload: { note?: string }): Promise<AdminCostCenterMembershipRequest>
  resumeCostCenterMembershipRequest(id: string, payload: { acknowledgeMembershipChanges: true }): Promise<AdminCostCenterMembershipRequest>
  /** Every budget, worst first, and whether email can reach anyone. */
  getBudgets(): Promise<BudgetOverview>
  checkBudgets(): Promise<BudgetOverview>
  /** A cost center's budget, or null when it has none. */
  getCostCenterBudget(costCenterId: string): Promise<BudgetView | null>
  setCostCenterBudget(costCenterId: string, payload: BudgetUpdate): Promise<BudgetView>
  deleteCostCenterBudget(costCenterId: string): Promise<void>
  /** A cost center's roles and each person's own budget. No roles is an empty list. */
  getRoleBudgets(costCenterId: string): Promise<RoleBudgetsView>
  setRoleBudgets(costCenterId: string, payload: RoleBudgetsUpdate): Promise<RoleBudgetsView>
  deleteRoleBudgets(costCenterId: string): Promise<void>
  getOrganizationBudget(): Promise<BudgetView | null>
  setOrganizationBudget(payload: BudgetUpdate): Promise<BudgetView>
  deleteOrganizationBudget(): Promise<void>
  getEmailSettings(): Promise<EmailSettings>
  checkEmailAccess(): Promise<CapabilityCheck[]>
  saveEmailSettings(payload: EmailSettingsUpdate): Promise<EmailSettings>
  sendTestEmail(to: string): Promise<EmailTestResult>
  listPrincipals(): Promise<Principal[]>
  createPrincipal(payload: {
    objectId: string
    kind: PrincipalKind
    label?: string
    identityParentId?: string
    defaultCostCenterId?: string | null
  }): Promise<Principal>
  updatePrincipal(
    principalId: string,
    payload: { kind?: PrincipalKind; label?: string | null; defaultCostCenterId?: string | null },
  ): Promise<Principal>
  deletePrincipal(principalId: string): Promise<void>
  listGroups(): Promise<Group[]>
  createGroup(payload: { name: string; description?: string }): Promise<Group>
  updateGroup(
    groupId: string,
    payload: { description?: string | null },
  ): Promise<Group>
  deleteGroup(groupId: string): Promise<void>
  listMemberships(groupId: string): Promise<GroupMembership[]>
  addMembership(groupId: string, principalId: string): Promise<GroupMembership>
  removeMembership(groupId: string, principalId: string): Promise<void>
  getDirectoryStatus(includePermissions?: boolean): Promise<DirectoryStatus>
  checkDirectoryGroup(groupObjectId: string): Promise<DirectoryVerificationStatus>
  searchDirectory(kind: DirectorySearchKind, query: string, limit?: number): Promise<DirectoryObject[]>
  getDirectoryObject(objectId: string): Promise<DirectoryObject>
  getDirectoryPhoto(objectId: string): Promise<Blob | null>
  listPrincipalMembers(principalId: string, limit?: number): Promise<DirectoryMemberPage>
  listGateways(): Promise<Gateway[]>
  registerGateway(payload: {
    azureCloud?: AzureCloud
    azureConnectionId?: string | null
    azureResourceId: string
    name?: string
    environmentLabel?: string
    environment?: string | null
  }): Promise<Gateway>
  getGateway(gatewayId: string): Promise<Gateway>
  listSelfHostedGateways(gatewayId: string): Promise<SelfHostedGateway[]>
  listSelfHostedGatewayCandidates(gatewayId: string): Promise<SelfHostedGatewayCandidate[]>
  registerSelfHostedGateway(gatewayId: string, value: SelfHostedGatewayCreate): Promise<SelfHostedGateway>
  removeSelfHostedGateway(gatewayId: string, runtimeId: string): Promise<void>
  getSelfHostedEvidence(gatewayId: string, runtimeId: string): Promise<SelfHostedEvidenceSummary>
  recordSelfHostedEvidence(gatewayId: string, runtimeId: string, value: SelfHostedEvidenceCreate): Promise<SelfHostedEvidence>
  /** How far a self-hosted gateway is from being forgotten. Changes nothing. */
  getSelfHostedRetirement(gatewayId: string, runtimeId: string): Promise<SelfHostedRetirement>
  /** Reports that a self-hosted gateway no longer exists. Changes nothing in API Management. */
  reportSelfHostedGone(gatewayId: string, runtimeId: string, value: SelfHostedGoneCreate): Promise<SelfHostedGateway>
  withdrawSelfHostedGone(gatewayId: string, runtimeId: string): Promise<void>
  getRuntimeUsage(gatewayId: string, runtimeId: string): Promise<RuntimeUsage>
  getRuntimeUsageResources(gatewayId: string, runtimeId: string): Promise<RuntimeUsageResources>
  checkRuntimeUsage(gatewayId: string, runtimeId: string, resourceId: string): Promise<RuntimeUsageChecks>
  countRuntimeUsage(gatewayId: string, runtimeId: string, resourceId: string): Promise<RuntimeUsage>
  stopRuntimeUsage(gatewayId: string, runtimeId: string): Promise<RuntimeUsage>
  getGatewayTelemetry(gatewayId: string): Promise<GatewayTelemetry>
  enableGatewayTelemetry(gatewayId: string): Promise<GatewayTelemetry>
  refreshGatewayTelemetry(gatewayId: string): Promise<AnalyticsGatewayHealth>
  backfillGatewayTelemetry(gatewayId: string, days?: number | null): Promise<AnalyticsGatewayHealth>
  updateGateway(
    gatewayId: string,
    payload: {
      name?: string
      environmentLabel?: string | null
      managementMode?: ManagementMode
    },
  ): Promise<Gateway>
  deleteGateway(gatewayId: string): Promise<void>
  preflightGateway(gatewayId: string): Promise<Gateway>
  getGatewayPolicyCapabilities(gatewayId: string, resource?: EntitlementResource | null): Promise<GatewayPolicyCapabilities>
  syncGateway(gatewayId: string): Promise<GatewaySyncRun>
  getSyncRun(gatewayId: string, runId: string): Promise<GatewaySyncRun>
  listSyncRuns(gatewayId: string): Promise<GatewaySyncRun[]>
  listSuggestedGateways(context?: { azureCloud?: AzureCloud; azureConnectionId?: string | null }): Promise<GatewaySuggestion[]>
  listPublishableModels(gatewayId: string): Promise<PublishableModel[]>
  listPublications(gatewayId?: string): Promise<Publication[]>
  createPublication(payload: {
    gatewayId: string
    modelEndpointId: string
    deploymentName: string
    displayName?: string
    apiName?: string
    apiPath?: string
    productName?: string
    subscriptionRequired: boolean
    /** Null exactly when the deployment's `tokenLimitsSupported` is false. */
    enforcement: TokenEnforcement | null
    governedAccess?: ModelAccessSettings | null
    runtimeTarget?: GatewayRuntimeChoice
  }): Promise<Publication>
  getPublication(publicationId: string): Promise<Publication>
  getPublicationLock(publicationId: string): Promise<PublicationLockInfo>
  updatePublication(
    publicationId: string,
    payload: {
      displayName?: string
      subscriptionRequired?: boolean
      enforcement?: TokenEnforcement
      governedAccess?: ModelAccessSettings | null
    },
  ): Promise<Publication>
  linkPublicationModelApi(publicationId: string): Promise<ModelApi>
  deletePublication(publicationId: string): Promise<void>
  createPublishPlan(publicationId: string): Promise<PublishPlan>
  applyPublishPlan(publicationId: string, planId: string): Promise<PublishRun>
  /** Plans an unpublish for review: what it deletes and whose access it ends. Deletes nothing. */
  planUnpublishPublication(publicationId: string): Promise<PublishPlan>
  /** Runs the reviewed unpublish plan, which the service refuses once it no longer matches. */
  unpublishPublication(publicationId: string, planId: string): Promise<PublishRun>
  listPublishRuns(publicationId: string): Promise<PublishRun[]>
  getPublishRun(publicationId: string, runId: string): Promise<PublishRun>
  diagnosePublicationRecovery(publicationId: string, runId: string): Promise<PublishRun>
  getMcpPublishingCapability(gatewayId: string): Promise<McpPublishingCapability>
  listMcpPublications(gatewayId?: string): Promise<McpPublication[]>
  createMcpPublication(payload: McpPublicationCreate): Promise<McpPublication>
  getMcpPublication(publicationId: string): Promise<McpPublication>
  updateMcpPublication(publicationId: string, payload: McpPublicationUpdate): Promise<McpPublication>
  setMcpModelCaller(publicationId: string, principalId: string): Promise<McpPublication>
  clearMcpModelCaller(publicationId: string): Promise<McpPublication>
  deleteMcpPublication(publicationId: string): Promise<void>
  planMcpPublication(publicationId: string): Promise<PublishPlan>
  applyMcpPublication(publicationId: string, planId: string): Promise<PublishRun>
  planUnpublishMcpPublication(publicationId: string): Promise<PublishPlan>
  unpublishMcpPublication(publicationId: string, planId: string): Promise<PublishRun>
  listMcpPublishRuns(publicationId: string): Promise<PublishRun[]>
  getMcpPublishRun(publicationId: string, runId: string): Promise<PublishRun>
  recoverMcpPublication(publicationId: string, payload: { runId: string; confirmQuiesced: boolean }): Promise<PublishRun>
  getMcpPublicationLock(publicationId: string): Promise<PublicationLockInfo>
  getMcpPublishPlan(planId: string): Promise<PublishPlan>
  /** The deployments a pool on the gateway could use, grouped by model, and the pool types it runs. */
  getPoolCandidates(gatewayId: string): Promise<PoolCandidates>
  listModelPools(gatewayId?: string): Promise<ModelPool[]>
  listModelPoolSummaries(gatewayId?: string): Promise<ModelPoolSummary[]>
  /** Pools worth creating: per managed gateway, one vendor's models deployed on two or more endpoints. */
  listModelPoolSuggestions(): Promise<PoolSuggestion[]>
  listEndpointPools(endpointId: string): Promise<EndpointPoolUse[]>
  createModelPool(payload: ModelPoolCreate): Promise<ModelPool>
  getModelPool(poolId: string): Promise<ModelPool>
  getModelPoolDetail(poolId: string): Promise<ModelPoolDetail>
  updateModelPool(poolId: string, payload: ModelPoolUpdate): Promise<ModelPool>
  updatePoolModelCatalog(poolId: string, modelId: string, payload: { summary?: string | null }): Promise<ModelPool>
  deleteModelPool(poolId: string): Promise<void>
  planModelPool(poolId: string): Promise<PublishPlan>
  applyModelPool(poolId: string, planId: string): Promise<PublishRun>
  planUnpublishModelPool(poolId: string): Promise<PublishPlan>
  unpublishModelPool(poolId: string, planId: string): Promise<PublishRun>
  listModelPoolRuns(poolId: string): Promise<PublishRun[]>
  /** How the gateway's calls to a pool ended over the last `hours` hours, from its attempt traces. */
  getModelPoolHealth(poolId: string, hours?: number): Promise<PoolHealth>
  getModelPoolRun(poolId: string, runId: string): Promise<PublishRun>
  recoverModelPool(poolId: string, payload: { runId: string; confirmQuiesced: boolean }): Promise<PublishRun>
  getModelPoolLock(poolId: string): Promise<PublicationLockInfo>
  getModelPoolPlan(planId: string): Promise<PublishPlan>
  listGatewayApis(gatewayId: string): Promise<ObservedApi[]>
  listGatewayOperations(gatewayId: string, apiName?: string): Promise<ObservedOperation[]>
  listGatewayProducts(gatewayId: string): Promise<ObservedProduct[]>
  listGatewaySubscriptions(gatewayId: string): Promise<ObservedSubscription[]>
  listGatewayUsers(gatewayId: string): Promise<ObservedApimUser[]>
  listGatewayGroups(gatewayId: string): Promise<ObservedApimGroup[]>
  listGatewayBackends(gatewayId: string): Promise<ObservedBackend[]>
  listGatewayNamedValues(gatewayId: string): Promise<ObservedNamedValue[]>
  getGatewayPolicies(gatewayId: string): Promise<GatewayPolicyView>
  listGatewayMcpServers(gatewayId: string): Promise<ObservedMcpServer[]>
  listImportableApis(gatewayId: string): Promise<ModelApiCandidateList>
  listImportableMcpServers(gatewayId: string): Promise<McpServerCandidateList>
  importModelApis(gatewayId: string, apiNames: string[]): Promise<ModelApi[]>
  importMcpServers(gatewayId: string, apiNames: string[]): Promise<McpServer[]>
  listModelApis(gatewayId?: string): Promise<ModelApi[]>
  listMcpServers(gatewayId?: string): Promise<McpServer[]>
  deleteModelApi(modelApiId: string): Promise<void>
  deleteMcpServer(mcpServerId: string): Promise<void>
  updateModelApiCatalog(
    modelApiId: string,
    payload: { visibility?: CatalogVisibility; summary?: string | null },
  ): Promise<ModelApi>
  updateMcpServerCatalog(
    mcpServerId: string,
    payload: { visibility?: CatalogVisibility; summary?: string | null },
  ): Promise<McpServer>
  listGovernedApis(gatewayId?: string): Promise<GovernedApi[]>
  getGovernedApi(governedApiId: string): Promise<GovernedApiDetail>
  listGovernedApiCandidates(gatewayId: string): Promise<GovernedApiCandidateList>
  importGovernedApis(gatewayId: string, apiNames: string[]): Promise<GovernedApi[]>
  updateGovernedApi(governedApiId: string, payload: GovernedApiUpdate): Promise<GovernedApi>
  deleteGovernedApi(governedApiId: string): Promise<void>
  listEntitlements(filters?: { subject?: string; resource?: string; costCenter?: string }): Promise<Entitlement[]>
  createEntitlement(payload: {
    subject: EntitlementSubject
    resource: EntitlementResource
    costCenterId?: string
    enabled?: boolean
    enforcement?: EntitlementEnforcement | null
    binding?: EntitlementBinding | null
    notes?: string | null
  }): Promise<Entitlement>
  updateEntitlement(
    entitlementId: string,
    payload: {
      enabled?: boolean
      enforcement?: EntitlementEnforcement | null
      binding?: EntitlementBinding | null
      notes?: string | null
    },
  ): Promise<Entitlement>
  deleteEntitlement(entitlementId: string): Promise<void>
  getEntitlementConnection(entitlementId: string): Promise<ModelConnection>
  getMcpConnection(entitlementId: string): Promise<McpConnection>
  createEntitlementKey(entitlementId: string): Promise<GrantKey>
  rotateEntitlementKey(entitlementId: string, slot: KeySlot): Promise<GrantKey>
  deleteEntitlementKey(entitlementId: string): Promise<GrantKey>
  revealEntitlementKey(entitlementId: string, slot: KeySlot, signal?: AbortSignal): Promise<KeyRevealResult>
  listMyEntitlements(): Promise<Entitlement[]>
  getMyEntitlementConnection(entitlementId: string): Promise<ModelConnection>
  revealMyEntitlementKey(entitlementId: string, slot: KeySlot, signal?: AbortSignal): Promise<KeyRevealResult>
  resolveEntitlements(principalId: string): Promise<ResolvedEntitlement[]>
  getGrantOverlaps(filters?: { resource?: string }): Promise<GrantOverlapReport>
  listAccessRequests(state?: string): Promise<AccessRequest[]>
  getAccessRequest(id: string): Promise<AccessRequest>
  getRequestForm(): Promise<RequestFormConfiguration>
  getRequestFormRevision(revision: number): Promise<RequestFormConfiguration>
  publishRequestForm(body: RequestFormPublishInput): Promise<RequestFormConfiguration>
  previewRequestForm(definition: RequestFormDefinition, resource: EntitlementResource): Promise<RequestFormResolution>
  getRequestCounts(): Promise<RequestCounts>
  listCostCenterRequests(state?: string): Promise<AdminCostCenterRequest[]>
  getCostCenterRequest(requestId: string): Promise<AdminCostCenterRequest>
  approveCostCenterRequest(requestId: string, approval: CostCenterRequestApproval): Promise<AdminCostCenterRequest>
  denyCostCenterRequest(requestId: string, note?: string | null): Promise<AdminCostCenterRequest>
  approveAccessRequest(requestId: string, approval: AccessRequestApproval): Promise<AccessRequest>
  denyAccessRequest(requestId: string, note?: string): Promise<AccessRequest>
  previewPolicy(payload: {
    enforcement: TokenEnforcement
    backendResource?: string
  }): Promise<PolicyPreview>
  listModelEndpoints(): Promise<ModelEndpoint[]>
  registerModelEndpoint(payload: {
    azureCloud?: AzureCloud
    azureConnectionId?: string | null
    azureResourceId?: string
    endpoint?: string
    /** Explicitly selects a provider contract; a URL alone is not publication support. */
    provider?: ModelProvider
    vertex?: import('./types').VertexConfiguration
    compatibleChat?: boolean
    anthropic?: import('./types').AnthropicSettings
    openAi?: import('./types').OpenAiSettings
    /** A server on the customer's network, and the approval of its exact address. */
    selfHosted?: import('./types').SelfHostedModelCreate
    name?: string
    environmentLabel?: string
    credentialSecretUri?: string
    /** The resource's API key, which MOSAIC stores in its own Key Vault and never returns. */
    apiKey?: string
    environment?: string | null
    deployments?: DeclaredDeploymentInput[]
  }): Promise<ModelEndpoint>
  getModelEndpoint(endpointId: string): Promise<ModelEndpoint>
  updateModelEndpoint(
    endpointId: string,
    payload: {
      name?: string
      environmentLabel?: string | null
      credentialSecretUri?: string
      /** A new key for an endpoint whose key MOSAIC keeps. Never returned. */
      apiKey?: string
      managementMode?: ManagementMode
      anthropic?: import('./types').AnthropicSettingsUpdate
      openAi?: import('./types').OpenAiSettingsUpdate
      selfHosted?: import('./types').SelfHostedProtectionUpdate
      /** Whether MOSAIC may read the provider's model list. Sent on its own. */
      readModelList?: boolean
      /** The AWS role the administrator was shown. Sent only to turn on a Bedrock endpoint's list. */
      modelListRole?: string
    },
  ): Promise<ModelEndpoint>
  deleteModelEndpoint(endpointId: string): Promise<void>
  preflightModelEndpoint(endpointId: string): Promise<ModelEndpoint>
  /** How every Bedrock API key is doing. Times and outcomes, never a key. */
  listBedrockKeys(): Promise<BedrockKey[]>
  /** Look for a newer key in Key Vault, and ask each gateway that hasn't read it to. */
  /** Reads the key and its gateways. Asks nothing of a gateway. */
  lookAtBedrockKey(endpointId: string): Promise<BedrockKey>
  refreshBedrockKey(endpointId: string): Promise<BedrockKey>
  /** Send the key to AWS once, to ask whether AWS accepts it. */
  checkBedrockKey(endpointId: string): Promise<BedrockKey>
  renewBedrockKey(endpointId: string): Promise<RenewedBedrockKey>
  getBedrockKeyRoleSetup(endpointId: string, roleArn?: string): Promise<AwsRoleSetup>
  turnOnBedrockKeyRenewal(endpointId: string, roleArn: string): Promise<BedrockKey>
  turnOffBedrockKeyRenewal(endpointId: string): Promise<BedrockKey>
  syncModelEndpoint(endpointId: string): Promise<ModelEndpointSyncRun>
  listModelEndpointSyncRuns(endpointId: string): Promise<ModelEndpointSyncRun[]>
  getModelEndpointSyncRun(endpointId: string, runId: string): Promise<ModelEndpointSyncRun>
  listModelDeployments(endpointId: string): Promise<ObservedModelDeployment[]>
  getModelDeploymentAccess(endpointId: string): Promise<DeploymentAccess>
  getDeployableModels(endpointId: string): Promise<DeploymentCatalogue>
  discoverModelChanges(endpointId: string, requestId: string): Promise<ModelDiscoveryRun>
  listModelProposals(endpointId: string): Promise<ModelProposalList>
  getModelProposal(endpointId: string, proposalId: string): Promise<ModelProposalDetail>
  saveModelProposalContext(endpointId: string, proposalId: string, context: ModelProposalContextUpdate): Promise<ModelProposalDetail>
  planModelDeployment(endpointId: string, payload: ModelDeploymentCreate): Promise<ModelDeploymentPlan>
  applyModelDeployment(endpointId: string, planId: string): Promise<ModelDeploymentRun>
  listModelDeploymentRuns(endpointId: string): Promise<ModelDeploymentRun[]>
  getModelDeploymentRun(endpointId: string, runId: string): Promise<ModelDeploymentRun>
  reconcileModelDeployment(endpointId: string, runId: string, payload: DeploymentRecoveryRequest): Promise<ModelDeploymentRun>
  refreshModelDeployment(endpointId: string, runId: string): Promise<ModelDeploymentRun>
  declareModelDeployment(
    endpointId: string,
    payload: DeclaredDeploymentInput,
  ): Promise<ModelEndpoint>
  removeDeclaredModelDeployment(endpointId: string, deploymentName: string): Promise<ModelEndpoint>
  listAvailableModels(endpointId: string): Promise<ObservedAvailableModel[]>
  /** Read recorded evidence only. Use preflightModelEndpoint for an intentional access check. */
  getModelEndpointRuntimeAccess(endpointId: string): Promise<GatewayRuntimeAccess[]>
  listSuggestedModelEndpoints(context?: { azureCloud?: AzureCloud; azureConnectionId?: string | null }): Promise<ModelEndpointSuggestionView>
  listMcpEndpoints(): Promise<McpEndpoint[]>
  registerMcpEndpoint(payload: {
    azureCloud?: AzureCloud
    azureConnectionId?: string | null
    endpoint: string
    name?: string
    environmentLabel?: string
    authMode?: McpAuthMode
    credentialSecretUri?: string
    resourceAudience?: string
    environment?: string | null
  }): Promise<McpEndpoint>
  getMcpEndpoint(endpointId: string): Promise<McpEndpoint>
  updateMcpEndpoint(
    endpointId: string,
    payload: {
      name?: string
      environmentLabel?: string | null
      credentialSecretUri?: string
      resourceAudience?: string
    },
  ): Promise<McpEndpoint>
  deleteMcpEndpoint(endpointId: string): Promise<void>
  preflightMcpEndpoint(endpointId: string): Promise<McpEndpoint>
  syncMcpEndpoint(endpointId: string): Promise<McpEndpointSyncRun>
  listMcpEndpointSyncRuns(endpointId: string): Promise<McpEndpointSyncRun[]>
  getMcpEndpointSyncRun(endpointId: string, runId: string): Promise<McpEndpointSyncRun>
  listMcpEndpointTools(endpointId: string): Promise<ObservedMcpTool[]>
}

export function useMosaicApi(): MosaicApi {
  const { instance, accounts } = useMsal()

  return useMemo(() => {
    async function requestHeaders(hasBody: boolean): Promise<Headers> {
      const headers = new Headers({ Accept: 'application/json' })
      if (hasBody) {
        headers.set('Content-Type', 'application/json')
      }
      if (runtimeConfig.authMode === 'entra') {
        const account = accounts[0]
        if (!account) {
          throw new ApiError('No signed-in account is available', 401)
        }
        const token = await instance.acquireTokenSilent({
          account,
          scopes: [runtimeConfig.entraApiScope],
        })
        headers.set('Authorization', `Bearer ${token.accessToken}`)
      }
      return headers
    }

    async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
      const headers = await requestHeaders(options.body !== undefined || options.rawBody !== undefined)
      if (options.ifMatch !== undefined) headers.set('If-Match', String(options.ifMatch))
      if (options.idempotencyKey) headers.set('Idempotency-Key', options.idempotencyKey)
      const response = await fetch(`${runtimeConfig.apiBaseUrl}${path}`, {
        method: options.method ?? 'GET',
        body: options.rawBody ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
        headers,
        cache: options.cache,
        signal: options.signal,
      })
      if (!response.ok) {
        let body: ApiErrorBody | undefined
        try {
          body = (await response.json()) as ApiErrorBody
        } catch {
          body = undefined
        }
        throw new ApiError(
          failureMessage(body, response.status),
          response.status,
          body,
        )
      }
      if (response.status === 204) {
        return undefined as T
      }
      return (await response.json()) as T
    }

    async function requestBlob(path: string, options: RequestOptions = {}): Promise<DownloadedFile> {
      const headers = await requestHeaders(options.body !== undefined)
      headers.set('Accept', 'text/csv')
      const response = await fetch(`${runtimeConfig.apiBaseUrl}${path}`, {
        method: options.method ?? 'GET',
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        headers,
        cache: options.cache,
        signal: options.signal,
      })
      if (!response.ok) {
        let body: ApiErrorBody | undefined
        try {
          body = (await response.json()) as ApiErrorBody
        } catch {
          body = undefined
        }
        throw new ApiError(
          failureMessage(body, response.status),
          response.status,
          body,
        )
      }
      return {
        blob: await response.blob(),
        filename: attachmentName(response.headers.get('Content-Disposition')),
      }
    }

    function analyticsQuery(filters?: AnalyticsFilters, extra?: Record<string, string | undefined>) {
      const params = new URLSearchParams()
      const range = filters?.range ?? '30d'
      params.set('range', range)
      if (range === 'custom') {
        if (filters?.start) params.set('start', filters.start)
        if (filters?.end) params.set('end', filters.end)
      }
      if (filters?.gatewayId) params.set('gatewayId', filters.gatewayId)
      if (filters?.azureCloud) params.set('azureCloud', filters.azureCloud)
      if (filters?.environment) params.set('environment', filters.environment)
      if (filters?.resourceId) params.set('resourceId', filters.resourceId)
      if (filters?.subjectKind) params.set('subjectKind', filters.subjectKind)
      if (filters?.costCenterId) params.set('costCenterId', filters.costCenterId)
      if (filters?.tag) params.set('tag', filters.tag)
      if (filters?.splitBy) params.set('splitBy', filters.splitBy)
      for (const [key, value] of Object.entries(extra ?? {})) {
        if (value) params.set(key, value)
      }
      const query = params.toString()
      return query ? `?${query}` : ''
    }

    return {
      ...adminApi(request),
      ...onboardingApi(request),
      ...adoptionApi(request),
      listAzureConnections: () => request<AzureConnection[]>('/api/v1/azure-connections'),
      createAzureConnection: (payload) => request<AzureConnection>('/api/v1/azure-connections', { method: 'POST', body: payload }),
      renameAzureConnection: (id, payload) => request<AzureConnection>(`/api/v1/azure-connections/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload }),
      testAzureConnection: (id) => request<AzureConnection>(`/api/v1/azure-connections/${encodeURIComponent(id)}/test`, { method: 'POST' }),
      replaceAzureConnectionSecret: (id, clientSecret) => request<AzureConnection>(`/api/v1/azure-connections/${encodeURIComponent(id)}/secret`, { method: 'PUT', body: { clientSecret } }),
      deleteAzureConnection: (id) => request<void>(`/api/v1/azure-connections/${encodeURIComponent(id)}`, { method: 'DELETE' }),
      getConsoleAccess: () => request<ConsoleAccess>('/api/v1/console/me'),
      getAnalyticsStatus: () => request<AnalyticsStatus>('/api/v1/analytics/status'),
      refreshAnalytics: () =>
        request<AnalyticsStatus>('/api/v1/analytics/refresh', { method: 'POST' }),
      getAnalyticsOverview: (filters) =>
        request<AnalyticsOverview>(`/api/v1/analytics/overview${analyticsQuery(filters)}`),
      getAnalyticsConsumers: (filters) =>
        request<AnalyticsConsumers>(`/api/v1/analytics/consumers${analyticsQuery(filters)}`),
      getAnalyticsTags: (filters) =>
        request<AnalyticsTags>(`/api/v1/analytics/tags${analyticsQuery(filters)}`),
      getAnalyticsModels: (filters) =>
        request<AnalyticsModels>(`/api/v1/analytics/models${analyticsQuery(filters)}`),
      getAnalyticsReliability: (filters) =>
        request<AnalyticsReliability>(`/api/v1/analytics/reliability${analyticsQuery(filters)}`),
      getAnalyticsLimits: (filters) =>
        request<AnalyticsLimits>(`/api/v1/analytics/limits${analyticsQuery(filters)}`),
      getAnalyticsHygiene: (filters) =>
        request<AnalyticsHygiene>(`/api/v1/analytics/hygiene${analyticsQuery(filters)}`),
      getAnalyticsUnattributed: (filters) =>
        request<AnalyticsUnattributed>(`/api/v1/analytics/unattributed${analyticsQuery(filters)}`),
      getAnalyticsCost: (filters) =>
        request<AnalyticsCost>(`/api/v1/analytics/cost${analyticsQuery(filters)}`),
      exportAnalytics: (view, filters) =>
        requestBlob(`/api/v1/analytics/export${analyticsQuery(filters, { view })}`),
      getPricingOverview: () => request<PricingOverview>('/api/v1/pricing'),
      getPublicCatalog: (offset = 0) =>
        request<PublicCatalogStatus>(`/api/v1/pricing/catalog?offset=${offset}`),
      getPublicCatalogTemplate: () =>
        request<PublicCatalogTemplate>('/api/v1/pricing/catalog/template'),
      importPublicCatalog: (content, baseRevision) =>
        request<PublicCatalogDraft>(
          `/api/v1/pricing/catalog/imports${baseRevision ? `?baseRevision=${encodeURIComponent(baseRevision)}` : ''}`,
          { method: 'POST', rawBody: content },
        ),
      refreshPublicCatalog: (baseRevision, draftId) =>
        request<PublicCatalogDraft>('/api/v1/pricing/catalog/refreshes', {
          method: 'POST', body: { baseRevision, draftId },
        }),
      getPublicCatalogDraft: (id) =>
        request<PublicCatalogDraft>(`/api/v1/pricing/catalog/drafts/${encodeURIComponent(id)}`),
      previewPublicCatalog: (id, effectiveFrom, offset = 0) =>
        request<PublicCatalogPreview>(
          `/api/v1/pricing/catalog/drafts/${encodeURIComponent(id)}/preview?offset=${offset}`,
          { method: 'POST', body: { effectiveFrom } },
        ),
      activatePublicCatalog: (id, approval) =>
        request<PublicCatalogActivation>(
          `/api/v1/pricing/catalog/drafts/${encodeURIComponent(id)}/activate`,
          { method: 'POST', body: approval },
        ),
      recoverPublicCatalog: (revision) =>
        request<PublicCatalogDraft>('/api/v1/pricing/catalog/recoveries', {
          method: 'POST', body: { revision },
        }),
      setPublicCatalogOnline: (onlineEnabled) =>
        request<PublicCatalogUpdates>('/api/v1/pricing/catalog/updates', {
          method: 'PUT', body: { onlineEnabled },
        }),
      checkPublicCatalogUpdates: () =>
        request<PublicCatalogUpdates>('/api/v1/pricing/catalog/updates/checks', { method: 'POST' }),
      listPrices: (cloud) =>
        request<PriceListView>(`/api/v1/pricing/prices?cloud=${encodeURIComponent(cloud)}`),
      addPrice: (payload) =>
        request<PriceView>('/api/v1/pricing/prices', { method: 'POST', body: payload }),
      getPriceHistory: (lineId) =>
        request<PriceHistoryView>(`/api/v1/pricing/prices/${encodeURIComponent(lineId)}/history`),
      getUnpricedDeployments: () => request<UnpricedReport>('/api/v1/pricing/unpriced'),
      listEndpointPricing: () => request<EndpointPricingView[]>('/api/v1/pricing/endpoints'),
      updateEndpointPricing: (endpointId, payload) =>
        request<EndpointPricingView>(`/api/v1/pricing/endpoints/${encodeURIComponent(endpointId)}`, {
          method: 'PATCH',
          body: payload,
        }),
      listBillingTemplates: () =>
        request<BillingSourceTemplateView[]>('/api/v1/pricing/billing/templates'),
      importBillingData: (payload) =>
        request<BillingRunDetailView>('/api/v1/pricing/billing/imports', {
          method: 'POST',
          body: payload,
        }),
      listBillingRuns: (connectionId) =>
        request<BillingRunSummaryView[]>(
          `/api/v1/pricing/billing/runs${connectionId ? `?connectionId=${encodeURIComponent(connectionId)}` : ''}`,
        ),
      getBillingRun: (runId) =>
        request<BillingRunDetailView>(`/api/v1/pricing/billing/runs/${encodeURIComponent(runId)}`),
      updateBillingMappings: (runId, payload) =>
        request<BillingRunDetailView>(
          `/api/v1/pricing/billing/runs/${encodeURIComponent(runId)}/mappings`,
          { method: 'PATCH', body: payload },
        ),
      publishBillingRun: (runId, payload) =>
        request<BillingPublicationView>(
          `/api/v1/pricing/billing/runs/${encodeURIComponent(runId)}/publish`,
          { method: 'POST', body: payload },
        ),
      pollBillingRun: (runId) =>
        request<BillingRunDetailView>(
          `/api/v1/pricing/billing/runs/${encodeURIComponent(runId)}/poll`,
          { method: 'POST' },
        ),
      listBillingPublications: () =>
        request<BillingPublicationView[]>('/api/v1/pricing/billing/publications'),
      listAnthropicBillingConnections: () =>
        request<AnthropicBillingConnectionView[]>(ANTHROPIC_BILLING),
      getAnthropicBillingConnection: (connectionId) =>
        request<AnthropicBillingConnectionView>(`${ANTHROPIC_BILLING}/${encodeURIComponent(connectionId)}`),
      createAnthropicBillingConnection: (payload) =>
        request<AnthropicBillingConnectionView>(ANTHROPIC_BILLING, { method: 'POST', body: payload }),
      updateAnthropicBillingConnection: (connectionId, payload) =>
        request<AnthropicBillingConnectionView>(
          `${ANTHROPIC_BILLING}/${encodeURIComponent(connectionId)}`,
          { method: 'PATCH', body: payload },
        ),
      deleteAnthropicBillingConnection: (connectionId, version) =>
        request<void>(
          `${ANTHROPIC_BILLING}/${encodeURIComponent(connectionId)}${version ? `?version=${encodeURIComponent(version)}` : ''}`,
          { method: 'DELETE' },
        ),
      checkAnthropicBillingConnection: (connectionId) =>
        request<BillingConnectionCheckResult>(
          `${ANTHROPIC_BILLING}/${encodeURIComponent(connectionId)}/check`, { method: 'POST' },
        ),
      startAnthropicBillingRun: (connectionId, payload) =>
        request<BillingRunDetailView>(
          `${ANTHROPIC_BILLING}/${encodeURIComponent(connectionId)}/runs`,
          { method: 'POST', body: payload ?? {} },
        ),
      listBillingConnections: () =>
        request<BillingConnectionView[]>('/api/v1/pricing/billing/connections'),
      getBillingConnection: (connectionId) =>
        request<BillingConnectionView>(
          `/api/v1/pricing/billing/connections/${encodeURIComponent(connectionId)}`,
        ),
      createBillingConnection: (payload) =>
        request<BillingConnectionView>('/api/v1/pricing/billing/connections', {
          method: 'POST',
          body: payload,
        }),
      updateBillingConnection: (connectionId, payload) =>
        request<BillingConnectionView>(
          `/api/v1/pricing/billing/connections/${encodeURIComponent(connectionId)}`,
          { method: 'PATCH', body: payload },
        ),
      deleteBillingConnection: (connectionId, version) =>
        request<void>(
          `/api/v1/pricing/billing/connections/${encodeURIComponent(connectionId)}${version ? `?version=${encodeURIComponent(version)}` : ''}`,
          { method: 'DELETE' },
        ),
      checkBillingConnection: (connectionId) =>
        request<BillingConnectionCheckResult>(
          `/api/v1/pricing/billing/connections/${encodeURIComponent(connectionId)}/check`,
          { method: 'POST' },
        ),
      startBillingConnectionRun: (connectionId, payload) =>
        request<BillingRunDetailView>(
          `/api/v1/pricing/billing/connections/${encodeURIComponent(connectionId)}/runs`,
          { method: 'POST', body: payload ?? {} },
        ),
      getEnvironmentCatalog: () => request<EnvironmentCatalogView>('/api/v1/environment-catalog'),
      createEnvironment: (payload) =>
        request<EnvironmentCatalogView>('/api/v1/environment-catalog/environments', {
          method: 'POST',
          body: payload,
        }),
      updateEnvironment: (key, payload) =>
        request<EnvironmentCatalogView>(
          `/api/v1/environment-catalog/environments/${encodeURIComponent(key)}`,
          { method: 'PATCH', body: payload },
        ),
      deleteEnvironment: (key) =>
        request<EnvironmentCatalogView>(
          `/api/v1/environment-catalog/environments/${encodeURIComponent(key)}`,
          { method: 'DELETE' },
        ),
      updateEnvironmentSettings: (payload) =>
        request<EnvironmentCatalogView>('/api/v1/environment-catalog/settings', {
          method: 'PATCH',
          body: payload,
        }),
      listEnvironmentSuggestions: () =>
        request<EnvironmentSuggestionList>('/api/v1/environment-suggestions'),
      assignEnvironments: (payload) =>
        request<EnvironmentAssignmentResult>('/api/v1/environment-assignments', {
          method: 'POST',
          body: payload,
        }),
      listEnvironmentFindings: (gatewayId) =>
        request<EnvironmentFindingList>(
          `/api/v1/environment-findings${gatewayId ? `?gatewayId=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      listCostCenters: () => request<CostCenter[]>('/api/v1/cost-centers'),
      createCostCenter: (payload) =>
        request<CostCenter>('/api/v1/cost-centers', { method: 'POST', body: payload }),
      getCostCenter: (id) => request<CostCenter>(`/api/v1/cost-centers/${encodeURIComponent(id)}`),
      assignCostCenterPocs: (id, payload) => request<CostCenter>(`/api/v1/cost-centers/${encodeURIComponent(id)}/pocs`, {
        method: 'PUT', body: payload,
      }),
      updateCostCenter: (id, payload) =>
        request<CostCenter>(`/api/v1/cost-centers/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          body: payload,
        }),
      deleteCostCenter: (id) =>
        request<void>(`/api/v1/cost-centers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
      addCostCenterMember: (id, principalId) =>
        request<CostCenter>(
          `/api/v1/cost-centers/${encodeURIComponent(id)}/members/${encodeURIComponent(principalId)}`,
          { method: 'PUT' },
        ),
      removeCostCenterMember: (id, principalId) =>
        request<CostCenter>(
          `/api/v1/cost-centers/${encodeURIComponent(id)}/members/${encodeURIComponent(principalId)}`,
          { method: 'DELETE' },
        ),
      getCostCenterGroupCapabilities: () =>
        request<CostCenterGroupCapabilities>('/api/v1/cost-centers/group-capabilities', { cache: 'no-store' }),
      listCostCenterDirectoryMembers: (id, options) => {
        const params = new URLSearchParams({ pageSize: String(options?.pageSize ?? 100) })
        if (options?.cursor) params.set('cursor', options.cursor)
        return request<CostCenterDirectoryMembers>(
          `/api/v1/cost-centers/${encodeURIComponent(id)}/directory-members?${params}`, { cache: 'no-store' },
        )
      },
      addCostCenterDirectoryMember: (id, objectId, memberKind, idempotencyKey) =>
        request<CostCenterDirectoryOperationView>(
          `/api/v1/cost-centers/${encodeURIComponent(id)}/directory-members/${encodeURIComponent(objectId)}`,
          { method: 'PUT', body: { memberKind }, idempotencyKey },
        ),
      removeCostCenterDirectoryMember: (id, objectId, idempotencyKey) =>
        request<CostCenterDirectoryOperationView>(
          `/api/v1/cost-centers/${encodeURIComponent(id)}/directory-members/${encodeURIComponent(objectId)}`,
          { method: 'DELETE', idempotencyKey },
        ),
      listCostCenterDirectoryOperations: (id) =>
        request<CostCenterDirectoryOperationView[]>(`/api/v1/cost-centers/${encodeURIComponent(id)}/directory-operations`, { cache: 'no-store' }),
      getCostCenterDirectoryOperation: (id, operationId) =>
        request<CostCenterDirectoryOperationView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/directory-operations/${encodeURIComponent(operationId)}`, { cache: 'no-store' }),
      retryCostCenterDirectoryOperation: (id, operationId) =>
        request<CostCenterDirectoryOperationView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/directory-operations/${encodeURIComponent(operationId)}/retry`, { method: 'POST' }),
      recoverCostCenterDirectoryOperation: (id, operationId) =>
        request<CostCenterDirectoryOperationView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/directory-operations/${encodeURIComponent(operationId)}/recover`, { method: 'POST' }),
      updateCostCenterLimits: (id, limits, expectedVersion) =>
        request<CostCenter>(`/api/v1/cost-centers/${encodeURIComponent(id)}/limits`, {
          method: 'PUT',
          body: { limits, ...(expectedVersion ? { expectedVersion } : {}) },
        }),
      recheckCostCenter: (id) =>
        request<CostCenter>(`/api/v1/cost-centers/${encodeURIComponent(id)}/recheck`, {
          method: 'POST',
        }),
      getCostCenterSettings: () => request<CostCenterSettings>('/api/v1/cost-center-settings'),
      getOrganizationAppearance: () => request<AppearanceSettings>('/api/v1/portal/appearance'),
      getAppearance: () => request<AppearanceSettings>('/api/v1/appearance', { cache: 'no-store' }),
      updateAppearance: (payload) => request<AppearanceSettings>('/api/v1/appearance', { method: 'PUT', body: payload }),
      listCostCenterChangeRequests: () =>
        request<AdminCostCenterChangeRequest[]>('/api/v1/cost-center-change-requests', { cache: 'no-store' }),
      getCostCenterChangeRequest: (id) =>
        request<AdminCostCenterChangeDetail>(`/api/v1/cost-center-change-requests/${encodeURIComponent(id)}`, { cache: 'no-store' }),
      approveCostCenterChangeRequest: (id, payload) =>
        request<AdminCostCenterChangeDetail>(`/api/v1/cost-center-change-requests/${encodeURIComponent(id)}/approve`, { method: 'POST', body: payload }),
      denyCostCenterChangeRequest: (id, payload) =>
        request<AdminCostCenterChangeDetail>(`/api/v1/cost-center-change-requests/${encodeURIComponent(id)}/deny`, { method: 'POST', body: payload }),
      applyCostCenterChangeRequest: (id, payload) =>
        request<AdminCostCenterChangeDetail>(`/api/v1/cost-center-change-requests/${encodeURIComponent(id)}/apply`, { method: 'POST', body: payload }),
      closeCostCenterChangeRequest: (id, payload) =>
        request<AdminCostCenterChangeDetail>(`/api/v1/cost-center-change-requests/${encodeURIComponent(id)}/close`, { method: 'POST', body: payload }),
      listCostCenterMembershipRequests: (state) =>
        request<AdminCostCenterMembershipRequest[]>(`/api/v1/cost-center-membership-requests${state ? `?state=${encodeURIComponent(state)}` : ''}`, { cache: 'no-store' }),
      getCostCenterMembershipRequest: (id) =>
        request<AdminCostCenterMembershipRequest>(`/api/v1/cost-center-membership-requests/${encodeURIComponent(id)}`, { cache: 'no-store' }),
      approveCostCenterMembershipRequest: (id, payload) =>
        request<AdminCostCenterMembershipRequest>(`/api/v1/cost-center-membership-requests/${encodeURIComponent(id)}/approve`, { method: 'POST', body: payload }),
      denyCostCenterMembershipRequest: (id, payload) =>
        request<AdminCostCenterMembershipRequest>(`/api/v1/cost-center-membership-requests/${encodeURIComponent(id)}/deny`, { method: 'POST', body: payload }),
      resumeCostCenterMembershipRequest: (id, payload) =>
        request<AdminCostCenterMembershipRequest>(`/api/v1/cost-center-membership-requests/${encodeURIComponent(id)}/resume`, { method: 'POST', body: payload }),
      updateCostCenterSettings: (payload) =>
        request<CostCenterSettings>('/api/v1/cost-center-settings', {
          method: 'PUT',
          body: payload,
        }),
      getAttributionPolicy: () => request<AttributionPolicy>('/api/v1/cost-center-attribution'),
      updateAttributionPolicy: (payload) =>
        request<AttributionPolicy>('/api/v1/cost-center-attribution', { method: 'PUT', body: payload }),
      checkAttribution: (payload) =>
        request<AttributionCheckResult>('/api/v1/cost-center-attribution/check', { method: 'POST', body: payload }),
      getModelClasses: () => request<ModelClassSettings>('/api/v1/model-classes'),
      updateModelClasses: (payload) => request<ModelClassSettings>('/api/v1/model-classes', { method: 'PUT', body: payload }),
      getTags: () => request<TagSettings>('/api/v1/tags'),
      updateTags: (payload) => request<TagSettings>('/api/v1/tags', { method: 'PUT', body: payload }),
      previewTag: (payload) => request<TagPreview>('/api/v1/tags/preview', { method: 'POST', body: payload }),
      getBudgets: () => request<BudgetOverview>('/api/v1/budgets'),
      checkBudgets: () => request<BudgetOverview>('/api/v1/budgets/check', { method: 'POST' }),
      getCostCenterBudget: (id) =>
        request<BudgetView | null>(`/api/v1/cost-centers/${encodeURIComponent(id)}/budget`),
      setCostCenterBudget: (id, payload) =>
        request<BudgetView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/budget`, {
          method: 'PUT',
          body: payload,
        }),
      deleteCostCenterBudget: (id) =>
        request<void>(`/api/v1/cost-centers/${encodeURIComponent(id)}/budget`, {
          method: 'DELETE',
        }),
      getRoleBudgets: (id) =>
        request<RoleBudgetsView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/role-budgets`),
      setRoleBudgets: (id, payload) =>
        request<RoleBudgetsView>(`/api/v1/cost-centers/${encodeURIComponent(id)}/role-budgets`, {
          method: 'PUT',
          body: payload,
        }),
      deleteRoleBudgets: (id) =>
        request<void>(`/api/v1/cost-centers/${encodeURIComponent(id)}/role-budgets`, {
          method: 'DELETE',
        }),
      getOrganizationBudget: () => request<BudgetView | null>('/api/v1/budgets/organization'),
      setOrganizationBudget: (payload) =>
        request<BudgetView>('/api/v1/budgets/organization', { method: 'PUT', body: payload }),
      deleteOrganizationBudget: () =>
        request<void>('/api/v1/budgets/organization', { method: 'DELETE' }),
      getEmailSettings: () => request<EmailSettings>('/api/v1/settings/email'),
      checkEmailAccess: () => request<CapabilityCheck[]>('/api/v1/settings/email/checks'),
      saveEmailSettings: (payload) =>
        request<EmailSettings>('/api/v1/settings/email', { method: 'PUT', body: payload }),
      sendTestEmail: (to) =>
        request<EmailTestResult>('/api/v1/settings/email/test', {
          method: 'POST',
          body: { to },
        }),
      listPrincipals: () => request<Principal[]>('/api/v1/principals'),
      createPrincipal: (payload) =>
        request<Principal>('/api/v1/principals', { method: 'POST', body: payload }),
      updatePrincipal: (id, payload) =>
        request<Principal>(`/api/v1/principals/${id}`, {
          method: 'PATCH',
          body: payload,
        }),
      deletePrincipal: (id) =>
        request<void>(`/api/v1/principals/${id}`, { method: 'DELETE' }),
      listGroups: () => request<Group[]>('/api/v1/groups'),
      createGroup: (payload) =>
        request<Group>('/api/v1/groups', { method: 'POST', body: payload }),
      updateGroup: (id, payload) =>
        request<Group>(`/api/v1/groups/${id}`, { method: 'PATCH', body: payload }),
      deleteGroup: (id) => request<void>(`/api/v1/groups/${id}`, { method: 'DELETE' }),
      listMemberships: (groupId) =>
        request<GroupMembership[]>(`/api/v1/groups/${groupId}/members`),
      addMembership: (groupId, principalId) =>
        request<GroupMembership>(`/api/v1/groups/${groupId}/members/${principalId}`, {
          method: 'PUT',
        }),
      removeMembership: (groupId, principalId) =>
        request<void>(`/api/v1/groups/${groupId}/members/${principalId}`, {
          method: 'DELETE',
        }),
      getDirectoryStatus: (includePermissions = false) =>
        request<DirectoryStatus>(
          `/api/v1/directory/status${includePermissions ? '?includePermissions=true' : ''}`,
        ),
      checkDirectoryGroup: (groupObjectId) =>
        request<DirectoryVerificationStatus>('/api/v1/directory/group-check', {
          method: 'POST', body: { groupObjectId },
        }),
      searchDirectory: (kind, query, limit = 20) =>
        request<DirectoryObject[]>(
          `/api/v1/directory/search?kind=${encodeURIComponent(kind)}&q=${encodeURIComponent(query)}&limit=${encodeURIComponent(String(limit))}`,
        ),
      getDirectoryObject: (objectId) =>
        request<DirectoryObject>(`/api/v1/directory/objects/${encodeURIComponent(objectId)}`),
      getDirectoryPhoto: async (objectId) => {
        const headers = await requestHeaders(false)
        headers.set('Accept', 'image/jpeg, image/png')
        const response = await fetch(`${runtimeConfig.apiBaseUrl}/api/v1/directory/objects/${encodeURIComponent(objectId)}/photo`, {
          headers, cache: 'no-store',
        })
        if (response.status === 404) return null
        if (!response.ok) {
          let body: ApiErrorBody | undefined
          try {
            body = await response.json() as ApiErrorBody
          } catch {
            body = undefined
          }
          throw new ApiError(failureMessage(body, response.status), response.status, body)
        }
        const blob = await response.blob()
        if (!['image/jpeg', 'image/png'].includes(blob.type) || blob.size > 262_144) {
          throw new ApiError('The profile photo response is not a supported thumbnail.', 502)
        }
        return blob
      },
      listPrincipalMembers: (principalId, limit = 200) =>
        request<DirectoryMemberPage>(
          `/api/v1/principals/${encodeURIComponent(principalId)}/members?limit=${encodeURIComponent(String(limit))}`,
        ),
      listGateways: () => request<Gateway[]>('/api/v1/gateways'),
      listSelfHostedGateways: (id) => request<SelfHostedGateway[]>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted`),
      listSelfHostedGatewayCandidates: (id) => request<SelfHostedGatewayCandidate[]>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/candidates`),
      registerSelfHostedGateway: (id, value) => request<SelfHostedGateway>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted`, {
        method: 'POST', body: value,
      }),
      removeSelfHostedGateway: (id, runtimeId) => request<void>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}`, { method: 'DELETE' }),
      getSelfHostedEvidence: (id, runtimeId) => request<SelfHostedEvidenceSummary>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}/evidence`),
      recordSelfHostedEvidence: (id, runtimeId, value) => request<SelfHostedEvidence>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}/evidence`, {
        method: 'POST', body: value,
      }),
      getSelfHostedRetirement: (id, runtimeId) => request<SelfHostedRetirement>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}/retirement`),
      reportSelfHostedGone: (id, runtimeId, value) => request<SelfHostedGateway>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}/gone`, {
        method: 'POST', body: value,
      }),
      withdrawSelfHostedGone: (id, runtimeId) => request<void>(`/api/v1/gateways/${encodeURIComponent(id)}/self-hosted/${encodeURIComponent(runtimeId)}/gone`, { method: 'DELETE' }),
      getRuntimeUsage: (id, runtimeId) => request<RuntimeUsage>(runtimeUsagePath(id, runtimeId)),
      getRuntimeUsageResources: (id, runtimeId) => request<RuntimeUsageResources>(`${runtimeUsagePath(id, runtimeId)}/resources`),
      checkRuntimeUsage: (id, runtimeId, resourceId) => request<RuntimeUsageChecks>(`${runtimeUsagePath(id, runtimeId)}/check`, {
        method: 'POST', body: { resourceId },
      }),
      countRuntimeUsage: (id, runtimeId, resourceId) => request<RuntimeUsage>(runtimeUsagePath(id, runtimeId), {
        method: 'PUT', body: { resourceId },
      }),
      stopRuntimeUsage: (id, runtimeId) => request<RuntimeUsage>(runtimeUsagePath(id, runtimeId), { method: 'DELETE' }),
      registerGateway: (payload) =>
        request<Gateway>('/api/v1/gateways', { method: 'POST', body: payload }),
      getGateway: (id) => request<Gateway>(`/api/v1/gateways/${id}`),
      updateGateway: (id, payload) =>
        request<Gateway>(`/api/v1/gateways/${id}`, { method: 'PATCH', body: payload }),
      deleteGateway: (id) => request<void>(`/api/v1/gateways/${id}`, { method: 'DELETE' }),
      preflightGateway: (id) =>
        request<Gateway>(`/api/v1/gateways/${id}/preflight`, { method: 'POST' }),
      getGatewayPolicyCapabilities: async (id, resource) => {
        const query = new URLSearchParams()
        if (resource) {
          query.set('resourceKind', resource.kind)
          query.set('resourceId', resource.id)
          if (resource.scopeId) query.set('scopeId', resource.scopeId)
        }
        const suffix = query.size ? `?${query.toString()}` : ''
        const result = await request<unknown>(
          `/api/v1/gateways/${encodeURIComponent(id)}/policy-capabilities${suffix}`,
        )
        if (!isGatewayPolicyCapabilities(result)) {
          throw new Error('Gateway policy support could not be verified: the capability response is incomplete.')
        }
        const matchesResource = resource
          ? result.resource?.kind === resource.kind
            && result.resource.id === resource.id
            && (result.resource.scopeId ?? '') === (resource.scopeId ?? '')
          : result.resource == null && result.apiShape === null
        if (result.gatewayId !== id || !matchesResource) {
          throw new Error('Gateway policy support could not be verified: the response does not match the requested target.')
        }
        return result
      },
      syncGateway: (id) =>
        request<GatewaySyncRun>(`/api/v1/gateways/${id}/sync`, { method: 'POST' }),
      getSyncRun: (id, runId) =>
        request<GatewaySyncRun>(`/api/v1/gateways/${encodeURIComponent(id)}/sync-runs/${encodeURIComponent(runId)}`),
      listSyncRuns: (id) => request<GatewaySyncRun[]>(`/api/v1/gateways/${id}/sync-runs`),
      listSuggestedGateways: (context) =>
        request<GatewaySuggestion[]>(`/api/v1/gateways/suggested${azureContextQuery(context)}`),
      getGatewayTelemetry: (id) =>
        request<GatewayTelemetry>(`/api/v1/gateways/${encodeURIComponent(id)}/telemetry`),
      enableGatewayTelemetry: (id) =>
        request<GatewayTelemetry>(`/api/v1/gateways/${encodeURIComponent(id)}/telemetry/enable`, {
          method: 'POST',
        }),
      refreshGatewayTelemetry: (id) =>
        request<AnalyticsGatewayHealth>(
          `/api/v1/gateways/${encodeURIComponent(id)}/telemetry/refresh`,
          { method: 'POST' },
        ),
      backfillGatewayTelemetry: (id, days) =>
        request<AnalyticsGatewayHealth>(
          `/api/v1/gateways/${encodeURIComponent(id)}/telemetry/backfill`,
          { method: 'POST', body: { days } },
        ),
      listPublishableModels: (id) =>
        request<PublishableModel[]>(`/api/v1/gateways/${id}/publishable-models`),
      listPublications: (gatewayId) =>
        request<Publication[]>(
          `/api/v1/publications${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      createPublication: (payload) =>
        request<Publication>('/api/v1/publications', { method: 'POST', body: payload }),
      getPublication: (id) => request<Publication>(`/api/v1/publications/${id}`),
      getPublicationLock: (id) =>
        request<PublicationLockInfo>(`/api/v1/publications/${encodeURIComponent(id)}/lock`),
      updatePublication: (id, payload) =>
        request<Publication>(`/api/v1/publications/${id}`, { method: 'PATCH', body: payload }),
      linkPublicationModelApi: (id) =>
        request<ModelApi>(`/api/v1/publications/${id}/model-api`, { method: 'POST' }),
      deletePublication: (id) =>
        request<void>(`/api/v1/publications/${id}`, { method: 'DELETE' }),
      createPublishPlan: (id) =>
        request<PublishPlan>(`/api/v1/publications/${id}/plan`, { method: 'POST' }),
      applyPublishPlan: (id, planId) =>
        request<PublishRun>(`/api/v1/publications/${id}/apply?plan=${encodeURIComponent(planId)}`, {
          method: 'POST',
        }),
      unpublishPublication: (id, planId) =>
        request<PublishRun>(
          `/api/v1/publications/${id}/unpublish?plan=${encodeURIComponent(planId)}`,
          { method: 'POST' },
        ),
      planUnpublishPublication: (id) =>
        request<PublishPlan>(`/api/v1/publications/${id}/unpublish-plan`, { method: 'POST' }),
      listPublishRuns: (id) => request<PublishRun[]>(`/api/v1/publications/${id}/runs`),
      getPublishRun: (id, runId) =>
        request<PublishRun>(`/api/v1/publications/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`),
      diagnosePublicationRecovery: (id, runId) =>
        request<PublishRun>(`/api/v1/publications/${id}/recover`, {
          method: 'POST',
          body: { runId, confirmQuiesced: false },
        }),
      getMcpPublishingCapability: (gatewayId) =>
        request<McpPublishingCapability>(
          `/api/v1/gateways/${encodeURIComponent(gatewayId)}/mcp-publishing`,
        ),
      listMcpPublications: (gatewayId) =>
        request<McpPublication[]>(
          `/api/v1/mcp-publications${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      createMcpPublication: (payload) =>
        request<McpPublication>('/api/v1/mcp-publications', { method: 'POST', body: payload }),
      getMcpPublication: (id) =>
        request<McpPublication>(`/api/v1/mcp-publications/${encodeURIComponent(id)}`),
      updateMcpPublication: (id, payload) =>
        request<McpPublication>(`/api/v1/mcp-publications/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          body: payload,
        }),
      setMcpModelCaller: (id, principalId) =>
        request<McpPublication>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/model-caller`, {
          method: 'PUT',
          body: { principalId },
        }),
      clearMcpModelCaller: (id) =>
        request<McpPublication>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/model-caller`, {
          method: 'DELETE',
        }),
      deleteMcpPublication: (id) =>
        request<void>(`/api/v1/mcp-publications/${encodeURIComponent(id)}`, {
          method: 'DELETE',
        }),
      planMcpPublication: (id) =>
        request<PublishPlan>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/plan`, {
          method: 'POST',
        }),
      applyMcpPublication: (id, planId) =>
        request<PublishRun>(
          `/api/v1/mcp-publications/${encodeURIComponent(id)}/apply?plan=${encodeURIComponent(planId)}`,
          { method: 'POST' },
        ),
      unpublishMcpPublication: (id, planId) =>
        request<PublishRun>(
          `/api/v1/mcp-publications/${encodeURIComponent(id)}/unpublish?plan=${encodeURIComponent(planId)}`,
          { method: 'POST' },
        ),
      planUnpublishMcpPublication: (id) =>
        request<PublishPlan>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/unpublish-plan`, {
          method: 'POST',
        }),
      listMcpPublishRuns: (id) =>
        request<PublishRun[]>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/runs`),
      getMcpPublishRun: (id, runId) =>
        request<PublishRun>(
          `/api/v1/mcp-publications/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`,
        ),
      recoverMcpPublication: (id, payload) =>
        request<PublishRun>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/recover`, {
          method: 'POST',
          body: payload,
        }),
      getMcpPublicationLock: (id) =>
        request<PublicationLockInfo>(`/api/v1/mcp-publications/${encodeURIComponent(id)}/lock`),
      getMcpPublishPlan: (planId) =>
        request<PublishPlan>(`/api/v1/mcp-publish-plans/${encodeURIComponent(planId)}`),
      getPoolCandidates: (gatewayId) =>
        request<PoolCandidates>(`/api/v1/gateways/${encodeURIComponent(gatewayId)}/pool-candidates`),
      listModelPools: (gatewayId) =>
        request<ModelPool[]>(
          `/api/v1/model-pools${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      listModelPoolSummaries: (gatewayId) =>
        request<ModelPoolSummary[]>(
          `/api/v1/model-pool-summaries${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      listModelPoolSuggestions: () => request<PoolSuggestion[]>('/api/v1/model-pool-suggestions'),
      listEndpointPools: (endpointId) =>
        request<EndpointPoolUse[]>(`/api/v1/model-endpoints/${encodeURIComponent(endpointId)}/pools`),
      createModelPool: (payload) =>
        request<ModelPool>('/api/v1/model-pools', { method: 'POST', body: payload }),
      getModelPool: (id) => request<ModelPool>(`/api/v1/model-pools/${encodeURIComponent(id)}`),
      getModelPoolDetail: (id) =>
        request<ModelPoolDetail>(`/api/v1/model-pools/${encodeURIComponent(id)}/detail`),
      updateModelPool: (id, payload) =>
        request<ModelPool>(`/api/v1/model-pools/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          body: payload,
        }),
      updatePoolModelCatalog: (poolId, modelId, payload) =>
        request<ModelPool>(`/api/v1/model-pools/${encodeURIComponent(poolId)}/models/${encodeURIComponent(modelId)}/catalog`, {
          method: 'PATCH',
          body: payload,
        }),
      deleteModelPool: (id) =>
        request<void>(`/api/v1/model-pools/${encodeURIComponent(id)}`, { method: 'DELETE' }),
      planModelPool: (id) =>
        request<PublishPlan>(`/api/v1/model-pools/${encodeURIComponent(id)}/plan`, {
          method: 'POST',
        }),
      applyModelPool: (id, planId) =>
        request<PublishRun>(
          `/api/v1/model-pools/${encodeURIComponent(id)}/apply?plan=${encodeURIComponent(planId)}`,
          { method: 'POST' },
        ),
      planUnpublishModelPool: (id) =>
        request<PublishPlan>(`/api/v1/model-pools/${encodeURIComponent(id)}/unpublish-plan`, {
          method: 'POST',
        }),
      unpublishModelPool: (id, planId) =>
        request<PublishRun>(
          `/api/v1/model-pools/${encodeURIComponent(id)}/unpublish?plan=${encodeURIComponent(planId)}`,
          { method: 'POST' },
        ),
      listModelPoolRuns: (id) =>
        request<PublishRun[]>(`/api/v1/model-pools/${encodeURIComponent(id)}/runs`),
      getModelPoolHealth: (id, hours) =>
        request<PoolHealth>(
          `/api/v1/model-pools/${encodeURIComponent(id)}/health${hours ? `?hours=${hours}` : ''}`,
        ),
      getModelPoolRun: (id, runId) =>
        request<PublishRun>(
          `/api/v1/model-pools/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`,
        ),
      recoverModelPool: (id, payload) =>
        request<PublishRun>(`/api/v1/model-pools/${encodeURIComponent(id)}/recover`, {
          method: 'POST',
          body: payload,
        }),
      getModelPoolLock: (id) =>
        request<PublicationLockInfo>(`/api/v1/model-pools/${encodeURIComponent(id)}/lock`),
      getModelPoolPlan: (planId) =>
        request<PublishPlan>(`/api/v1/model-pool-plans/${encodeURIComponent(planId)}`),
      listGatewayApis: (id) => request<ObservedApi[]>(`/api/v1/gateways/${id}/apis`),
      listGatewayOperations: (id, apiName) =>
        request<ObservedOperation[]>(
          `/api/v1/gateways/${id}/operations${apiName ? `?api=${encodeURIComponent(apiName)}` : ''}`,
        ),
      listGatewayProducts: (id) => request<ObservedProduct[]>(`/api/v1/gateways/${id}/products`),
      listGatewaySubscriptions: (id) =>
        request<ObservedSubscription[]>(`/api/v1/gateways/${id}/subscriptions`),
      listGatewayUsers: (id) => request<ObservedApimUser[]>(`/api/v1/gateways/${id}/users`),
      listGatewayGroups: (id) => request<ObservedApimGroup[]>(`/api/v1/gateways/${id}/groups`),
      listGatewayBackends: (id) => request<ObservedBackend[]>(`/api/v1/gateways/${id}/backends`),
      listGatewayNamedValues: (id) =>
        request<ObservedNamedValue[]>(`/api/v1/gateways/${id}/named-values`),
      getGatewayPolicies: (id) => request<GatewayPolicyView>(`/api/v1/gateways/${id}/policies`),
      listGatewayMcpServers: (id) =>
        request<ObservedMcpServer[]>(`/api/v1/gateways/${id}/mcp-servers`),
      listImportableApis: (id) =>
        request<ModelApiCandidateList>(`/api/v1/gateways/${id}/importable-apis`),
      listImportableMcpServers: (id) =>
        request<McpServerCandidateList>(`/api/v1/gateways/${id}/importable-mcp-servers`),
      importModelApis: (id, apiNames) =>
        request<ModelApi[]>(`/api/v1/gateways/${id}/import-apis`, {
          method: 'POST',
          body: { apiNames },
        }),
      importMcpServers: (id, apiNames) =>
        request<McpServer[]>(`/api/v1/gateways/${id}/import-mcp-servers`, {
          method: 'POST',
          body: { apiNames },
        }),
      listModelApis: (gatewayId) =>
        request<ModelApi[]>(
          `/api/v1/model-apis${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      listMcpServers: (gatewayId) =>
        request<McpServer[]>(
          `/api/v1/mcp-servers${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`,
        ),
      deleteModelApi: (id) => request<void>(`/api/v1/model-apis/${id}`, { method: 'DELETE' }),
      deleteMcpServer: (id) => request<void>(`/api/v1/mcp-servers/${id}`, { method: 'DELETE' }),
      updateModelApiCatalog: (id, payload) =>
        request<ModelApi>(`/api/v1/model-apis/${id}/catalog`, {
          method: 'PATCH',
          body: payload,
        }),
      updateMcpServerCatalog: (id, payload) =>
        request<McpServer>(`/api/v1/mcp-servers/${id}/catalog`, {
          method: 'PATCH',
          body: payload,
        }),
      listGovernedApis: (gatewayId) =>
        request<GovernedApi[]>(`/api/v1/apis${gatewayId ? `?gateway=${encodeURIComponent(gatewayId)}` : ''}`),
      getGovernedApi: (id) => request<GovernedApiDetail>(`/api/v1/apis/${encodeURIComponent(id)}`),
      listGovernedApiCandidates: (id) =>
        request<GovernedApiCandidateList>(`/api/v1/gateways/${id}/api-candidates`),
      importGovernedApis: (id, apiNames) =>
        request<GovernedApi[]>(`/api/v1/gateways/${id}/adopt-apis`, { method: 'POST', body: { apiNames } }),
      updateGovernedApi: (id, payload) =>
        request<GovernedApi>(`/api/v1/apis/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload }),
      deleteGovernedApi: (id) =>
        request<void>(`/api/v1/apis/${encodeURIComponent(id)}`, { method: 'DELETE' }),
      listEntitlements: (filters) => {
        const params = new URLSearchParams()
        if (filters?.subject) {
          params.set('subject', filters.subject)
        }
        if (filters?.resource) {
          params.set('resource', filters.resource)
        }
        if (filters?.costCenter) {
          params.set('costCenter', filters.costCenter)
        }
        const query = params.toString()
        return request<Entitlement[]>(`/api/v1/entitlements${query ? `?${query}` : ''}`)
      },
      createEntitlement: (payload) =>
        request<Entitlement>('/api/v1/entitlements', { method: 'POST', body: payload }),
      updateEntitlement: (id, payload) =>
        request<Entitlement>(`/api/v1/entitlements/${id}`, { method: 'PATCH', body: payload }),
      deleteEntitlement: (id) =>
        request<void>(`/api/v1/entitlements/${id}`, { method: 'DELETE' }),
      getEntitlementConnection: (id) =>
        request<ModelConnection>(`/api/v1/entitlements/${id}/connection`),
      getMcpConnection: (id) =>
        request<McpConnection>(`/api/v1/entitlements/${encodeURIComponent(id)}/mcp-connection`),
      createEntitlementKey: (id) =>
        request<GrantKey>(`/api/v1/entitlements/${encodeURIComponent(id)}/keys`, {
          method: 'POST',
          cache: 'no-store',
        }),
      rotateEntitlementKey: (id, slot) =>
        request<GrantKey>(`/api/v1/entitlements/${encodeURIComponent(id)}/keys/rotate`, {
          method: 'POST',
          body: { slot },
          cache: 'no-store',
        }),
      deleteEntitlementKey: (id) =>
        request<GrantKey>(`/api/v1/entitlements/${encodeURIComponent(id)}/keys`, {
          method: 'DELETE',
          cache: 'no-store',
        }),
      revealEntitlementKey: (id, slot, signal) =>
        request<KeyRevealResult>(`/api/v1/entitlements/${id}/keys/reveal`, {
          method: 'POST', body: { slot }, cache: 'no-store', signal,
        }),
      listMyEntitlements: () => request<Entitlement[]>('/api/v1/me/entitlements'),
      getMyEntitlementConnection: (id) =>
        request<ModelConnection>(`/api/v1/me/entitlements/${id}/connection`),
      revealMyEntitlementKey: (id, slot, signal) =>
        request<KeyRevealResult>(`/api/v1/me/entitlements/${id}/keys/reveal`, {
          method: 'POST', body: { slot }, cache: 'no-store', signal,
        }),
      resolveEntitlements: (principalId) =>
        request<ResolvedEntitlement[]>(
          `/api/v1/entitlements/resolve?principalId=${encodeURIComponent(principalId)}`,
        ),
      getGrantOverlaps: (filters) =>
        request<GrantOverlapReport>(
          `/api/v1/entitlements/overlaps${filters?.resource ? `?resource=${encodeURIComponent(filters.resource)}` : ''}`,
        ),
      getRequestCounts: () => request<RequestCounts>('/api/v1/request-counts'),
      listCostCenterRequests: (state) =>
        request<AdminCostCenterRequest[]>(`/api/v1/cost-center-requests${state ? `?state=${encodeURIComponent(state)}` : ''}`),
      getCostCenterRequest: (id) =>
        request<AdminCostCenterRequest>(`/api/v1/cost-center-requests/${encodeURIComponent(id)}`),
      approveCostCenterRequest: (id, approval) =>
        request<AdminCostCenterRequest>(`/api/v1/cost-center-requests/${encodeURIComponent(id)}/approve`, { method: 'POST', body: approval }),
      denyCostCenterRequest: (id, note) =>
        request<AdminCostCenterRequest>(`/api/v1/cost-center-requests/${encodeURIComponent(id)}/deny`, { method: 'POST', body: { note: note ?? null } }),
      listAccessRequests: (state) =>
        request<AccessRequest[]>(
          `/api/v1/access-requests${state ? `?state=${encodeURIComponent(state)}` : ''}`,
        ),
      getAccessRequest: (id) => request<AccessRequest>(`/api/v1/access-requests/${encodeURIComponent(id)}`),
      getRequestForm: () => request<RequestFormConfiguration>('/api/v1/request-form'),
      getRequestFormRevision: (revision) => request<RequestFormConfiguration>(`/api/v1/request-form/revisions/${revision}`),
      publishRequestForm: (body) => request<RequestFormConfiguration>('/api/v1/request-form', { method: 'PUT', body }),
      previewRequestForm: (definition, resource) => request<RequestFormResolution>(
        '/api/v1/request-form/preview', { method: 'POST', body: { definition, resource } },
      ),
      approveAccessRequest: (id, approval) =>
        request<AccessRequest>(`/api/v1/access-requests/${id}/approve`, {
          method: 'POST',
          body: approval,
        }),
      denyAccessRequest: (id, note) =>
        request<AccessRequest>(`/api/v1/access-requests/${id}/deny`, {
          method: 'POST',
          body: { note },
        }),
      previewPolicy: (payload) =>
        request<PolicyPreview>('/api/v1/policies/preview', {
          method: 'POST',
          body: payload,
        }),
      listModelEndpoints: () => request<ModelEndpoint[]>('/api/v1/model-endpoints'),
      registerModelEndpoint: (payload) =>
        request<ModelEndpoint>('/api/v1/model-endpoints', { method: 'POST', body: payload }),
      getModelEndpoint: (id) => request<ModelEndpoint>(`/api/v1/model-endpoints/${id}`),
      updateModelEndpoint: (id, payload) =>
        request<ModelEndpoint>(`/api/v1/model-endpoints/${id}`, {
          method: 'PATCH',
          body: payload,
        }),
      deleteModelEndpoint: (id) =>
        request<void>(`/api/v1/model-endpoints/${id}`, { method: 'DELETE' }),
      preflightModelEndpoint: (id) =>
        request<ModelEndpoint>(`/api/v1/model-endpoints/${id}/preflight`, { method: 'POST' }),
      listBedrockKeys: () => request<BedrockKey[]>('/api/v1/bedrock-keys'),
      lookAtBedrockKey: (id) =>
        request<BedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/look`, { method: 'POST' }),
      refreshBedrockKey: (id) =>
        request<BedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/refresh`, { method: 'POST' }),
      checkBedrockKey: (id) =>
        request<BedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/check`, { method: 'POST' }),
      renewBedrockKey: (id) =>
        request<RenewedBedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/renew`, { method: 'POST' }),
      getBedrockKeyRoleSetup: (id, roleArn) =>
        request<AwsRoleSetup>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/role-setup${
          roleArn ? `?${new URLSearchParams({ roleArn })}` : ''}`),
      turnOnBedrockKeyRenewal: (id, roleArn) =>
        request<BedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/renewal`, {
          method: 'PUT',
          body: { roleArn },
        }),
      turnOffBedrockKeyRenewal: (id) =>
        request<BedrockKey>(`/api/v1/bedrock-keys/${encodeURIComponent(id)}/renewal`, { method: 'DELETE' }),
      syncModelEndpoint: (id) =>
        request<ModelEndpointSyncRun>(`/api/v1/model-endpoints/${id}/sync`, { method: 'POST' }),
      listModelEndpointSyncRuns: (id) =>
        request<ModelEndpointSyncRun[]>(`/api/v1/model-endpoints/${id}/sync-runs`),
      getModelEndpointSyncRun: (id, runId) =>
        request<ModelEndpointSyncRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/sync-runs/${encodeURIComponent(runId)}`),
      listModelDeployments: (id) =>
        request<ObservedModelDeployment[]>(`/api/v1/model-endpoints/${id}/deployments`),
      getModelDeploymentAccess: (id) =>
        request<DeploymentAccess>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-access`),
      getDeployableModels: (id) =>
        request<DeploymentCatalogue>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployable-models`),
      discoverModelChanges: (id, requestId) =>
        request<ModelDiscoveryRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/model-lifecycle/discoveries`, {
          method: 'POST', body: { requestId },
        }),
      listModelProposals: (id) =>
        request<ModelProposalList>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/model-lifecycle/proposals`),
      getModelProposal: (id, proposalId) =>
        request<ModelProposalDetail>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/model-lifecycle/proposals/${encodeURIComponent(proposalId)}`),
      saveModelProposalContext: (id, proposalId, context) =>
        request<ModelProposalDetail>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/model-lifecycle/proposals/${encodeURIComponent(proposalId)}/context`, {
          method: 'PUT', body: context,
        }),
      planModelDeployment: (id, payload) =>
        request<ModelDeploymentPlan>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-plans`, {
          method: 'POST', body: payload,
        }),
      applyModelDeployment: (id, planId) =>
        request<ModelDeploymentRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-plans/${encodeURIComponent(planId)}/apply`, {
          method: 'POST',
        }),
      listModelDeploymentRuns: (id) =>
        request<ModelDeploymentRun[]>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-runs`),
      getModelDeploymentRun: (id, runId) =>
        request<ModelDeploymentRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-runs/${encodeURIComponent(runId)}`),
      reconcileModelDeployment: (id, runId, payload) =>
        request<ModelDeploymentRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-runs/${encodeURIComponent(runId)}/reconcile`, {
          method: 'POST', body: payload,
        }),
      refreshModelDeployment: (id, runId) =>
        request<ModelDeploymentRun>(`/api/v1/model-endpoints/${encodeURIComponent(id)}/deployment-runs/${encodeURIComponent(runId)}/refresh`, {
          method: 'POST',
        }),
      declareModelDeployment: (id, payload) =>
        request<ModelEndpoint>(`/api/v1/model-endpoints/${id}/declared-deployments`, {
          method: 'POST',
          body: payload,
        }),
      removeDeclaredModelDeployment: (id, deploymentName) =>
        request<ModelEndpoint>(
          `/api/v1/model-endpoints/${id}/declared-deployments/${encodeURIComponent(deploymentName)}`,
          { method: 'DELETE' },
        ),
      listAvailableModels: (id) =>
        request<ObservedAvailableModel[]>(`/api/v1/model-endpoints/${id}/available-models`),
      getModelEndpointRuntimeAccess: (id) =>
        request<GatewayRuntimeAccess[]>(`/api/v1/model-endpoints/${id}/runtime-access`),
      listSuggestedModelEndpoints: (context) =>
        request<ModelEndpointSuggestionView>(`/api/v1/model-endpoints/suggested${azureContextQuery(context)}`),
      listMcpEndpoints: () => request<McpEndpoint[]>('/api/v1/mcp-endpoints'),
      registerMcpEndpoint: (payload) =>
        request<McpEndpoint>('/api/v1/mcp-endpoints', { method: 'POST', body: payload }),
      getMcpEndpoint: (id) => request<McpEndpoint>(`/api/v1/mcp-endpoints/${id}`),
      updateMcpEndpoint: (id, payload) =>
        request<McpEndpoint>(`/api/v1/mcp-endpoints/${id}`, { method: 'PATCH', body: payload }),
      deleteMcpEndpoint: (id) =>
        request<void>(`/api/v1/mcp-endpoints/${id}`, { method: 'DELETE' }),
      preflightMcpEndpoint: (id) =>
        request<McpEndpoint>(`/api/v1/mcp-endpoints/${id}/preflight`, { method: 'POST' }),
      syncMcpEndpoint: (id) =>
        request<McpEndpointSyncRun>(`/api/v1/mcp-endpoints/${id}/sync`, { method: 'POST' }),
      listMcpEndpointSyncRuns: (id) =>
        request<McpEndpointSyncRun[]>(`/api/v1/mcp-endpoints/${id}/sync-runs`),
      getMcpEndpointSyncRun: (id, runId) =>
        request<McpEndpointSyncRun>(`/api/v1/mcp-endpoints/${encodeURIComponent(id)}/sync-runs/${encodeURIComponent(runId)}`),
      listMcpEndpointTools: (id) =>
        request<ObservedMcpTool[]>(`/api/v1/mcp-endpoints/${id}/tools`),
    }
  }, [accounts, instance])
}
import type { PocAssignmentsUpdate } from './types'
