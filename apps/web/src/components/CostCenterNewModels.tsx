import {
  Button, Checkbox, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field, Input, MessageBar, MessageBarBody,
  Radio, RadioGroup, Select, Switch, Text,
} from '@fluentui/react-components'
import { AddRegular, ArrowDownRegular, ArrowUpRegular, DeleteRegular } from '@fluentui/react-icons'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useId, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  ACCESS_LABELS, type AdoptedAccess, type AdoptionMode, type AdoptionPolicy, type AdoptionRule, allowedClasses, classNames, type LimitField,
  limitsToCopy, MAX_RULE_NAME, MAX_RULES, MODE_LABELS, PERIOD_LABELS, previewSays, type RuleDraft, ruleDraft, rulesProblem, rulesToSave, sameRules,
} from '../adoption'
import { ApiError, useMosaicApi } from '../api'
import { resourceKey } from '../attribution'
import { costCenterSetupState } from '../cost-centers'
import { providerLabels } from '../labels'
import type { CostCenter, EntitlementResource, ModelProvider, QuotaPeriod } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { NewModelAdds } from './NewModelAdds'
import { useClassLabels } from './useClassLabels'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './Adoption.module.css'
import shared from './ModelOnboarding.module.css'

const PROVIDERS = Object.entries(providerLabels) as [ModelProvider, string][]
const PERIODS = Object.entries(PERIOD_LABELS) as [QuotaPeriod, string][]
const PREVIEWED = 10
const drafts = (policy: AdoptionPolicy | null) => (policy?.rules ?? []).map((rule, index) => ruleDraft(`saved:${index}`, rule))

/** What a model is called, for the limits a rule copies. */
function useModelNames() {
  const api = useMosaicApi()
  const models = useQuery({ queryKey: ['model-apis'], queryFn: () => api.listModelApis() })
  const pools = useQuery({ queryKey: ['model-pools', 'list'], queryFn: () => api.listModelPools() })
  return useMemo(() => {
    const names = new Map<string, string>((models.data ?? []).map((item) => [resourceKey({ kind: 'modelApi', id: item.id }), item.displayName]))
    for (const pool of pools.data ?? []) {
      for (const model of pool.models) names.set(resourceKey({ kind: 'poolModel', id: model.id, scopeId: pool.id }), `${model.displayName} in ${pool.displayName}`)
    }
    return (resource: EntitlementResource) => names.get(resourceKey(resource)) ?? 'A model that’s gone'
  }, [models.data, pools.data])
}

function Amount({ rule, field, label, period, onPeriod, onChange, disabled }: {
  rule: RuleDraft; field: LimitField; label: string; disabled: boolean
  period?: QuotaPeriod; onPeriod?: (period: QuotaPeriod) => void; onChange: (values: Partial<RuleDraft>) => void
}) {
  return <Field label={label}><div className={styles.amount}>
    <Input className={shared.number} inputMode="numeric" value={rule[field]} disabled={disabled} aria-label={label} onChange={(_, data) => onChange({ [field]: data.value })} />
    {period && <Select value={period} disabled={disabled} aria-label={`${label}, in`} onChange={(_, data) => onPeriod?.(data.value as QuotaPeriod)}>
      {PERIODS.map(([key, name]) => <option key={key} value={key}>{name}</option>)}</Select>}
  </div></Field>
}

