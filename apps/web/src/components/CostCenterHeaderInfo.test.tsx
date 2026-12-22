import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { ConnectionAttribution } from '../types'
import { CostCenterHeaderInfo } from './CostCenterHeaderInfo'

const research = { id: 'cc-research', name: 'Research', code: 'RES' }
const optional: ConnectionAttribution = {
  mode: 'header-optional',
  header: 'optional',
  modeScope: 'organization',
  withoutHeader: research,
  reason: 'default',
  costCenters: [research],
  groupsKnown: true,
}

async function open(attribution?: ConnectionAttribution | null) {
  const user = userEvent.setup()
  render(<MemoryRouter><CostCenterHeaderInfo attribution={attribution} resource="model" /></MemoryRouter>)
  const button = screen.getByRole('button', { name: 'About the cost center header' })
  await user.click(button)
  return { user, button, info: await screen.findByRole('dialog', { name: 'About the cost center header' }) }
}

describe('CostCenterHeaderInfo', () => {
  it('closes on Escape and returns focus to its button', async () => {
    const { user, button } = await open(optional)
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(button).toHaveFocus()
  })

  it("says who pays without the header and links to the policy", async () => {
    const { info } = await open(optional)
    expect(info).toHaveTextContent("Without the header, this person's calls to this model charge Research.")
    expect(info).toHaveTextContent('Why: Research is their default cost center.')
    expect(screen.getByRole('link', { name: 'How the cost center is chosen' })).toHaveAttribute('href', '/cost-centers?tab=attribution')
  })

  it("is honest about groups it couldn't read and grants anyone may hold", async () => {
    const { info } = await open({ ...optional, groupsKnown: false })
    expect(info).toHaveTextContent("couldn't read this person's groups")
  })

  it("doesn't guess for a group's grant", async () => {
    const { info } = await open({ ...optional, withoutHeader: null, reason: null, groupsKnown: false })
    expect(info).toHaveTextContent('depends on the other grants each caller holds')
    expect(info).not.toHaveTextContent('Why:')
  })

  it('says why a call without the header is refused', async () => {
    const { info } = await open({ ...optional, withoutHeader: null, reason: null, header: 'required', refusal: 'cost-center-required' })
    expect(info).toHaveTextContent('Without the header: Refused. The header is required')
  })
})
