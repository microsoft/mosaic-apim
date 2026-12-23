import { Button, Card, Field, Select, Text, Title3 } from '@fluentui/react-components'
import { Link } from 'react-router-dom'
import { atLeast, CAN_LOSE_CALLS } from '../at-least'
import { formatCost } from '../cost-format'
import type { AnalyticsTagRow, AnalyticsTags } from '../types'
import { EmptyState } from './AsyncState'
import styles from './AnalyticsTagsReport.module.css'

/** What a row that isn't a plain value means. */
const MEANING: Partial<Record<AnalyticsTagRow['kind'], string>> = {
  fallback: 'Calls with a key, or without this claim',
  other: "Values the tag doesn't list, or too many to keep",
  notRecorded: "Before the tag was applied, or where it isn't used",
  notSet: 'No value set for these calls',
}

function meaning(row: AnalyticsTagRow, fromToken: boolean) {
  if (row.kind === 'notRecorded' && fromToken && row.bestEffort) {
    return "Before the tag was applied, where it isn't used, and a self-hosted gateway's tokens and cost"
  }
  return MEANING[row.kind]
}

const compact = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })

/** Usage and cost by each value of one tag. See ADR 0048. */
export function AnalyticsTagsReport({ report, onSplit, onFilter }: {
  report: AnalyticsTags
  onSplit: (key: string) => void
  onFilter: (tag: string) => void
}) {
  const { tag, rows } = report
  if (!tag) {
    return <EmptyState title="No tags yet">
      Tags split usage and cost by department, project or program. <Link to="/cost-centers?tab=tags">Add a tag</Link>
    </EmptyState>
  }
  const priced = report.cost?.total != null
  const share = (row: AnalyticsTagRow) => (priced ? row.costShare : row.requestShare) ?? 0
  const from = (source: 'static' | 'claim') => report.tags.filter((item) => item.source === source)
  return <div className={styles.stack}>
    <div className={styles.head}>
      <Field label="Split by" orientation="horizontal"><Select value={tag.key} onChange={(_, data) => onSplit(data.value)}>
        {from('claim').length > 0 && <optgroup label="From the sign-in token">
          {from('claim').map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
        </optgroup>}
        {from('static').length > 0 && <optgroup label="Set by hand">
          {from('static').map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
        </optgroup>}
      </Select></Field>
      <Link to="/cost-centers?tab=tags">Manage tags</Link>
    </div>
    <Card className={styles.card}>
      <div className={styles.head}>
        <Title3 as="h2">{priced ? 'Cost' : 'Calls'} by {tag.label}</Title3>
        <Text className={styles.muted}>
          {priced ? atLeast(formatCost(report.cost!.total), report.bestEffort) : atLeast(`${compact.format(report.linkedRequests)} calls`, report.bestEffort)}
        </Text>
      </div>
      {rows.length === 0 ? <Text>No calls linked to a grant match these filters.</Text> : <div className="table-scroll">
        <table aria-label={`Usage by ${tag.label}`} className={styles.table}>
          <thead><tr>
            <th>{tag.label}</th><th>{priced ? 'Share of cost' : 'Share of calls'}</th>{priced && <th className={styles.number}>Cost</th>}
            <th className={styles.number}>Calls</th><th className={styles.number}>Tokens</th><th>Mostly charged to</th><th><span className="sr-only">Actions</span></th>
          </tr></thead>
          <tbody>{rows.map((row) => <tr key={`${row.kind}:${row.key}`}>
            <td>
              <strong>{row.label}</strong>
              {meaning(row, tag.source === 'claim') && <Text block size={200} className={styles.muted}>{meaning(row, tag.source === 'claim')}</Text>}
              {row.bestEffort && <Text block size={200}>{CAN_LOSE_CALLS}</Text>}
            </td>
            <td><span className={styles.track} aria-hidden="true"><span className={row.key ? styles.fill : styles.quiet}
              style={{ width: `${share(row) * 100}%` }} /></span>
              <Text size={200} className={styles.muted}>{(share(row) * 100).toFixed(1)}%</Text></td>
            {priced && <td className={styles.number}>{row.cost == null ? '—' : formatCost(row.cost)}</td>}
            <td className={styles.number}>{row.requests.toLocaleString('en-US')}</td>
            <td className={styles.number}>{compact.format(row.totalTokens)}</td>
            <td>{row.costCenters.slice(0, 2).map((center) => center.label).join(', ') || '—'}
              {row.costCenters.length > 2 && ` and ${row.costCenters.length - 2} more`}</td>
            <td>{row.key && <Button size="small" appearance="subtle" aria-label={`Show only ${row.label}`}
              onClick={() => onFilter(`${tag.key}:${row.key}`)}>Show only this</Button>}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      {report.truncated && <Text size={200}>Only the first {rows.length} values are shown. Export the CSV for more.</Text>}
    </Card>
  </div>
}
