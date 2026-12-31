import {
  Button,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  Select,
  Text,
  Title3,
} from '@fluentui/react-components'
import { AddRegular, DeleteRegular, EditRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { ApiError, useMosaicApi } from '../api'
import { resourceKey } from '../attribution'
import { AI_KIND_LABELS, providerLabel } from '../labels'
import {
  type ClassChanges,
  type ClassDraft,
  type ClassifiableModel,
  type ClassSuggestion,
  MAX_CLASS_DESCRIPTION,
  MAX_CLASS_NAME,
  MAX_CLASSES,
  type ModelClass,
  type ModelClassSettings,
  assignmentsToSave,
  classesProblem,
  classesToSave,
  modelKey,
  remainingChanges,
  savedClasses,
  suggestClasses,
} from '../model-classes'
import { isUnpublished } from '../publication-state'
import type { EntitlementResource } from '../types'
import { EmptyState, ErrorState, Loading } from './AsyncState'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './ModelClasses.module.css'

const SHOWN = 50
const NO_CHANGES: ClassChanges = new Map()
// What the page read is out of date. Nothing was saved, and it has to read again first.
const STALE = new Set(['modelClassesChanged', 'modelReplaced', 'unknownModel'])

function reasonOf(error: unknown): string | null {
  const reason = error instanceof ApiError ? error.body?.details?.reason : null
  return typeof reason === 'string' ? reason : null
}

function useClassifiableModels() {
  const api = useMosaicApi()
  const modelApis = useQuery({ queryKey: ['model-apis'], queryFn: () => api.listModelApis() })
  const pools = useQuery({ queryKey: ['model-pools', 'list'], queryFn: () => api.listModelPools() })
  const publications = useQuery({ queryKey: ['publications'], queryFn: () => api.listPublications() })
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
  const models = useMemo<ClassifiableModel[]>(() => {
    const gatewayNames = new Map((gateways.data ?? []).map((item) => [item.id, item.name]))
    const published = new Map((publications.data ?? []).map((item) => [item.id, item]))
    const found = (modelApis.data ?? []).map((record): ClassifiableModel => {
      const publication = record.publicationId ? published.get(record.publicationId) : undefined
      const resource: EntitlementResource = { kind: 'modelApi', id: record.id }
      return {
        key: modelKey(resource, record.createdAt),
        resource,
        createdAt: record.createdAt,
        name: publication?.displayName ?? record.displayName,
        detail: publication?.deploymentName ?? (record.publicationId ? '' : 'Imported'),
        where: gatewayNames.get(record.gatewayId) ?? 'Unknown gateway',
        state: publication && isUnpublished(publication) ? 'Unpublished' : null,
        provider: publication ? providerLabel(publication.provider) : AI_KIND_LABELS[record.aiKind] ?? '',
        model: publication?.deploymentName ?? null,
      }
    })
    for (const pool of pools.data ?? []) {
      for (const model of pool.models) {
        const resource: EntitlementResource = { kind: 'poolModel', id: model.id, scopeId: pool.id }
        found.push({
          key: modelKey(resource),
          resource,
          createdAt: null,
          name: model.displayName,
          detail: model.modelName ?? model.publicName,
          where: /\bpool$/i.test(pool.displayName.trim()) ? pool.displayName : `${pool.displayName} pool`,
          state: isUnpublished(pool) ? 'Unpublished' : null,
          provider: model.modelFormat ?? pool.vendor ?? '',
          model: model.modelName ?? model.publicName,
        })
      }
    }
    return found.sort((left, right) => left.name.localeCompare(right.name) || left.where.localeCompare(right.where))
  }, [gateways.data, modelApis.data, pools.data, publications.data])
  return {
    models,
    pending: [modelApis, pools, publications, gateways].some((query) => query.isPending),
    error: (modelApis.data ? null : modelApis.error) ?? (pools.data ? null : pools.error),
    namesError: publications.error ?? gateways.error,
    refetch: () => Promise.all([modelApis.refetch(), pools.refetch(), publications.refetch(), gateways.refetch()]),
  }
}

function labelOf(classes: readonly ModelClass[], key: string) {
  return classes.find((item) => item.key === key)?.label ?? key
}

function ClassCell({ model, classes, value, suggestion, disabled, onChoose }: {
  model: ClassifiableModel
  classes: readonly ModelClass[]
  value: string | undefined
  suggestion: ClassSuggestion | undefined
  disabled: boolean
  onChoose: (classKey: string | null) => void
}) {
  const label = suggestion && labelOf(classes, suggestion.classKey)
  return <>
    <Select aria-label={`Class of ${model.name} in ${model.where}`} value={value ?? ''} disabled={disabled}
      onChange={(_, data) => onChoose(data.value || null)}>
      <option value="">No class</option>
      {classes.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
    </Select>
    {suggestion && <span className={styles.suggestion}>
      <span>Suggested: <strong>{label}</strong>, {suggestion.because}</span>
      <Button size="small" disabled={disabled} aria-label={`Use it: ${label} for ${model.name} in ${model.where}`}
        onClick={() => onChoose(suggestion.classKey)}>Use it</Button>
    </span>}
  </>
}

function ClassEditor({ classes, inUse, pending, error, onSave, onClose }: {
  classes: readonly ModelClass[]
  /** Classes a model has, saved or chosen on the page. */
  inUse: ReadonlySet<string>
  pending: boolean
  error: unknown
  onSave: (classes: ModelClass[]) => void
  onClose: () => void
}) {
  // What was open when the editor was, so a new key never matches a class that's being removed.
  const [before] = useState(classes)
  const [drafts, setDrafts] = useState<ClassDraft[]>(() => classes.map((item) => ({
    id: item.key, key: item.key, label: item.label, description: item.description ?? '',
  })))
  const [dirty, setDirty] = useState(false)
  const nextId = useRef(0)
  const surface = useRef<HTMLDivElement>(null)
  const surfaceMotion = useDialogFocusReturn({ open: true, surfaceRef: surface })
  const problem = classesProblem(drafts)
  const stale = STALE.has(reasonOf(error) ?? '')
  const update = (next: ClassDraft[]) => { setDirty(true); setDrafts(next) }
  const change = (id: string, values: Partial<ClassDraft>) =>
    update(drafts.map((item) => item.id === id ? { ...item, ...values } : item))
  return <Dialog open surfaceMotion={surfaceMotion} onOpenChange={(_, data) => {
    // A click beside the editor shouldn't throw away what was typed.
    if (!data.open && !pending && !(dirty && data.type === 'backdropClick')) onClose()
  }}>
    <DialogSurface ref={surface}><DialogBody>
      <DialogTitle>Classes</DialogTitle>
      <DialogContent>
        <div className={styles.editor}>
          <Text>Rename a class, or add your own. You can&apos;t remove a class that a model has.</Text>
          {drafts.map((item, index) => {
            const name = item.label.trim() || 'the new class'
            const used = item.key !== null && inUse.has(item.key)
            return <div key={item.id} className={styles.editorRow}>
              <Field label={index === 0 ? 'Name' : undefined}>
                <Input value={item.label} maxLength={MAX_CLASS_NAME} disabled={pending || stale} aria-label={`Name of class ${index + 1}`}
                  onChange={(_, data) => change(item.id, { label: data.value })} />
              </Field>
              <Field label={index === 0 ? 'What it means (optional)' : undefined}>
                <Input value={item.description} maxLength={MAX_CLASS_DESCRIPTION} disabled={pending || stale}
                  aria-label={`What class ${index + 1} means`} placeholder="For example: cheap and quick"
                  onChange={(_, data) => change(item.id, { description: data.value })} />
              </Field>
              <Button icon={<DeleteRegular />} appearance="subtle" disabled={pending || stale || used} aria-label={`Remove ${name}`}
                title={used ? 'A model has this class. Give it another class and save that first.' : undefined}
                onClick={() => update(drafts.filter((other) => other.id !== item.id))} />
            </div>
          })}
          <div className={styles.actions}>
            <Button icon={<AddRegular />} disabled={pending || stale || drafts.length >= MAX_CLASSES}
              onClick={() => update([...drafts, { id: `new:${nextId.current++}`, key: null, label: '', description: '' }])}>Add a class</Button>
            {drafts.length >= MAX_CLASSES && <Text className={styles.muted}>{MAX_CLASSES} classes is the most you can have.</Text>}
          </div>
          {dirty && problem && <Text role="status" className={styles.muted}>{problem}</Text>}
          {Boolean(error) && (stale
            ? <MessageBar intent="warning" politeness="assertive" layout="multiline"><MessageBarBody>
              The classes or models changed since you opened this, so nothing was saved. Close this and edit the latest ones.
            </MessageBarBody></MessageBar>
            : <ErrorState context="action" title="Classes not saved" error={error} />)}
        </div>
      </DialogContent>
      <DialogActions>
        <Button disabled={pending} onClick={onClose}>{stale ? 'Close' : 'Cancel'}</Button>
        <Button appearance="primary" disabled={!dirty || pending || stale || problem !== null}
          onClick={() => onSave(classesToSave(drafts, before))}>{pending ? 'Saving…' : 'Save classes'}</Button>
      </DialogActions>
    </DialogBody></DialogSurface>
  </Dialog>
}

interface Draft { base: ModelClassSettings; changes: ClassChanges }
interface SaveRequest { from: 'list' | 'editor'; classes: ModelClass[]; base: ModelClassSettings; changes: ClassChanges }
interface Notice { intent: 'warning' | 'success'; title: string; text: string }

/** Every model and its class, changed together and saved once. See ADR 0058. */
export function ModelClasses({ mutationKey }: { mutationKey?: readonly unknown[] }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const headingId = useId()
  const classesId = useId()
  const settings = useQuery({ queryKey: ['model-classes'], queryFn: () => api.getModelClasses() })
  const { models, pending, error, namesError, refetch } = useClassifiableModels()
  // Changes stay on the version they were made on, so a save by someone else can't slip in under them.
  const [draft, setDraft] = useState<Draft | null>(null)
  const [onlyMissing, setOnlyMissing] = useState(false)
  const [shown, setShown] = useState(SHOWN)
  const [editing, setEditing] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const noticeRef = useRef<HTMLDivElement>(null)

  const save = useMutation({
    mutationKey,
    mutationFn: ({ classes, base, changes }: SaveRequest) => api.updateModelClasses({
      revision: base.revision, classes, assignments: assignmentsToSave(base, models, changes),
    }),
    onSuccess: async (saved, request) => {
      // An older answer that's still on its way must not replace what was just saved.
      await client.cancelQueries({ queryKey: ['model-classes'] })
      client.setQueryData(['model-classes'], saved)
      if (request.from === 'list') setDraft(null)
      else {
        setDraft((current) => current && { base: saved, changes: remainingChanges(current.changes, saved) })
        setEditing(false)
      }
      setNotice({ intent: 'success', title: 'Saved.', text: '' })
    },
    onError: async (failure, request) => {
      const reason = reasonOf(failure)
      if (!reason || !STALE.has(reason)) return
      const gone = failure instanceof ApiError ? failure.body?.details?.resource as EntitlementResource | undefined : undefined
      const name = models.find((item) => gone && resourceKey(item.resource) === resourceKey(gone))?.name ?? 'A model'
      const [latest] = await Promise.all([settings.refetch(), refetch()])
      const fresh = latest.isSuccess ? latest.data : null
      // A change made on a model that's gone goes with it. Every other one stays.
      const kept = [...(draft?.changes ?? NO_CHANGES)].filter(([key]) => !gone || !key.startsWith(`${resourceKey(gone)}@`))
      const left = fresh ? remainingChanges(new Map(kept), fresh) : NO_CHANGES
      if (fresh) setDraft(left.size > 0 ? { base: fresh, changes: left } : null)
      if (request.from === 'editor') return
      const next = !fresh ? 'The latest classes couldn’t be loaded. Reload this page before you try again.'
        : reason === 'modelReplaced' ? `The new model starts with no class, so choose its class again.${left.size > 0 ? ' Your other changes are still here.' : ''}`
          : reason === 'unknownModel' ? left.size > 0 ? 'Your other changes are still here. Check them, then save again.' : 'This page now shows the latest.'
            : left.size > 0 ? 'This page now shows the latest, with your changes on top. Check them, then save again.'
              : 'This page now shows the latest, and it already has what you chose.'
      setNotice({
        intent: 'warning',
        title: reason === 'modelReplaced' ? `${name} was removed and published again since you opened this page.`
          : reason === 'unknownModel' ? `${name} was removed since you opened this page.`
            : 'The classes changed since you opened this page.',
        text: `Nothing was saved. ${next}`,
      })
    },
  })

  useEffect(() => {
    if (notice?.intent === 'warning') noticeRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [notice])

  const base = draft?.base ?? settings.data
  const saved = useMemo(() => base ? savedClasses(base) : new Map<string, string>(), [base])
  const changes = draft?.changes ?? NO_CHANGES
  const chosen = useMemo(() => {
    const next = new Map(saved)
    for (const [key, value] of changes) if (value === null) next.delete(key); else next.set(key, value)
    return next
  }, [changes, saved])
  const suggestions = useMemo(() => suggestClasses(models, chosen, base?.classes ?? []), [base, chosen, models])

  if (error ?? (base ? null : settings.error)) {
    return <ErrorState title="Classes unavailable" error={error ?? settings.error} />
  }
  if (!base || pending) return <Loading label="Loading classes" />

  const { classes } = base
  const missing = models.filter((model) => !chosen.has(model.key)).length
  const changed = models.filter((model) => chosen.get(model.key) !== saved.get(model.key)).length
  // By what's saved, so a row stays where it is while someone is choosing.
  const rows = models.filter((model) => !onlyMissing || !saved.has(model.key))
    .sort((left, right) => Number(saved.has(left.key)) - Number(saved.has(right.key)))
  const perClass = new Map<string, number>()
  for (const model of models) {
    const key = chosen.get(model.key)
    if (key) perClass.set(key, (perClass.get(key) ?? 0) + 1)
  }
  function choose(next: Iterable<readonly [string, string | null]>) {
    setNotice(null)
    if (save.isError) save.reset()
    const left = remainingChanges(new Map([...changes, ...next]), base!)
    setDraft(left.size > 0 ? { base: base!, changes: left } : null)
  }
  const listError = save.isError && save.variables.from === 'list' && !STALE.has(reasonOf(save.error) ?? '')

  return <WorkspaceLeaveGuard dirty={changed > 0} pending={save.isPending}>{() => <div className={styles.page}>
    {notice && <MessageBar ref={noticeRef} className={styles.notice} intent={notice.intent}
      politeness={notice.intent === 'warning' ? 'assertive' : 'polite'} layout="multiline">
      <MessageBarBody><strong>{notice.title}</strong> {notice.text}</MessageBarBody>
    </MessageBar>}
    {namesError && <ErrorState title="Some names couldn't be loaded" error={namesError} />}
    <div className={styles.split}>
      <section className={styles.card} aria-labelledby={headingId}>
        <div className={styles.head}>
          <div>
            <Title3 as="h2" id={headingId}>{models.length === 0 ? 'No models yet' : missing === 0 ? 'Every model has a class'
              : `${missing} of ${models.length} models ${missing === 1 ? 'has' : 'have'} no class`}</Title3>
            <Text block className={styles.muted}>
              Cost centers&apos; rules for new models will go by class. Nothing uses a class yet, so saving here changes nobody&apos;s access.
            </Text>
          </div>
          {models.length > 0 && <div className={styles.actions}>
            <Button appearance={onlyMissing ? 'primary' : 'secondary'} onClick={() => { setOnlyMissing(!onlyMissing); setShown(SHOWN) }}>
              {onlyMissing ? 'Show all models' : 'Show only models with no class'}</Button>
            {suggestions.size > 0 && <Button disabled={save.isPending}
              onClick={() => choose([...suggestions].map(([key, item]) => [key, item.classKey] as const))}>
              {suggestions.size === 1 ? 'Use the suggestion' : `Use all ${suggestions.size} suggestions`}</Button>}
          </div>}
        </div>
        {models.length === 0 ? <EmptyState title="Nothing to classify">Publish or import a model, and it&apos;s listed here.</EmptyState>
          : rows.length === 0 ? <Text>Every model has a class.</Text>
            : <table className={styles.table} aria-labelledby={headingId}>
              <thead><tr><th>Model</th><th>Where</th><th>Provider</th><th>Class</th></tr></thead>
              <tbody>{rows.slice(0, shown).map((model) => <tr key={model.key}
                className={chosen.get(model.key) !== saved.get(model.key) ? styles.changed : undefined}>
                <td><strong>{model.name}</strong>{model.detail && <span className={styles.sub}>{model.detail}</span>}</td>
                <td>{model.where}{model.state && <span className={styles.sub}>{model.state}</span>}</td>
                <td>{model.provider}</td>
                <td><ClassCell model={model} classes={classes} value={chosen.get(model.key)} suggestion={suggestions.get(model.key)}
                  disabled={save.isPending} onChoose={(classKey) => choose([[model.key, classKey]])} /></td>
              </tr>)}</tbody>
            </table>}
        {rows.length > shown && <div className={styles.actions}>
          <Button onClick={() => setShown(shown + SHOWN)}>Show more</Button>
          <Text className={styles.muted}>{shown} of {rows.length} shown</Text>
        </div>}
      </section>
      <section className={styles.card} aria-labelledby={classesId}>
        <div className={styles.head}>
          <Title3 as="h2" id={classesId}>Classes</Title3>
          <Button icon={<EditRegular />} aria-label="Edit classes" disabled={save.isPending}
            onClick={() => { save.reset(); setNotice(null); setEditing(true) }}>Edit</Button>
        </div>
        {classes.length === 0 ? <Text className={styles.muted}>No classes. Choose Edit to add one.</Text>
          : <ul className={styles.classes}>{classes.map((item) => <li key={item.key}>
            <span>{item.label}{item.description && <span className={styles.sub}>{item.description}</span>}</span>
            <span className={styles.muted}>{perClass.get(item.key) ?? 0}<span className="sr-only"> models</span></span>
          </li>)}</ul>}
      </section>
    </div>
    {listError && <ErrorState context="action" title="Classes not saved" error={save.error} />}
    {changed > 0 && <div className={styles.save} role="group" aria-label="Unsaved changes">
      <Text role="status">{changed} {changed === 1 ? 'model' : 'models'} changed. Nothing is saved yet.</Text>
      <div className={styles.actions}>
        <Button disabled={save.isPending} onClick={() => { save.reset(); setNotice(null); setDraft(null) }}>Discard</Button>
        <Button appearance="primary" disabled={save.isPending}
          onClick={() => save.mutate({ from: 'list', classes, base, changes })}>{save.isPending ? 'Saving…' : 'Save classes'}</Button>
      </div>
    </div>}
    {editing && <ClassEditor classes={classes} inUse={new Set([...saved.values(), ...chosen.values()])} pending={save.isPending}
      error={save.isError && save.variables.from === 'editor' ? save.error : null} onClose={() => { save.reset(); setEditing(false) }}
      onSave={(next) => save.mutate({ from: 'editor', classes: next, base, changes: NO_CHANGES })} />}
  </div>}</WorkspaceLeaveGuard>
}
