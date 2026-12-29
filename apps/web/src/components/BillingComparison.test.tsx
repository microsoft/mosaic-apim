import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { describeModel, leftOut, summarize } from '../billing-comparison'
import type {
  BillingComparison as Comparison,
  BillingMeasuredFigures,
  BillingModelComparison,
  BillingReportedFigures,
} from '../types'
import { BillingComparison } from './BillingComparison'

const M = 1_000_000

function reported(overrides: Partial<BillingReportedFigures> = {}): BillingReportedFigures {
  return {
    uncachedTokens: 10 * M,
    cacheReadTokens: 0,
    cacheWriteTokens: 0,
    outputTokens: M,
    otherTokens: 0,
    unchargedTokens: 0,
    usTokens: 0,
    chargedUsd: 60,
    uncountedChargedUsd: 0,
    batchTokens: 0,
    batchChargedUsd: 0,
    ...overrides,
  }
}

function measured(overrides: Partial<BillingMeasuredFigures> = {}): BillingMeasuredFigures {
  return {
    endpoints: [{ key: 'claude/claude-opus-5-6', name: 'Contoso Claude', current: true }],
    servedCalls: 500,
    countedCalls: 500,
    unknownCalls: 0,
    promptTokens: 10 * M,
    completionTokens: M,
    estimateUsd: 60,
    estimatePartial: false,
    priceChanged: false,
    priceAveraged: false,
    uncountedGateways: [],
    unplacedPools: [],
    ...overrides,
  }
}

function line(overrides: Partial<BillingModelComparison> = {}): BillingModelComparison {
  return {
    model: 'claude-opus-5-6',
    findings: ['matches'],
    tokens: 'same',
    cost: 'same',
    tokenDifferenceAtLeast: false,
    reported: reported(),
    measured: measured(),
    ...overrides,
  }
}

function comparison(...models: BillingModelComparison[]): Comparison {
  return { monthMeasured: true, marginPercent: 2, unnamedTokens: 0, unnamedChargedUsd: 0, unread: [], models }
}

function said(overrides: Partial<BillingModelComparison>) {
  const model = line(overrides)
  return describeModel(model, comparison(model), '2026-11')
}

function show(value: Comparison) {
  render(<BillingComparison comparison={value} month="2026-11" sectionClass="section" />)
}