function RuleDetails({ rule, labels, allowed, copies, nameOf, disabled, onChange }: {
  rule: RuleDraft; labels: ReadonlyMap<string, string>; allowed: ReadonlySet<string>; copies: EntitlementResource[]
  nameOf: (resource: EntitlementResource) => string; disabled: boolean; onChange: (values: Partial<RuleDraft>) => void
}) {
  const toggle = <T extends string>(list: T[], item: T) => list.includes(item) ? list.filter((other) => other !== item) : [...list, item]
  return <div>
    <div className={shared.field}><span className={shared.fieldLabel}>Name</span>
      <Input aria-label="Name of the rule" value={rule.name} maxLength={MAX_RULE_NAME} disabled={disabled} placeholder="For example: Small models"
        onChange={(_, data) => onChange({ name: data.value })} /></div>
    <div className={shared.field}><span className={shared.fieldLabel}>Classes it covers</span>
      <div className={shared.boxes} role="group" aria-label="Classes it covers">{[...labels].map(([key, label]) => <Checkbox key={key} disabled={disabled}
        label={allowed.has(key) ? label : `${label} (not allowed in Settings)`} checked={rule.classes.includes(key)}
        onChange={() => onChange({ classes: toggle(rule.classes, key) })} />)}</div></div>
    <div className={shared.field}><span className={shared.fieldLabel}>Providers<small>None ticked means any</small></span>
      <div className={shared.boxes} role="group" aria-label="Providers">{PROVIDERS.map(([key, label]) => <Checkbox key={key} disabled={disabled}
        label={label} checked={rule.providers.includes(key)} onChange={() => onChange({ providers: toggle(rule.providers, key) })} />)}</div></div>
    <div className={shared.field}><span className={shared.fieldLabel}>Limits</span>
      <div>
        <RadioGroup aria-label="Where the limits come from" layout="horizontal" value={rule.copyFrom ? 'copy' : 'set'} disabled={disabled}
          onChange={(_, data) => onChange({ copyFrom: data.value === 'copy' ? copies[0] ?? null : null })}>
          <Radio value="set" label="Set them here" />
          <Radio value="copy" label="Copy this cost center’s limits on another model" disabled={copies.length === 0} />
        </RadioGroup>
        {rule.copyFrom ? <Field label="Copy the limits on"><Select value={resourceKey(rule.copyFrom)} disabled={disabled}
          onChange={(_, data) => onChange({ copyFrom: copies.find((item) => resourceKey(item) === data.value) ?? null })}>
          {copies.map((item) => <option key={resourceKey(item)} value={resourceKey(item)}>{nameOf(item)}</option>)}</Select></Field>
          : <div className={styles.fields}>
            <Amount rule={rule} field="tokenQuota" label="Tokens in all, each person" period={rule.tokenQuotaPeriod} disabled={disabled}
              onPeriod={(tokenQuotaPeriod) => onChange({ tokenQuotaPeriod })} onChange={onChange} />
            <Amount rule={rule} field="callsPerMinute" label="Calls a minute, each person" disabled={disabled} onChange={onChange} />
            <Amount rule={rule} field="callQuota" label="Calls in all, each person" period={rule.callQuotaPeriod} disabled={disabled}
              onPeriod={(callQuotaPeriod) => onChange({ callQuotaPeriod })} onChange={onChange} />
            <Amount rule={rule} field="monthlyCalls" label="Calls a month, everyone together" disabled={disabled} onChange={onChange} />
          </div>}
      </div></div>
  </div>
}

function Preview({ costCenterId, rules, labels, automationEnabled }: {
  costCenterId: string; rules: AdoptionRule[]; labels: ReadonlyMap<string, string>; automationEnabled: boolean
}) {
  const api = useMosaicApi()
  const headingId = useId()
  const [shown, setShown] = useState(PREVIEWED)
  const preview = useInfiniteQuery({
    queryKey: ['adoption-preview', costCenterId, rules],
    queryFn: ({ pageParam }) => api.previewAdoptionPolicy(costCenterId, rules, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last) => last.nextSkip ?? undefined,
  })
  const items = preview.data?.pages.flatMap((page) => page.items) ?? []
  const unclassified = preview.data?.pages[0].unclassifiedModels ?? 0
  return <section aria-labelledby={headingId} className={shared.stack} style={{ gap: 8 }}>
    <h4 id={headingId}>If the models you publish today were new</h4>
    {preview.isPending ? <Loading label="Working out what these rules would do" />
      : preview.isError ? <ErrorState title="The preview isn’t available" error={preview.error} />
        : items.length === 0 ? <Text className={shared.muted}>No published model has a class yet.</Text>
          : <div className={shared.scroll}><table className={shared.table} aria-labelledby={headingId}>
            <thead><tr><th>Model</th><th>Class</th><th>Rule</th><th>What would happen</th></tr></thead>
            <tbody>{items.slice(0, shown).map((item) => {
              const says = previewSays(item.whenOn, automationEnabled)
              return <tr key={resourceKey(item.resource)}><td>{item.modelName}</td><td>{labels.get(item.classKey) ?? item.classKey}</td><td>{item.rule ?? 'None'}</td>
                <td>{says.label}{says.why && <span className={styles.sub}>{says.why}</span>}</td></tr>
            })}</tbody>
          </table></div>}
    {(items.length > shown || preview.hasNextPage) && <div><Button size="small" disabled={preview.isFetchingNextPage} onClick={() => {
      if (items.length < shown + 50 && preview.hasNextPage) void preview.fetchNextPage()
      setShown(shown + 50)
    }}>Show more</Button></div>}
    {unclassified > 0 && <Text className={shared.muted}>
      {unclassified} more {unclassified === 1 ? 'has' : 'have'} no class, so no rule covers {unclassified === 1 ? 'it' : 'them'}. <Link to="/models?tab=classes">Give models a class</Link>
    </Text>}
  </section>
}

