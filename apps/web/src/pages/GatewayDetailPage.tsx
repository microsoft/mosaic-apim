import {
  Badge,
  Button,
  Card,
  Input,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  MenuPopover,
  MenuTrigger,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Text,
  Title3,
} from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { CloudRegular, CodeRegular, DocumentRegular, InfoRegular, KeyRegular, PeopleRegular, PlugConnectedRegular, ShieldRegular } from '@fluentui/react-icons'
import { ApiError, useMosaicApi } from '../api'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { GatewayNotificationRun } from '../components/GatewayNotificationRun'
import { GatewayRecordEditor } from '../components/GatewayEditors'
import { EnvironmentBadge } from '../components/EnvironmentBadge'
import { EnvironmentFindings } from '../components/EnvironmentFindings'
import { GatewayManagementMode } from '../components/GatewayManagementMode'
import { AI_KIND_LABELS, BACKFILL_STATUS_LABELS, MANAGEMENT_MODE_LABELS, TELEMETRY_CHECK_STATUS_LABELS } from '../labels'
import { PolicyDocumentCard, PolicyFragmentCard } from '../components/PolicyFacets'
import { lastAppliedLabel, publicationStatusLabel } from '../publication-state'
import type { AiBackendKind, ApiDiagnosticGap, ApiTelemetry, Gateway, GatewayTelemetry } from '../types'
import { environmentLabel, useEnvironmentCatalog } from '../environments'
import { PageHeader } from '../components/PageHeader'
import { SectionLayout, usePageSection } from '../components/SectionLayout'
import { RemovalDialog } from '../components/RemovalDialog'
import { RowActions } from '../components/RowActions'
import { useWorkbenchLocation } from '../components/useWorkbenchLocation'
import { AccessPanel, GatewayStatusBadge } from './GatewaysPage'
import styles from './GatewayDetailPage.module.css'

const gatewaySections = [
  { value: 'overview', label: 'Overview', icon: <InfoRegular /> },
  { value: 'apis', label: 'APIs and endpoints', icon: <CodeRegular /> },
  { value: 'mcpServers', label: 'MCP servers', icon: <PlugConnectedRegular /> },
  { value: 'products', label: 'Products', icon: <DocumentRegular /> },
  { value: 'subscriptions', label: 'Subscriptions', icon: <KeyRegular /> },
  { value: 'identities', label: 'Users and groups', icon: <PeopleRegular /> },
  { value: 'policies', label: 'Policies', icon: <ShieldRegular /> },
  { value: 'backends', label: 'Backends', icon: <CloudRegular /> },
]


