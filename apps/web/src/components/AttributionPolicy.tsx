import {
  Badge,
  Button,
  Field,
  MessageBar,
  MessageBarBody,
  Radio,
  RadioGroup,
  Select,
  Text,
  Title3,
} from '@fluentui/react-components'
import { AddRegular, ArrowDownRegular, ArrowUpRegular, DeleteRegular, EditRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, useMosaicApi } from '../api'
import {
  ATTRIBUTION_MODES,
  REFUSAL_TEXT,
  exceptionKey,
  headerConflict,
  modeColor,
  modeLabel,
  policyUpdate,
  reasonText,
  resourceKey,
} from '../attribution'
import type {
  AttributionException,
  AttributionMode,
  AttributionPolicy as Policy,
  AttributionPriority,
  CostCenter,
  Entitlement,
  EntitlementResource,
  Principal,
} from '../types'
import { ErrorState, Loading } from './AsyncState'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './Attribution.module.css'

interface ResourceChoice {
  key: string
  label: string
  resource: EntitlementResource
}

const SCOPE_LABELS: Record<AttributionException['scope'], string> = {
  entitlement: 'Grant',
  costCenter: 'Cost center',
  resource: 'Model or MCP server',
}

function useChoices() {
  const api = useMosaicApi()
  const models = useQuery({ queryKey: ['model-apis'], queryFn: () => api.listModelApis() })
  const servers = useQuery({ queryKey: ['mcp-servers'], queryFn: () => api.listMcpServers() })
  const pools = useQuery({ queryKey: ['model-pools', 'list'], queryFn: () => api.listModelPools() })
  const principals = useQuery({ queryKey: ['principals'], queryFn: () => api.listPrincipals() })
  const grants = useQuery({ queryKey: ['entitlements'], queryFn: () => api.listEntitlements() })
  const resources = useMemo<ResourceChoice[]>(() => {
    const items: Omit<ResourceChoice, 'key'>[] = [
      ...(models.data ?? []).map((item) => ({
        label: item.displayName, resource: { kind: 'modelApi' as const, id: item.id },
      })),
      ...(pools.data ?? []).flatMap((pool) => pool.models.map((item) => ({
        label: `${item.displayName} · ${pool.displayName} pool`,
        resource: { kind: 'poolModel' as const, id: item.id, scopeId: pool.id },
      }))),
      ...(servers.data ?? []).map((item) => ({
        label: `${item.displayName} · MCP server`, resource: { kind: 'mcpServer' as const, id: item.id },
      })),
    ]
    return items
      .map((item) => ({ ...item, key: resourceKey(item.resource) }))
      .sort((left, right) => left.label.localeCompare(right.label))
  }, [models.data, pools.data, servers.data])
  const queries = [models, servers, pools, principals, grants]
  return {
    resources,
    principals: principals.data ?? [],
    grants: grants.data ?? [],
    loading: queries.some((query) => query.isPending),
    error: queries.find((query) => query.isError)?.error,
  }
}

type Choices = ReturnType<typeof useChoices>

function principalName(principal: Principal | undefined) {
  return principal?.label?.trim() || principal?.objectId || 'Someone no longer registered'
}

function grantName(grant: Entitlement, choices: Choices, centers: Map<string, CostCenter>) {
  const who = principalName(choices.principals.find((item) => item.id === grant.subject.id))
  const key = resourceKey(grant.resource)
  const what = choices.resources.find((item) => item.key === key)?.label ?? grant.resource.id
  return `${who} · ${what} · ${centers.get(grant.costCenterId ?? '')?.name ?? 'General'}`
}

