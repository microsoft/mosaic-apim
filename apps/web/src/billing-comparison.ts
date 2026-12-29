/** What the review of an Anthropic billing run says about each model, in words. See ADR 0055. */

import { formatCost } from './cost-format'
import { plural } from './labels'
import type {
  BillingComparison,
  BillingComparisonFinding,
  BillingModelComparison,
  BillingReportedFigures,
  BillingUncountedGateway,
} from './types'

export const COMPARISON_TITLE = 'Anthropic’s figures beside MOSAIC’s'
export const COMPARISON_UNAVAILABLE = 'The comparison with MOSAIC’s own figures isn’t available right now.'

export type FindingColor = 'success' | 'warning' | 'informative' | 'subtle'

const BADGES: Record<BillingComparisonFinding, [label: string, color: FindingColor]> = {
  matches: ['Matches', 'success'],
  anthropicMore: ['Anthropic reports more', 'warning'],
  mosaicMore: ['MOSAIC measured more', 'warning'],
  unclear: ['Not explained', 'warning'],
  noEndpoint: ['No endpoint in MOSAIC', 'warning'],
  mappingFindsNone: ['Mapping finds no endpoint', 'warning'],
  sharedEndpoint: ['Endpoint used by two models', 'subtle'],
  notMeasured: ['Not measured', 'subtle'],
  partlyMeasured: ['Partly measured', 'subtle'],
  monthIncomplete: ['Month incomplete in MOSAIC', 'subtle'],
  chargeWithoutTokens: ['Charge without a token count', 'subtle'],
  tokensWithoutCharge: ['Tokens without a charge', 'subtle'],
  batch: ['Includes batches', 'informative'],
  cache: ['Cache not counted separately', 'informative'],
  usProcessing: ['Processed in the United States', 'informative'],
  otherPrices: ['Some tokens at other prices', 'informative'],
  priceDiffers: ['Price differs', 'warning'],
  noPrice: ['No price in MOSAIC', 'subtle'],
}

export function findingBadge(finding: BillingComparisonFinding, line: BillingModelComparison) {
  const [label, color] = BADGES[finding]
  const gateways = line.measured?.uncountedGateways ?? []
  const byTier = finding === 'notMeasured' && gateways.length > 0 && gateways.every((item) => item.tier)
  return { label: byTier ? 'Not measured on this gateway tier' : label, color }
}

/** "2026-11" as "November 2026". */
export function monthName(month: string) {
  const [year, number] = month.split('-').map(Number)
  return new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'long', year: 'numeric' }).format(
    new Date(Date.UTC(year, number - 1, 1)),
  )
}

export function tokenCount(value: number) {
  if (value >= 999_950) return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (value >= 1_000) return `${Math.round(value / 1_000)}K`
  return Math.round(value).toLocaleString('en-US')
}

export function listed(names: string[]) {
  return new Intl.ListFormat('en-US', { type: 'conjunction' }).format(names)
}

function cachedTokens(line: BillingModelComparison) {
  return line.reported.cacheReadTokens + line.reported.cacheWriteTokens
}

function reportedTokens(line: BillingModelComparison) {
  const { uncachedTokens, outputTokens, otherTokens, unchargedTokens } = line.reported
  return uncachedTokens + outputTokens + otherTokens + unchargedTokens + cachedTokens(line)
}

export function batches({ batchTokens, batchChargedUsd }: BillingReportedFigures) {
  const charged = formatCost(batchChargedUsd)
  return batchTokens > 0 ? `${tokenCount(batchTokens)} tokens, for ${charged}` : `${charged}, without a token count`
}

function gatewayNames(gateways: BillingUncountedGateway[]) {
  return listed(gateways.map((item) => item.name ?? 'a gateway that MOSAIC no longer manages'))
}