function PublishedModelsSection({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const publications = useQuery({
    queryKey: ['publications', gatewayId],
    queryFn: () => api.listPublications(gatewayId),
  })

  if (publications.isPending) return <Loading label="Loading published models" />
  if (publications.isError) return <ErrorState error={publications.error} />
  if (publications.data.length === 0) {
    return (
      <EmptyState title="No models published into this gateway">
        Publish a model from the Models page to create APIM resources here.
      </EmptyState>
    )
  }

  return (
    <Card className={styles.apiCard}>
      <Title3 as="h2">Published by MOSAIC</Title3>
      <Text size={200}>Resources MOSAIC created through the model publication workflow.</Text>
      <div className="table-scroll">
        <table aria-label="Gateway published models">
          <thead>
            <tr>
              <th>Publication</th>
              <th>Status</th>
              <th>API path</th>
              <th>Last applied</th>
            </tr>
          </thead>
          <tbody>
            {publications.data.map((publication) => (
              <tr key={publication.id}>
                <td>{publication.displayName}</td>
                <td>{publicationStatusLabel(publication)}</td>
                <td>/{publication.apiPath}</td>
                <td>{lastAppliedLabel(publication)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function AiBadge({ kind }: { kind: AiBackendKind }) {
  if (kind === 'none') {
    return null
  }
  return (
    <Badge appearance="tint" className={styles.aiBadge}>
      {AI_KIND_LABELS[kind]}
    </Badge>
  )
}

function Overview({ gateway, onEdit }: { gateway: Gateway; onEdit: () => void }) {
  const { inventory, capabilities } = gateway
  const catalog = useEnvironmentCatalog()
  return (
    <>
      <Card className={styles.detailCard}>
        <Title3 as="h3">Service</Title3>
        <div className={styles.environmentRow}>
          <Text weight="semibold">Environment</Text>
          <EnvironmentBadge azureCloud={gateway.azureCloud ?? 'commercial'} environment={gateway.environment} catalog={catalog.data} />
          <Button appearance="subtle" size="small" onClick={onEdit}>Change</Button>
        </div>
        {gateway.azureEnvironmentTag && <Text block size={200}>Azure tag: {gateway.azureEnvironmentTag}</Text>}
        {gateway.environmentLabel && <Text block size={200}>Legacy label: {gateway.environmentLabel}</Text>}
        <Text block size={200}>
          Use {environmentLabel(catalog.data, gateway.environment)} consistently for endpoints published through this gateway.
        </Text>
        <Text block>
          {gateway.serviceName} · {capabilities.skuName ?? 'unknown tier'}
          {capabilities.skuCapacity ? ` × ${capabilities.skuCapacity}` : ''} ·{' '}
          {capabilities.location ?? 'unknown region'}
        </Text>
        {capabilities.gatewayUrl && <Text block>Gateway URL: {capabilities.gatewayUrl}</Text>}
        <Text block size={200}>
          Resource group {gateway.resourceGroup} in subscription {gateway.subscriptionId}.
        </Text>
        <Text block size={200}>Last synced: {gateway.lastSyncedAt ? new Date(gateway.lastSyncedAt).toLocaleString() : 'Not synced yet'}</Text>
        <Text block size={200}>
          AI gateway policies: {capabilities.aiGatewayPolicies === 'available'
            ? 'observed in use on this gateway'
            : 'not observed yet'}
          .
        </Text>
        {capabilities.notes.map((note) => (
          <Text key={note} block size={200}>
            {note}
          </Text>
        ))}
      </Card>
      <section aria-label="Observed inventory">
        <Title3 as="h2">Inventory</Title3>
        <Text block size={200} className={styles.muted}>Read-only · Synced from APIM</Text>
        <dl className={styles.inventory}>
          <div><dt>AI APIs / all APIs</dt><dd>{inventory.aiApis} / {inventory.apis}</dd></div>
          <div><dt>Endpoints</dt><dd>{inventory.operations} operations</dd></div>
          <div><dt>MCP servers</dt><dd>{capabilities.mcpServers === 'unavailable' ? 'Not supported' : inventory.mcpServers}</dd></div>
          <div><dt>Access paths</dt><dd>{inventory.subscriptions} subscriptions · {inventory.products} products</dd></div>
          <div><dt>Policy rules</dt><dd>{inventory.recognizedFacets} understood · {inventory.unrecognizedFacets} authored outside MOSAIC</dd></div>
        </dl>
      </section>
      <AccessPanel gateway={gateway} />
      <GatewayManagementMode key={gateway.id} gateway={gateway} />
    </>
  )
}

function checkColor(status: string): 'success' | 'warning' | 'danger' | 'subtle' {
  if (status === 'ok') return 'success'
  if (status === 'warning' || status === 'unknown') return 'warning'
  if (status === 'error') return 'danger'
  return 'subtle'
}

const diagnosticGaps: Record<ApiDiagnosticGap, string> = {
  missing: 'No Azure Monitor diagnostic found',
  logger: "Doesn't send to the azuremonitor logger",
  verbosity: 'Verbosity below Information',
  sampling: 'Sampling below 100%',
  llmLogs: 'LLM logs off',
}

function diagnosticReadiness(api: ApiTelemetry) {
  const text = api.gaps.length === 0 ? 'Ready' : api.gaps.map((gap) => diagnosticGaps[gap] ?? gap).join('; ')
  return api.allApis ? `${text} (All APIs setting)` : text
}

/** The workspace's own name, from the end of its Azure resource ID. */
function workspaceName(workspaceId: string) {
  return workspaceId.split('/').filter(Boolean).pop() ?? workspaceId
}

function telemetryError(error: unknown) {
  const status = error instanceof ApiError ? error.status : (error as { status?: number }).status
  if (status === 409) {
    return "This deployment doesn't check gateway telemetry."
  }
  if (status === 429) {
    return 'Telemetry was refreshed less than a minute ago. Try again shortly.'
  }
  if (status === 422) {
    return error instanceof Error && error.message
      ? error.message
      : 'Backfill days must be between 1 and 730.'
  }
  if (status === 403) {
    return "MOSAIC's identity lacks permission for that telemetry action."
  }
  return error instanceof Error ? error.message : 'Telemetry action failed.'
}

function TelemetrySection({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const [days, setDays] = useState('30')
  const [message, setMessage] = useState<string | null>(null)
  const telemetry = useQuery({
    queryKey: ['gateway-telemetry', gatewayId],
    queryFn: () => api.getGatewayTelemetry(gatewayId),
    retry: false,
  })
  const actionOptions = {
    onSuccess: async () => {
      setMessage('Telemetry action accepted. MOSAIC will update rollups shortly.')
      await queryClient.invalidateQueries({ queryKey: ['gateway-telemetry', gatewayId] })
      await queryClient.invalidateQueries({ queryKey: ['analytics'] })
    },
    onError: (error: unknown) => setMessage(telemetryError(error)),
  }
  const enable = useMutation({ mutationFn: () => api.enableGatewayTelemetry(gatewayId), ...actionOptions })
  const refresh = useMutation({ mutationFn: () => api.refreshGatewayTelemetry(gatewayId), ...actionOptions })
  const backfill = useMutation({ mutationFn: () => api.backfillGatewayTelemetry(gatewayId, Number(days)), ...actionOptions })

  if (telemetry.isPending) return <Loading label="Loading telemetry" />
  if (telemetry.isError) {
    const text = telemetryError(telemetry.error)
    if (telemetry.error instanceof ApiError && telemetry.error.status === 409) {
      return (
        <Card className={styles.detailCard}>
          <Title3 as="h2">Telemetry</Title3>
          <Text>{text}</Text>
        </Card>
      )
    }
    return <ErrorState error={new Error(text)} title="Unable to load telemetry" />
  }

  const data: GatewayTelemetry = telemetry.data
  return (
    <Card className={`${styles.detailCard} ${styles.telemetryCard}`}>
      <div className={styles.apiHeader}>
        <div className={styles.apiHeaderText}>
          <Title3 as="h2">Telemetry</Title3>
          <Text size={200}>
            {data.ready ? 'This gateway is ready for usage analytics.' : 'Telemetry still needs attention.'}
          </Text>
          <Text size={200}>
            {data.workspaceId ? (
              <>Log Analytics workspace <span title={data.workspaceId}>{workspaceName(data.workspaceId)}</span></>
            ) : 'No Log Analytics workspace is linked yet.'}
          </Text>
        </div>
        <Badge color={data.ready ? 'success' : 'warning'}>{data.ready ? 'Ready' : 'Needs setup'}</Badge>
      </div>
      {message && (
        <MessageBar intent={message.includes('failed') || message.includes('lacks') ? 'error' : 'info'}>
          <MessageBarBody>{message}</MessageBarBody>
        </MessageBar>
      )}
      <div className={styles.telemetryActions}>
        <Button appearance="secondary" disabled={!data.canEnable || enable.isPending} onClick={() => enable.mutate()}>
          {enable.isPending ? 'Enabling…' : 'Enable API diagnostics'}
        </Button>
        <Button appearance="secondary" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          {refresh.isPending ? 'Refreshing…' : 'Refresh now'}
        </Button>
        <div className={styles.backfillActions}>
          <label className={styles.daysControl}>
            <span>Backfill days</span>
            <Input type="number" min={1} max={730} value={days} onChange={(event) => setDays(event.target.value)} />
          </label>
          <Button appearance="secondary" disabled={backfill.isPending} onClick={() => backfill.mutate()}>
            {backfill.isPending ? 'Starting…' : 'Backfill'}
          </Button>
        </div>
      </div>
      <div className="table-scroll">
        <table aria-label="Telemetry checks">
          <thead><tr><th>Check</th><th>Status</th><th>Message</th><th>Command</th></tr></thead>
          <tbody>
            {data.checks.map((check) => (
              <tr key={check.id}>
                <td>{check.title}</td>
                <td><Badge color={checkColor(check.status)}>{TELEMETRY_CHECK_STATUS_LABELS[check.status]}</Badge></td>
                <td>{check.detail}</td>
                <td>{check.command ? <details className={styles.technicalDetails}>
                  <summary>Recovery command</summary>
                  <code className={styles.command}>{check.command}</code>
                </details> : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Title3 as="h3">API diagnostics readiness</Title3>
      <div className="table-scroll">
        <table aria-label="API diagnostics readiness">
          <thead><tr><th>API</th><th>Kind</th><th>Published by MOSAIC</th><th>Gaps</th></tr></thead>
          <tbody>
            {data.apis.length === 0 ? (
              <tr><td colSpan={4}>MOSAIC governs no APIs on this gateway yet.</td></tr>
            ) : data.apis.map((item) => (
              <tr key={item.apiName}>
                <td>{item.displayName}<Text block size={200}>{item.apiName}</Text></td>
                <td>{item.kind === 'mcp' ? 'MCP server' : item.kind === 'pool' ? 'Model pool' : 'Model API'}</td>
                <td>{item.published ? 'Yes' : 'No'}</td>
                <td>{diagnosticReadiness(item)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Title3 as="h3">Rollups</Title3>
      {data.rollup ? (
        <div className={styles.rollupGrid}>
          <Text>Last success: {data.rollup.lastSuccessAt ? new Date(data.rollup.lastSuccessAt).toLocaleString() : 'Never'}</Text>
          <Text>Queried through: {data.rollup.queriedThrough ? new Date(data.rollup.queriedThrough).toLocaleString() : 'Never'}</Text>
          <Text>Lag: {data.rollup.lagMinutes == null ? 'unknown' : `${data.rollup.lagMinutes} min`}</Text>
          <Text>Backfill: {BACKFILL_STATUS_LABELS[data.rollup.backfillStatus]}{data.rollup.backfillNext ? ` · next ${data.rollup.backfillNext}` : ''}</Text>
          <Text>Rows written last run: {data.rollup.lastWritten}</Text>
          {data.rollup.lastError && <Text className={styles.syncError}>Last error: {data.rollup.lastError}</Text>}
        </div>
      ) : (
        <Text>MOSAIC has not created a rollup state for this gateway yet.</Text>
      )}
      <MessageBar>
        <MessageBarBody>
          <MessageBarTitle>Diagnostic settings are manual</MessageBarTitle>
          MOSAIC can create the Azure Monitor logger and API diagnostics for APIs it published, but it does not write Azure Monitor diagnostic settings. Use the az commands above when a check provides one.
        </MessageBarBody>
      </MessageBar>
    </Card>
  )
}

function ApisTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const apis = useQuery({
    queryKey: ['gateway-apis', gatewayId],
    queryFn: () => api.listGatewayApis(gatewayId),
  })
  const operations = useQuery({
    queryKey: ['gateway-operations', gatewayId],
    queryFn: () => api.listGatewayOperations(gatewayId),
  })

  if (apis.isPending) return <Loading label="Loading APIs" />
  if (apis.isError) return <ErrorState error={apis.error} />
  if (apis.data.length === 0) {
    return <EmptyState title="No APIs">Sync this gateway to load its APIs.</EmptyState>
  }

  return (
    <>
      {apis.data.map((item) => (
        <Card key={item.id} className={styles.apiCard}>
          <div className={styles.apiHeader}>
            <div>
              <Title3 as="h3">{item.displayName}</Title3>
              <Text size={200}>
                /{item.path} · {item.operationCount} endpoint
                {item.operationCount === 1 ? '' : 's'}
                {item.productNames.length > 0 && ` · in ${item.productNames.join(', ')}`}
              </Text>
            </div>
            <AiBadge kind={item.aiKind} />
          </div>
          {item.aiSignals.map((signal) => (
            <Text key={signal} block size={200}>
              {signal}
            </Text>
          ))}
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Method</th>
                  <th>Endpoint</th>
                  <th>Name</th>
                </tr>
              </thead>
              <tbody>
                {(operations.data ?? [])
                  .filter((operation) => operation.apiName === item.name)
                  .map((operation) => (
                    <tr key={operation.id}>
                      <td>{operation.method}</td>
                      <td>{operation.urlTemplate}</td>
                      <td>{operation.displayName}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </Card>
      ))}
    </>
  )
}

function McpServersTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const servers = useQuery({
    queryKey: ['gateway-mcp-servers', gatewayId],
    queryFn: () => api.listGatewayMcpServers(gatewayId),
  })

  if (servers.isPending) return <Loading label="Loading MCP servers" />
  if (servers.isError) return <ErrorState error={servers.error} />
  if (servers.data.length === 0) {
    return (
      <EmptyState title="No MCP servers">
        MOSAIC observed no MCP servers here. They also require an API Management service on a
        management API version that supports them.
      </EmptyState>
    )
  }

  return (
    <>
      {servers.data.map((server) => (
        <Card key={server.id} className={styles.apiCard}>
          <div className={styles.apiHeader}>
            <div>
              <Title3 as="h3">{server.displayName}</Title3>
              <Text size={200}>
                /{server.path} · {server.toolCount} tool{server.toolCount === 1 ? '' : 's'}
                {server.productNames.length > 0 && ` · in ${server.productNames.join(', ')}`}
              </Text>
            </div>
            <Badge appearance="tint" className={styles.aiBadge}>
              {server.kind === 'passthrough'
                ? `Passthrough · ${server.transportType === 'sse' ? 'SSE' : 'Streamable HTTP'}`
                : 'Backed by REST APIs'}
            </Badge>
          </div>
          {server.endpoints.length > 0 && (
            <Text block size={200}>
              Endpoints:{' '}
              {server.endpoints.map((endpoint) => `${endpoint.name} ${endpoint.uriTemplate}`).join(', ')}
            </Text>
          )}
          {server.tools.length > 0 && (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Tool</th>
                    <th>Description</th>
                    <th>Backing operation</th>
                  </tr>
                </thead>
                <tbody>
                  {server.tools.map((tool) => (
                    <tr key={tool.name}>
                      <td>{tool.displayName}</td>
                      <td>{tool.description ?? '—'}</td>
                      <td>
                        {tool.backingApiName
                          ? `${tool.backingApiName}/${tool.backingOperationName ?? ''}`
                          : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      ))}
    </>
  )
}

function ProductsTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const products = useQuery({
    queryKey: ['gateway-products', gatewayId],
    queryFn: () => api.listGatewayProducts(gatewayId),
  })

  if (products.isPending) return <Loading label="Loading products" />
  if (products.isError) return <ErrorState error={products.error} />
  if (products.data.length === 0) {
    return <EmptyState title="No products">This gateway groups no APIs into products.</EmptyState>
  }

  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>Product</th>
            <th>State</th>
            <th>Access</th>
            <th>APIs</th>
          </tr>
        </thead>
        <tbody>
          {products.data.map((product) => (
            <tr key={product.id}>
              <td>
                {product.displayName}
                {product.description && (
                  <Text block size={200}>
                    {product.description}
                  </Text>
                )}
              </td>
              <td>{product.state ?? 'unknown'}</td>
              <td>
                {product.subscriptionRequired ? 'Subscription required' : 'Open'}
                {product.approvalRequired ? ', approval required' : ''}
              </td>
              <td>{product.apiNames.join(', ') || 'None'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function SubscriptionsTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const subscriptions = useQuery({
    queryKey: ['gateway-subscriptions', gatewayId],
    queryFn: () => api.listGatewaySubscriptions(gatewayId),
  })

  if (subscriptions.isPending) return <Loading label="Loading subscriptions" />
  if (subscriptions.isError) return <ErrorState error={subscriptions.error} />
  if (subscriptions.data.length === 0) {
    return (
      <EmptyState title="No subscriptions">
        Nothing currently holds a key for this gateway.
      </EmptyState>
    )
  }

  return (
    <>
      <Text block>
        Subscriptions are how callers reach this gateway today. MOSAIC never reads subscription
        keys.
      </Text>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Subscription</th>
              <th>Applies to</th>
              <th>State</th>
              <th>Owner</th>
            </tr>
          </thead>
          <tbody>
            {subscriptions.data.map((subscription) => (
              <tr key={subscription.id}>
                <td>{subscription.displayName ?? subscription.name}</td>
                <td>
                  {subscription.scopeKind === 'allApis'
                    ? 'All APIs'
                    : `${subscription.scopeKind}: ${subscription.scopeName ?? 'unknown'}`}
                </td>
                <td>{subscription.state ?? 'unknown'}</td>
                <td>{subscription.ownerLabel ?? 'Unassigned'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

function IdentitiesTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const users = useQuery({
    queryKey: ['gateway-users', gatewayId],
    queryFn: () => api.listGatewayUsers(gatewayId),
  })
  const groups = useQuery({
    queryKey: ['gateway-groups', gatewayId],
    queryFn: () => api.listGatewayGroups(gatewayId),
  })

  if (users.isPending || groups.isPending) return <Loading label="Loading identities" />
  if (users.isError) return <ErrorState error={users.error} />
  if (groups.isError) return <ErrorState error={groups.error} />

  return (
    <>
      <Text block>
        These are gateway-local identities from API Management, not MOSAIC principals. MOSAIC
        governs access through Entra principals and subscriptions.
      </Text>
      <Title3 as="h3">Users</Title3>
      {users.data.length === 0 ? (
        <EmptyState title="No gateway users">
          This gateway has no developer-portal users.
        </EmptyState>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>User</th>
                <th>Email</th>
                <th>Entra object ID</th>
                <th>Groups</th>
              </tr>
            </thead>
            <tbody>
              {users.data.map((user) => (
                <tr key={user.id}>
                  <td>{user.displayName ?? user.name}</td>
                  <td>{user.email ?? '—'}</td>
                  <td>{user.entraObjectId ?? 'Not linked to Entra'}</td>
                  <td>{user.groupNames.join(', ') || 'None'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Title3 as="h3">Groups</Title3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Group</th>
              <th>Type</th>
            </tr>
          </thead>
          <tbody>
            {groups.data.map((group) => (
              <tr key={group.id}>
                <td>{group.displayName}</td>
                <td>{group.builtIn ? 'Built in' : (group.groupType ?? 'custom')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

function PoliciesTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const policies = useQuery({
    queryKey: ['gateway-policies', gatewayId],
    queryFn: () => api.getGatewayPolicies(gatewayId),
  })

  if (policies.isPending) return <Loading label="Loading policies" />
  if (policies.isError) return <ErrorState error={policies.error} />

  const { documents, fragments, recognizedCount, unrecognizedCount } = policies.data
  if (documents.length === 0 && fragments.length === 0) {
    return (
      <EmptyState title="No policies">
        Sync this gateway to read the rules that govern it.
      </EmptyState>
    )
  }

  return (
    <>
      <Text block>
        MOSAIC describes what each rule does. It never shows or stores the underlying policy
        markup, which can contain credentials.
      </Text>
      <Text block size={200}>
        {recognizedCount} rule{recognizedCount === 1 ? '' : 's'} understood,{' '}
        {unrecognizedCount} authored outside MOSAIC.
      </Text>
      {documents.map((document) => (
        <PolicyDocumentCard key={document.id} document={document} />
      ))}
      {fragments.length > 0 && <Title3 as="h3">Shared rule sets</Title3>}
      {fragments.map((fragment) => (
        <PolicyFragmentCard key={fragment.id} fragment={fragment} />
      ))}
    </>
  )
}

function BackendsTab({ gatewayId }: { gatewayId: string }) {
  const api = useMosaicApi()
  const backends = useQuery({
    queryKey: ['gateway-backends', gatewayId],
    queryFn: () => api.listGatewayBackends(gatewayId),
  })
  const namedValues = useQuery({
    queryKey: ['gateway-named-values', gatewayId],
    queryFn: () => api.listGatewayNamedValues(gatewayId),
  })

  if (backends.isPending || namedValues.isPending) return <Loading label="Loading backends" />
  if (backends.isError) return <ErrorState error={backends.error} />
  if (namedValues.isError) return <ErrorState error={namedValues.error} />

  return (
    <>
      <Title3 as="h3">Backends</Title3>
      {backends.data.length === 0 ? (
        <EmptyState title="No backends">
          This gateway routes directly to service URLs rather than named backends.
        </EmptyState>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Backend</th>
                <th>URL</th>
                <th>Kind</th>
              </tr>
            </thead>
            <tbody>
              {backends.data.map((backend) => (
                <tr key={backend.id}>
                  <td>{backend.title ?? backend.name}</td>
                  <td>{backend.url ?? '—'}</td>
                  <td>
                    <AiBadge kind={backend.aiKind} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Title3 as="h3">Named values</Title3>
      <Text block size={200}>
        MOSAIC records only the name and whether a value is a secret. Secret values are never read.
      </Text>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Secret</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {namedValues.data.map((value) => (
              <tr key={value.id}>
                <td>{value.displayName}</td>
                <td>{value.secret ? 'Yes' : 'No'}</td>
                <td>{value.keyVaultSecretIdentifier ? 'Key Vault' : 'Inline'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

export function GatewayDetailPage({ gatewayId: selectedGatewayId, embedded = false }: { gatewayId?: string; embedded?: boolean } = {}) {
  const { gatewayId: routeGatewayId = '' } = useParams()
  const gatewayId = selectedGatewayId ?? routeGatewayId
  return <GatewayDetail key={gatewayId} gatewayId={gatewayId} embedded={embedded} />
}

function GatewayDetail({ gatewayId, embedded }: { gatewayId: string; embedded: boolean }) {
  const api = useMosaicApi()
  const navigate = useNavigate()
  const location = useLocation()
  const returnTo = (location.state as { gatewayReturnTo?: string } | null)?.gatewayReturnTo
  const listUrl = returnTo === '/gateways' || returnTo?.startsWith('/gateways?')
    ? returnTo : `/gateways?selected=${encodeURIComponent(gatewayId)}`
  const queryClient = useQueryClient()
  const [tab] = usePageSection(gatewaySections, 'overview', embedded ? 'gatewayTab' : 'tab')
  const [, setParams] = useSearchParams()
  const workbench = useWorkbenchLocation({ section: embedded ? 'registered' : 'gateway-detail' })
  function setTab(value: string) {
    setParams((current) => {
      const next = new URLSearchParams(current)
      next.set(embedded ? 'gatewayTab' : 'tab', value)
      return next
    }, { preventScrollReset: true })
  }
  const [message, setMessage] = useState<string | null>(null)
  const [removing, setRemoving] = useState(false)
  const catalog = useEnvironmentCatalog()

  const gateway = useQuery({
    queryKey: ['gateway', gatewayId],
    queryFn: () => api.getGateway(gatewayId),
  })

  const sync = useMutation({
    mutationFn: () => api.syncGateway(gatewayId),
    onSuccess: () => queryClient.invalidateQueries(),
  })
  const recheck = useMutation({
    mutationFn: () => api.preflightGateway(gatewayId),
    onSuccess: (result) => {
      queryClient.setQueryData(['gateway', gatewayId], result)
      void queryClient.invalidateQueries({ queryKey: ['gateways'] })
    },
  })
  const remove = useMutation({
    mutationFn: () => api.deleteGateway(gatewayId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['gateways'] })
      void queryClient.invalidateQueries({ queryKey: ['gateway-suggestions'] })
      if (embedded) workbench.close(null)
      else {
        const next = new URLSearchParams(listUrl.split('?')[1])
        next.delete('selected')
        next.delete('mode')
        next.delete('workbench')
        navigate({ pathname: '/gateways', search: `?${next}` }, { replace: true })
      }
    },
  })

  if (gateway.isPending) return <Loading label="Loading gateway" />
  if (gateway.isError) return <div className={styles.page}>
    {embedded ? <Button onClick={() => workbench.close()}>Back to gateways</Button>
      : <Link className={styles.backLink} to={listUrl}>← Back to gateways</Link>}
    <ErrorState error={gateway.error} />
  </div>

  if (workbench.mode === 'edit') return <GatewayRecordEditor gateway={gateway.data}
    onClose={() => workbench.close()} onSaved={() => { setMessage('Updated the MOSAIC gateway record.'); workbench.close(gatewayId) }} />

  return (
    <div className={styles.page}>
      {!embedded && <Link className={styles.backLink} to={listUrl}>
        ← Back to gateways
      </Link>}
      <PageHeader
        title={gateway.data.name}
        description={`${gateway.data.serviceName} · ${
          MANAGEMENT_MODE_LABELS[gateway.data.managementMode]
        } mode`}
        actions={
          <div className={styles.headerActions}>
            <GatewayStatusBadge status={gateway.data.status} />
            <EnvironmentBadge azureCloud={gateway.data.azureCloud ?? 'commercial'} environment={gateway.data.environment} catalog={catalog.data} />
            <Menu>
              <MenuTrigger disableButtonEnhancement>
                <MenuButton appearance="secondary" disabled={!gateway.data.lastSyncedAt}>
                  Import
                </MenuButton>
              </MenuTrigger>
              <MenuPopover>
                <MenuList>
                  {/* Every entry hands off to the section that owns the resource, so the import
                      workflow is the same wherever an administrator starts it. */}
                  <MenuItem onClick={() => navigate(`/models?import=${gatewayId}`)}>
                    Model APIs
                  </MenuItem>
                  <MenuItem onClick={() => navigate(`/mcps?import=${gatewayId}`)}>
                    MCP servers
                  </MenuItem>
                  <MenuItem onClick={() => navigate(`/apis?import=${gatewayId}`)}>
                    APIs
                  </MenuItem>
                </MenuList>
              </MenuPopover>
            </Menu>
            <Button
              appearance="primary"
              onClick={() => sync.mutate()}
              disabled={sync.isPending || !gateway.data.access.canRead}
            >
              {sync.isPending ? 'Syncing…' : 'Sync now'}
            </Button>
            <RowActions label={`More actions for ${gateway.data.name}`}
              primary={<Button aria-label="Check gateway access" disabled={recheck.isPending} onClick={() => recheck.mutate()}>
                {recheck.isPending ? 'Checking access…' : 'Check access'}</Button>}
              actions={[{ label: 'Edit', onClick: () => workbench.open('edit', gatewayId) }]}
              destructiveActions={[{ label: 'Remove MOSAIC record', disabled: remove.isPending, onClick: () => setRemoving(true) }]} />
            {embedded && <Link className={styles.backLink} to={`/gateways/${gatewayId}`}
              state={{ gatewayReturnTo: `${location.pathname}${location.search}` }}>Open full detail</Link>}
          </div>
        }
      />
      {gateway.data.lastSyncError && (
        <Text block size={200} className={styles.syncError}>
          Last sync reported: {gateway.data.lastSyncError}
        </Text>
      )}
      {message && <Text block size={200} className={styles.syncError}>{message}</Text>}
      {sync.isError && <ErrorState error={sync.error} title="MOSAIC couldn’t sync the gateway" />}
      {recheck.isError && <ErrorState error={recheck.error} title="MOSAIC couldn’t check access" />}

      <EnvironmentFindings gatewayId={gatewayId} hideWhenEmpty />
      <GatewayNotificationRun gatewayId={gatewayId} />
      <SectionLayout label="Gateway" sections={gatewaySections} active={tab} onSelect={setTab} orientation={embedded ? 'horizontal' : 'vertical'}>
      <div className={styles.tabPanel}>
        {tab !== 'overview' && <Text block size={200} className={styles.muted}>Read-only · Synced from APIM. Import records governance in MOSAIC; it does not edit this inventory.</Text>}
        {tab === 'overview' && (
          <>
            <Overview gateway={gateway.data} onEdit={() => workbench.open('edit', gatewayId)} />
            <TelemetrySection gatewayId={gatewayId} />
            <PublishedModelsSection gatewayId={gatewayId} />
          </>
        )}
        {tab === 'apis' && <ApisTab gatewayId={gatewayId} />}
        {tab === 'mcpServers' && <McpServersTab gatewayId={gatewayId} />}
        {tab === 'products' && <ProductsTab gatewayId={gatewayId} />}
        {tab === 'subscriptions' && <SubscriptionsTab gatewayId={gatewayId} />}
        {tab === 'identities' && <IdentitiesTab gatewayId={gatewayId} />}
        {tab === 'policies' && <PoliciesTab gatewayId={gatewayId} />}
        {tab === 'backends' && <BackendsTab gatewayId={gatewayId} />}
      </div>
      </SectionLayout>
      <RemovalDialog open={removing} title={`Remove ${gateway.data.name}?`} confirmLabel="Remove MOSAIC record"
        refusalTitle="MOSAIC didn't remove this gateway record"
        pending={remove.isPending} error={remove.error} onConfirm={() => remove.mutate()}
        onCancel={() => { setRemoving(false); remove.reset() }}>
        Removing this record deletes only what MOSAIC stored about it. The API Management service itself is never modified.
      </RemovalDialog>
    </div>
  )
}
