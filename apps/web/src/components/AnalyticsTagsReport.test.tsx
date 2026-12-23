import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { overviewFixture } from '../test/analytics-fixtures'
import type { AnalyticsTagRow, AnalyticsTags } from '../types'
import { AnalyticsTagsReport } from './AnalyticsTagsReport'

const usage = {
  promptTokens: 0, completionTokens: 0, throttled: 0, quotaRefused: 0, errors: 0, lastSeen: null, tokenShare: null,
}
const center = (label: string) => ({ ...usage, key: label, label, code: label, requests: 1, totalTokens: 1, requestShare: 1 })
const row = (value: Partial<AnalyticsTagRow>): AnalyticsTagRow => ({
  ...usage, key: 'finance', label: 'finance', kind: 'value', requests: 1200, totalTokens: 2_500_000, requestShare: 0.6, costShare: 0.75, cost: 9, grants: 1,
  costCenters: [center('General'), center('Research'), center('Support')], ...value,
})
const report = (value: Partial<AnalyticsTags> = {}): AnalyticsTags => ({
  ...overviewFixture,
  tags: [{ key: 'department', label: 'Department', source: 'claim' }, { key: 'program', label: 'Program', source: 'static' }],
  tag: { key: 'department', label: 'Department', source: 'claim' },
  linkedRequests: 2000, linkedTokens: 3_000_000, recordedShare: 0.6, truncated: false,
  cost: { currency: 'USD', total: 12 } as AnalyticsTags['cost'],
  rows: [row({}), row({ key: '', label: 'Not recorded', kind: 'notRecorded', costShare: 0.25, cost: 3, requests: 800, costCenters: [] })],
  ...value,
})

function open(value: AnalyticsTags) {
  const onSplit = vi.fn()
  const onFilter = vi.fn()
  render(<MemoryRouter><AnalyticsTagsReport report={value} onSplit={onSplit} onFilter={onFilter} /></MemoryRouter>)
  return { user: userEvent.setup(), onSplit, onFilter }
}

describe('AnalyticsTagsReport', () => {
  it('shows each value’s cost, what an unrecorded row means, and who paid', () => {
    open(report())
    const finance = within(screen.getByRole('row', { name: /^finance/ }))
    expect(finance.getByText('75.0%')).toBeVisible()
    expect(finance.getByText('1,200')).toBeVisible()
    expect(finance.getByText(/^General, Research and 1 more$/)).toBeVisible()
    const rest = within(screen.getByRole('row', { name: /^Not recorded/ }))
    expect(rest.getByText(/Before the tag was applied/)).toBeVisible()
    // There's nothing to filter to for calls without a value.
    expect(rest.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByText(/At least/i)).not.toBeInTheDocument()
  })

  it('splits by another tag and filters to one value', async () => {
    const { user, onSplit, onFilter } = open(report())
    await user.selectOptions(screen.getByRole('combobox', { name: 'Split by' }), 'program')
    expect(onSplit).toHaveBeenCalledWith('program')
    await user.click(screen.getByRole('button', { name: 'Show only finance' }))
    expect(onFilter).toHaveBeenCalledWith('department:finance')
  })

  it('says at least when a self-hosted gateway is included', () => {
    open(report({ bestEffort: true, rows: [row({ bestEffort: true })] }))
    expect(screen.getByText(/^At least \$12/)).toBeVisible()
    expect(within(screen.getByRole('row', { name: /^finance/ })).getByText(/may be missing calls|can go unreported|at least/i)).toBeVisible()
  })

  it("says a self-hosted gateway's tokens and cost are in what wasn't recorded", () => {
    open(report({ bestEffort: true, rows: [row({}), row({ key: '', label: 'Not recorded', kind: 'notRecorded', bestEffort: true })] }))
    expect(screen.getByText(/a self-hosted gateway's tokens and cost$/)).toBeVisible()
  })

  it('draws each bar as its share of the whole', () => {
    open(report({ rows: [row({ costShare: 0.756 })] }))
    expect(screen.getByRole('table').querySelector('[aria-hidden="true"] > span')).toHaveStyle({ width: '75.6%' })
  })

  it('splits calls when nothing has a price', () => {
    open(report({ cost: null, rows: [row({ cost: null, costShare: null })] }))
    expect(screen.getByRole('heading', { name: 'Calls by Department' })).toBeVisible()
    expect(screen.queryByRole('columnheader', { name: 'Cost' })).not.toBeInTheDocument()
    expect(screen.getByText('60.0%')).toBeVisible()
  })

  it('points to where tags are added when there are none', () => {
    open(report({ tags: [], tag: null, rows: [] }))
    expect(screen.getByRole('link', { name: 'Add a tag' })).toHaveAttribute('href', '/cost-centers?tab=tags')
  })
})