/** Why a gateway has no tokens, when its tier is the reason. */
function tierReason(gateways: BillingUncountedGateway[]) {
  return gateways
    .filter((item) => item.tier)
    .map((item) => `${item.name} is on the ${item.tier} tier, which doesn’t count tokens for Claude.`)
}

/** Calls a pool answered and MOSAIC can't tie to an endpoint, so they're in no model's figures. */
function unplacedCalls(pools: string[]) {
  return pools.length > 0
    ? [
        `MOSAIC couldn’t tell which endpoint answered some calls to the ${pools.length > 1 ? 'pools' : 'pool'} ${listed(pools)}. They may be for this model, so its figures here may be too low to compare.`,
      ]
    : []
}

function matchingTokens(line: BillingModelComparison, margin: number): string {
  if (line.cost === 'same')
    return `MOSAIC measured the same tokens as Anthropic reports, within ${margin}%. MOSAIC’s estimate for this model holds.`
  if (line.cost === 'anthropicMore')
    return `The tokens match, but Anthropic charged ${formatCost(line.costDifferenceUsd)} more than MOSAIC estimated.`
  if (line.cost === 'mosaicMore')
    return `The tokens match, but MOSAIC’s estimate is ${formatCost(line.costDifferenceUsd)} higher than the charge.`
  return `The tokens match, within ${margin}%.`
}

function missingFromMosaic(line: BillingModelComparison): string[] {
  const measured = line.measured
  const least = line.tokenDifferenceAtLeast ? 'at least ' : ''
  const said =
    measured?.servedCalls === 0
      ? `Anthropic reports ${tokenCount(reportedTokens(line))} tokens, and MOSAIC saw no calls to this model.`
      : `Anthropic reports ${least}${tokenCount(line.tokenDifference ?? 0)} more tokens than MOSAIC measured.`
  const uncounted = (measured?.servedCalls ?? 0) - (measured?.countedCalls ?? 0)
  return [
    said,
    'Some calls reached Anthropic without passing a MOSAIC gateway, or something else uses this workspace.',
    ...(uncounted > 0
      ? [
          `MOSAIC also has no token count for ${uncounted.toLocaleString('en-US')} of the ${(measured?.servedCalls ?? 0).toLocaleString('en-US')} calls it served, which can be part of the difference.`,
        ]
      : []),
  ]
}

function cacheSentence(line: BillingModelComparison): string {
  const cached = cachedTokens(line)
  if (line.tokens !== 'same')
    return `Anthropic’s figures include ${tokenCount(cached)} cached tokens. It isn’t known whether a gateway counts those, so ${
      line.tokenDifferenceAtLeast ? 'this is the least the difference can be' : 'they may be the difference'
    }.`
  const { cacheReadTokens: read, cacheWriteTokens: written } = line.reported
  const used = listed([
    ...(read > 0 ? [`read ${tokenCount(read)} prompt tokens from its cache`] : []),
    ...(written > 0 ? [`wrote ${tokenCount(written)} to it`] : []),
  ])
  const measured = (line.measured?.promptTokens ?? 0) + (line.measured?.completionTokens ?? 0)
  // The tokens match one of two totals. Which one says how the gateway counted the cached ones.
  const counted = measured > reportedTokens(line) - cached / 2
  return `Anthropic ${used}, at other prices. ${
    counted
      ? 'MOSAIC prices every prompt token at the input price.'
      : 'MOSAIC’s count leaves those tokens out, and so does its estimate.'
  }`
}

/** What the price in MOSAIC doesn't account for, and what can be behind it in that direction. */
function priceSentences(line: BillingModelComparison): string[] {
  const left = line.unexplainedUsd
  const higher = left == null ? line.cost === 'anthropicMore' : left > 0
  // A discount only ever lowers a charge.
  const reason = higher
    ? 'The price may be out of date.'
    : 'A discount on the account explains that, and so does a price that’s out of date.'
  if (left == null) return ['The price in MOSAIC isn’t the one this charge works out to.', reason]
  const others = line.findings.includes('cache') || line.findings.includes('otherPrices')
  return [
    `Beyond that, the charge${others ? ' for the other tokens' : ''} is ${formatCost(Math.abs(left))} ${
      higher ? 'higher' : 'lower'
    } than MOSAIC’s price gives.`,
    reason,
  ]
}