const CASES: [string, Partial<BillingModelComparison>, string][] = [
  [
    'figures that agree',
    {},
    'MOSAIC measured the same tokens as Anthropic reports, within 2%. MOSAIC’s estimate for this model holds.',
  ],
  [
    'more tokens at Anthropic',
    { findings: ['anthropicMore'], tokens: 'anthropicMore', cost: null, tokenDifference: 7_400_000 },
    'Anthropic reports 7.4M more tokens than MOSAIC measured. Some calls reached Anthropic without passing a MOSAIC gateway, or something else uses this workspace.',
  ],
  [
    'more tokens at Anthropic, with calls that have no count',
    {
      findings: ['anthropicMore'],
      tokens: 'anthropicMore',
      cost: null,
      tokenDifference: 4 * M,
      measured: measured({ servedCalls: 1_800 }),
    },
    'Anthropic reports 4M more tokens than MOSAIC measured. Some calls reached Anthropic without passing a MOSAIC gateway, or something else uses this workspace. MOSAIC also has no token count for 1,300 of the 1,800 calls it served, which can be part of the difference.',
  ],
  [
    'no calls at all',
    {
      findings: ['anthropicMore'],
      tokens: 'anthropicMore',
      cost: null,
      tokenDifference: 11 * M,
      measured: measured({ servedCalls: 0, countedCalls: 0, promptTokens: 0, completionTokens: 0, estimateUsd: null }),
    },
    'Anthropic reports 11M tokens, and MOSAIC saw no calls to this model. Some calls reached Anthropic without passing a MOSAIC gateway, or something else uses this workspace.',
  ],
  [
    'more tokens at MOSAIC',
    { findings: ['mosaicMore'], tokens: 'mosaicMore', cost: null, tokenDifference: 5 * M },
    'MOSAIC measured 5M more tokens than Anthropic reports. An endpoint’s key decides which Anthropic workspace pays, so some of these calls may be billed to another workspace than this file’s.',
  ],
  [
    'cached tokens that the gateway counted',
    {
      findings: ['cache'],
      cost: 'mosaicMore',
      costDifferenceUsd: 40.8,
      reported: reported({ uncachedTokens: 6 * M, cacheReadTokens: 22 * M, cacheWriteTokens: 2 * M, outputTokens: 4 * M }),
      measured: measured({ promptTokens: 30 * M, completionTokens: 4 * M }),
    },
    'The tokens match, but MOSAIC’s estimate is $40.80 higher than the charge. Anthropic read 22M prompt tokens from its cache and wrote 2M to it, at other prices. MOSAIC prices every prompt token at the input price.',
  ],
  [
    'cached tokens that the gateway left out',
    {
      findings: ['cache'],
      cost: 'anthropicMore',
      costDifferenceUsd: 2.2,
      reported: reported({ uncachedTokens: 6 * M, cacheReadTokens: 22 * M, outputTokens: 4 * M }),
      measured: measured({ promptTokens: 6 * M, completionTokens: 4 * M }),
    },
    'The tokens match, but Anthropic charged $2.20 more than MOSAIC estimated. Anthropic read 22M prompt tokens from its cache, at other prices. MOSAIC’s count leaves those tokens out, and so does its estimate.',
  ],
  [
    'a difference beside cached tokens',
    {
      findings: ['mosaicMore', 'cache'],
      tokens: 'mosaicMore',
      cost: null,
      tokenDifference: 8 * M,
      tokenDifferenceAtLeast: true,
      reported: reported({ cacheReadTokens: 9 * M }),
    },
    'MOSAIC measured at least 8M more tokens than Anthropic reports. An endpoint’s key decides which Anthropic workspace pays, so some of these calls may be billed to another workspace than this file’s. Anthropic’s figures include 9M cached tokens. It isn’t known whether a gateway counts those, so this is the least the difference can be.',
  ],
  [
    'counts that nothing explains',
    { findings: ['unclear'], tokens: 'unclear', cost: null },
    'The token counts don’t agree, and these figures don’t show why.',
  ],
  [
    'processing in the United States',
    { findings: ['usProcessing'], cost: 'anthropicMore', costDifferenceUsd: 2.16, reported: reported({ usTokens: 11 * M }) },
    'The tokens match, but Anthropic charged $2.16 more than MOSAIC estimated. 11M of the tokens were processed in the United States only, which costs 10% more. The endpoint doesn’t require that, so a caller or the workspace’s default asked for it.',
  ],
  [
    'tokens at other prices',
    { findings: ['otherPrices'], cost: 'anthropicMore', costDifferenceUsd: 16, reported: reported({ otherTokens: 4 * M }) },
    'The tokens match, but Anthropic charged $16.00 more than MOSAIC estimated. 4M of Anthropic’s tokens have a price that MOSAIC doesn’t keep, such as long prompts, fast mode or Priority Tier.',
  ],
  [
    'a charge that US processing explains only a little of',
    {
      findings: ['usProcessing', 'priceDiffers'],
      cost: 'anthropicMore',
      costDifferenceUsd: 540,
      unexplainedUsd: 534,
      reported: reported({ usTokens: 11 * M, chargedUsd: 600 }),
    },
    'The tokens match, but Anthropic charged $540.00 more than MOSAIC estimated. 11M of the tokens were processed in the United States only, which costs 10% more. The endpoint doesn’t require that, so a caller or the workspace’s default asked for it. Beyond that, the charge is $534.00 higher than MOSAIC’s price gives. The price may be out of date.',
  ],
  [
    'a discount beside tokens at other prices',
    {
      findings: ['otherPrices', 'priceDiffers'],
      cost: 'mosaicMore',
      costDifferenceUsd: 14,
      unexplainedUsd: -30,
      reported: reported({ otherTokens: 4 * M }),
    },
    'The tokens match, but MOSAIC’s estimate is $14.00 higher than the charge. 4M of Anthropic’s tokens have a price that MOSAIC doesn’t keep, such as long prompts, fast mode or Priority Tier. Beyond that, the charge for the other tokens is $30.00 lower than MOSAIC’s price gives. A discount on the account explains that, and so does a price that’s out of date.',
  ],
  [
    'a price that is too low',
    { findings: ['priceDiffers'], cost: 'anthropicMore', costDifferenceUsd: 12 },
    'The tokens match, but Anthropic charged $12.00 more than MOSAIC estimated. The price in MOSAIC isn’t the one this charge works out to. The price may be out of date.',
  ],
  [
    'a charge without its tokens',
    {
      findings: ['chargeWithoutTokens'],
      tokens: null,
      cost: null,
      reported: reported({ chargedUsd: 40, uncountedChargedUsd: 20 }),
    },
    'Anthropic also charged $20.00 for this model without saying how many tokens that was, so neither the tokens nor the cost can be compared.',
  ],
  [
    'a charge without its tokens beside a difference',
    {
      findings: ['anthropicMore', 'chargeWithoutTokens'],
      tokens: 'anthropicMore',
      cost: null,
      tokenDifference: 4 * M,
      tokenDifferenceAtLeast: true,
      reported: reported({ uncountedChargedUsd: 20 }),
    },
    'Anthropic reports at least 4M more tokens than MOSAIC measured. Some calls reached Anthropic without passing a MOSAIC gateway, or something else uses this workspace. Anthropic also charged $20.00 for this model without saying how many tokens that was, so the difference can be larger.',
  ],
  [
    'tokens without their charge',
    {
      findings: ['tokensWithoutCharge'],
      cost: null,
      reported: reported({ outputTokens: 0, unchargedTokens: M, chargedUsd: 40 }),
    },
    'The tokens match, within 2%. Anthropic gave no charge for 1M of these tokens, so the cost can’t be compared.',
  ],
  [
    'calls a pool answered that no endpoint has',
    {
      findings: ['partlyMeasured'],
      tokens: null,
      cost: null,
      measured: measured({ unplacedPools: ['Claude everywhere'] }),
    },
    'MOSAIC couldn’t tell which endpoint answered some calls to the pool Claude everywhere. They may be for this model, so its figures here may be too low to compare.',
  ],
  [
    'calls two pools answered, beside a gateway that counted nothing',
    {
      findings: ['partlyMeasured'],
      tokens: null,
      cost: null,
      measured: measured({
        unplacedPools: ['Claude east', 'Claude west'],
        uncountedGateways: [{ name: 'Contoso AI Gateway', tier: null }],
      }),
    },
    'MOSAIC couldn’t tell which endpoint answered some calls to the pools Claude east and Claude west. They may be for this model, so its figures here may be too low to compare. Some calls on Contoso AI Gateway have no token count in MOSAIC. They may be the whole difference, so the figures can’t be compared.',
  ],
  [
    'a month’s total behind its days',
    { findings: ['monthIncomplete'], tokens: null, cost: null, measured: measured({ behind: 'month' }) },
    'MOSAIC’s total for the month is behind its own daily figures, so it’s too low to compare.',
  ],
  [
    'days behind their month’s total',
    { findings: ['monthIncomplete'], tokens: null, cost: null, measured: measured({ behind: 'days' }) },
    'MOSAIC’s daily figures are behind its own total for the month, so they’re too low to compare.',
  ],
  [
    'batches without a token count',
    { findings: ['batch'], reported: reported({ batchChargedUsd: 30 }) },
    'MOSAIC measured the same tokens as Anthropic reports, within 2%. MOSAIC’s estimate for this model holds. Anthropic also reports batches for this model: $30.00, without a token count. Batches don’t pass a MOSAIC gateway, so they aren’t compared.',
  ],
  [
    'a price that differs',
    { findings: ['priceDiffers'], cost: 'mosaicMore', costDifferenceUsd: 12 },
    'The tokens match, but MOSAIC’s estimate is $12.00 higher than the charge. The price in MOSAIC isn’t the one this charge works out to. A discount on the account explains that, and so does a price that’s out of date.',
  ],
  [
    'no price',
    { findings: ['noPrice'], cost: null, measured: measured({ estimateUsd: null, estimatePartial: true }) },
    'The tokens match, within 2%. MOSAIC has no price for this model in November 2026, so it has no estimate to compare with the charge.',
  ],
  [
    'a price for part of the month',
    { findings: ['noPrice'], cost: null, measured: measured({ estimateUsd: 30, estimatePartial: true }) },
    'The tokens match, within 2%. MOSAIC has no price for some of these tokens in November 2026, so its estimate is too low to compare with the charge.',
  ],
  [
    'batches beside other calls',
    { findings: ['batch'], reported: reported({ batchTokens: 3 * M, batchChargedUsd: 30 }) },
    'MOSAIC measured the same tokens as Anthropic reports, within 2%. MOSAIC’s estimate for this model holds. Anthropic also reports batches for this model: 3M tokens, for $30.00. Batches don’t pass a MOSAIC gateway, so they aren’t compared.',
  ],
  [
    'nothing but batches',
    { findings: ['batch'], tokens: null, cost: null, reported: reported({ batchTokens: 3 * M, batchChargedUsd: 30 }) },
    'Anthropic reports only batches for this model: 3M tokens, for $30.00. Batches don’t pass a MOSAIC gateway, so they aren’t compared.',
  ],
  [
    'no endpoint',
    { findings: ['noEndpoint'], tokens: null, cost: null, measured: null },
    'MOSAIC has no endpoint for this model, so it has nothing to compare. MOSAIC may know the model under another name, its endpoint may have been removed or renamed since November 2026, or these calls never passed MOSAIC.',
  ],
  [
    'a mapping that finds no endpoint',
    { findings: ['mappingFindsNone'], tokens: null, cost: null, measured: null },
    'This model’s rate is mapped by cloud and model, and that finds no endpoint in MOSAIC, so there’s nothing to compare. Its endpoint may have another pricing cloud. To compare it, map the rate to a specific deployment.',
  ],
  [
    'one endpoint behind two models',
    { findings: ['sharedEndpoint'], tokens: null, cost: null },
    'This model and another one are mapped to the same endpoint, so MOSAIC’s figures can’t be divided between them.',
  ],
  [
    'a gateway tier that counts no tokens',
    {
      findings: ['notMeasured'],
      tokens: null,
      cost: null,
      measured: measured({ uncountedGateways: [{ name: 'Contoso AI Dev Gateway', tier: 'Developer' }] }),
    },
    'MOSAIC has no token or cost figures to compare. Contoso AI Dev Gateway is on the Developer tier, which doesn’t count tokens for Claude. Anthropic’s figures are the only ones.',
  ],
  [
    'a gateway that counted nothing for a reason MOSAIC doesn’t know',
    { findings: ['notMeasured'], tokens: null, cost: null, measured: measured({ uncountedGateways: [{ name: null, tier: null }] }) },
    'MOSAIC has no token or cost figures to compare. It has no token count for the calls on a gateway that MOSAIC no longer manages. Anthropic’s figures are the only ones.',
  ],
  [
    'one gateway of two that counted nothing',
    {
      findings: ['partlyMeasured'],
      tokens: null,
      cost: null,
      measured: measured({ uncountedGateways: [{ name: 'Contoso AI Dev Gateway', tier: 'Developer' }] }),
    },
    'Some calls on Contoso AI Dev Gateway have no token count in MOSAIC. They may be the whole difference, so the figures can’t be compared. Contoso AI Dev Gateway is on the Developer tier, which doesn’t count tokens for Claude.',
  ],
]

