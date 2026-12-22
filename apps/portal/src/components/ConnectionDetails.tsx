import { useMsal } from '@azure/msal-react'
import {
  Badge,
  Button,
  MessageBar,
  MessageBarActions,
  MessageBarBody,
  MessageBarTitle,
  Spinner,
  Text,
  useAnnounce,
} from '@fluentui/react-components'
import { ChevronDownRegular, ChevronUpRegular, CopyRegular } from '@fluentui/react-icons'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { usePortalApi } from '../api'
import {
  buildSamples,
  buildTokenSample,
  connectionProblem,
  describeConnectionRuntime,
  governmentReadiness,
  isClientError,
  operationUrl,
} from '../connection-format'
import {
  describeEnforcementLimits,
  describeRequestLimits,
  describeTokenLimits,
  isSecurityGroupGrant,
} from '../entitlement-format'
import { useFocusHandoff, useFocusHandoffSource, type FocusHandoff } from '../focus-handoff'
import { runtimeConfig } from '../runtime-config'
import { isAutomaticAccess } from '../portal-access'
import type { Entitlement, McpConnection, ModelConnection, ResolvedEntitlement } from '../types'
import { CostCenterHeaderInfo } from './CostCenterHeaderInfo'
import { KeyReveal } from './KeyReveal'
import { CloudBadge } from './CloudBadge'

/** Expandable connection panel for one model grant. Nothing is fetched until it is opened. */
export function ConnectionDetails({ resolved }: { resolved: ResolvedEntitlement }) {
  const [expanded, setExpanded] = useState(false)
  const panelId = useId()
  // MOSAIC groups live only in MOSAIC and the gateway never enforces them, so there's nothing to
  // connect with; the API answers 404 for them.
  const mosaicGroup = resolved.via === 'group' || resolved.entitlement.subject.kind === 'group'
  const securityGroup = isSecurityGroupGrant(resolved)
  const resourceKind = resolved.entitlement.resource.kind === 'mcpServer' ? 'mcpServer' : 'modelApi'

  return (
    <div className="connection-details">
      <Button
        appearance="secondary"
        icon={expanded ? <ChevronUpRegular /> : <ChevronDownRegular />}
        iconPosition="after"
        aria-expanded={expanded}
        aria-controls={expanded ? panelId : undefined}
        onClick={() => setExpanded((open) => !open)}
      >
        Connection details
      </Button>
      {expanded && (
        <div id={panelId} className="connection-panel">
          {mosaicGroup && !securityGroup ? (
            <GroupGrantNotice resourceKind={resourceKind} />
          ) : (
            <DirectGrantConnection entitlement={resolved.entitlement}
              allowPersonalKey={!isAutomaticAccess(resolved) && resolved.entitlement.subject.kind === 'user'} />
          )}
        </div>
      )}
    </div>
  )
}

