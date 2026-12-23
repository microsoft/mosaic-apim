import { CheckmarkCircleFilled, CircleRegular, DismissCircleRegular, WarningRegular } from '@fluentui/react-icons'
import type { ReactNode } from 'react'
import styles from './ModelDiscoveryWorkbench.module.css'

export type FactState = 'yes' | 'no' | 'unknown' | 'gone'

export function Fact({ state, children, detail }: { state: FactState; children: ReactNode; detail?: ReactNode }) {
  const Icon = { yes: CheckmarkCircleFilled, no: CircleRegular, unknown: WarningRegular, gone: DismissCircleRegular }[state]
  return <span className={styles.fact}>
    <Icon className={styles[state]} aria-hidden />
    <span>{children}{detail && <small>{detail}</small>}</span>
  </span>
}
