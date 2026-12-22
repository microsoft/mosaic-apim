import { Badge, Button, Link } from '@fluentui/react-components'
import { ShieldCheckmarkFilled, WarningFilled } from '@fluentui/react-icons'
import { type ReactNode, useState } from 'react'
import { formatRate } from '../cost-format'
import { regionLabel, typeLabel } from '../pricing-labels'
import type {
  PublicCatalogDraft, PublicCatalogMapping, PublicCatalogPreview, PublicCatalogRate, PublicCatalogSignature,
  PublicCatalogSource,
} from '../types'
import { cloudName, dateLabel } from './pricing-catalog-format'
import styles from './PricingCatalogWorkspace.module.css'

const SOURCE_METHODS: Record<PublicCatalogSource['method'], string> = {
  packaged: 'Built into MOSAIC',
  published: 'Published by MOSAIC',
  retail: 'Read from Azure',
  supplied: 'From a file',
}

export function Trust({ signed }: { signed: boolean }) {
  return signed
    ? <Badge appearance="tint" color="success" icon={<ShieldCheckmarkFilled />}>Signed by MOSAIC</Badge>
    : <Badge appearance="tint" color="warning" icon={<WarningFilled />}>Not signed by MOSAIC</Badge>
}

export function Note({ tone = 'info', icon, title, children }: {
  tone?: 'info' | 'warning'; icon: ReactNode; title: ReactNode; children: ReactNode
}) {
  return <div className={tone === 'warning' ? styles.warn : styles.info} role="note">
    {icon}<div><strong>{title}</strong><div>{children}</div></div>
  </div>
}

function rateLabel(rate: PublicCatalogRate) {
  if (rate.ptuHourly != null) return `${formatRate(rate.ptuHourly)} per PTU an hour`
  return `${formatRate(rate.inputPerMillion)} in${rate.outputPerMillion != null ? ` · ${formatRate(rate.outputPerMillion)} out` : ''}`
}