function CostCenterHeaderSection({
  connection,
  kind,
}: {
  connection: ModelConnection | McpConnection
  kind: 'modelApi' | 'mcpServer'
}) {
  const headingId = useId()
  if (!connection.costCenter || !connection.costCenterHeader || connection.azureCloud === 'government') return null
  // The code samples below use a key when keys are accepted, and a key needs no header, so the
  // token call that does is shown here.
  const model = kind === 'modelApi' ? (connection as ModelConnection) : null
  const tokenCurl =
    model && buildSamples(model)?.credential === 'key'
      ? (buildSamples(model, { credential: 'token' })?.curl ?? null)
      : null
  const resource = kind === 'mcpServer' ? 'MCP server' : 'model'
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <div className="header-info-heading">
        <h3 id={headingId}>Cost center header</h3>
        <CostCenterHeaderInfo attribution={connection.attribution} resource={resource} />
      </div>
      <dl className="fact-list">
        <div>
          <dt>Header name</dt>
          <dd><CopyableCode value={connection.costCenterHeader} label="cost center header name" /></dd>
        </div>
        <div>
          <dt>Header value</dt>
          <dd><CopyableCode value={connection.costCenter.code} label="cost center header value" /></dd>
        </div>
      </dl>
      <Text as="p" size={200} className="connection-note">
        This grant charges {connection.costCenter.name}.{' '}
        {connection.attribution?.header === 'ignored' ? (
          'The gateway ignores the header for you and chooses the cost center itself.'
        ) : (
          <>
            Send{' '}
            <code className="nowrap">{connection.costCenterHeader}: {connection.costCenter.code}</code>{' '}
            with your Microsoft Entra token to charge a call here. The header is{' '}
            {connection.attribution?.header === 'required' ? 'required' : 'optional'}.
          </>
        )}
        {kind === 'modelApi' && ' A key always charges its own grant, so a key needs no header.'}
      </Text>
      {tokenCurl && (
        <>
          <h4>curl with a Microsoft Entra token</h4>
          <pre className="header-sample"><code>{tokenCurl}</code></pre>
          <div className="key-actions">
            <CopyButton value={tokenCurl} label="curl with the cost center header" />
          </div>
        </>
      )}
      {kind === 'modelApi' ? (
        <>
          <Text as="p" size={200} className="connection-note">
            Responses say what's left of the limits that applied, when they apply:
          </Text>
          <ul className="header-list">
            <li><code>x-mosaic-remaining-tokens</code> Your tokens this minute</li>
            <li><code>x-mosaic-remaining-quota-tokens</code> Your token quota</li>
            <li><code>x-mosaic-remaining-calls</code> Your calls in this rate window</li>
            <li>
              <code>x-mosaic-cost-center-remaining-quota-tokens</code> The cost center's pooled
              tokens this month, shared with everyone who charges it
            </li>
          </ul>
        </>
      ) : (
        <Text as="p" size={200} className="connection-note">
          When your grant has a rate limit, responses carry{' '}
          <code className="nowrap">x-mosaic-remaining-calls</code>, the calls left in the current
          window.
        </Text>
      )}
    </section>
  )
}

function GroupGrantNotice({ resourceKind }: { resourceKind: 'modelApi' | 'mcpServer' }) {
  if (resourceKind === 'mcpServer') {
    return (
      <MessageBar intent="info">
        <MessageBarBody>
          <MessageBarTitle>Connection details are for direct and Entra group grants</MessageBarTitle>
          You have this access through a MOSAIC group, which the gateway doesn&apos;t enforce. Ask
          an administrator for a direct grant, or a grant to a Microsoft Entra security group
          you&apos;re in, if you need to call this MCP server.
        </MessageBarBody>
      </MessageBar>
    )
  }
  return (
    <MessageBar intent="info">
      <MessageBarBody>
        <MessageBarTitle>Credentials are issued for direct grants only</MessageBarTitle>
        You have this access through a group. MOSAIC does not issue keys or connection details for
        group grants yet. Ask an administrator for a direct grant if you need to call this model.
      </MessageBarBody>
    </MessageBar>
  )
}

