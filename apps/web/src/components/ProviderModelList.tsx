import {
  Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field, Switch,
} from '@fluentui/react-components'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { listCompany, listedDay, listedStatus, notProof, whatIsKept } from '../provider-model-list'
import type { ModelEndpoint, ModelProposalDetail, ModelProposalSummary, ModelProvider } from '../types'
import { ErrorState } from './AsyncState'
import { Fact } from './DiscoveryFact'
import { formatTimestamp } from '../publication-state'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import bench from './ModelDiscoveryWorkbench.module.css'
import styles from './ProviderModelList.module.css'

export function DeclaredByYou() {
  return <Badge appearance="tint" color="informative">Declared by you</Badge>
}

/** The switch for a provider whose list is read with the endpoint's API key. */
export function ModelListSwitch({ endpoint, company }: { endpoint: ModelEndpoint; company: string }) {
  const on = endpoint.modelList?.enabled === true
  const proof = notProof(endpoint.provider)
  return <ListReadingSwitch endpoint={endpoint} company={company} on={on}
    hint={on
      ? `On since ${formatTimestamp(endpoint.modelList?.changedAt)}. MOSAIC sends the key to ${company} for this only when you choose Discover changes. ${proof}`
      : `Off. MOSAIC sends the key to ${company} only for Check key, and reads only whether it was accepted.`}
    terms={<>
      <li>When you choose <strong>Discover changes</strong>, MOSAIC sends this endpoint&apos;s API key
        to {new URL(endpoint.endpoint).host} in a request that lists models. It&apos;s the request Check
        key sends, and it runs no model. A long list takes more than one.</li>
      <li>{whatIsKept(endpoint.provider)}</li>
      <li>{proof}</li>
      <li>MOSAIC never sends it on a schedule. What it finds doesn&apos;t appear under New models, and no
        onboarding policy acts on it.</li>
    </>} />
}

/**
 * Whether MOSAIC may read a provider's model list. Turning it on says what is sent and kept, and is
 * confirmed. Turning it off isn't, because it only stops something.
 */
export function ListReadingSwitch({ endpoint, company, on, role, hint, terms, children }: {
  endpoint: ModelEndpoint
  company: string
  on: boolean
  /** The AWS role the page names. The API refuses it if another renews the key by then. */
  role?: string
  hint: string
  terms: ReactNode
  children?: ReactNode
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const surfaceRef = useRef<HTMLDivElement>(null)
  const [confirming, setConfirming] = useState(false)
  const motion = useDialogFocusReturn({ open: confirming, surfaceRef })
  const save = useMutation({
    mutationFn: (readModelList: boolean) => api.updateModelEndpoint(
      endpoint.id, readModelList && role ? { readModelList, modelListRole: role } : { readModelList }),
    onSuccess: async saved => {
      cache.setQueryData<ModelEndpoint[]>(['model-endpoints'], current =>
        current?.map(item => (item.id === saved.id ? saved : item)))
      setConfirming(false)
      await cache.invalidateQueries({ queryKey: ['model-endpoints'] })
      await cache.invalidateQueries({ queryKey: ['model-discovery', endpoint.id] })
    },
  })
  const label = `Let MOSAIC read ${company}'s model list`
  return <section className={styles.setting} aria-label={`Reading ${company}'s model list`}>
    <Field hint={hint}>
      <Switch checked={on} label={label} disabled={save.isPending} onChange={(_, data) => {
        save.reset()
        if (data.checked) setConfirming(true)
        else save.mutate(false)
      }} />
    </Field>
    {save.isError && !confirming && <ErrorState title="MOSAIC didn't save this setting" error={save.error} />}
    <Dialog open={confirming} surfaceMotion={motion} onOpenChange={(_, data) => {
      if (!data.open && !save.isPending) setConfirming(false)
    }}>
      <DialogSurface ref={surfaceRef}><DialogBody>
        <DialogTitle>Let MOSAIC read {company}&apos;s model list for {endpoint.name}?</DialogTitle>
        <DialogContent>
          {save.isError && <ErrorState title="MOSAIC didn't save this setting" error={save.error} />}
          <ul className={styles.terms}>{terms}</ul>
          {children}
        </DialogContent>
        <DialogActions>
          <Button appearance="secondary" disabledFocusable={save.isPending} onClick={() => setConfirming(false)}>Cancel</Button>
          <Button appearance="primary" disabledFocusable={save.isPending}
            onClick={() => { if (!save.isPending) save.mutate(true) }}>{save.isPending ? 'Turning on…' : 'Turn on'}</Button>
        </DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </section>
}

/** A listed or declared model's source, its place on the list, and whether it's published. */
export function ListedModelFacts({ item, provider }: { item: ModelProposalSummary; provider: ModelProvider }) {
  // Gateways, because a model's row can have several declared IDs published on one, and a pool there can
  // serve it with or without a publication of its own.
  const applied = new Set([
    ...item.publications.filter(publication => publication.appliedApiRecorded),
    ...item.pools.filter(pool => pool.appliedBackendRecorded && !pool.drained),
  ].map(({ gatewayId }) => gatewayId)).size
  const { state, label, detail } = listedStatus(item, provider)
  return <>
    <td><span className={styles.sources}>
      {item.listed && <Badge appearance="tint" color="brand">Listed by {listCompany(provider)}</Badge>}
      {item.deployments.length > 0 && <DeclaredByYou />}
    </span></td>
    <td><Fact state={state} detail={detail}>{label}</Fact></td>
    <td><Fact state={applied ? 'yes' : 'no'}
      detail={item.pools.length > 0 && `In ${item.pools.length === 1 ? 'pool' : 'pools'} ${item.pools.map(pool => pool.displayName).join(', ')}`}>
      {applied ? `Applied on ${applied} gateway${applied === 1 ? '' : 's'}`
        : item.publications.length ? 'Saved, not applied' : 'Not published'}</Fact></td>
  </>
}

/** A model declared since the last read. Only a new read can say the rest. */
export function DeclaredSinceFacts() {
  return <>
    <td><DeclaredByYou /></td>
    <td><Fact state="unknown" detail="Declared since the list was read">Not on the last list</Fact></td>
    <td><Fact state="unknown" detail="Discover changes again to see">Not known yet</Fact></td>
  </>
}

export function ListEvidence({ proposal, company }: { proposal: ModelProposalDetail; company: string }) {
  const { evidence } = proposal
  const dates = [
    proposal.releasedOn && `Released ${listedDay(proposal.releasedOn)}`,
    proposal.deprecatedOn && `Deprecated ${listedDay(proposal.deprecatedOn)}`,
    proposal.retiresOn && `Retires ${listedDay(proposal.retiresOn)}`,
  ].filter(Boolean)
  return <div className={bench.evidence}>
    <h4>Source and freshness</h4>
    <p>{company}&apos;s model list · {evidence.source.accountScope}</p>
    {dates.length > 0 && <p>{dates.join('. ')}.</p>}
    <p>Read {formatTimestamp(evidence.catalogObservedAt)}, when an administrator chose Discover changes.</p>
    <p>{notProof(evidence.source.provider)} {whatIsKept(evidence.source.provider)}</p>
  </div>
}
