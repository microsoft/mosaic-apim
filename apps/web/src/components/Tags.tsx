import {
  Badge,
  Button,
  Checkbox,
  Field,
  Input,
  MessageBar,
  MessageBarActions,
  MessageBarBody,
  Radio,
  RadioGroup,
  Select,
  Switch,
  Text,
  Title3,
} from '@fluentui/react-components'
import { AddRegular, DeleteRegular, EditRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useEffect, useId, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, useMosaicApi } from '../api'
import {
  MAX_ALLOWED_VALUES,
  MAX_TAGS,
  MAX_TOKEN_TAGS,
  type TagStatus,
  cleanTag,
  isTagValue,
  newTag,
  placeKey,
  publicationLink,
  tagKey,
  tagNamed,
  tagProblem,
  tagStatus,
  tagsUpdate,
} from '../tags'
import type { CostCenter, TagDefinition, TagPublication, TagSettings, TagSettingsUpdate, TagUse } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './Tags.module.css'

interface PlaceChoice {
  key: string
  label: string
  use: TagUse
  /** Whether MOSAIC writes this place's gateway policy, which is what reads a token. */
  governed: boolean
}

interface PlaceGroup {
  kind: string
  label: string
  hint?: string
  items: PlaceChoice[]
}

const STATUS: Record<TagStatus, { label: string; color: 'success' | 'warning' | 'informative' }> = {
  recording: { label: 'Recording', color: 'success' },
  reports: { label: 'In reports', color: 'success' },
  waiting: { label: 'Not applied yet', color: 'warning' },
  unused: { label: 'Not used', color: 'informative' },
  off: { label: 'Off', color: 'informative' },
}
const LISTED = 6

const count = (number: number, one: string) => `${number.toLocaleString()} ${one}${number === 1 ? '' : 's'}`

function usePlaces(costCenters: CostCenter[]) {
  const api = useMosaicApi()
  const models = useQuery({ queryKey: ['model-apis'], queryFn: () => api.listModelApis() })
  const servers = useQuery({ queryKey: ['mcp-servers'], queryFn: () => api.listMcpServers() })
  const pools = useQuery({ queryKey: ['model-pools', 'list'], queryFn: () => api.listModelPools() })
  const groups = useMemo<PlaceGroup[]>(() => {
    const choice = (label: string, use: TagUse, governed: boolean): PlaceChoice => ({ key: placeKey(use), label, use, governed })
    const byName = (items: PlaceChoice[]) => items.sort((left, right) => left.label.localeCompare(right.label))
    return [
      { kind: 'costCenter', label: 'Cost centers', items: byName(costCenters.map((item) => choice(item.name, { costCenterId: item.id }, true))) },
      {
        kind: 'modelApi',
        label: 'Models',
        items: byName((models.data ?? []).map((item) =>
          choice(item.displayName, { resource: { kind: 'modelApi', id: item.id } }, Boolean(item.publicationId)))),
      },
      {
        kind: 'poolModel',
        label: 'Models in pools',
        items: byName((pools.data ?? []).flatMap((pool) => pool.models.map((model) =>
          choice(`${model.displayName} in ${pool.displayName}`, { resource: { kind: 'poolModel', id: model.id, scopeId: pool.id } }, true)))),
      },
      {
        kind: 'mcpServer',
        label: 'MCP servers',
        hint: 'Their calls have no tokens or cost of their own, so reports split only the calls.',
        items: byName((servers.data ?? []).map((item) =>
          choice(item.displayName, { resource: { kind: 'mcpServer', id: item.id } }, Boolean(item.publicationId)))),
      },
    ]
  }, [costCenters, models.data, pools.data, servers.data])
  return { groups, error: models.error ?? servers.error ?? pools.error }
}

/** Text that settles, so typing doesn't ask the API about every letter. */
function useSettled<T>(value: T) {
  const [settled, setSettled] = useState(value)
  const text = JSON.stringify(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(JSON.parse(text) as T), 300)
    return () => window.clearTimeout(timer)
  }, [text])
  return settled
}