function DirectGrantConnection({ entitlement, allowPersonalKey }: { entitlement: Entitlement; allowPersonalKey: boolean }) {
  const api = usePortalApi()
  const { accounts } = useMsal()
  const location = useLocation()
  const account = accounts[0]
  const resourceKind: 'modelApi' | 'mcpServer' =
    entitlement.resource.kind === 'mcpServer' ? 'mcpServer' : 'modelApi'
  const identity = `${runtimeConfig.authMode}:${account?.homeAccountId ?? ''}:${account?.tenantId ?? ''}:${account?.localAccountId ?? ''}`
  const connection = useQuery<ModelConnection | McpConnection>({
    queryKey: ['portal', 'connection', resourceKind, identity, entitlement.id],
    queryFn: () =>
      resourceKind === 'mcpServer'
        ? api.getMcpConnection(entitlement.id)
        : api.getMyEntitlementConnection(entitlement.id),
    // A 4xx answer describes the grant's state; asking again will not change it.
    retry: (failureCount, error) => !isClientError(error) && failureCount < 1,
  })
  // Keeps keyboard focus in the panel when a reload replaces the part of it that held focus.
  const focusHandoff = useFocusHandoffSource()

  if (connection.isPending) {
    return <Spinner size="small" label="Loading connection details" />
  }
  if (connection.isError) {
    return (
      <ConnectionError
        error={connection.error}
        onRetry={() => void connection.refetch()}
        focusHandoff={focusHandoff}
        resourceKind={resourceKind}
      />
    )
  }

  const info = connection.data
  if (resourceKind === 'mcpServer') {
    const mcp = info as McpConnection
    return <>
      <McpConnectionPanel connection={mcp} focusHandoff={focusHandoff} />
      {allowPersonalKey && mcp.azureCloud === 'government' && <KeyReveal
        key={[identity, location.key, entitlement.id, entitlement.updatedAt, mcp.runtime?.status,
          mcp.runtime?.keyState, mcp.runtime?.subscriptionName, mcp.keyExists].join('|')}
        entitlementId={entitlement.id} connection={mcp}
        onConflict={() => void connection.refetch()} focusHandoff={focusHandoff} />}
    </>
  }
  const model = info as ModelConnection
  // Any change to who is signed in, the route, the grant, or its applied state discards a key.
  const keySession = [
    identity,
    location.key,
    entitlement.id,
    entitlement.updatedAt,
    model.entitlementId,
    model.publicationId,
    model.runtime?.status ?? 'none',
    model.runtime?.subscriptionName ?? '',
    String(model.appliedMethods?.keysEnabled),
    String(model.runtime?.appliedMethods?.keysEnabled),
    String(model.keysAvailable),
    String(model.keysAllowedByCostCenter),
    String(model.keyExists),
    model.runtime?.keyState ?? '',
  ].join('|')

  return (
    <>
      <RuntimeSummary connection={model} focusHandoff={focusHandoff} />
      <EndpointSection connection={model} />
      <CostCenterHeaderSection connection={model} kind="modelApi" />
      <AuthenticationSection connection={model} />
      {!allowPersonalKey && <Text as="p" className="connection-note">Access granted to a group uses Microsoft Entra sign-in only, so there&apos;s no key. Sign in with your own account to get a token.</Text>}
      {allowPersonalKey && <KeyReveal
        key={keySession}
        entitlementId={entitlement.id}
        connection={model}
        onConflict={() => void connection.refetch()}
        focusHandoff={focusHandoff}
      />}
      <SamplesSection connection={model} />
      <LimitsSection connection={model} />
    </>
  )
}

function ConnectionError({
  error,
  onRetry,
  focusHandoff,
  resourceKind = 'modelApi',
}: {
  error: Error
  onRetry: () => void
  focusHandoff: FocusHandoff
  resourceKind?: 'modelApi' | 'mcpServer'
}) {
  const bar = useRef<HTMLDivElement | null>(null)
  const retry = useRef<HTMLButtonElement | HTMLAnchorElement | null>(null)
  useFocusHandoff(focusHandoff, bar, retry, bar)
  const problem = connectionProblem(error, resourceKind)
  return (
    <MessageBar intent="error" ref={bar} tabIndex={-1}>
      <MessageBarBody>
        <MessageBarTitle>{problem.title}</MessageBarTitle>
        {problem.message}
      </MessageBarBody>
      {!isClientError(error) && (
        <MessageBarActions>
          <Button ref={retry} onClick={onRetry}>
            Try again
          </Button>
        </MessageBarActions>
      )}
    </MessageBar>
  )
}

