import {
  Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field, Input, MessageBar, MessageBarBody, Select, Switch, Text,
} from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { type AdoptionBounds, type AdoptionMode, type AdoptionSettings, type BoundsDraft, boundsDraft, boundsProblem, boundsToSave, CEILINGS } from '../adoption'
import { ApiError, useMosaicApi } from '../api'
import { shortTime } from '../model-onboarding'
import { ErrorState, Loading } from './AsyncState'
import { useClassLabels } from './useClassLabels'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './Adoption.module.css'
import shared from './ModelOnboarding.module.css'

const SWITCHES = [
  ['automaticAccessAllowed', 'A rule may give a model to every member'],
  ['productionAllowed', 'A rule may add to a production gateway without asking'],
  ['pooledQuotaRequired', 'Every rule must set a monthly amount for everyone together'],
  ['budgetRequired', 'The cost center must have a budget'],
] as const

interface SaveRequest { kind: 'switch' | 'bounds'; base: AdoptionSettings; enabled: boolean; bounds: AdoptionBounds }

/** Whether new models are held for cost centers, and the most any rule may do. See ADR 0058. */
export function NewModelSettings() {
  const api = useMosaicApi()
  const client = useQueryClient()
  const headingId = useId()
  const settings = useQuery({ queryKey: ['adoption-settings'], queryFn: () => api.getAdoptionSettings() })
  const { labels, pending, error: classesError } = useClassLabels()
  // Changes stay on the version they were made on, so a save by someone else can't slip in under them.
  const [draft, setDraft] = useState<{ base: AdoptionSettings; bounds: BoundsDraft } | null>(null)
  const [turningOff, setTurningOff] = useState(false)
  const [saved, setSaved] = useState(false)
  const surface = useRef<HTMLDivElement>(null)
  const motion = useDialogFocusReturn({ open: turningOff, surfaceRef: surface })
  const save = useMutation({
    mutationFn: ({ base, enabled, bounds }: SaveRequest) => api.updateAdoptionSettings({
      expectedRevision: base.revision, enabled, automationEnabled: base.automationEnabled, contactsMayWrite: base.contactsMayWrite,
      bounds, centerBounds: base.centerBounds,
    }),
    onMutate: () => setSaved(false),
    onSuccess: async (next, { kind }) => {
      await client.cancelQueries({ queryKey: ['adoption-settings'] })
      client.setQueryData(['adoption-settings'], next)
      if (kind === 'bounds') { setDraft(null); setSaved(true) } else setDraft((current) => current && { ...current, base: next })
      await client.invalidateQueries({ queryKey: ['adoption-preview'] })
    },
  })
  const error = (settings.data ? null : settings.error) ?? classesError
  if (error) return <ErrorState title="Settings for new models unavailable" error={error} />
  if (!settings.data || pending) return <Loading label="Loading settings for new models" />

  const base = draft?.base ?? settings.data
  const before = boundsDraft(base.bounds)
  const bounds = draft?.bounds ?? before
  const problem = boundsProblem(bounds)
  const dirty = problem !== null || JSON.stringify(boundsToSave(bounds)) !== JSON.stringify(boundsToSave(before))
  const stale = save.isError && save.error instanceof ApiError && save.error.body?.details?.reason === 'adoptionSettingsChanged'
  const disabled = save.isPending || stale
  const most = new Map(bounds.classes.map((item) => [item.classKey, item.most]))
  const own = base.centerBounds.length

  function change(values: Partial<BoundsDraft>) {
    setSaved(false)
    if (save.isError && !stale) save.reset()
    setDraft({ base, bounds: { ...bounds, ...values } })
  }
  function allow(classKey: string, value: string) {
    const next = new Map(most)
    if (value === 'none') next.delete(classKey); else next.set(classKey, value as AdoptionMode)
    // In the order the classes have, so that choosing and then undoing leaves nothing to save.
    const order = [...new Set([...base.bounds.classes.map((item) => item.classKey), ...labels.keys()])]
    change({ classes: order.filter((key) => next.has(key)).map((key) => ({ classKey: key, most: next.get(key)! })) })
  }
  function discard() { save.reset(); setDraft(null) }
  // A refetch that fails doesn't throw. What was changed goes only once the latest is here.
  const loadLatest = () => void settings.refetch().then((latest) => { if (latest.isSuccess) discard() })
  const turn = (enabled: boolean) => save.mutate({ kind: 'switch', base, enabled, bounds: base.bounds })

  return <WorkspaceLeaveGuard dirty={dirty} pending={save.isPending}>{() => <div className={shared.stack}>
    <div className={shared.switches}>
      <div className={`${shared.switchRow} ${styles.switchCard}`}>
        <Switch label="Hold new models for cost centers" checked={base.enabled} disabled={disabled}
          onChange={(_, data) => { if (data.checked) turn(true); else setTurningOff(true) }} />
        <Text className={shared.muted}>{base.enabled
          ? `On since ${shortTime(base.startedAt)}. A model published after that waits for an administrator, in each cost center whose rules match it.`
          : 'Off. Nothing looks at new models. Once it’s on, models published from then on wait for an administrator.'}</Text>
      </div>
      <div className={`${shared.switchRow} ${styles.switchCard}`}>
        <Switch label="Add without asking" checked={base.automationEnabled} disabled />
        <Text className={shared.muted}>Not available yet. Every rule asks first, whatever it says.</Text>
      </div>
      <div className={`${shared.switchRow} ${styles.switchCard}`}>
        <Switch label="Contacts write their cost center’s rules" checked={base.contactsMayWrite} disabled />
        <Text className={shared.muted}>Not available yet. Only administrators write rules.</Text>
      </div>
    </div>
    {stale ? <MessageBar intent="warning" politeness="assertive" layout="multiline"><MessageBarBody>
      <strong>Someone else changed these settings since you opened them, so nothing was saved.</strong> Load the latest, then make your changes again.{' '}
      <Button size="small" onClick={loadLatest}>Load the latest</Button>
      {settings.isRefetchError && <Text block>The latest settings couldn’t be loaded. Your changes are still here. Try again.</Text>}
    </MessageBarBody></MessageBar> : save.isError && <ErrorState context="action" title="Not saved" error={save.error} />}
    <section className={shared.card} aria-labelledby={headingId} data-workspace-editor>
      <h3 id={headingId} className={styles.title}>What rules may do</h3>
      <Text className={shared.muted}>No rule can go past this, whoever writes it. A rule that does can&apos;t be saved. Rules are on each <Link to="/cost-centers">cost center&apos;s</Link> page.</Text>
      {labels.size === 0 ? <Text>There are no classes. <Link to="/models?tab=classes">Add one</Link></Text> : <div className={shared.scroll}><table className={shared.table} aria-labelledby={headingId}>
        <thead><tr><th>Class</th><th>A rule for it may</th></tr></thead>
        <tbody>{[...labels].map(([key, label]) => <tr key={key}><td>{label}</td>
          <td><Select className={styles.select} aria-label={`What a rule may do with ${label} models`} value={most.get(key) ?? 'none'} disabled={disabled}
            onChange={(_, data) => allow(key, data.value)}>
            <option value="none">Do nothing. Not allowed</option><option value="hold">Ask first only</option><option value="add">Add without asking</option>
          </Select></td></tr>)}</tbody>
      </table></div>}
      <div className={styles.switches}>{SWITCHES.map(([field, label]) => <Switch key={field} label={label} checked={bounds[field]} disabled={disabled}
        onChange={(_, data) => change({ [field]: data.checked })} />)}</div>
      <details className={shared.technical}><summary>Highest limits and prices</summary>
        <Text block className={shared.muted} style={{ marginTop: 8 }}>Leave one empty for no highest amount. If you set one, every rule has to set that limit.</Text>
        <div className={styles.fields}>
          {CEILINGS.map(({ field, label, money }) => <Field key={field} label={label}><Input className={shared.number} inputMode={money ? 'decimal' : 'numeric'}
            contentBefore={money ? '$' : undefined} value={bounds[field]} disabled={disabled} onChange={(_, data) => change({ [field]: data.value })} /></Field>)}
          <Field label="Models added without asking, in 30 days"><Input className={shared.number} inputMode="numeric" value={bounds.maxAdds} disabled={disabled}
            onChange={(_, data) => change({ maxAdds: data.value })} /></Field>
        </div>
      </details>
      {own > 0 && <Text className={shared.muted}>{own} cost center{own === 1 ? ' has stricter limits' : 's have stricter limits'} of {own === 1 ? 'its' : 'their'} own, set with the API. Saving here keeps them.</Text>}
      {saved && <MessageBar intent="success" politeness="polite"><MessageBarBody>Saved.</MessageBarBody></MessageBar>}
      {dirty && !stale && <div className={styles.save} role="group" aria-label="Unsaved settings">
        <Text role="status">{problem ?? 'Nothing is saved yet.'}</Text>
        <div className={shared.actions}>
          <Button disabled={disabled} onClick={discard}>Discard</Button>
          <Button appearance="primary" disabled={disabled || problem !== null}
            onClick={() => save.mutate({ kind: 'bounds', base, enabled: base.enabled, bounds: boundsToSave(bounds) })}>{save.isPending ? 'Saving…' : 'Save'}</Button>
        </div>
      </div>}
    </section>
    <Dialog open={turningOff} surfaceMotion={motion} onOpenChange={(_, data) => { if (!data.open) setTurningOff(false) }}>
      <DialogSurface ref={surface}><DialogBody>
        <DialogTitle>Stop holding new models?</DialogTitle>
        <DialogContent>Models published while this is off never count as new, even after you turn it on again. What already waits stays, but it can only be dismissed until then.</DialogContent>
        <DialogActions>
          <Button onClick={() => setTurningOff(false)}>Cancel</Button>
          <Button appearance="primary" onClick={() => { setTurningOff(false); turn(false) }}>Turn off</Button>
        </DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </div>}</WorkspaceLeaveGuard>
}
