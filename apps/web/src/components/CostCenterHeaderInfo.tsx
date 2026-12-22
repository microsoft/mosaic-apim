import { Badge, Button, Popover, PopoverSurface, PopoverTrigger, Text } from '@fluentui/react-components'
import { Info16Regular } from '@fluentui/react-icons'
import { Link } from 'react-router-dom'
import { HEADER_LABELS, REFUSAL_TEXT, reasonText, scopeText } from '../attribution'
import type { ConnectionAttribution } from '../types'
import styles from './Attribution.module.css'

/** What the header does for the person a grant belongs to, and who pays without it. */
export function CostCenterHeaderInfo({ attribution, resource }: {
  attribution?: ConnectionAttribution | null
  resource: string
}) {
  const charged = attribution?.withoutHeader
  return (
    <Popover withArrow trapFocus positioning="below-start">
      <PopoverTrigger disableButtonEnhancement>
        <Button appearance="transparent" size="small" icon={<Info16Regular />} className={styles.infoButton}
          aria-label="About the cost center header" />
      </PopoverTrigger>
      <PopoverSurface className={styles.popover} aria-label="About the cost center header">
        <div className={styles.popoverRow}>
          <Badge appearance="tint" color={attribution?.header === 'required' ? 'warning' : 'informative'}>
            {HEADER_LABELS[attribution?.header ?? 'optional']}
          </Badge>
          {attribution && <Text size={200} className={styles.muted}>{scopeText(attribution)}</Text>}
        </div>
        {!attribution && <Text as="p" block>Once this grant is applied, this says which cost center a call without the header charges.</Text>}
        {attribution && charged && <>
          <Text as="p" block>
            {attribution.header === 'ignored' ? 'The gateway ignores the header for this person. Their' : "Without the header, this person's"} calls
            to this {resource} charge <strong>{charged.name}</strong>.
          </Text>
          <Text as="p" block size={200} className={styles.muted}>Why: {reasonText(attribution.reason, charged.name)}</Text>
        </>}
        {attribution?.refusal && !charged && <Text as="p" block>
          Without the header: {REFUSAL_TEXT[attribution.refusal] ?? 'Refused.'}
        </Text>}
        {attribution && !charged && !attribution.refusal && <Text as="p" block>
          Without the header, the cost center charged depends on the other grants each caller holds.
        </Text>}
        {attribution && !attribution.groupsKnown && charged && <Text as="p" block size={200} className={styles.muted}>
          MOSAIC couldn&apos;t read this person&apos;s groups, so grants they hold through a group may be missing.
        </Text>}
        <Text as="p" block size={200} className={styles.muted}>
          The header only chooses among grants already held; it never grants access. A key always charges its own grant.
        </Text>
        <Link to="/cost-centers?tab=attribution">How the cost center is chosen</Link>
      </PopoverSurface>
    </Popover>
  )
}