function McpConnectionPanel({
  connection,
  focusHandoff,
}: {
  connection: McpConnection
  focusHandoff: FocusHandoff
}) {
  const summary = useRef<HTMLDivElement | null>(null)
  useFocusHandoff(focusHandoff, summary, summary)
  const government = connection.azureCloud === 'government'
  const readiness = government ? governmentReadiness(connection) : null
  return (
    <>
      <div className="connection-status" ref={summary} tabIndex={-1}>
        <Badge appearance={connection.enforced ? 'filled' : 'tint'}>
          {readiness?.label ?? (connection.enforced ? 'Enforced by the gateway' : 'Recorded, not enforced')}
        </Badge>
        <CloudBadge cloud={connection.azureCloud} />
        <Text>{readiness?.explanation ?? connection.statusMessage}</Text>
        {!government && connection.runtime?.error && (
          <MessageBar intent="warning" className="connection-status-error">
            <MessageBarBody>
              <MessageBarTitle>Last gateway error</MessageBarTitle>
              {connection.runtime.error}
            </MessageBarBody>
          </MessageBar>
        )}
      </div>
      <McpEndpointSection connection={connection} />
      {/* Only MOSAIC's applied policy reads the header and strips it before the server sees it. */}
      {connection.enforced && !government && <CostCenterHeaderSection connection={connection} kind="mcpServer" />}
      <McpAuthenticationSection connection={connection} />
      <McpLimitsSection connection={connection} />
      <McpAdvancedSection connection={connection} />
    </>
  )
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [notice, setNotice] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const { announce } = useAnnounce()
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  async function copy() {
    setAttempt((current) => current + 1)
    setNotice(null)
    setFailed(false)
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable')
      await navigator.clipboard.writeText(value)
      if (!mounted.current) return
      setNotice(`${label} copied.`)
      announce(`${label} copied.`, { polite: true })
    } catch {
      if (mounted.current) setFailed(true)
    }
  }
  return (
    <>
      <Button icon={<CopyRegular />} onClick={() => void copy()}>
        Copy {label}
      </Button>
      <Text as="span" size={200} className="key-status">
        {notice}
      </Text>
      {failed && (
        <MessageBar key={attempt} intent="warning" politeness="polite">
          <MessageBarBody>
            Could not copy {label.toLowerCase()}. Your browser may require clipboard permission; copy it
            manually or try again.
          </MessageBarBody>
        </MessageBar>
      )}
    </>
  )
}

function CopyableCode({ value, label }: { value: string; label: string }) {
  return (
    <div className="copyable-value">
      <code>{value}</code>
      <div className="key-actions">
        <CopyButton key={`${label}:${value}`} value={value} label={label} />
      </div>
    </div>
  )
}

function mcpSnippet(connection: McpConnection) {
  if (!connection.serverUrl) return null
  // A server MOSAIC doesn't enforce would receive the header itself, so it's sent only where
  // MOSAIC's applied policy reads and removes it.
  const government = connection.azureCloud === 'government'
  const headers = government
    ? { [connection.subscriptionHeader ?? 'Ocp-Apim-Subscription-Key']: '${input:mosaic-key}' }
    :
    connection.enforced && connection.costCenter && connection.costCenterHeader
      ? { [connection.costCenterHeader]: connection.costCenter.code }
      : undefined
  return JSON.stringify(
    {
      ...(government ? { inputs: [{ id: 'mosaic-key', type: 'promptString', description: 'MOSAIC subscription key', password: true }] } : {}),
      servers: {
        [connection.displayName]: {
          type: 'http',
          url: connection.serverUrl,
          ...(headers ? { headers } : {}),
        },
      },
    },
    null,
    2,
  )
}

function McpEndpointSection({ connection }: { connection: McpConnection }) {
  const headingId = useId()
  const snippet = mcpSnippet(connection)
  const showVsCode =
    Boolean(snippet) &&
    (connection.azureCloud === 'government' || connection.principalKind === 'user' ||
      connection.principalKind === 'agentUser' ||
      connection.principalKind === 'securityGroup' ||
      Boolean(connection.delegatedScope))
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Server</h3>
      {connection.selfHosted && <Text as="p">
        Connect from a network that can reach the self-hosted gateway. Tools use the server’s
        gateway; there is no Azure fallback.
      </Text>}
      <dl className="fact-list">
        <div>
          <dt>Server URL</dt>
          <dd>
            {connection.serverUrl ? (
              <CopyableCode value={connection.serverUrl} label="Server URL" />
            ) : (
              "The gateway URL isn't known yet."
            )}
          </dd>
        </div>
        <div>
          <dt>Transport</dt>
          <dd>{connection.transport}</dd>
        </div>
      </dl>
      {showVsCode && snippet && (
        <>
          <h4>VS Code</h4>
          <Text as="p" size={200} className="connection-note">
            {connection.azureCloud === 'government'
              ? <>Add this entry to <code>.vscode/mcp.json</code>. Use a client that supports custom headers and secure input; enter your key only when prompted. No Government account linking or OAuth sign-in is used.</>
              : <>Add this entry to <code>.vscode/mcp.json</code>. VS Code signs in with Microsoft Entra
            ID and discovers the resource metadata from the server URL. Your tenant may need an
            administrator to consent to{' '}
            {connection.delegatedScope ? <code>{connection.delegatedScope}</code> : 'the delegated scope'}.</>}
          </Text>
          <pre className="code-sample"><code>{snippet}</code></pre>
          <div className="key-actions">
            <CopyButton value={snippet} label="VS Code snippet" />
          </div>
        </>
      )}
    </section>
  )
}

