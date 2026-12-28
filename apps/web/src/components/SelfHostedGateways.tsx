import {
  Badge, Button, Field, Input, MessageBar, MessageBarActions, MessageBarBody, MessageBarTitle, Select, Text,
} from '@fluentui/react-components'
import { AddRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMosaicApi } from '../api'
import type { Gateway, SelfHostedGateway } from '../types'
import { EmptyState, ErrorState, Loading } from './AsyncState'
import { runtimeQueryKey, runtimeRefusal, useGatewayRuntimes } from './GatewayRuntimePicker'
import { ResourceWorkbench } from './ResourceWorkbench'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import { RetireGateway } from './RetireGateway'
import { RecordProofRun } from './RuntimeEvidence'
import { RuntimeUsage } from './RuntimeUsage'
import { ApprovedModelServers } from './SelfHostedModels'
import type { useWorkbenchLocation } from './useWorkbenchLocation'
import { moment } from '../gateway-retirement'
import { confirmedCount, evidenceQueryKey, stageLabel } from '../self-hosted-evidence'
import styles from './SelfHostedGateways.module.css'

export function SelfHostedGateways({ parents, workbench }: {
  parents: Gateway[]; workbench: ReturnType<typeof useWorkbenchLocation>
}) {
  // Retiring a gateway can take a day, so its page has an address to come back to.
  const [params, setParams] = useSearchParams()
  const parentId = params.get('service') ?? ''
  const [creating, setCreating] = useState(false)
  const parent = parents.find((item) => item.id === parentId)
  const runtimes = useGatewayRuntimes(parentId)
  const retiring = workbench.mode === 'edit' && runtimes.data?.find((item) => item.id === workbench.selectedId)
  if (creating && parent) return <OnboardRuntime parent={parent} onBack={() => setCreating(false)}
    onSaved={(runtime) => { workbench.select(runtime.id); setCreating(false) }} />
  if (retiring) return <RetireGateway key={retiring.id} runtime={retiring} parentName={parent?.name}
    onBack={() => workbench.close()} onForgotten={() => workbench.close(null)} />
  return <ResourceWorkbench title="Self-hosted gateways"
    description="Register an existing runtime under its API Management service. Registration does not deploy a gateway or change any API."
    toolbar={<Field label="Parent APIM service"><Select value={parentId} onChange={(event) => {
      const next = new URLSearchParams(params)
      if (event.target.value) next.set('service', event.target.value)
      else next.delete('service')
      for (const key of ['selected', 'mode', 'workbench']) next.delete(key)
      setParams(next, { preventScrollReset: true })
    }}>
      <option value="">Choose an APIM service</option>
      {parents.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
    </Select></Field>}
    actions={<Button appearance="primary" icon={<AddRegular />} disabled={!parent}
      onClick={() => setCreating(true)}>Onboard self-hosted gateway</Button>}
    items={runtimes.data ?? []} getId={(item) => item.id}
    selectedId={workbench.selectedId} onSelect={workbench.select}
    listLabel="Registered self-hosted gateways"
    emptyList={!parent
      ? <EmptyState title="Choose a parent APIM service">Only its registered self-hosted runtimes appear here.</EmptyState>
      : runtimes.isPending ? <Loading label="Loading self-hosted gateways" />
      : runtimes.isError ? <ErrorState error={runtimes.error} />
      : <EmptyState title="No self-hosted gateways registered">Onboard an existing gateway from this service.</EmptyState>}
    renderListItem={(item) => <div className={styles.row}>
      <Text weight="semibold">{item.gatewayName}</Text>
      <Text size={200}>{item.gone ? 'Reported as gone' : `Self-hosted ${item.imageVersion}`}</Text>
    </div>}
    renderDetail={(item) => <section className={styles.details}>
      <h2>{item.gatewayName}</h2>
      {item.gone && <MessageBar intent="warning" layout="multiline">
        <MessageBarBody><MessageBarTitle>Reported as gone</MessageBarTitle> On {moment(item.gone.declaredAt)}. Nobody can be given access here.</MessageBarBody>
        <MessageBarActions><Button onClick={() => workbench.open('edit', item.id)}>Continue retiring</Button></MessageBarActions>
      </MessageBar>}
      {runtimeRefusal(parent, item) && <Badge appearance="tint" color="warning">{runtimeRefusal(parent, item)}</Badge>}
      <RuntimeUsage key={item.id} runtime={item} />
      <dl>
        <div><dt>Parent APIM service</dt><dd>{parent?.name} · {parent?.managementMode === 'manage' ? 'Manage' : 'Observe'}</dd></div>
        <div><dt>Local caller ingress</dt><dd><code>{item.ingressOrigin}</code></dd></div>
        <div><dt>Registered image</dt><dd>{item.imageVersion}{item.imageDigest && <code>{item.imageDigest}</code>}</dd></div>
        <div><dt>Registered</dt><dd>{new Date(item.createdAt).toLocaleString()}</dd></div>
      </dl>
      <Text block size={200}>These are registered facts, not proof of reachability, policy, or identity.</Text>
      <RuntimePublications runtime={item} />
      <ApprovedModelServers runtime={item} />
      {!item.gone && <Button onClick={() => workbench.open('edit', item.id)}>Retire this gateway</Button>}
    </section>}
  />
}

function RuntimePublications({ runtime }: { runtime: SelfHostedGateway }) {
  const api = useMosaicApi()
  const evidence = useQuery({
    queryKey: evidenceQueryKey(runtime.parentGatewayId, runtime.id),
    queryFn: () => api.getSelfHostedEvidence(runtime.parentGatewayId, runtime.id),
  })
  return <section className={styles.publications} aria-label="Publications on this runtime">
    <h3>Publications on this runtime</h3>
    {evidence.isPending ? <Loading label="Loading runtime evidence" />
      : evidence.isError ? <ErrorState error={evidence.error} />
      : !evidence.data.publications.length
        ? <Text block>No publication selects this runtime yet. Choose it as the gateway runtime when you publish a model or MCP server.</Text>
        : <>
          <ul>{evidence.data.publications.map((item) => <li key={item.publicationId}>
            <span><Link to={item.target === 'mcp' ? '/mcps?tab=published' : '/models?tab=published'}>{item.displayName}</Link>{' '}
              <Text size={200}>{item.target === 'mcp' ? 'MCP server' : 'Model'}</Text></span>
            <Badge appearance="tint" color={item.stage === 'open' ? 'success' : item.stage ? 'warning' : 'informative'}>
              {stageLabel(item.stage)} · {confirmedCount(item.checks)}
            </Badge>
          </li>)}</ul>
          <RecordProofRun gatewayId={runtime.parentGatewayId} runtimeId={runtime.id} />
          <Text block size={200}>Each publication’s review lists its checks. Before unpublishing, record a proof run that shows this gateway refuses its former callers. If it no longer exists, retire it instead.</Text>
        </>}
  </section>
}

function OnboardRuntime({ parent, onBack, onSaved }: {
  parent: Gateway; onBack: () => void; onSaved: (runtime: SelfHostedGateway) => void
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const [name, setName] = useState('')
  const [origin, setOrigin] = useState('')
  const [version, setVersion] = useState('')
  const [digest, setDigest] = useState('')
  const candidates = useQuery({
    queryKey: ['self-hosted-candidates', parent.id],
    queryFn: () => api.listSelfHostedGatewayCandidates(parent.id),
  })
  const register = useMutation({
    mutationFn: () => api.registerSelfHostedGateway(parent.id, {
      gatewayName: name, ingressOrigin: origin.trim(), imageVersion: version.trim(),
      ...(digest.trim() ? { imageDigest: digest.trim() } : {}),
    }),
    onSuccess: (runtime) => {
      void cache.invalidateQueries({ queryKey: runtimeQueryKey(parent.id) })
      completeWorkspaceNavigation(() => onSaved(runtime))
    },
  })
  return <WorkspaceEditorFrame title="Onboard a self-hosted gateway"
    description={`Record an existing runtime under ${parent.name}. This does not deploy or attach anything in APIM.`}
    onBack={onBack} onCancel={onBack} dirty={Boolean(name || origin || version || digest)}
    error={register.error?.message} pending={register.isPending}
    primaryAction={{ label: 'Register runtime', disabled: !(name && origin.trim() && version.trim()), onClick: () => register.mutate() }}>
    <div className={styles.fields}>
      <Field label="Existing self-hosted gateway" required>
        <Select value={name} onChange={(event) => setName(event.target.value)}>
          <option value="">Select a gateway on this service</option>
          {candidates.data?.map((item) => <option key={item.resourceId} value={item.gatewayName}>{item.gatewayName}</option>)}
        </Select>
      </Field>
      {candidates.isPending && <Loading label="Reading existing gateway inventory" />}
      {candidates.isError && <ErrorState error={candidates.error} />}
      {candidates.isSuccess && !candidates.data.length && <Text>No existing self-hosted gateways were found on this service.</Text>}
      <Field label="Local HTTPS ingress origin" hint="Use the address callers reach. Do not enter the APIM configuration endpoint." required>
        <Input type="url" value={origin} onChange={(_, data) => setOrigin(data.value)} />
      </Field>
      <Field label="Running image version" hint="Enter the exact major.minor.patch, not a rolling tag." required>
        <Input value={version} onChange={(_, data) => setVersion(data.value)} />
      </Field>
      <Field label="Running image digest" hint="Required before this runtime can be qualified.">
        <Input value={digest} onChange={(_, data) => setDigest(data.value)} />
      </Field>
    </div>
  </WorkspaceEditorFrame>
}