function explain(
  finding: BillingComparisonFinding,
  line: BillingModelComparison,
  month: string,
): string[] {
  const { reported, measured } = line
  const gateways = measured?.uncountedGateways ?? []
  switch (finding) {
    case 'matches':
      return []
    case 'anthropicMore':
      return missingFromMosaic(line)
    case 'mosaicMore':
      return [
        `MOSAIC measured ${line.tokenDifferenceAtLeast ? 'at least ' : ''}${tokenCount(line.tokenDifference ?? 0)} more tokens than Anthropic reports.`,
        'An endpoint’s key decides which Anthropic workspace pays, so some of these calls may be billed to another workspace than this file’s.',
        ...((measured?.endpoints.length ?? 0) > 1
          ? ['Mapping the model to this workspace’s endpoint leaves the others out.']
          : []),
      ]
    case 'unclear':
      return ['The token counts don’t agree, and these figures don’t show why.']
    case 'noEndpoint':
      return [
        'MOSAIC has no endpoint for this model, so it has nothing to compare.',
        `MOSAIC may know the model under another name, its endpoint may have been removed or renamed since ${monthName(month)}, or these calls never passed MOSAIC.`,
      ]
    case 'mappingFindsNone':
      return [
        'This model’s rate is mapped by cloud and model, and that finds no endpoint in MOSAIC, so there’s nothing to compare.',
        'Its endpoint may have another pricing cloud. To compare it, map the rate to a specific deployment.',
      ]
    case 'sharedEndpoint':
      return [
        'This model and another one are mapped to the same endpoint, so MOSAIC’s figures can’t be divided between them.',
      ]
    case 'notMeasured':
      return [
        'MOSAIC has no token or cost figures to compare.',
        ...(gateways.every((item) => item.tier)
          ? tierReason(gateways)
          : [`It has no token count for the calls on ${gatewayNames(gateways)}.`, ...tierReason(gateways)]),
        'Anthropic’s figures are the only ones.',
      ]
    case 'partlyMeasured':
      return [
        ...unplacedCalls(measured?.unplacedPools ?? []),
        ...(gateways.length > 0
          ? [
              `Some calls on ${gatewayNames(gateways)} have no token count in MOSAIC. They may be the whole difference, so the figures can’t be compared.`,
              ...tierReason(gateways),
            ]
          : []),
      ]
    case 'monthIncomplete':
      return [
        measured?.behind === 'days'
          ? 'MOSAIC’s daily figures are behind its own total for the month, so they’re too low to compare.'
          : 'MOSAIC’s total for the month is behind its own daily figures, so it’s too low to compare.',
      ]
    case 'chargeWithoutTokens': {
      const charge = `Anthropic ${reportedTokens(line) > 0 ? 'also ' : ''}charged ${formatCost(reported.uncountedChargedUsd)} for this model without saying how many tokens that was`
      return [
        line.tokens === 'anthropicMore'
          ? `${charge}, so the difference can be larger.`
          : `${charge}, so neither the tokens nor the cost can be compared.`,
      ]
    }
    case 'tokensWithoutCharge':
      return [
        `Anthropic gave no charge for ${tokenCount(reported.unchargedTokens)} of these tokens, so the cost can’t be compared.`,
      ]
    case 'batch':
      return [
        `Anthropic ${line.tokens || line.findings.length > 1 ? 'also reports' : 'reports only'} batches for this model: ${batches(reported)}. Batches don’t pass a MOSAIC gateway, so they aren’t compared.`,
      ]
    case 'cache':
      return [cacheSentence(line)]
    case 'usProcessing':
      return [
        `${tokenCount(reported.usTokens)} of the tokens were processed in the United States only, which costs 10% more. ${
          measured?.endpoints.length === 1 ? 'The endpoint doesn’t require' : 'Not every endpoint here requires'
        } that, so a caller or the workspace’s default asked for it.`,
      ]
    case 'otherPrices':
      return [
        `${tokenCount(reported.otherTokens)} of Anthropic’s tokens have a price that MOSAIC doesn’t keep, such as long prompts, fast mode or Priority Tier.`,
      ]
    case 'priceDiffers':
      return priceSentences(line)
    case 'noPrice':
      return [
        measured?.estimateUsd == null
          ? `MOSAIC has no price for this model in ${monthName(month)}, so it has no estimate to compare with the charge.`
          : `MOSAIC has no price for some of these tokens in ${monthName(month)}, so its estimate is too low to compare with the charge.`,
      ]
  }
}