function McpAuthenticationSection({ connection }: { connection: McpConnection }) {
  const headingId = useId()
  if (connection.azureCloud === 'government') return <GovernmentAuthentication />
  const isAppCaller =
    connection.principalKind === 'agentIdentity' ||
    connection.principalKind === 'servicePrincipal' ||
    connection.principalKind === 'managedIdentity'
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Authentication</h3>
      <dl className="fact-list">
        <div>
          <dt>Tenant ID</dt>
          <dd><code>{connection.tenantId}</code></dd>
        </div>
        {connection.entraAudience && (
          <div>
            <dt>Audience</dt>
            <dd><code>{connection.entraAudience}</code></dd>
          </div>
        )}
        {connection.delegatedScope && (
          <div>
            <dt>Delegated scope</dt>
            <dd><code>{connection.delegatedScope}</code></dd>
          </div>
        )}
        {connection.applicationScope && (
          <div>
            <dt>Application scope</dt>
            <dd><code>{connection.applicationScope}</code></dd>
          </div>
        )}
        {connection.requiredAppRole && (
          <div>
            <dt>Required app role</dt>
            <dd><code>{connection.requiredAppRole}</code></dd>
          </div>
        )}
        {connection.clientId && (
          <div>
            <dt>Client ID</dt>
            <dd><code>{connection.clientId}</code></dd>
          </div>
        )}
      </dl>
      {connection.principalKind === 'agentUser' && connection.clientId && (
        <Text as="p" size={200} className="connection-note">
          This is the parent agent identity client ID. Use it when the agent user signs in for the
          delegated scope.
        </Text>
      )}
      {(isAppCaller || connection.applicationScope || connection.requiredAppRole) && (
        <Text as="p" size={200} className="connection-note">
          Agent identities and applications request the application scope with client credentials.
          Assign <code>{connection.requiredAppRole ?? 'Mcp.Invoke.Application'}</code> to the agent,
          application, or agent blueprint before it calls this server.
        </Text>
      )}
      {(connection.viaGroupId || connection.principalKind === 'securityGroup') && (
        <MessageBar intent="info">
          <MessageBarBody>
            <MessageBarTitle>Access is via group</MessageBarTitle>
            {connection.viaGroupName ?? connection.viaGroupId ?? 'This group'} grants this access.
            Each member gets the group&apos;s limits separately. App roles are not inherited through
            groups, so agents and apps need the required app role assigned directly or through their
            blueprint.
          </MessageBarBody>
        </MessageBar>
      )}
    </section>
  )
}

function McpLimitsSection({ connection }: { connection: McpConnection }) {
  const headingId = useId()
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Call limits</h3>
      <ul className="plain-list">
        {describeRequestLimits(connection.limits).map((limit) => (
          <li key={limit}>{limit}</li>
        ))}
      </ul>
      <Text as="p" size={200} className="connection-note">
        MCP grants are limited by calls, not tokens.
      </Text>
    </section>
  )
}

