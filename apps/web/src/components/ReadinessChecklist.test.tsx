import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ReadinessChecklist } from './ReadinessChecklist'

describe('ReadinessChecklist', () => {
  it('needs only a label, a state and a detail, and then shows no empty columns', () => {
    render(<ReadinessChecklist label="Format checks" items={[
      { key: 'a', label: 'Forwarding', detail: 'Reaches only the approved host', state: 'confirmed' },
      { key: 'b', label: 'Token policies', detail: 'Waiting for a live proof', state: 'unproven' },
    ]} />)
    const region = screen.getByRole('region', { name: 'Format checks' })
    expect(within(region).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Check', 'State'])
    const waiting = within(region).getByRole('row', { name: /Token policies/ })
    expect(within(waiting).getByText('Not proven')).toBeVisible()
    expect(within(waiting).getByText('Waiting for a live proof')).toBeVisible()
  })

  it('names all four states and adds dates and purpose when an item has them', () => {
    render(<ReadinessChecklist label="Runtime checks" items={(['confirmed', 'unproven', 'failed', 'expired'] as const).map((state) => ({
      key: state, label: state, detail: '', state, neededTo: 'Open', checkedAt: null,
    }))} />)
    expect(screen.getAllByRole('columnheader').map((cell) => cell.textContent))
      .toEqual(['Check', 'State', 'Needed to', 'Measured', 'Expires'])
    for (const word of ['Confirmed', 'Not proven', 'Failed', 'Expired']) {
      expect(screen.getAllByText(word).some((element) => element.closest('td'))).toBe(true)
    }
  })
})