/** A ranked list of cost centers. The first is charged first. */
function CenterOrder({ label, value, centers, onChange, disabled }: {
  label: string
  value: string[]
  centers: CostCenter[]
  onChange: (value: string[]) => void
  disabled?: boolean
}) {
  const byId = new Map(centers.map((item) => [item.id, item]))
  const unlisted = centers.filter((item) => !value.includes(item.id))
  const move = (index: number, by: -1 | 1) => {
    const next = [...value]
    const [item] = next.splice(index, 1)
    next.splice(index + by, 0, item)
    onChange(next)
  }
  return <>
    {value.length > 0 && <ol className={styles.rank} aria-label={label}>
      {value.map((id, index) => {
        const name = byId.get(id)?.name ?? id
        return <li key={id} className={styles.rankRow}>
          <span className={styles.rankNumber} aria-hidden>{index + 1}</span>
          <span className={styles.rankName}>{name} <span className={`${styles.muted} ${styles.nowrap}`}>{byId.get(id)?.code}</span></span>
          <span className={styles.rankActions}>
            <Button size="small" appearance="subtle" icon={<ArrowUpRegular />} aria-label={`Move ${name} up`}
              disabled={disabled || index === 0} onClick={() => move(index, -1)} />
            <Button size="small" appearance="subtle" icon={<ArrowDownRegular />} aria-label={`Move ${name} down`}
              disabled={disabled || index === value.length - 1} onClick={() => move(index, 1)} />
            <Button size="small" appearance="subtle" icon={<DeleteRegular />} aria-label={`Remove ${name} from the ${label.toLowerCase()}`}
              disabled={disabled} onClick={() => onChange(value.filter((item) => item !== id))} />
          </span>
        </li>
      })}
    </ol>}
    {unlisted.length > 0 && <Field label={`Add to the ${label.toLowerCase()}`}>
      <Select value="" disabled={disabled} onChange={(_, data) => data.value && onChange([...value, data.value])}>
        <option value="">Choose a cost center</option>
        {unlisted.map((item) => <option key={item.id} value={item.id}>{item.name} ({item.code})</option>)}
      </Select>
    </Field>}
  </>
}

function PriorityEditor({ initial, taken, choices, centers, onCancel, onSave }: {
  initial?: AttributionPriority
  taken: Set<string>
  choices: Choices
  centers: CostCenter[]
  onCancel: () => void
  onSave: (priority: AttributionPriority) => void
}) {
  const [who, setWho] = useState(initial?.principalId ?? '')
  const [order, setOrder] = useState(initial?.costCenterIds ?? [])
  const people = choices.principals
    .filter((item) => item.id === initial?.principalId || !taken.has(item.id))
    .sort((left, right) => principalName(left).localeCompare(principalName(right)))
  const save = () => {
    const principal = choices.principals.find((item) => item.id === who)
    if (!principal || !order.length) return
    onSave({
      principalId: principal.id,
      objectId: principal.objectId,
      kind: principal.kind === 'securityGroup' ? 'securityGroup'
        : principal.kind === 'user' || principal.kind === 'agentUser' ? 'user' : 'application',
      displayName: principalName(principal),
      costCenterIds: order,
    })
  }
  return <div className={styles.editor} role="group" aria-label={initial ? `Priority for ${initial.displayName}` : 'New priority'}>
    <Field label="Who">
      <Select value={who} disabled={Boolean(initial)} onChange={(_, data) => setWho(data.value)}>
        <option value="">Choose a person, application or group</option>
        {people.map((item) => <option key={item.id} value={item.id}>
          {principalName(item)}{item.kind === 'securityGroup' ? ' (security group)' : ''}
        </option>)}
      </Select>
    </Field>
    <CenterOrder label="Priority" value={order} centers={centers} onChange={setOrder} />
    <div className={styles.row}>
      <Button appearance="primary" disabled={!who || !order.length} onClick={save}>{initial ? 'Update priority' : 'Add priority'}</Button>
      <Button onClick={onCancel}>Cancel</Button>
    </div>
  </div>
}