function McpAdvancedSection({ connection }: { connection: McpConnection }) {
  const headingId = useId()
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <details>
        <summary id={headingId}>Advanced details</summary>
        <dl className="fact-list">
          <div>
            <dt>Resource metadata URL</dt>
            <dd>
              {connection.resourceMetadataUrl ? (
                <CopyableCode value={connection.resourceMetadataUrl} label="Resource metadata URL" />
              ) : (
                connection.azureCloud === 'government' ? 'Not applicable for key-only access' : 'Not available yet'
              )}
            </dd>
          </div>
          <div>
            <dt>MCP server ID</dt>
            <dd><code>{connection.mcpServerId}</code></dd>
          </div>
          {connection.publicationId && (
            <div>
              <dt>Publication ID</dt>
              <dd><code>{connection.publicationId}</code></dd>
            </div>
          )}
        </dl>
      </details>
    </section>
  )
}

function RuntimeSummary({
  connection,
  focusHandoff,
}: {
  connection: ModelConnection
  focusHandoff: FocusHandoff
}) {
  const summary = useRef<HTMLDivElement | null>(null)
  useFocusHandoff(focusHandoff, summary, summary)
  const runtime = connection.azureCloud === 'government'
    ? governmentReadiness(connection) : describeConnectionRuntime(connection.runtime)
  return (
    <div className="connection-status" ref={summary} tabIndex={-1}>
      <Badge appearance={runtime.applied ? 'filled' : 'tint'}>{runtime.label}</Badge>
      <CloudBadge cloud={connection.azureCloud} />
      <Text>{runtime.explanation}</Text>
    </div>
  )
}

function EndpointSection({ connection }: { connection: ModelConnection }) {
  const headingId = useId()
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Endpoint</h3>
      {connection.selfHosted && <Text as="p">Use the self-hosted ingress from an approved network. There is no Azure gateway fallback.</Text>}
      <dl className="fact-list">
        <div>
          <dt>Base URL</dt>
          <dd><code>{connection.endpoint}</code></dd>
        </div>
        {connection.apiVersion && <div><dt>API version</dt><dd><code>{connection.apiVersion}</code></dd></div>}
        <div>
          {/* A pool model has no one deployment: callers send the model's name. */}
          <dt>{connection.poolModelId ? 'Model' : 'Deployment'}</dt>
          <dd><code>{connection.deploymentName}</code></dd>
        </div>
        {connection.keysAvailable !== false && (
          <div>
            <dt>Key header</dt>
            <dd><code>{connection.subscriptionHeader}</code></dd>
          </div>
        )}
      </dl>
      <h4>Operations</h4>
      {connection.operations.length > 0 ? (
        <ul className="operation-list">
          {connection.operations.map((operation) => (
            <li key={`${operation.name}:${operation.method}:${operation.path}`}>
              <span className="operation-method">{operation.method.toUpperCase()}</span>
              <code>{operationUrl(connection.endpoint, operation.path)}{connection.apiVersion ? `?api-version=${connection.apiVersion}` : ''}</code>
              <span className="operation-name">{operation.name}</span>
            </li>
          ))}
        </ul>
      ) : (
        <Text as="p">No operations are published for this model.</Text>
      )}
    </section>
  )
}

