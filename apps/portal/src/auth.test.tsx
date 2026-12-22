import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthGate } from './auth'

const mocks = vi.hoisted(() => ({ authenticated: false, loginRedirect: vi.fn() }))
vi.mock('./runtime-config', () => ({ runtimeConfig: { authMode: 'entra', entraApiScope: 'api://portal/access' } }))
vi.mock('@azure/msal-react', () => ({
  useIsAuthenticated: () => mocks.authenticated,
  useMsal: () => ({ inProgress: 'none', instance: { loginRedirect: mocks.loginRedirect } }),
}))

describe('sign-in from a notification link', () => {
  beforeEach(() => { mocks.authenticated = false; mocks.loginRedirect.mockReset() })

  it('shows nothing before sign-in and asks to come back to the exact request', async () => {
    window.history.replaceState(null, '', '/approvals/resourceAccess/request-1?state=pending')
    render(<AuthGate><p>Request evidence</p></AuthGate>)
    expect(screen.queryByText('Request evidence')).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Sign in with Microsoft' }))
    expect(mocks.loginRedirect).toHaveBeenCalledWith({
      scopes: ['api://portal/access'],
      redirectStartPage: `${window.location.origin}/approvals/resourceAccess/request-1?state=pending`,
    })
  })

  it('opens the page once signed in', () => {
    mocks.authenticated = true
    render(<AuthGate><p>Request evidence</p></AuthGate>)
    expect(screen.getByText('Request evidence')).toBeVisible()
  })
})