/** One model's difference in a few sentences: what it is, then what explains it. */
export function describeModel(
  line: BillingModelComparison,
  comparison: BillingComparison,
  month: string,
): string {
  return [
    ...(line.tokens === 'same' ? [matchingTokens(line, comparison.marginPercent)] : []),
    ...line.findings.flatMap((finding) => explain(finding, line, month)),
  ].join(' ')
}

const MOST_NAMED = 6

/** What the lines leave out: what Anthropic named no model for, and calls that no line reads. */
export function leftOut({ unnamedTokens, unnamedChargedUsd, unread }: BillingComparison): string[] {
  const unnamed = [
    ...(unnamedTokens > 0 ? [`${tokenCount(unnamedTokens)} tokens`] : []),
    ...(unnamedChargedUsd !== 0 ? [`${formatCost(unnamedChargedUsd)} of charges`] : []),
  ]
  // MOSAIC can know of a call and not whether it was answered.
  const had = unread.every((item) => item.served) ? 'served' : 'recorded'
  const named = unread.slice(0, MOST_NAMED).map((item) => `${item.model} (${item.name})`)
  if (unread.length > MOST_NAMED) named.push(`${unread.length - MOST_NAMED} more`)
  return [
    ...(unnamed.length > 0
      ? [`Anthropic named no model for ${listed(unnamed)}, so they aren’t in any of these.`]
      : []),
    ...(named.length > 0
      ? [
          `MOSAIC also ${had} calls that month to ${listed(named)}, and no line here includes them. Anthropic may use another name for a model, or bill it to another workspace.`,
        ]
      : []),
  ]
}

/** How many models match, differ or can't be compared. Each is in one group only. */
export function summarize(comparison: BillingComparison): string {
  const { models } = comparison
  const count = (test: (line: BillingModelComparison) => boolean) => models.filter(test).length
  const matches = count((line) => line.tokens === 'same' && line.cost === 'same')
  const uncharged = count((line) => line.findings.includes('tokensWithoutCharge'))
  const unpriced = count((line) => line.tokens === 'same' && line.cost == null) - uncharged
  const unknown = count((line) => line.tokens == null)
  const differ = models.length - matches - uncharged - unpriced - unknown
  const verb = (value: number, one: string, more: string) => `${value} ${value === 1 ? one : more}`
  return [
    `${matches} of ${plural(models.length, 'model')} ${matches === 1 ? 'matches' : 'match'}.`,
    ...(differ > 0 ? [`${verb(differ, 'differs', 'differ')}.`] : []),
    ...(unpriced > 0
      ? [`${verb(unpriced, 'has matching tokens and no complete price', 'have matching tokens and no complete price')} in MOSAIC.`]
      : []),
    ...(uncharged > 0
      ? [`${verb(uncharged, 'has matching tokens and no complete charge', 'have matching tokens and no complete charge')} from Anthropic.`]
      : []),
    ...(unknown > 0 ? [`${unknown} can’t be compared.`] : []),
  ].join(' ')
}