function AuthenticationSection({ connection }: { connection: ModelConnection }) {
  const headingId = useId()
  if (connection.azureCloud === 'government') return <GovernmentAuthentication />
  const methods = connection.appliedMethods
  const keysAccepted = connection.keysAvailable === false ? false : methods?.keysEnabled
  const groupGrant = connection.principalKind === 'securityGroup' || connection.keysAvailable === false
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Authentication</h3>
      {methods ? (
        <dl className="fact-list">
          <div>
            <dt>Subscription key</dt>
            <dd>{keysAccepted ? 'Accepted' : 'Not accepted'}</dd>
          </div>
          <div>
            <dt>Microsoft Entra ID token</dt>
            <dd>{methods.entraEnabled ? 'Accepted' : 'Not accepted'}</dd>
          </div>
        </dl>
      ) : (
        <Text as="p">
          No access methods are applied yet. APIM accepts no credentials for this model until an
          administrator applies governed access.
        </Text>
      )}
      {methods && !methods.keysEnabled && !methods.entraEnabled && (
        <Text as="p">Both methods are turned off, so APIM denies every call to this model.</Text>
      )}
      {methods?.entraEnabled && (
        <>
          <h4>Microsoft Entra ID</h4>
          <dl className="fact-list">
            <div>
              <dt>Tenant ID</dt>
              <dd><code>{connection.tenantId}</code></dd>
            </div>
            {connection.entraClientId && (
              <div>
                <dt>Client ID</dt>
                <dd><code>{connection.entraClientId}</code></dd>
              </div>
            )}
            <div>
              <dt>Scope</dt>
              <dd>{connection.entraScope ? <code>{connection.entraScope}</code> : 'Not configured'}</dd>
            </div>
            <div>
              <dt>Audience</dt>
              <dd>{connection.entraAudience ? <code>{connection.entraAudience}</code> : 'Not configured'}</dd>
            </div>
          </dl>
          <Text as="p" size={200} className="connection-note">
            {connection.entraClientId
              ? 'Sign in with the client ID above and request the scope to get an access token.'
              : 'Request an access token for the scope above.'}{' '}
            Send it as a bearer token; your portal sign-in is not a model token.
          </Text>
          {groupGrant && (connection.entraApplicationScope || connection.requiredAppRole) && (
            <details className="connection-note">
              <summary>Agents and apps in this group</summary>
              <Text as="p" size={200}>
                Request the application scope
                {connection.entraApplicationScope ? (
                  <>
                    {' '}<code>{connection.entraApplicationScope}</code>
                  </>
                ) : (
                  ' configured for this model'
                )}
                {connection.requiredAppRole ? (
                  <>
                    {' '}and make sure <code>{connection.requiredAppRole}</code> is assigned to the
                    agent or app itself.
                  </>
                ) : (
                  ' and make sure the required app role is assigned to the agent or app itself.'
                )}
              </Text>
            </details>
          )}
          {!connection.entraClientId && (
            <Text as="p" size={200} className="connection-note">
              MOSAIC has no client ID for you to sign in with for this grant. Ask an administrator
              which client ID to use, or to reapply this model's access.
            </Text>
          )}
        </>
      )}
    </section>
  )
}

function GovernmentAuthentication() {
  return <section className="connection-section" aria-label="Azure Government authentication">
    <h3>Authentication</h3>
    <Text as="p">Azure Government uses your grant&apos;s subscription key only. Your commercial
      MOSAIC sign-in is for this portal, not for gateway calls. Do not send a commercial bearer token.</Text>
    <Text as="p" size={200} className="connection-note">Your client must reach the gateway&apos;s network,
      including any required VPN or private endpoint. A key does not provide network connectivity.
      Keep keys in secure storage and rotate them if exposed; calls are attributed to the key holder,
      not a verified Government user identity.</Text>
  </section>
}