/** What a claim's text would be recorded as, or why the claim can't be a tag. */
function usePreview(tag: TagDefinition, text: string) {
  const api = useMosaicApi()
  const asked = useSettled({
    text,
    definition: {
      ...newTag(), key: 'preview', label: 'Preview', claim: tag.claim?.trim() ?? '', fallback: tag.fallback, maxLength: tag.maxLength,
      values: tag.values.filter((item) => item.match.trim() && isTagValue(item.value)),
    },
  })
  return useQuery({
    queryKey: ['tag-preview', asked],
    queryFn: () => api.previewTag(asked),
    enabled: tag.source === 'claim' && Boolean(asked.definition.claim) && isTagValue(asked.definition.fallback),
    retry: false,
    placeholderData: (previous) => previous,
  })
}

function PlacePicker({ tag, groups, onChange }: { tag: TagDefinition; groups: PlaceGroup[]; onChange: (uses: TagUse[]) => void }) {
  const uses = new Map(tag.uses.map((use) => [placeKey(use), use]))
  const fixed = tag.source === 'static'
  // Decided once, so a group never closes under someone who clears its last choice.
  const [opened] = useState(() => new Set(['costCenter', ...tag.uses.map((use) => use.resource?.kind ?? 'costCenter')]))
  return <div className={styles.groups} role="group" aria-label="Where the tag is used">
    {groups.map((group) => {
      const items = group.items.filter((item) => fixed || item.governed)
      if (items.length === 0) return null
      const chosen = items.filter((item) => uses.has(item.key)).length
      return <details key={group.kind} className={styles.details} open={opened.has(group.kind)}>
        <summary>{group.label}{chosen > 0 && ` · ${chosen} chosen`}</summary>
        <div>
          {group.hint && <Text size={200} className={styles.muted}>{group.hint}</Text>}
          <div className={styles.places}>{items.map((item) => {
            const use = uses.get(item.key)
            return <div key={item.key} className={styles.place}>
              <Checkbox label={item.label} checked={Boolean(use)} onChange={(_, data) => onChange(
                data.checked ? [...tag.uses, { ...item.use, value: fixed ? '' : null }] : tag.uses.filter((other) => placeKey(other) !== item.key),
              )} />
              {fixed && use && <Input value={use.value ?? ''} placeholder="Value" aria-label={`Value for ${item.label}`}
                aria-invalid={Boolean(use.value) && !isTagValue(use.value)}
                onChange={(_, data) => onChange(tag.uses.map((other) => placeKey(other) === item.key ? { ...other, value: data.value.toLowerCase() } : other))} />}
            </div>
          })}</div>
        </div>
      </details>
    })}
    {fixed && <Text size={200} className={styles.muted}>Values use lowercase letters, digits, dots and dashes.</Text>}
  </div>
}

function AllowedValues({ tag, onChange }: { tag: TagDefinition; onChange: (values: TagDefinition['values']) => void }) {
  const set = (index: number, change: Partial<TagDefinition['values'][number]>) =>
    onChange(tag.values.map((item, at) => at === index ? { ...item, ...change } : item))
  return <>
    <RadioGroup aria-label="Which values are recorded" value={tag.values.length > 0 ? 'listed' : 'any'}
      onChange={(_, data) => onChange(data.value === 'listed' ? [{ match: '', value: '' }] : [])}>
      <Radio value="any" label="Any value, cleaned to letters, digits, dots and dashes" />
      <Radio value="listed" label="Only values I list. Anything else is recorded as other." />
    </RadioGroup>
    {tag.values.length > 0 && <div className={styles.allowed}>
      {tag.values.map((item, index) => <div key={index} className={styles.allowedRow}>
        <Input value={item.match} placeholder="In the token" aria-label={`Allowed value ${index + 1} in the token`} onChange={(_, data) => set(index, { match: data.value })} />
        <Input value={item.value} placeholder="Recorded as" aria-label={`Allowed value ${index + 1} recorded as`} onChange={(_, data) => set(index, { value: data.value.toLowerCase() })} />
        <Button size="small" appearance="subtle" icon={<DeleteRegular />} aria-label={`Remove allowed value ${index + 1}`} onClick={() => onChange(tag.values.filter((_, at) => at !== index))} />
      </div>)}
      <div><Button size="small" icon={<AddRegular />} disabled={tag.values.length >= MAX_ALLOWED_VALUES} onClick={() => onChange([...tag.values, { match: '', value: '' }])}>Add a value</Button></div>
    </div>}
  </>
}