export function Changes({ rows, total, unchanged, startsOn, onMore, loading }: {
  rows: PublicCatalogPreview['changes']; total: number; unchanged: number; startsOn: string
  onMore: () => void; loading: boolean
}) {
  const [all, setAll] = useState(false)
  const shown = all ? rows : rows.slice(0, 5)
  return <div>
    {total > 0 && <div className={styles.scroll} tabIndex={0} role="region" aria-label="Price changes">
      <table className={styles.table} aria-label="Price changes">
        <thead><tr><th scope="col">Model</th><th scope="col">Where</th><th scope="col">Price now</th><th scope="col">New price per 1M tokens</th></tr></thead>
        <tbody>{shown.map((item) => <tr key={item.price.id}>
          <th scope="row">{item.price.model === '*' ? 'Any model' : item.price.model}<small>{[item.price.publisher, item.price.version].filter(Boolean).join(', ')}</small></th>
          <td>{typeLabel(item.price.deploymentType)}<small>{item.price.cloud !== 'commercial' && `${cloudName(item.price.cloud)} · `}{item.price.regions?.map(regionLabel).join(', ') ?? 'Every region'}</small></td>
          <td className={styles.muted}>{item.previous ? rateLabel(item.previous) : item.previousLabel === 'Varies by region' ? 'Differs by region' : 'No price'}</td>
          <td><strong>{rateLabel(item.price)}</strong>
            {item.price.cachedInputPerMillion != null && <small>{formatRate(item.price.cachedInputPerMillion)} cached in</small>}
            {item.effectiveFrom > startsOn && <small>From {dateLabel(item.effectiveFrom)}</small>}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    <div className={styles.under}>
      {rows.length > 5 && <Button size="small" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${total}`}</Button>}
      {all && rows.length < total && <Button size="small" disabled={loading} onClick={onMore}>Show {Math.min(100, total - rows.length)} more</Button>}
      {total === 0 ? <span>No price amounts change. Using this set can still change which models have a price, or when a price starts.</span>
        : unchanged > 0 && <span className={styles.muted}>{unchanged} other {unchanged === 1 ? 'price is' : 'prices are'} the same as now.</span>}
    </div>
  </div>
}

export function Sources({ sources }: { sources: PublicCatalogSource[] }) {
  return <ul className={styles.sources} aria-label="Price sources">
    {sources.map((source) => <li key={source.id}>
      <Link href={source.url} target="_blank" rel="noreferrer">{source.title}</Link>
      <span className={styles.muted}>{SOURCE_METHODS[source.method]}, dated {dateLabel(source.retrievedOn)}{source.method === 'supplied' && '. MOSAIC hasn’t checked it'}</span>
    </li>)}
  </ul>
}

export function Mappings({ mappings, label }: { mappings: PublicCatalogMapping[]; label: string }) {
  const [visible, setVisible] = useState(50)
  return <>
    <div className={styles.scroll} tabIndex={0} role="region" aria-label={label}>
      <table className={styles.table} aria-label={label}><thead><tr><th scope="col">Model</th><th scope="col">Where</th><th scope="col">Azure price it reads</th></tr></thead><tbody>
        {mappings.slice(0, visible).map((mapping, index) => <tr key={index}>
          <th scope="row">{mapping.model}<small>{mapping.publisher}, {mapping.version ?? 'any version'}</small></th>
          <td>{typeLabel(mapping.deploymentType)}<small>{cloudName(mapping.cloud)}</small></td>
          <td>{mapping.meters
            ? <>{mapping.meters.product}<small>{[mapping.meters.input, mapping.meters.output, mapping.meters.cachedInput, mapping.meters.provisioned].filter(Boolean).join(', ')}</small></>
            : 'None'}
            {mapping.availabilitySource && <small><Link href={mapping.availabilitySource.url} target="_blank" rel="noreferrer">Where it’s available</Link>, {dateLabel(mapping.availabilitySource.retrievedOn)}</small>}</td>
        </tr>)}
      </tbody></table>
    </div>
    {visible < mappings.length && <Button size="small" onClick={() => setVisible((value) => value + 50)}>Show 50 more</Button>}
  </>
}

function SignatureDetails({ signature }: { signature: PublicCatalogSignature }) {
  return <>
    <div><dt>Signing key</dt><dd>{signature.keyId}</dd></div>
    <div><dt>Published from commit</dt><dd><code>{signature.sourceCommit.slice(0, 12)}</code></dd></div>
    <div><dt>SHA-256</dt><dd><code>{signature.sha256}</code></dd></div>
    <div><dt>Needs MOSAIC</dt><dd>{signature.minimumAppVersion} or later</dd></div>
  </>
}

export function TechnicalDetails({ draft, children }: { draft: PublicCatalogDraft; children?: ReactNode }) {
  const [visible, setVisible] = useState(50)
  return <details className={styles.fold}><summary>Technical details</summary>
    <dl className={styles.tech}>
      {draft.signature && <SignatureDetails signature={draft.signature} />}
      <div><dt>In this set</dt><dd>{draft.prices} prices for {draft.definitions} model definitions</dd></div>
    </dl>
    <h4>Sources</h4>
    <Sources sources={draft.sources} />
    {draft.evidence.length > 0 && <details className={styles.fold}><summary>Evidence in the file ({draft.evidence.length})</summary>
      <ul className={styles.sources}>{draft.evidence.slice(0, visible).map((item, index) => <li key={`${item.sourceId}-${index}`}>
        <span>{item.excerpt}</span>
        <span className={styles.muted}>{cloudName(item.cloud)}, {draft.sources.find((source) => source.id === item.sourceId)?.title ?? item.sourceId}</span>
      </li>)}</ul>
      {visible < draft.evidence.length && <Button size="small" onClick={() => setVisible((value) => value + 50)}>Show 50 more</Button>}
    </details>}
    <details className={styles.fold}><summary>Models and the Azure prices they read ({draft.mappings.length})</summary>
      <Mappings mappings={draft.mappings} label="Models in this set" /></details>
    {children}
  </details>
}