function SamplesSection({ connection }: { connection: ModelConnection }) {
  const headingId = useId()
  const methods = connection.appliedMethods
  const samples = buildSamples(connection)
  const tokenSample = buildTokenSample(connection)
  const keysAccepted = connection.keysAvailable === false ? false : methods?.keysEnabled
  const tokenBlock = tokenSample && (
    <>
      <h4>Get a token (Python)</h4>
      <Text as="p" size={200} className="connection-note">
        Signs you in with a device code and prints an access token for the scope above. Install{' '}
        <code>msal</code>, save this as <code>get_token.py</code>, and run{' '}
        <code>export MOSAIC_ACCESS_TOKEN="$(python get_token.py)"</code>. Tokens expire after
        about an hour.
      </Text>
      <pre className="code-sample"><code>{tokenSample}</code></pre>
    </>
  )
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Code samples</h3>
      {samples ? (
        <>
          <Text as="p" size={200} className="connection-note">
            {samples.credential === 'key' ? (
              <>Set <code>MOSAIC_API_KEY</code> to a key shown above</>
            ) : (
              <>Set <code>MOSAIC_ACCESS_TOKEN</code> to an access token for the scope above</>
            )}
            {!samples.asksForApiVersion ? (
              '.'
            ) : (
              <>
                {' '}and <code>MOSAIC_API_VERSION</code> to an API version{' '}
                {connection.poolModelId ? 'the model' : 'your deployment'} supports.
              </>
            )}
            {' '}Samples use placeholders and never include your key.
          </Text>
          {connection.apiShape === 'openAiChat' && (
            <Text as="p" size={200} className="connection-note">
              {methods?.entraEnabled && (
                <>
                  With an OpenAI SDK, use <code>{operationUrl(connection.endpoint, 'v1')}</code> as the
                  base URL and pass a token as <code>api_key</code>.{' '}
                </>
              )}
              When you stream, set <code>stream_options.include_usage</code> so your usage is counted
              exactly.
            </Text>
          )}
          {samples.kind === 'messages' && (
            <Text as="p" size={200} className="connection-note">
              This model uses the Anthropic Messages API, which takes no API version. The gateway
              adds the <code>anthropic-version</code> header when a request omits it. With an
              Anthropic SDK, use <code>{operationUrl(connection.endpoint, 'anthropic')}</code> as the
              base URL
              {keysAccepted && (
                <>
                  . The gateway removes <code>x-api-key</code>, so send a key in the{' '}
                  <code>{connection.subscriptionHeader}</code> header
                </>
              )}
              {methods?.entraEnabled && (
                <>
                  {keysAccepted ? ', or' : ' and'} pass a token as <code>auth_token</code>
                </>
              )}
              .
            </Text>
          )}
          {samples.credential === 'key' && methods?.entraEnabled && (
            <Text as="p" size={200} className="connection-note">
              To use a token instead, replace the key header with{' '}
              <code>Authorization: Bearer $MOSAIC_ACCESS_TOKEN</code>. Send one credential per
              request; if you send both, both must be valid.
            </Text>
          )}
          {samples.credential === 'token' && tokenBlock}
          <h4>curl (bash)</h4>
          <pre className="code-sample"><code>{samples.curl}</code></pre>
          <h4>Python</h4>
          <pre className="code-sample"><code>{samples.python}</code></pre>
          {samples.credential === 'key' && tokenBlock}
        </>
      ) : (
        <>
          <Text as="p">
            {!methods
              ? 'Samples appear after governed access is applied to this model.'
              : !methods.keysEnabled && !methods.entraEnabled
                ? 'No sample is shown because APIM denies every call to this model.'
                : 'No sample is available for these operations.'}
          </Text>
          {tokenBlock}
        </>
      )}
    </section>
  )
}

function LimitsSection({ connection }: { connection: ModelConnection }) {
  const headingId = useId()
  const publicationLimits = describeTokenLimits(connection.publicationLimits)
  const keySubject = connection.keysAvailable === false ? 'Entra tokens share' : 'Your primary key, secondary key, and Entra tokens share'
  // A pool model's limit is one every caller of the model shares, not a publication's.
  const shared = connection.poolModelId ? 'Model' : 'Publication'
  // A publication without limits is one whose tier can't count its tokens. A pool model without
  // one may just have no limit set, so its connection says which.
  const unmetered = connection.poolModelId
    ? connection.tokenMetering === false
    : !connection.publicationLimits
  return (
    <section className="connection-section" aria-labelledby={headingId}>
      <h3 id={headingId}>Limits</h3>
      <dl className="fact-list">
        <div>
          <dt>{shared} limits</dt>
          <dd>
            {publicationLimits.length > 0 ? (
              <ul className="plain-list">
                {publicationLimits.map((limit) => <li key={limit}>{limit}</li>)}
              </ul>
            ) : unmetered ? (
              "Token limits are unavailable for this model on this gateway's tier"
            ) : (
              `No ${shared.toLowerCase()} token limit configured`
            )}
          </dd>
        </div>
        <div>
          <dt>Grant limits</dt>
          <dd>
            <ul className="plain-list">
              {describeEnforcementLimits(connection.grantLimits).map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
          </dd>
        </div>
      </dl>
      <Text as="p" size={200} className="connection-note">
        {keySubject} this grant&apos;s limits.
        {connection.publicationLimits &&
          (connection.poolModelId
            ? ' Model limits are shared by everyone who calls this model, and are counted separately.'
            : ' Publication limits apply as well and are counted separately.')}
        {connection.keysAvailable === false && ' Each person or app that uses this group grant is counted separately.'}
      </Text>
    </section>
  )
}
