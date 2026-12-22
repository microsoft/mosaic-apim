import {
  Badge, Checkbox, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, Radio, RadioGroup,
  Select, Text, Title3,
} from '@fluentui/react-components'
import { useQueries, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { useEnvironmentCatalog, environmentLabel } from '../environments'
import {
  approvedAddress, modelServersOn, protectionSummary, refusal, SERVER_LABELS, type SelfHostedDraft,
} from '../self-hosted-model'
import type {
  BackendProtection, Gateway, ModelEndpoint, SelfHostedGateway, SelfHostedRuntimeReview,
  SelfHostedServer,
} from '../types'
import { ErrorState, Loading } from './AsyncState'
import { runtimeQueryKey, runtimeRefusal } from './GatewayRuntimePicker'
import pageStyles from '../pages/ModelsPage.module.css'
import styles from './SelfHostedModels.module.css'

/** Every registered self-hosted gateway, with the API Management service it belongs to. */
function useAllRuntimes() {
  const api = useMosaicApi()
  const parents = useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
  const gateways: Gateway[] = parents.data ?? []
  const lists = useQueries({
    queries: gateways.map((parent) => ({
      queryKey: runtimeQueryKey(parent.id),
      queryFn: () => api.listSelfHostedGateways(parent.id),
    })),
  })
  return {
    rows: gateways.flatMap((parent, index) => (lists[index]?.data ?? []).map((runtime) => ({ runtime, parent }))),
    pending: parents.isPending || lists.some((list) => list.isPending),
    error: parents.error ?? lists.find((list) => list.isError)?.error ?? null,
  }
}

/** A host and port that wraps between the two on a narrow screen, never inside the port. */
function Address({ value }: { value: string }) {
  const port = value.lastIndexOf(':')
  return <code>{value.slice(0, port)}<wbr />{value.slice(port)}</code>
}

/**
 * What the Self-hosted tab asks for, above the models and name every tab shares. Registering is the
 * approval, so the address and the one gateway that may call it are said back in words to tick.
 */
export function SelfHostedModelFields({ draft, checked, onChange }: {
  draft: SelfHostedDraft
  /** Register was pressed, so anything missing is pointed out. */
  checked: boolean
  onChange: (draft: SelfHostedDraft) => void
}) {
  const runtimes = useAllRuntimes()
  const catalog = useEnvironmentCatalog()
  const chosen = runtimes.rows.find((row) => row.runtime.id === draft.runtimeId)
  const address = approvedAddress(draft.address)
  const refused = refusal(draft.address)
  const unreadable = checked && !address && !refused
  const ready = Boolean(chosen && address)

  // An approval covers what it named. Changing either half of that starts it again.
  const change = (values: Partial<SelfHostedDraft>) => onChange({
    ...draft, ...values,
    ...('address' in values || 'runtimeId' in values ? { approved: false } : {}),
  })

  return <>
    {runtimes.pending && <Loading label="Loading self-hosted gateways" />}
    {runtimes.error && <ErrorState title="MOSAIC couldn't list every self-hosted gateway" error={runtimes.error} />}
    {!runtimes.pending && !runtimes.error && runtimes.rows.length === 0 && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      <MessageBarTitle>No self-hosted gateway is registered</MessageBarTitle>
      A model server on your own network is called by a gateway on that network.{' '}
      <Link to="/gateways">Onboard one under Gateways</Link> first.
    </MessageBarBody></MessageBar>}
    <div className={styles.pair}>
      <Field label="Model server" required>
        <Select value={draft.server} onChange={(event) => {
          const server = event.target.value as SelfHostedServer
          change({ server, protection: server === 'vllm' ? 'apiKey' : 'mutualTls' })
        }}>
          <option value="vllm">vLLM</option>
          <option value="nim">NVIDIA NIM</option>
        </Select>
      </Field>
      <Field label="Self-hosted gateway" required hint="Only this gateway will call the server."
        validationMessage={checked && !chosen ? 'Choose the gateway that will call the server.' : undefined}>
        <Select value={draft.runtimeId} onChange={(event) => {
          const next = runtimes.rows.find((row) => row.runtime.id === event.target.value)
          change({ runtimeId: event.target.value, environment: next?.parent.environment ?? null })
        }}>
          <option value="">Choose a gateway</option>
          {runtimes.rows.map(({ runtime, parent }) => {
            const reason = runtimeRefusal(parent, runtime)
            return <option key={runtime.id} value={runtime.id} disabled={Boolean(reason)}>
              {runtime.gatewayName} · {parent.name}{reason ? ` — ${reason}` : ''}
            </option>
          })}
        </Select>
      </Field>
    </div>
    {chosen && !chosen.parent.environment && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      <MessageBarTitle>{chosen.parent.name} has no environment</MessageBarTitle>
      A model server takes its gateway’s environment. Set one on {chosen.parent.name} first.
    </MessageBarBody></MessageBar>}
    <Field label="Server address" required
      hint="The exact HTTPS address the gateway calls on your network, with its port."
      validationState={refused || unreadable ? 'error' : 'none'}
      validationMessage={refused ?? (unreadable
        ? 'Enter one HTTPS address, such as https://vllm.models.plant.internal:8443.' : undefined)}>
      <Input value={draft.address} spellCheck={false}
        onChange={(_, data) => change({ address: data.value })}
        placeholder="https://vllm.models.plant.internal:8443" />
    </Field>
    <div className={styles.approval} role="group" aria-label="Approval">
      <Checkbox checked={draft.approved} disabled={!ready}
        onChange={(_, data) => onChange({ ...draft, approved: data.checked === true })}
        label={ready
          ? <>I approve <strong>{chosen!.runtime.gatewayName}</strong> to call <Address value={address!} />. No other gateway may.</>
          : 'Approve this gateway to call this address'} />
      <Text size={200} className={styles.muted}>
        MOSAIC records your name and the time. A different address or gateway needs its own approval.
      </Text>
      {checked && ready && !draft.approved && <Text size={200} role="alert" className={styles.approvalError}>
        Tick to approve this address before you register it.
      </Text>}
    </div>
    <ProtectionFields server={draft.server} protection={draft.protection}
      certificateId={draft.certificateId} checked={checked} onChange={change} />
    {draft.protection === 'apiKey' && <Field label="Key Vault secret URI" required
      hint="The secret that holds the server’s key. MOSAIC keeps only this URI. The gateway sends the key as a bearer token."
      validationMessage={checked && !draft.secretUri.trim() ? 'Give the secret that holds the key.' : undefined}>
      <Input value={draft.secretUri} type="url" spellCheck={false}
        onChange={(_, data) => change({ secretUri: data.value })}
        placeholder="https://my-vault.vault.azure.net/secrets/model-key" />
    </Field>}
    {chosen?.parent.environment && <Text block>
      Environment: <strong>{environmentLabel(catalog.data, chosen.parent.environment)}</strong>, the same as {chosen.parent.name}.
    </Text>}
    <details className={styles.technical}>
      <summary>Addresses MOSAIC never allows</summary>
      <ul>
        <li>This machine: <code>localhost</code>, <code>127.x.x.x</code>, <code>::1</code></li>
        <li>Link-local and cloud metadata, such as <code>169.254.169.254</code></li>
        <li>The Kubernetes API by its names, a gateway’s own address, and public IP addresses</li>
        <li>Plain HTTP, and anything with a user name, a query or a wildcard</li>
      </ul>
    </details>
  </>
}

/** How the gateway signs in. A server that checks no key has to be protected some other way. */
export function ProtectionFields({ server, protection, certificateId, checked = false, keyAllowed = true, onChange }: {
  server: SelfHostedServer
  protection: BackendProtection
  certificateId: string
  checked?: boolean
  /** False once registered: a server registered without a key can't be given one later. */
  keyAllowed?: boolean
  onChange: (value: { protection?: BackendProtection; certificateId?: string }) => void
}) {
  if (server === 'vllm') return <Text block size={200} className={styles.muted}>
    vLLM checks its key only on some paths, so put a proxy in front that allows only chat calls.
  </Text>
  return <>
    <Field label="What keeps other callers out" required
      hint="NVIDIA NIM checks no key of its own, so anyone who can reach it can use it.">
      <RadioGroup value={protection}
        onChange={(_, data) => onChange({ protection: data.value as BackendProtection })}>
        <Radio value="mutualTls" label="A client certificate. The server refuses anyone without it" />
        <Radio value="networkBoundary" label="The network. Only the gateway can reach the server" />
        {keyAllowed && <Radio value="apiKey" label="An API key, checked by a proxy in front of the server" />}
      </RadioGroup>
    </Field>
    {protection === 'mutualTls' && <Field label="Client certificate ID in API Management" required
      hint="The gateway presents this certificate. MOSAIC reads its name and expiry, never its private key."
      validationMessage={checked && !certificateId.trim() ? 'Give the certificate’s ID.' : undefined}>
      <Input value={certificateId} spellCheck={false} placeholder="plant-edge-client"
        onChange={(_, data) => onChange({ certificateId: data.value })} />
    </Field>}
    {protection === 'networkBoundary' && <MessageBar intent="info" layout="multiline"><MessageBarBody>
      <MessageBarTitle>Your word isn’t enough for this one</MessageBarTitle>
      Before anyone else can call the model, a proof run has to show that a caller’s machine can’t reach the server.
    </MessageBarBody></MessageBar>}
  </>
}

/** The endpoint page's facts about a server on a private network: what may call it, and how. */
export function ApprovedServerPanel({ endpoint }: { endpoint: ModelEndpoint }) {
  const settings = endpoint.selfHosted
  if (!settings) return null
  const { access } = endpoint
  const waiting = access.unprovenChecks?.length ?? 0
  return <section className={pageStyles.detailSection} aria-label="Approved gateway">
    <Title3 as="h3">Only {settings.runtimeName} may call this server</Title3>
    <dl className={styles.facts}>
      <div><dt>Model server</dt><dd>{SERVER_LABELS[settings.server]}</dd></div>
      <div><dt>Approved address</dt><dd><Address value={settings.approval.address} /></dd></div>
      <div><dt>How it signs in</dt><dd>{protectionSummary(settings)}</dd></div>
      <div><dt>Approved</dt><dd>{new Date(settings.approval.approvedAt).toLocaleString()}</dd></div>
    </dl>
    {waiting > 0 && <div className={pageStyles.readinessLine}>
      <Badge appearance="tint" color="warning">{waiting} gateway {waiting === 1 ? 'check' : 'checks'} not proven</Badge>
      <Text>You can review a publication now. Apply stays off until a real gateway proves each check.</Text>
    </div>}
    {waiting === 0 && access.message && <Text block>{access.message}</Text>}
    <details className={styles.technical}>
      <summary>Technical details</summary>
      <ul>
        <li>To change the address or the gateway, remove this endpoint and register it again.</li>
        <li>MOSAIC can’t reach this server, so it never checks that the server answers.</li>
        <li>MOSAIC can’t see where a name leads on your network. Allow only this address in the gateway’s outbound rules.</li>
        {settings.approval.approvedBy && <li>Approved by object ID <code>{settings.approval.approvedBy}</code></li>}
      </ul>
    </details>
  </section>
}

/** On a self-hosted gateway: the private servers it has been approved to call. */
export function ApprovedModelServers({ runtime }: { runtime: SelfHostedGateway }) {
  const api = useMosaicApi()
  const endpoints = useQuery({ queryKey: ['model-endpoints'], queryFn: api.listModelEndpoints })
  const servers = modelServersOn(endpoints.data, runtime.id)
  return <section className={styles.servers} aria-label="Model servers this gateway may call">
    <h3>Model servers this gateway may call</h3>
    {endpoints.isPending ? <Loading label="Loading model servers" />
      : endpoints.isError ? <ErrorState error={endpoints.error} />
      : servers.length === 0
        ? <Text block>None yet. To approve one, register it under <Link to="/models?tab=endpoints">Model endpoints</Link> on the Self-hosted tab.</Text>
        : <ul>{servers.map((endpoint) => <li key={endpoint.id}>
          <span><Link to={`/models?tab=endpoints&selected=${encodeURIComponent(endpoint.id)}`}>{endpoint.name}</Link>{' '}
            <Text size={200}>{SERVER_LABELS[endpoint.selfHosted!.server]}</Text></span>
          <Address value={endpoint.selfHosted!.approval.address} />
        </li>)}</ul>}
  </section>
}

/** In a publication review: the private server calls go to, and what the certificate says. */
export function PrivateServerReview({ runtime }: { runtime: SelfHostedRuntimeReview }) {
  const server = runtime.privateBackend
  if (!server) return null
  const certificate = runtime.clientCertificate
  return <>
    <dl className={styles.facts}>
      <div><dt>Calls go to</dt><dd>{SERVER_LABELS[server.server]}<br /><Address value={server.address} /></dd></div>
      <div><dt>How it signs in</dt><dd>{protectionSummary(server)}</dd></div>
      {certificate?.expiresOn && <div><dt>Certificate expires</dt>
        <dd>{new Date(certificate.expiresOn).toLocaleDateString(undefined, { dateStyle: 'medium' })}</dd></div>}
    </dl>
    <Text block>Only {runtime.gatewayName} is approved to call this address.</Text>
  </>
}
