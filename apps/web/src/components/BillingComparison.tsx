import { Badge, Text } from '@fluentui/react-components'
import {
  batches,
  COMPARISON_TITLE,
  describeModel,
  findingBadge,
  leftOut,
  listed,
  monthName,
  summarize,
  tokenCount,
} from '../billing-comparison'
import { formatCost } from '../cost-format'
import type { BillingComparison as Comparison, BillingModelComparison } from '../types'
import styles from './BillingComparison.module.css'

function ReportedFigures({ line }: { line: BillingModelComparison }) {
  const { reported } = line
  const prompt = reported.uncachedTokens + reported.cacheReadTokens + reported.cacheWriteTokens
  const cached = [
    ...(reported.cacheReadTokens > 0 ? [`${tokenCount(reported.cacheReadTokens)} read from its cache`] : []),
    ...(reported.cacheWriteTokens > 0 ? [`${tokenCount(reported.cacheWriteTokens)} written to it`] : []),
  ]
  const compared = prompt + reported.outputTokens + reported.otherTokens + reported.unchargedTokens > 0
  return (
    <dl>
      <dt>Anthropic reported</dt>
      {compared && (
        <>
          <dd>
            {tokenCount(prompt)} prompt tokens
            {cached.length > 0 && `, of which ${listed(cached)}`}
          </dd>
          <dd>{tokenCount(reported.outputTokens)} output tokens</dd>
          {reported.otherTokens > 0 && <dd>{tokenCount(reported.otherTokens)} tokens at other prices</dd>}
          {reported.unchargedTokens > 0 && <dd>{tokenCount(reported.unchargedTokens)} tokens without a charge</dd>}
          <dd>{formatCost(reported.chargedUsd)} charged</dd>
        </>
      )}
      {reported.uncountedChargedUsd !== 0 && (
        <dd>
          {formatCost(reported.uncountedChargedUsd)} {compared && 'more '}charged, without a token count
        </dd>
      )}
      {(reported.batchTokens > 0 || reported.batchChargedUsd !== 0) && (
        <dd>Batches, not compared: {batches(reported)}</dd>
      )}
    </dl>
  )
}

function MeasuredFigures({ line }: { line: BillingModelComparison }) {
  const { measured, reported } = line
  if (!measured) {
    return (
      <dl>
        <dt>MOSAIC measured</dt>
        <dd>
          Nothing, because{' '}
          {line.findings.includes('mappingFindsNone')
            ? 'the mapping finds no endpoint'
            : 'it has no endpoint for this model'}
        </dd>
      </dl>
    )
  }
  const uncounted = measured.servedCalls - measured.countedCalls
  const used = measured.promptTokens + measured.completionTokens > 0
  const cached = reported.cacheReadTokens + reported.cacheWriteTokens > 0
  return (
    <dl>
      <dt>
        MOSAIC measured, through{' '}
        {listed(measured.endpoints.map((item) => (item.current ? item.name : `${item.name} (no longer in MOSAIC)`)))}
      </dt>
      {used && (
        <>
          <dd>
            {tokenCount(measured.promptTokens)} prompt tokens
            {cached && ', with cached ones not separated'}
          </dd>
          <dd>{tokenCount(measured.completionTokens)} output tokens</dd>
          <dd>
            {measured.estimateUsd == null
              ? 'No estimate, because MOSAIC has no price for it'
              : `${formatCost(measured.estimateUsd)} estimated, at the month’s own price`}
            {measured.estimateUsd != null && measured.estimatePartial && ', for only some of these tokens'}
          </dd>
        </>
      )}
      <dd>
        {measured.servedCalls.toLocaleString('en-US')} {measured.servedCalls === 1 ? 'call' : 'calls'} served
        {uncounted > 0 && `, ${uncounted.toLocaleString('en-US')} of them without a token count`}
      </dd>
      {measured.unknownCalls > 0 && (
        <dd>
          {measured.unknownCalls.toLocaleString('en-US')} more {measured.unknownCalls === 1 ? 'call' : 'calls'} that
          MOSAIC can’t say the outcome of
        </dd>
      )}
      {measured.behind && (
        <dd>
          {measured.behind === 'days'
            ? 'MOSAIC’s total for the month holds more than these daily figures.'
            : 'MOSAIC’s daily figures for the month hold more than this total.'}
        </dd>
      )}
      {used && measured.priceChanged && (
        <dd>
          {measured.priceAveraged
            ? 'The price changed during the month. MOSAIC no longer has each day’s usage, so the estimate spreads the calls evenly.'
            : 'The price changed during the month. Each day is estimated at its own price.'}
        </dd>
      )}
    </dl>
  )
}

/**
 * What Anthropic's figures for a month show beside MOSAIC's, one model at a time. The meaning comes
 * first and the figures are behind an expander. It only explains: nothing here can change a price.
 */
export function BillingComparison({
  comparison,
  month,
  sectionClass,
}: {
  comparison: Comparison
  month: string
  sectionClass: string
}) {
  return (
    <div className={sectionClass}>
      <h3>{COMPARISON_TITLE}</h3>
      <div className={styles.intro}>
        <Text weight="semibold">
          {comparison.monthMeasured
            ? summarize(comparison)
            : `MOSAIC has no measurements for ${monthName(month)}, so there’s nothing to compare. That doesn’t mean there was no usage.`}
        </Text>
        <Text size={200} className={styles.muted}>
          For reading only. Nothing here changes a price, a report or a budget. Only Publish rates changes
          prices.
          {comparison.monthMeasured &&
            ' Charges that aren’t for tokens, such as web searches, are left out.'}
        </Text>
      </div>
      {comparison.models.length > 0 && (
        <ul className={styles.models} aria-label={COMPARISON_TITLE}>
          {comparison.models.map((line) => (
            <li key={line.model} className={styles.model}>
              <div className={styles.head}>
                <strong>{line.model}</strong>
                {line.findings.map((finding) => {
                  const badge = findingBadge(finding, line)
                  return (
                    <Badge key={finding} appearance="tint" color={badge.color}>
                      {badge.label}
                    </Badge>
                  )
                })}
              </div>
              <div className={styles.body}>
                <Text block>{describeModel(line, comparison, month)}</Text>
                <details className={styles.details}>
                  <summary aria-label={`Figures for ${line.model}`}>Figures</summary>
                  <div className={styles.figures}>
                    <ReportedFigures line={line} />
                    <MeasuredFigures line={line} />
                  </div>
                </details>
              </div>
            </li>
          ))}
        </ul>
      )}
      {comparison.monthMeasured &&
        leftOut(comparison).map((sentence) => (
          <Text key={sentence} block size={200} className={styles.muted}>
            {sentence}
          </Text>
        ))}
    </div>
  )
}