function TagEditor({ initial, settings, groups, pending, onDirty, onCancel, onSave }: {
  initial?: TagDefinition
  settings: TagSettings
  groups: PlaceGroup[]
  pending: boolean
  onDirty: () => void
  onCancel: () => void
  onSave: (tag: TagDefinition, allowPersonal: boolean) => void
}) {
  const [tag, setTag] = useState<TagDefinition>(() => initial ?? newTag())
  const [text, setText] = useState('')
  const [allowPersonal, setAllowPersonal] = useState(false)
  const [startOpen] = useState(() => tag.values.length > 0)
  const preview = usePreview(tag, text)
  const change = (update: Partial<TagDefinition>) => { onDirty(); setTag({ ...tag, ...update }) }
  const taken = new Set(settings.definitions.map((item) => item.key))
  const key = initial?.key ?? tagKey(tag.label, taken)
  const token = tag.source === 'claim'
  const tokenTags = settings.definitions.filter((item) => item.source === 'claim' && item.key !== initial?.key).length
  const full = token && tokenTags >= MAX_TOKEN_TAGS
  const refused = token && preview.isError ? preview.error : null
  const personal = token && Boolean(tag.claim?.trim()) && !refused && Boolean(preview.data?.personal)
  const needsOptIn = personal && !settings.personalClaimsAllowed
  const problem = tagProblem(tag)
  const namesake = tagNamed(tag.label, settings.definitions.filter((item) => item.key !== initial?.key))
  return <div className={styles.editor} role="group" aria-label={initial ? `Edit ${initial.label}` : 'New tag'}>
    <div className={styles.row}>
      <Field label="Name" validationMessage={namesake && `Another tag is already named ${namesake.label}. Choose a different name.`}><Input value={tag.label} maxLength={80} onChange={(_, data) => change({ label: data.value })} /></Field>
      <Field label="Where the value comes from">
        <Select value={tag.source} onChange={(_, data) => change({ source: data.value as TagDefinition['source'], uses: [] })}>
          <option value="claim">The caller&apos;s sign-in token</option>
          <option value="static">I set it</option>
        </Select>
      </Field>
      {token && <Field label="Token claim" hint="Its exact name in the access token." validationState={refused ? 'error' : 'none'}
        validationMessage={refused instanceof Error ? refused.message : undefined}>
        <Input value={tag.claim ?? ''} maxLength={120} onChange={(_, data) => change({ claim: data.value })} />
      </Field>}
    </div>
    {token && <Field label="Used on">
      <RadioGroup layout="horizontal" value={tag.everywhere ? 'all' : 'some'} onChange={(_, data) => change({ everywhere: data.value === 'all' })}>
        <Radio value="all" label="Every call" />
        <Radio value="some" label="Chosen cost centers, models and MCP servers" />
      </RadioGroup>
    </Field>}
    {(!token || !tag.everywhere) && <PlacePicker tag={tag} groups={groups} onChange={(uses) => change({ uses })} />}
    {token && <div className={styles.try}>
      <Field label="Try a value"><Input value={text} placeholder="Such as Human Resources" onChange={(_, data) => setText(data.value)} /></Field>
      <Text className={styles.recorded} role="status">
        {refused ? 'Nothing would be recorded.' : preview.data && tag.claim?.trim()
          ? <>{text.trim() ? 'Recorded as ' : 'Without a value, recorded as '}<code>{preview.data.value}</code></>
          : 'Name the claim to see what is recorded.'}
      </Text>
    </div>}
    {needsOptIn && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      This claim says who the caller is. MOSAIC already reports use by person, so you rarely need it.
      <Checkbox label="Allow claims that identify a person, for the whole organization" checked={allowPersonal}
        onChange={(_, data) => setAllowPersonal(data.checked === true)} />
    </MessageBarBody></MessageBar>}
    {token && <details className={styles.details} open={startOpen}>
      <summary>Allowed values and missing values</summary>
      <div>
        <AllowedValues tag={tag} onChange={(values) => change({ values })} />
        <div className={styles.row}>
          <Field label="When the token has no value"><Input value={tag.fallback} maxLength={64} onChange={(_, data) => change({ fallback: data.value.toLowerCase() })} /></Field>
          {tag.values.length === 0 && <Field label="Longest value kept">
            <Input type="number" min={1} max={64} value={String(tag.maxLength)} onChange={(_, data) => change({ maxLength: Math.min(64, Math.max(1, Math.trunc(Number(data.value)) || 1)) })} />
          </Field>}
        </div>
        <Text size={200} className={styles.muted}>In logs this tag is called <code>{key}</code>.{initial && ' Renaming it keeps that, so past calls still count.'}</Text>
      </div>
    </details>}
    {full && <Text>{count(MAX_TOKEN_TAGS, 'tag')} already come from the token, which is the most there can be.</Text>}
    <div className={styles.actions}>
      <Button appearance="primary" disabled={pending || Boolean(problem) || Boolean(namesake) || Boolean(refused) || full || (needsOptIn && !allowPersonal)}
        onClick={() => onSave(cleanTag({ ...tag, key }), needsOptIn && allowPersonal)}>{initial ? 'Save tag' : 'Add tag'}</Button>
      <Button disabled={pending} onClick={onCancel}>Cancel</Button>
      {problem && tag.label.trim() && <Text size={200} className={styles.muted}>{problem}</Text>}
    </div>
  </div>
}