interface Draft { base: AdoptionPolicy | null; rules: RuleDraft[] }
interface SaveRequest { kind: 'rules' | 'switch'; base: AdoptionPolicy | null; rules: AdoptionRule[]; enabled: boolean }

function problemsOf(error: unknown): { rule: string; message: string }[] {
  const problems = error instanceof ApiError ? error.body?.details?.problems : null
  return Array.isArray(problems) ? problems as { rule: string; message: string }[] : []
}
const reasonOf = (error: unknown) => error instanceof ApiError ? error.body?.details?.reason : undefined

/** One cost center's rules for new models, what waits for it, and what the rules would do. See ADR 0058. */
export function CostCenterNewModels({ costCenter }: { costCenter: CostCenter }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const headingId = useId()
  const key = ['adoption-policy', costCenter.id]
  const general = costCenterSetupState(costCenter) === 'exempt'
  const settings = useQuery({ queryKey: ['adoption-settings'], queryFn: () => api.getAdoptionSettings() })
  const policy = useQuery({
    queryKey: key,
    queryFn: () => api.getAdoptionPolicy(costCenter.id).catch((error: unknown) => {
      // It has no rules yet.
      if (error instanceof ApiError && error.status === 404) return null
      throw error
    }),
  })
  const { labels, pending: classesPending, error: classesError } = useClassLabels()
  const nameOf = useModelNames()
  // Changes stay on the version they were made on, so a save by someone else can't slip in under them.
  const [draft, setDraft] = useState<Draft | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [previewed, setPreviewed] = useState<AdoptionRule[] | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [saved, setSaved] = useState(false)
  const nextId = useRef(0)
  const surface = useRef<HTMLDivElement>(null)
  const addButton = useRef<HTMLButtonElement>(null)
  const motion = useDialogFocusReturn({ open: confirming, surfaceRef: surface })

  const save = useMutation({
    mutationFn: ({ base, rules, enabled }: SaveRequest) => api.saveAdoptionPolicy(costCenter.id, {
      expectedVersion: base?.version ?? null, enabled, enableConfirmed: enabled, rules,
    }),
    onMutate: () => setSaved(false),
    onSuccess: async (next, { kind }) => {
      // An older answer that's still on its way must not replace what was just saved.
      await client.cancelQueries({ queryKey: key })
      client.setQueryData(key, next)
      if (kind === 'rules') { setDraft(null); setPreviewed(null); setSelected(null); setSaved(true) }
      else setDraft((current) => current && { ...current, base: next })
      await client.invalidateQueries({ queryKey: ['adoptions'] })
    },
  })

  const error = (settings.data ? null : settings.error) ?? (policy.data === undefined ? policy.error : null) ?? classesError
  if (error) return <ErrorState title="Rules for new models unavailable" error={error} />
  if (!settings.data || policy.data === undefined || classesPending) return <Loading label="Loading rules for new models" />

  const base = draft ? draft.base : policy.data
  const before = drafts(base)
  const rules = draft?.rules ?? before
  const dirty = !sameRules(rules, before)
  const problem = rulesProblem(rules)
  const enabled = Boolean(base?.enabled)
  const busy = save.isPending
  const allowed = allowedClasses(settings.data, costCenter.id)
  const savedRules = base?.rules ?? []
  const ready = dirty && !problem ? rulesToSave(rules, general) : null
  const asked = previewed ?? savedRules
  const stale = save.isError && reasonOf(save.error) === 'adoptionPolicyChanged'

  function update(next: RuleDraft[]) {
    setSaved(false)
    if (save.isError && !stale) save.reset()
    // It was of the rules before this change.
    setPreviewed(null)
    setDraft({ base, rules: next })
  }
  const change = (id: string, values: Partial<RuleDraft>) => update(rules.map((item) => item.id === id ? { ...item, ...values } : item))
  function move(index: number, by: number) {
    const next = [...rules]
    next.splice(index + by, 0, ...next.splice(index, 1))
    update(next)
  }
  function add() {
    const id = `new:${nextId.current++}`
    update([...rules, ruleDraft(id)])
    setSelected(id)
  }
  function discard() { save.reset(); setDraft(null); setPreviewed(null); setSelected(null) }
  // A refetch that fails doesn't throw. What was typed goes only once the latest is here.
  const loadLatest = () => void policy.refetch().then((latest) => { if (latest.isSuccess) discard() })
  const turn = (on: boolean) => save.mutate({ kind: 'switch', base, rules: savedRules, enabled: on })

  return <WorkspaceLeaveGuard dirty={dirty} pending={busy}>{() => <div className={shared.stack}>
    <div className={shared.switchRow}>
      <Switch label="Use these rules for new models" checked={enabled} disabled={busy || stale || (!enabled && (dirty || savedRules.length === 0))}
        onChange={(_, data) => { if (data.checked) setConfirming(true); else turn(false) }} />
      <Text className={shared.muted}>{!settings.data.enabled
        ? <>Holding new models is off for every cost center, so these rules do nothing. <Link to="/settings?tab=newModels">Turn it on in Settings</Link></>
        : enabled ? 'On. A new model these rules match waits for approval. Nothing is added without asking.'
          : savedRules.length === 0 ? 'Off. Save a rule first, then turn it on.'
            : dirty ? 'Off. Save or discard your changes before you turn it on.'
              : 'Off. A new model reaches this cost center only when someone adds it.'}</Text>
    </div>
    <NewModelAdds costCenterId={costCenter.id} off={!settings.data.enabled} />
    <section className={shared.card} aria-labelledby={headingId} data-workspace-editor>
      <div className={shared.cardHead}>
        <h3 id={headingId} className={styles.title}>Rules</h3>
        <Button ref={addButton} icon={<AddRegular />} disabled={busy || stale || rules.length >= MAX_RULES} onClick={add}>Add a rule</Button>
      </div>
      <Text className={shared.muted}>Read in order. The first that matches a new model is the only one used. A rule never changes a model this cost center already has.</Text>
      {allowed.size === 0 && <MessageBar intent="info" layout="multiline"><MessageBarBody>
        No rule may do anything yet. <Link to="/settings?tab=newModels">Choose what rules may do in Settings</Link>
      </MessageBarBody></MessageBar>}
      {rules.length === 0 ? <Text>No rules yet.</Text> : <div className={shared.scroll}><table className={shared.table} aria-labelledby={headingId}>
        <thead><tr><th>A new model of class</th><th>Do this</th>{!general && <th>Who gets it</th>}<th>Tokens a minute, each person</th>
          <th>Tokens a month, everyone</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{rules.map((rule, index) => {
          const name = rule.name.trim() || `rule ${index + 1}`
          const shown = rule.id === selected
          const off = busy || stale
          return <Fragment key={rule.id}>
            <tr className={shown ? styles.open : undefined}>
              <td>{classNames(rule.classes, labels) || 'No class yet'}<span className={styles.sub}>{rule.name || 'No name yet'}</span></td>
              <td><Select className={styles.select} aria-label={`What ${name} does`} value={rule.mode} disabled={off}
                onChange={(_, data) => change(rule.id, { mode: data.value as AdoptionMode })}>
                {Object.entries(MODE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select>
                {rule.mode === 'add' && !settings.data.automationEnabled && <span className={styles.sub}>Not available yet, so it asks first</span>}</td>
              {!general && <td><Select className={styles.select} aria-label={`Who gets it by ${name}`} value={rule.access} disabled={off}
                onChange={(_, data) => change(rule.id, { access: data.value as AdoptedAccess })}>
                {Object.entries(ACCESS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select></td>}
              {rule.copyFrom ? <td colSpan={2}>The limits on {nameOf(rule.copyFrom)}<span className={styles.sub}>As they are when the model is new</span></td> : <>
                <td><Input className={styles.amountCell} inputMode="numeric" aria-label={`Tokens a minute for each person by ${name}`} value={rule.tokensPerMinute} disabled={off}
                  onChange={(_, data) => change(rule.id, { tokensPerMinute: data.value })} /></td>
                <td><Input className={styles.amountCell} inputMode="numeric" aria-label={`Tokens a month for everyone by ${name}`} value={rule.monthlyTokens} disabled={off}
                  onChange={(_, data) => change(rule.id, { monthlyTokens: data.value })} /></td></>}
              <td><div className={styles.rowActions}>
                <Button size="small" appearance="subtle" aria-expanded={shown} aria-label={`${shown ? 'Hide' : 'Edit'} the rest of ${name}`}
                  onClick={() => setSelected(shown ? null : rule.id)}>{shown ? 'Hide' : 'Edit'}</Button>
                {rules.length > 1 && <>
                  <Button size="small" appearance="subtle" icon={<ArrowUpRegular />} aria-label={`Move ${name} up`} disabled={off || index === 0} onClick={() => move(index, -1)} />
                  <Button size="small" appearance="subtle" icon={<ArrowDownRegular />} aria-label={`Move ${name} down`} disabled={off || index === rules.length - 1} onClick={() => move(index, 1)} /></>}
                <Button size="small" appearance="subtle" icon={<DeleteRegular />} aria-label={`Remove ${name}`} disabled={off}
                  onClick={() => { update(rules.filter((item) => item.id !== rule.id)); addButton.current?.focus() }} />
              </div></td>
            </tr>
            {shown && <tr className={styles.detail}><td colSpan={general ? 5 : 6}>
              <RuleDetails rule={rule} labels={labels} allowed={allowed} copies={limitsToCopy(costCenter.limits, rule.copyFrom)} nameOf={nameOf} disabled={off}
                onChange={(values) => change(rule.id, values)} />
            </td></tr>}
          </Fragment>
        })}</tbody>
      </table></div>}
      {stale ? <MessageBar intent="warning" politeness="assertive" layout="multiline"><MessageBarBody>
        <strong>Someone else changed these rules since you opened them, so nothing was saved.</strong> Load the latest rules, then make your changes again.{' '}
        <Button size="small" onClick={loadLatest}>Load the latest rules</Button>
        {policy.isRefetchError && <Text block>The latest rules couldn’t be loaded. Your changes are still here. Try again.</Text>}
      </MessageBarBody></MessageBar>
        : save.isError && (problemsOf(save.error).length > 0 ? <MessageBar intent="error" politeness="assertive" layout="multiline"><MessageBarBody>
          <strong>Not saved. These rules go past what Settings allow.</strong>
          <ul className={styles.reasons}>{problemsOf(save.error).map((item, index) => <li key={index}>{item.rule}: {item.message}</li>)}</ul>
        </MessageBarBody></MessageBar> : <ErrorState context="action" title="Rules not saved" error={save.error} />)}
      {saved && <MessageBar intent="success" politeness="polite"><MessageBarBody>Rules saved. They cover models published from now on.</MessageBarBody></MessageBar>}
      {dirty && !stale && <div className={styles.save} role="group" aria-label="Unsaved rules">
        <Text role="status">{problem ?? (enabled ? 'Nothing is saved yet. These rules are on, so your changes count as soon as you save.' : 'Nothing is saved yet.')}</Text>
        <div className={shared.actions}>
          <Button disabled={busy} onClick={discard}>Discard</Button>
          <Button disabled={busy || !ready} onClick={() => setPreviewed(ready)}>Preview</Button>
          <Button appearance="primary" disabled={busy || !ready} onClick={() => { if (ready) save.mutate({ kind: 'rules', base, rules: ready, enabled }) }}>{busy ? 'Saving…' : 'Save rules'}</Button>
        </div>
      </div>}
      {asked.length > 0 && <>
        {previewed && <Text className={shared.muted}>This preview is of your unsaved rules.</Text>}
        <Preview key={JSON.stringify(asked)} costCenterId={costCenter.id} rules={asked} labels={labels} automationEnabled={settings.data.automationEnabled} />
      </>}
    </section>
    <Dialog open={confirming} surfaceMotion={motion} onOpenChange={(_, data) => { if (!data.open) setConfirming(false) }}>
      <DialogSurface ref={surface}><DialogBody>
        <DialogTitle>Use these rules for new models?</DialogTitle>
        <DialogContent>From now on, a new model that matches {savedRules.length === 1 ? 'the rule' : `one of the ${savedRules.length} rules`} waits
          for an administrator to approve it for {costCenter.name}. Models you already publish stay as they are.</DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirming(false)}>Cancel</Button>
          <Button appearance="primary" onClick={() => { setConfirming(false); turn(true) }}>Turn on</Button>
        </DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </div>}</WorkspaceLeaveGuard>
}