describe('BillingComparison', () => {
  it.each(CASES)('says what %s means', (_, overrides, sentence) => {
    expect(said(overrides)).toBe(sentence)
  })

  it('suggests a mapping only when it read more than one endpoint', () => {
    const two = [
      { key: 'a/m', name: 'Claude one', current: true },
      { key: 'b/m', name: 'Claude two', current: true },
    ]
    expect(
      said({ findings: ['mosaicMore'], tokens: 'mosaicMore', cost: null, tokenDifference: M, measured: measured({ endpoints: two }) }),
    ).toContain('Mapping the model to this workspace’s endpoint leaves the others out.')
  })

  it('never calls a month without measurements a month without usage', () => {
    show({ ...comparison(), monthMeasured: false, unnamedTokens: 7_000 })
    expect(
      screen.getByText(
        'MOSAIC has no measurements for November 2026, so there’s nothing to compare. That doesn’t mean there was no usage.',
      ),
    ).toBeVisible()
    expect(screen.queryByRole('list')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('named no model')
  })

  it('says what no line includes', () => {
    const unread = (count: number) =>
      Array.from({ length: count }, (_, index) => ({ model: `claude-${index + 1}`, name: 'Claude two', served: true }))
    expect(leftOut(comparison())).toEqual([])
    expect(leftOut({ ...comparison(), unnamedTokens: 7_000, unnamedChargedUsd: 0.1, unread: unread(2) })).toEqual([
      'Anthropic named no model for 7K tokens and $0.10 of charges, so they aren’t in any of these.',
      'MOSAIC also served calls that month to claude-1 (Claude two) and claude-2 (Claude two), and no line here includes them. Anthropic may use another name for a model, or bill it to another workspace.',
    ])
    expect(leftOut({ ...comparison(), unread: unread(8) })[0]).toContain('claude-6 (Claude two), and 2 more, and no line')
    // It can't say a call was served when nothing reported how it ended.
    const lost = { model: 'claude-9', name: 'Claude two', served: false }
    expect(leftOut({ ...comparison(), unread: [...unread(1), lost] })[0]).toContain(
      'MOSAIC also recorded calls that month to claude-1 (Claude two) and claude-9 (Claude two), and no line',
    )
  })

  it('counts every model in one group', () => {
    const differs = line({ findings: ['anthropicMore'], tokens: 'anthropicMore', cost: null })
    const unpriced = line({ findings: ['noPrice'], cost: null })
    const unknown = line({ findings: ['notMeasured'], tokens: null, cost: null })
    expect(summarize(comparison(line(), differs, differs, unpriced, unknown))).toBe(
      '1 of 5 models matches. 2 differ. 1 has matching tokens and no complete price in MOSAIC. 1 can’t be compared.',
    )
    const uncharged = line({ findings: ['tokensWithoutCharge'], cost: null })
    const neither = line({ findings: ['tokensWithoutCharge', 'noPrice'], cost: null })
    expect(summarize(comparison(line(), uncharged, neither, unpriced))).toBe(
      '1 of 4 models matches. 1 has matching tokens and no complete price in MOSAIC. 2 have matching tokens and no complete charge from Anthropic.',
    )
    expect(summarize(comparison(line(), line()))).toBe('2 of 2 models match.')
    expect(summarize(comparison(differs))).toBe('0 of 1 model match. 1 differs.')
  })

  it('shows the meaning first and keeps the figures behind an expander', async () => {
    const user = userEvent.setup()
    show({
      ...comparison(
        line({
          findings: ['cache', 'usProcessing'],
          cost: 'anthropicMore',
          costDifferenceUsd: 3,
          reported: reported({
            cacheReadTokens: 9 * M,
            cacheWriteTokens: M,
            usTokens: M,
            otherTokens: 2_000,
            unchargedTokens: 5_000,
            uncountedChargedUsd: 20,
            batchTokens: 3 * M,
            batchChargedUsd: 30,
          }),
          measured: measured({
            servedCalls: 1_800,
            unknownCalls: 40,
            endpoints: [
              { key: 'claude/claude-opus-5-6', name: 'Contoso Claude', current: true },
              { key: 'gone/claude-opus-5-6', name: 'claude-opus-5-6', current: false },
            ],
            priceChanged: true,
            priceAveraged: true,
            behind: 'month',
          }),
        }),
      ),
      unnamedTokens: 7_000,
      unread: [{ model: 'claude-opus-4-7', name: 'Contoso Claude', served: true }],
    })

    const row = within(screen.getByRole('listitem'))
    expect(row.getByText('Cache not counted separately')).toBeVisible()
    expect(row.getByText('Processed in the United States')).toBeVisible()
    expect(row.getByText('Anthropic reported')).not.toBeVisible()
    expect(screen.getByText(/Anthropic named no model for 7K tokens/)).toBeVisible()
    expect(screen.getByText(/MOSAIC also served calls that month to claude-opus-4-7/)).toBeVisible()
    expect(screen.getByText(/Nothing here changes a price, a report or a budget/)).toBeVisible()

    await user.click(row.getByText('Figures'))

    for (const figure of [
      '20M prompt tokens, of which 9M read from its cache and 1M written to it',
      '2K tokens at other prices',
      '5K tokens without a charge',
      '$60.00 charged',
      '$20.00 more charged, without a token count',
      'Batches, not compared: 3M tokens, for $30.00',
      'MOSAIC’s daily figures for the month hold more than this total.',
      'MOSAIC measured, through Contoso Claude and claude-opus-5-6 (no longer in MOSAIC)',
      '10M prompt tokens, with cached ones not separated',
      '$60.00 estimated, at the month’s own price',
      '1,800 calls served, 1,300 of them without a token count',
      '40 more calls that MOSAIC can’t say the outcome of',
      'The price changed during the month. MOSAIC no longer has each day’s usage, so the estimate spreads the calls evenly.',
    ]) {
      expect(row.getByText((_, element) => element?.textContent === figure && /^D[DT]$/.test(element.tagName))).toBeVisible()
    }
  })

  it('says that MOSAIC has no endpoint only when it has none', async () => {
    const user = userEvent.setup()
    const nothing = { tokens: null, cost: null, measured: null } as const
    show(
      comparison(
        line({ ...nothing, model: 'one', findings: ['noEndpoint'] }),
        line({ ...nothing, model: 'two', findings: ['mappingFindsNone'] }),
      ),
    )
    const [without, mapped] = screen.getAllByRole('listitem').map((row) => within(row))
    await user.click(without.getByText('Figures'))
    await user.click(mapped.getByText('Figures'))

    expect(without.getByText('No endpoint in MOSAIC')).toBeVisible()
    expect(without.getByText('Nothing, because it has no endpoint for this model')).toBeVisible()
    expect(mapped.getByText('Mapping finds no endpoint')).toBeVisible()
    expect(mapped.getByText('Nothing, because the mapping finds no endpoint')).toBeVisible()
    expect(mapped.queryByText(/no endpoint for this model/)).toBeNull()
  })

  it('names the tier only when it is the reason', () => {
    const tiered = [{ name: 'Contoso AI Dev Gateway', tier: 'Developer' }]
    show(
      comparison(
        line({ model: 'one', findings: ['notMeasured'], tokens: null, cost: null, measured: measured({ uncountedGateways: tiered }) }),
        line({
          model: 'two',
          findings: ['notMeasured'],
          tokens: null,
          cost: null,
          measured: measured({ uncountedGateways: [...tiered, { name: 'Contoso AI Gateway', tier: null }] }),
        }),
      ),
    )
    expect(screen.getByText('Not measured on this gateway tier')).toBeVisible()
    expect(screen.getByText('Not measured')).toBeVisible()
  })
})
