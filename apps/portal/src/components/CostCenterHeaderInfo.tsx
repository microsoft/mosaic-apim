import { Badge, Button, Popover, PopoverSurface, PopoverTrigger, Text } from '@fluentui/react-components'
import { Info16Regular } from '@fluentui/react-icons'
import type { AttributionReason, ConnectionAttribution } from '../types'

const HEADER_LABELS: Record<ConnectionAttribution['header'], string> = {
  optional: 'Optional',
  required: 'Required',
  ignored: 'Ignored',
}

function scopeText(attribution: ConnectionAttribution, resource: string) {
  switch (attribution.modeScope) {
    case 'organization':
      return 'Set by your organization'
    case 'costCenter':
      return 'Set for this cost center'
    case 'resource':
      return `Set for this ${resource}`
    case 'entitlement':
      return 'Set for this grant'
    default:
      return 'As last applied to the gateway'
  }
}

function reasonText(reason: AttributionReason | null | undefined, name: string) {
  switch (reason) {
    case 'priority':
      return `An administrator put ${name} first for you or one of your groups.`
    case 'default':
      return `${name} is your default cost center.`
    case 'order':
      return `${name} comes first in your organization's order of cost centers.`
    case 'oldest':
      return 'It is your oldest individual grant.'
    case 'generous':
      return 'It is the most generous of your group grants.'
    default:
      return ''
  }
}

const REFUSALS: Record<string, string> = {
  'cost-center-required': 'Calls without the header are refused, because this cost center requires it.',
  'cost-center-ambiguous': 'Calls without the header are refused, because nothing decides between the cost centers you hold.',
}

/** What the cost center header does for the signed-in person, and who pays without it. */
export function CostCenterHeaderInfo({ attribution, resource }: {
  attribution?: ConnectionAttribution | null
  resource: string
}) {
  const charged = attribution?.withoutHeader
  return (
    <Popover withArrow trapFocus positioning="below-start">
      <PopoverTrigger disableButtonEnhancement>
        <Button
          appearance="transparent"
          size="small"
          icon={<Info16Regular />}
          className="header-info-button"
          aria-label="About the cost center header"
        />
      </PopoverTrigger>
      <PopoverSurface className="header-info" aria-label="About the cost center header">
        <div className="header-info-row">
          <Badge appearance="tint" color={attribution?.header === 'required' ? 'warning' : 'informative'}>
            {HEADER_LABELS[attribution?.header ?? 'optional']}
          </Badge>
          {attribution && <Text size={200} className="header-info-muted">{scopeText(attribution, resource)}</Text>}
        </div>
        {!attribution && (
          <Text as="p" block>
            Once this grant is applied, this says which cost center a call without the header charges.
          </Text>
        )}
        {attribution && charged && (
          <>
            <Text as="p" block>
              {attribution.header === 'ignored'
                ? 'The gateway ignores the header for you. Your'
                : 'Without the header, your'}{' '}
              calls to this {resource} charge <strong>{charged.name}</strong>.
            </Text>
            <Text as="p" block size={200} className="header-info-muted">
              Why: {reasonText(attribution.reason, charged.name)}
            </Text>
          </>
        )}
        {attribution?.refusal && !charged && (
          <Text as="p" block>{REFUSALS[attribution.refusal] ?? 'Calls without the header are refused.'}</Text>
        )}
        <Text as="p" block size={200} className="header-info-muted">
          The header only chooses among grants you already hold; it never grants access. A key always
          charges its own grant.
        </Text>
        <details>
          <summary>How the cost center is chosen</summary>
          <ol>
            <li>A priority an administrator set for you, then for your groups</li>
            <li>Your own default cost center, when it isn't your organization's default</li>
            <li>Your organization's order of cost centers</li>
            <li>Your organization's default cost center</li>
            <li>Your oldest individual grant, then your most generous group grant</li>
          </ol>
        </details>
      </PopoverSurface>
    </Popover>
  )
}
