import { Text } from '@fluentui/react-components'
import { CheckmarkCircleFilled, CircleRegular, ClockRegular, DismissCircleRegular } from '@fluentui/react-icons'
import type { ReactNode } from 'react'
import styles from './ReadinessChecklist.module.css'

export type ReadinessState = 'confirmed' | 'unproven' | 'failed' | 'expired'

export interface ReadinessItem {
  key: string
  label: string
  /** What the check means, or what an unproven one is waiting for. */
  detail: string
  state: ReadinessState
  note?: ReactNode
  neededTo?: string
  checkedAt?: string | null
  expiresAt?: string | null
}

const states: Record<ReadinessState, { label: string; icon: ReactNode; className: string }> = {
  confirmed: { label: 'Confirmed', icon: <CheckmarkCircleFilled aria-hidden />, className: styles.good },
  unproven: { label: 'Not proven', icon: <CircleRegular aria-hidden />, className: styles.warn },
  failed: { label: 'Failed', icon: <DismissCircleRegular aria-hidden />, className: styles.bad },
  expired: { label: 'Expired', icon: <ClockRegular aria-hidden />, className: styles.warn },
}
const day = (value?: string | null) => value ? new Date(value).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '—'

/**
 * What has to be true before a plan can be applied, and what is known about each part.
 *
 * It only displays: whichever gate owns the items decides what blocks Apply. The last three columns
 * appear only when some item sets them, so a gate without dates or stages shows neither.
 */
export function ReadinessChecklist({ label, items }: { label: string; items: ReadinessItem[] }) {
  const needed = items.some((item) => item.neededTo !== undefined)
  const dated = items.some((item) => item.checkedAt !== undefined || item.expiresAt !== undefined)
  return <div className={styles.scroll} tabIndex={0} role="region" aria-label={label}>
    <table className={needed || dated ? `${styles.table} ${styles.wide}` : styles.table}>
      <thead><tr>
        <th scope="col">Check</th><th scope="col">State</th>
        {needed && <th scope="col">Needed to</th>}
        {dated && <><th scope="col">Measured</th><th scope="col">Expires</th></>}
      </tr></thead>
      <tbody>{items.map((item) => {
        const state = states[item.state]
        return <tr key={item.key}>
          <th scope="row"><strong>{item.label}</strong>
            <Text block size={200}>{item.detail}</Text>
            {item.note && <Text block size={200}>{item.note}</Text>}
          </th>
          <td><span className={state.className}>{state.icon} {state.label}</span></td>
          {needed && <td>{item.neededTo ?? '—'}</td>}
          {dated && <><td>{day(item.checkedAt)}</td><td>{day(item.expiresAt)}</td></>}
        </tr>
      })}</tbody>
    </table>
  </div>
}