function Waiting({ publications }: { publications: TagPublication[] }) {
  const waiting = publications.filter((item) => item.waitingKeys.length > 0)
  if (waiting.length === 0) return null
  return <MessageBar intent="warning" layout="multiline"><MessageBarBody>
    {waiting.length === 1 ? '1 gateway policy still uses' : `${waiting.length} gateway policies still use`} the old tags. Review and apply:{' '}
    {waiting.slice(0, LISTED).map((item, index) => <Fragment key={`${item.kind}:${item.id}`}>
      {index > 0 && ', '}<Link to={publicationLink(item)}>{item.name}</Link>
    </Fragment>)}
    {waiting.length > LISTED && ` and ${waiting.length - LISTED} more`}
  </MessageBarBody></MessageBar>
}

/** Every tag, where its value comes from and where it's used. See ADR 0048. */
export function Tags({ costCenters }: { costCenters: CostCenter[] }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const headingId = useId()
  const settings = useQuery({ queryKey: ['tags'], queryFn: () => api.getTags() })
  const { groups, error: placesError } = usePlaces(costCenters)
  const names = useMemo(() => new Map(groups.flatMap((group) => group.items.map((item) => [item.key, item.label] as const))), [groups])
  const [editing, setEditing] = useState<string | null>(null)
  const [removing, setRemoving] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const close = () => { setEditing(null); setRemoving(null); setDirty(false) }
  const save = useMutation({
    mutationFn: (payload: TagSettingsUpdate) => api.updateTags(payload),
    onSuccess: (saved) => { client.setQueryData(['tags'], saved); close() },
  })

  if (settings.isPending) return <Loading label="Loading tags" />
  if (settings.isError) return <ErrorState title="Tags unavailable" error={settings.error} />
  const data = settings.data
  const update = (change: Partial<TagSettingsUpdate>) => save.mutate(tagsUpdate(data, change))
  const store = (tag: TagDefinition, allowPersonal: boolean) => update({
    definitions: data.definitions.some((item) => item.key === tag.key)
      ? data.definitions.map((item) => item.key === tag.key ? tag : item)
      : [...data.definitions, tag],
    ...(allowPersonal ? { personalClaimsAllowed: true } : {}),
  })
  const stale = save.error instanceof ApiError && save.error.body?.details?.reason === 'tagsChanged'
  const open = (key: string) => { save.reset(); setRemoving(null); setDirty(false); setEditing(key) }
  const usedOn = (tag: TagDefinition) => {
    if (tag.everywhere) return 'Every call'
    const places = tag.uses.map((use) => names.get(placeKey(use)) ?? 'Unavailable')
    return places.length === 0 ? 'Nowhere yet'
      : `${places.slice(0, 3).join(', ')}${places.length > 3 ? ` and ${places.length - 3} more` : ''}`
  }
  const source = (tag: TagDefinition) => tag.source === 'static'
    ? { from: 'Set by you', detail: [...new Set(tag.uses.map((use) => use.value))].slice(0, 4).join(', ') }
    : {
      from: 'Sign-in token',
      detail: `${tag.claim} claim${tag.values.length > 0 ? `, ${count(tag.values.length, 'allowed value')}` : ''}${data.personalKeys.includes(tag.key) ? ' · identifies a person' : ''}`,
    }

  return <WorkspaceLeaveGuard dirty={dirty} pending={save.isPending}>{() => <div className={styles.page}>
    <section className={styles.card} aria-label="Recording">
      <div className={styles.head}>
        <Switch label="Record tags on calls" checked={data.enabled} disabled={save.isPending || editing !== null}
          onChange={(_, value) => update({ enabled: value.checked })} />
        <Text className={styles.muted}>Tags only describe a call. They never decide access, who pays or a limit.</Text>
      </div>
      <Waiting publications={data.publications} />
    </section>

    <section className={styles.card} aria-labelledby={headingId}>
      <div className={styles.head}>
        <Title3 as="h2" id={headingId}>Your tags</Title3>
        {editing === null && <Button appearance="primary" icon={<AddRegular />} disabled={save.isPending || data.definitions.length >= MAX_TAGS}
          onClick={() => open('')}>Add a tag</Button>}
      </div>
      {save.isError && <MessageBar intent="error" layout="multiline"><MessageBarBody>
        {save.error instanceof Error ? save.error.message : 'The tags were not saved.'}{' '}
        {stale && <Button size="small" onClick={() => { close(); save.reset(); void settings.refetch() }}>Reload tags</Button>}
      </MessageBarBody></MessageBar>}
      {placesError && <ErrorState title="Some names couldn't be loaded" error={placesError} />}
      {editing !== null && <TagEditor key={editing} initial={data.definitions.find((item) => item.key === editing)} settings={data}
        groups={groups} pending={save.isPending} onDirty={() => setDirty(true)} onCancel={close} onSave={store} />}
      {data.definitions.length === 0 && editing === null && <Text>
        No tags yet. Add one to split usage and cost by something MOSAIC doesn&apos;t know, such as department, project or program.
      </Text>}
      {data.definitions.length > 0 && <div className={styles.scroll}><table className={styles.table}>
        <thead><tr><th>Tag</th><th>Status</th><th>Value comes from</th><th>Used on</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{data.definitions.map((tag) => {
          const status = STATUS[tagStatus(data, tag)]
          const { from, detail } = source(tag)
          return <tr key={tag.key}>
            <td><strong>{tag.label}</strong></td>
            <td><Badge appearance="tint" color={status.color}>{status.label}</Badge></td>
            <td>{from}{detail && <span className={styles.sub}>{detail}</span>}</td>
            <td>{usedOn(tag)}</td>
            <td>
              <Button size="small" appearance="subtle" icon={<EditRegular />} aria-label={`Edit ${tag.label}`} disabled={save.isPending || editing !== null} onClick={() => open(tag.key)} />
              <Button size="small" appearance="subtle" icon={<DeleteRegular />} aria-label={`Remove ${tag.label}`} disabled={save.isPending || editing !== null} onClick={() => { save.reset(); setRemoving(tag.key) }} />
            </td>
          </tr>
        })}</tbody>
      </table></div>}
      {removing !== null && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
        Remove <strong>{data.definitions.find((item) => item.key === removing)?.label}</strong>? Reports stop splitting by it. Values already recorded stay in your logs.
      </MessageBarBody><MessageBarActions>
        <Button size="small" appearance="primary" disabled={save.isPending} onClick={() => update({ definitions: data.definitions.filter((item) => item.key !== removing) })}>Remove tag</Button>
        <Button size="small" disabled={save.isPending} onClick={() => setRemoving(null)}>Keep it</Button>
      </MessageBarActions></MessageBar>}
      <span role="status">{save.isPending ? <Text>Saving…</Text> : save.isSuccess && editing === null ? <Text>Saved.</Text> : null}</span>
    </section>

    <details className={`${styles.card} ${styles.details}`}>
      <summary>Privacy and limits</summary>
      <div>
        <Switch label="Allow claims that identify a person" checked={data.personalClaimsAllowed}
          disabled={save.isPending || editing !== null || data.personalKeys.length > 0} onChange={(_, value) => update({ personalClaimsAllowed: value.checked })} />
        <Text size={200} className={styles.muted}>
          {data.personalKeys.length > 0 ? 'Remove the tags that use one before you turn this off. ' : ''}
          Covers claims such as email and user name. MOSAIC can&apos;t tell what a custom claim holds, so check those yourself.
        </Text>
        <Text size={200} className={styles.muted}>
          {data.definitions.length} of {MAX_TAGS} tags, {data.definitions.filter((item) => item.source === 'claim').length} of {MAX_TOKEN_TAGS} from
          the token. Together they add at most {(data.policyBytes / 1024).toFixed(1)} KB to a gateway policy, of {Math.round(data.policyLimitBytes / 1024)} KB allowed.
        </Text>
      </div>
    </details>
  </div>}</WorkspaceLeaveGuard>
}
