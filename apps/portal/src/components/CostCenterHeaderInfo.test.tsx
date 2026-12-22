import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { ConnectionAttribution } from '../types'
import { CostCenterHeaderInfo } from './CostCenterHeaderInfo'

const research = { id: 'cc-research', name: 'Research', code: 'RES' }
const optional: ConnectionAttribution = {
  mode: 'header-optional',
  header: 'optional',
  modeScope: 'organization',
  withoutHeader: research,
  reason: 'order',
  costCenters: [research],
  groupsKnown: true,
}

async function open(attribution?: ConnectionAttribution | null) {
  const user = userEvent.setup()
  render(<CostCenterHeaderInfo attribution={attribution} resource="model" />)
  const button = screen.getByRole('button', { name: 'About the cost center header' })
  await user.tab()
  expect(button).toHaveFocus()
  await user.keyboard('{Enter}')
  return { user, button, info: await screen.findByRole('dialog', { name: 'About the cost center header' }) }
}

describe('CostCenterHeaderInfo', () => {
  it('opens from the keyboard, closes on Escape and returns focus to its button', async () => {
    const { user, button, info } = await open(optional)
    expect(info).toBeVisible()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(button).toHaveFocus()
  })

  it('says who pays without the header, and why', async () => {
    const { info } = await open(optional)
    expect(info).toHaveTextContent('Optional')
    expect(info).toHaveTextContent('Set by your organization')
    expect(info).toHaveTextContent('Without the header, your calls to this model charge Research.')
    expect(info).toHaveTextContent("Why: Research comes first in your organization's order of cost centers.")
    expect(info).toHaveTextContent('it never grants access')
    expect(within(info).getAllByRole('listitem', { hidden: true })).toHaveLength(5)
  })

  it('says a required header is required and what happens without it', async () => {
    const { info } = await open({
      ...optional, mode: 'header-required', header: 'required', modeScope: 'costCenter',
      withoutHeader: null, reason: null, refusal: 'cost-center-required',
    })
    expect(info).toHaveTextContent('RequiredSet for this cost center')
    expect(info).toHaveTextContent('Calls without the header are refused')
  })

  it('says when the gateway ignores the header', async () => {
    const { info } = await open({ ...optional, mode: 'infer-only', header: 'ignored', modeScope: null, reason: 'priority' })
    expect(info).toHaveTextContent('IgnoredAs last applied to the gateway')
    expect(info).toHaveTextContent('The gateway ignores the header for you. Your calls to this model charge Research.')
    expect(info).toHaveTextContent('put Research first for you or one of your groups')
  })

  it('promises nothing before the grant is applied', async () => {
    const { info } = await open(null)
    expect(info).toHaveTextContent('Once this grant is applied')
    expect(info).not.toHaveTextContent('Why:')
  })
})