function ExceptionEditor({ taken, choices, centers, onCancel, onSave }: {
  taken: Set<string>
  choices: Choices
  centers: CostCenter[]
  onCancel: () => void
  onSave: (exception: AttributionException) => void
}) {
  const [scope, setScope] = useState<AttributionException['scope']>('costCenter')
  const [target, setTarget] = useState('')
  const [mode, setMode] = useState<AttributionMode>('header-required')
  const byId = useMemo(() => new Map(centers.map((item) => [item.id, item])), [centers])
  const options = (scope === 'costCenter'
    ? centers.map((item) => ({ value: item.id, label: `${item.name} (${item.code})`, exception: { scope, costCenterId: item.id } }))
    : scope === 'resource'
      ? choices.resources.map((item) => ({ value: item.key, label: item.label, exception: { scope, resource: item.resource } }))
      : choices.grants
        .filter((item) => item.subject.kind !== 'group' && ['modelApi', 'poolModel', 'mcpServer'].includes(item.resource.kind))
        .map((item) => ({ value: item.id, label: grantName(item, choices, byId), exception: { scope, entitlementId: item.id } }))
        .sort((left, right) => left.label.localeCompare(right.label))
  ).filter((item) => !taken.has(exceptionKey(item.exception)))
  const chosen = options.find((item) => item.value === target)
  return <div className={styles.editor} role="group" aria-label="New exception">
    <div className={styles.row}>
      <Field label="Scope">
        <Select value={scope} onChange={(_, data) => { setScope(data.value as AttributionException['scope']); setTarget('') }}>
          {Object.entries(SCOPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </Select>
      </Field>
      <Field label="Applies to">
        <Select value={target} onChange={(_, data) => setTarget(data.value)}>
          <option value="">Choose</option>
          {options.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
        </Select>
      </Field>
      <Field label="Cost center header">
        <Select value={mode} onChange={(_, data) => setMode(data.value as AttributionMode)}>
          {ATTRIBUTION_MODES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
        </Select>
      </Field>
    </div>
    <div className={styles.row}>
      <Button appearance="primary" disabled={!chosen} onClick={() => chosen && onSave({ ...chosen.exception, mode })}>Add exception</Button>
      <Button onClick={onCancel}>Cancel</Button>
    </div>
  </div>
}

function WhoPays({ choices }: { choices: Choices }) {
  const api = useMosaicApi()
  const [principalId, setPrincipalId] = useState('')
  const [chosenKey, setChosenKey] = useState('')
  const callers = choices.principals
    .filter((item) => item.kind !== 'securityGroup')
    .sort((left, right) => principalName(left).localeCompare(principalName(right)))
  const chosen = choices.resources.find((item) => item.key === chosenKey)
  const check = useMutation({
    mutationFn: () => api.checkAttribution({ principalId, resource: chosen!.resource }),
  })
  const result = check.data
  const who = principalName(callers.find((item) => item.id === principalId))
  const held = result?.held.map((item) => item.name).join(', ')
  const required = result?.held.filter((item) => item.mode === 'header-required') ?? []
  const change = (update: () => void) => { update(); check.reset() }
  return <section className={styles.card} aria-label="Who pays?">
    <Title3 as="h2">Who pays?</Title3>
    <Text className={styles.muted}>Check what the gateway does for one caller, from the last applied policy. Nothing is called.</Text>
    <div className={styles.row}>
      <Field label="Caller">
        <Select value={principalId} onChange={(_, data) => change(() => setPrincipalId(data.value))}>
          <option value="">Choose a person or application</option>
          {callers.map((item) => <option key={item.id} value={item.id}>{principalName(item)}</option>)}
        </Select>
      </Field>
      <Field label="Resource">
        <Select value={chosenKey} onChange={(_, data) => change(() => setChosenKey(data.value))}>
          <option value="">Choose a model or MCP server</option>
          {choices.resources.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
        </Select>
      </Field>
      <Button disabled={!principalId || !chosen || check.isPending} onClick={() => check.mutate()}>Check</Button>
    </div>
    {check.isError && <ErrorState title="The check couldn't run" error={check.error} />}
    {result && <div className={styles.result} role="status">
      {!result.applied
        ? <Text weight="semibold">No access has been applied to this resource&apos;s gateway yet.</Text>
        : !result.tokensAccepted ? <>
          <Text weight="semibold">This resource doesn&apos;t accept Microsoft Entra tokens.</Text>
          <Text size={200} className={styles.muted}>Only keys work here, and a key always charges its own cost center.</Text>
        </> : <>
          <Text weight="semibold">
            Without the header: {result.charged ? result.charged.name
              : result.refusal ? REFUSAL_TEXT[result.refusal] ?? 'Refused.'
                : `Refused. ${who} holds no applied grant here.`}
          </Text>
          {held && <Text size={200} className={styles.muted}>
            {who} holds this under {held}. {result.charged && reasonText(result.reason, result.charged.name)}
          </Text>}
          {result.headerIgnored
            ? <Text size={200} className={styles.muted}>The gateway ignores any header they send.</Text>
            : result.held.length > 1 && <Text size={200} className={styles.muted}>With the header they can charge any of these.</Text>}
          {required.length > 0 && !result.headerIgnored && <Text size={200} className={styles.muted}>
            {required.map((item) => item.name).join(', ')} {required.length === 1 ? 'is' : 'are'} never chosen automatically: the header is required.
          </Text>}
          {!result.groupsKnown && <Text size={200} className={styles.muted}>
            MOSAIC couldn&apos;t read their groups, so grants they hold through a group are missing here.
          </Text>}
        </>}
    </div>}
  </section>
}

/** The whole attribution policy: what happens to a call that names no cost center. ADR 0035. */
export function AttributionPolicy({ costCenters }: { costCenters: CostCenter[] }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const helpId = useId()
  const policy = useQuery({ queryKey: ['cost-center-attribution'], queryFn: () => api.getAttributionPolicy() })
  const choices = useChoices()
  const [draft, setDraft] = useState<Policy | null>(null)
  const [adding, setAdding] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: (value: Policy) => api.updateAttributionPolicy(policyUpdate(value)),
    onSuccess: async (saved) => {
      client.setQueryData(['cost-center-attribution'], saved)
      setDraft(null)
      setAdding(null)
      await client.invalidateQueries({ queryKey: ['entitlements'] })
    },
  })
  const centers = useMemo(
    () => [...costCenters].sort((left, right) => left.name.localeCompare(right.name)), [costCenters],
  )
  const byId = useMemo(() => new Map(centers.map((item) => [item.id, item])), [centers])

  if (policy.isPending) return <Loading label="Loading attribution settings" />
  if (policy.isError) return <ErrorState title="Attribution settings unavailable" error={policy.error} />
  const value = draft ?? policy.data
  const dirty = draft !== null && JSON.stringify(policyUpdate(draft)) !== JSON.stringify(policyUpdate(policy.data))
  const change = (update: Partial<Policy>) => {
    save.reset()
    setDraft({ ...value, ...update })
  }
  const stale = save.error instanceof ApiError && save.error.body?.details?.reason === 'attributionChanged'
  const reload = () => { setDraft(null); save.reset(); void policy.refetch() }
  const nameOf = (item: AttributionException) => {
    if (item.scope === 'costCenter') return byId.get(item.costCenterId ?? '')?.name ?? 'Deleted cost center'
    if (item.scope === 'resource') return choices.resources.find((choice) => `resource:${choice.key}` === exceptionKey(item))?.label ?? 'Unavailable resource'
    const grant = choices.grants.find((choice) => choice.id === item.entitlementId)
    return grant ? grantName(grant, choices, byId) : 'Unavailable grant'
  }

  return <WorkspaceLeaveGuard dirty={dirty} pending={save.isPending}>{() => <div className={styles.tab}>
    <section className={styles.card} aria-labelledby={`${helpId}-mode`}>
      <Title3 as="h2" id={`${helpId}-mode`}>When a call names no cost center</Title3>
      <Text className={styles.muted}>
        Applies to Microsoft Entra token calls on every model, pool and MCP server unless an exception below says otherwise. A key always charges its own grant.
      </Text>
      <RadioGroup aria-labelledby={`${helpId}-mode`} value={value.mode} disabled={save.isPending}
        onChange={(_, data) => change({ mode: data.value as AttributionMode })}>
        {ATTRIBUTION_MODES.map((mode) => <Radio key={mode.value} value={mode.value} label={<>
          <strong>{mode.label}</strong><br /><span className={styles.muted}>{mode.help}</span>
        </>} />)}
      </RadioGroup>
    </section>
    <div className={styles.twoUp}>
      <section className={styles.card} aria-label="Order of cost centers">
        <Title3 as="h2">Order of cost centers</Title3>
        <Text className={styles.muted}>
          When a caller holds a resource under more than one cost center, the first one here is charged. A person&apos;s own default goes first when it isn&apos;t the organization&apos;s.
        </Text>
        {value.order.length === 0 && <>
          <Text>No order is set. The gateway tries a caller&apos;s default cost center, then their oldest individual grant, then their most generous group grant.</Text>
          <div><Button disabled={save.isPending} onClick={() => change({ order: [...centers.filter((item) => !item.builtIn), ...centers.filter((item) => item.builtIn)].map((item) => item.id) })}>Set an order</Button></div>
        </>}
        {value.order.length > 0 && <CenterOrder label="Order" value={value.order} centers={centers} disabled={save.isPending}
          onChange={(order) => change({ order })} />}
        <Field label="When nothing decides between two cost centers">
          <Select value={value.undecided} disabled={save.isPending}
            onChange={(_, data) => change({ undecided: data.value as Policy['undecided'] })}>
            <option value="pick">Pick the oldest grant, then the most generous</option>
            <option value="refuse">Refuse the call and name the header</option>
          </Select>
        </Field>
      </section>
      <section className={styles.card} aria-label="Priority for a person or group">
        <Title3 as="h2">Priority for a person or group</Title3>
        <Text className={styles.muted}>Overrides the order for one caller, or for every member of a security group. A caller&apos;s own priority goes before their groups&apos;.</Text>
        {value.priorities.length > 0 && <div className={styles.scroll}><table className={styles.table}>
          <thead><tr><th>Who</th><th>Charged first</th><th><span className={styles.srOnly}>Actions</span></th></tr></thead>
          <tbody>{value.priorities.map((item) => <tr key={item.principalId}>
            <td>{item.displayName}<br /><span className={styles.muted}>{item.kind === 'securityGroup' ? 'Security group' : item.kind === 'user' ? 'Person' : 'Application'}</span></td>
            <td>{item.costCenterIds.map((id) => byId.get(id)?.name ?? id).join(', then ')}</td>
            <td>
              <Button size="small" appearance="subtle" icon={<EditRegular />} disabled={save.isPending} aria-label={`Edit the priority for ${item.displayName}`}
                onClick={() => setAdding(item.principalId)} />
              <Button size="small" appearance="subtle" icon={<DeleteRegular />} disabled={save.isPending} aria-label={`Remove the priority for ${item.displayName}`}
                onClick={() => change({ priorities: value.priorities.filter((other) => other !== item) })} />
            </td>
          </tr>)}</tbody>
        </table></div>}
        {adding !== null && adding !== 'exception'
          ? <PriorityEditor key={adding} initial={value.priorities.find((item) => item.principalId === adding)}
            taken={new Set(value.priorities.map((item) => item.principalId))} choices={choices} centers={centers}
            onCancel={() => setAdding(null)}
            onSave={(priority) => {
              const known = value.priorities.some((item) => item.principalId === priority.principalId)
              change({
                priorities: known
                  ? value.priorities.map((item) => item.principalId === priority.principalId ? priority : item)
                  : [...value.priorities, priority],
              })
              setAdding(null)
            }} />
          : <div><Button icon={<AddRegular />} disabled={save.isPending || choices.loading} onClick={() => setAdding('priority')}>Add a priority</Button></div>}
      </section>
    </div>
    <section className={styles.card} aria-label="Exceptions">
      <Title3 as="h2">Exceptions</Title3>
      <Text className={styles.muted}>The most specific setting wins: a grant, then its cost center, then the model or MCP server, then the organization.</Text>
      {value.exceptions.length > 0 && <div className={styles.scroll}><table className={styles.table}>
        <thead><tr><th>Scope</th><th>Applies to</th><th>Cost center header</th><th>Set by</th><th><span className={styles.srOnly}>Actions</span></th></tr></thead>
        <tbody>{value.exceptions.map((item) => {
          const name = nameOf(item)
          return <tr key={exceptionKey(item)}>
            <td className={styles.nowrap}>{SCOPE_LABELS[item.scope]}</td>
            <td>{name}</td>
            <td className={styles.nowrap}><Badge appearance="tint" color={modeColor(item.mode)}>{modeLabel(item.mode)}</Badge></td>
            <td>{item.setBy ?? 'Not saved yet'}</td>
            <td><Button size="small" appearance="subtle" icon={<DeleteRegular />} disabled={save.isPending} aria-label={`Remove the exception for ${name}`}
              onClick={() => change({ exceptions: value.exceptions.filter((other) => other !== item) })} /></td>
          </tr>
        })}</tbody>
      </table></div>}
      {headerConflict(value) && <MessageBar intent="warning"><MessageBarBody>
        Some grants require the header while others ignore it. Someone who holds the same resource both ways can never charge the grant that requires it, because the gateway ignores their header.
      </MessageBarBody></MessageBar>}
      {adding === 'exception'
        ? <ExceptionEditor taken={new Set(value.exceptions.map(exceptionKey))} choices={choices} centers={centers}
          onCancel={() => setAdding(null)}
          onSave={(exception) => { change({ exceptions: [...value.exceptions, exception] }); setAdding(null) }} />
        : <div><Button icon={<AddRegular />} disabled={save.isPending || choices.loading} onClick={() => setAdding('exception')}>Add an exception</Button></div>}
      {Boolean(choices.error) && <ErrorState title="Some names couldn't be loaded" error={choices.error} />}
    </section>
    <div className={styles.saveBar}>
      <Button appearance="primary" disabled={!dirty || save.isPending} onClick={() => save.mutate(value)}>Save attribution</Button>
      <Button disabled={!dirty || save.isPending} onClick={() => { setDraft(null); setAdding(null); save.reset() }}>Discard changes</Button>
      <span role="status">
        {save.isPending && <Text>Saving…</Text>}
        {save.isSuccess && !dirty && <Text>Saved. The gateways keep the old rules until you <Link to="/entitlements">review and apply the grants</Link> this affects.</Text>}
      </span>
    </div>
    {save.isError && <MessageBar intent="error"><MessageBarBody>
      {save.error instanceof Error ? save.error.message : 'The settings were not saved.'}{' '}
      {stale && <Button size="small" onClick={reload}>Reload settings</Button>}
    </MessageBarBody></MessageBar>}
    <WhoPays choices={choices} />
  </div>}</WorkspaceLeaveGuard>
}
