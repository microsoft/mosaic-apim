import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { PortalApi } from './api'
import App from './App'
import type { PortalProfile } from './types'
import { notificationPreferences } from './test/notification-fixtures'

const mocks = vi.hoisted(() => ({
  api: {} as PortalApi,
}))

vi.mock('@azure/msal-react', () => ({
  useIsAuthenticated: () => true,
  useMsal: () => ({
    accounts: [{ name: 'Ada Lovelace' }],
    inProgress: 'none',
    instance: {
      loginRedirect: vi.fn(),
      logoutRedirect: vi.fn(),
      acquireTokenSilent: vi.fn(),
    },
  }),
}))

vi.mock('./api', () => ({
  ApiError: class ApiError extends Error {
    status = 403
  },
  usePortalApi: () => Object.assign({
    listNotifications: async () => ({ items: [], unreadCount: 0, continuationToken: null }),
    getRequestCounts: async () => ({ pendingCount: 0, pendingResourceCount: 0, pendingCostCenterCount: 0 }),
  }, mocks.api),
}))

function renderApp(path = '/access') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={createMemoryRouter([{ path: '*', element: <App /> }], { initialEntries: [path] })} />
    </QueryClientProvider>,
  )
}

function portalProfile(overrides: Partial<PortalProfile> = {}): PortalProfile {
  return {
    objectId: 'object-id',
    tenantId: 'tenant-id',
    roles: ['User'],
    isAdmin: false,
    principalId: null,
    displayLabel: 'Ada Lovelace',
    entitlementCount: 0,
    pendingRequestCount: 0,
    groupsOverage: false,
    ...overrides,
  }
}

describe('App', () => {
  it('exposes inbox through navigation and bell, and personal preferences through the account menu', async () => {
    const user = userEvent.setup()
    mocks.api = {
      getProfile: async () => portalProfile(),
      listNotifications: async () => ({ items: [], unreadCount: 3, continuationToken: null }),
      getNotificationPreferences: async () => notificationPreferences(),
      getNotificationHealth: async () => [],
      getNotificationPreferencePreview: async () => ({ preferences: notificationPreferences(), channels: [], checks: [] }),
      getPersonalTeamsStatus: async () => ({ enabled: false, state: 'notInstalled', checks: [] }),
    } as unknown as PortalApi
    renderApp('/notifications')
    expect(await screen.findByRole('heading', { name: 'Notifications' })).toBeVisible()
    expect(await screen.findByRole('link', { name: 'Notifications — 3 unread' })).toHaveAttribute('href', '/notifications')
    await user.click(screen.getByRole('button', { name: 'Account menu for Ada Lovelace' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Notification preferences' }))
    expect(await screen.findByRole('heading', { name: 'Notification preferences' })).toBeVisible()
    expect(await screen.findByLabelText('Email — Access requests')).toHaveValue('off')
  })
  it('paints the organization\u2019s colors and opens custom colors from the account menu', async () => {
    const user = userEvent.setup()
    localStorage.clear()
    mocks.api = {
      getProfile: async () => portalProfile(),
      getAppearance: async () => ({
        scheme: {
          light: { accent: '#0f9d8a', backdrop: '#eef6f4', panel: '#ffffff', border: '#c9dcd8', text: '#10231f', textMuted: '#45605a' },
          dark: { accent: '#0f9d8a', backdrop: '#07120f', panel: '#15241f', border: '#2f4a43', text: '#eef7f4', textMuted: '#a9c2bb' },
        },
        allowCustomThemes: true,
      }),
    } as unknown as PortalApi
    renderApp('/notifications')

    expect(await screen.findByRole('heading', { name: 'Notifications' })).toBeVisible()
    await vi.waitFor(() => expect(document.documentElement.style.getPropertyValue('--mosaic-accent')).toBe('#0f9d8a'))
    // Kept for the next visit, so the page paints in these colors before the API answers.
    expect(JSON.parse(localStorage.getItem('mosaic-organization-appearance')!).scheme.light.accent).toBe('#0f9d8a')

    await user.click(screen.getByRole('button', { name: 'Account menu for Ada Lovelace' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Custom colors' }))
    // The account menu's focus handling leaves the dialog marked hidden in this test DOM, which also blanks its
    // accessible name here. A real browser exposes it normally, so find it by its title and look past the flag.
    const surface = (await screen.findByText('Your custom colors')).closest('[role="dialog"]') as HTMLElement
    const dialog = within(surface)
    expect(dialog.getByRole('textbox', { name: 'Accent', hidden: true })).toHaveValue('#0f9d8a')
    await user.click(dialog.getByRole('button', { name: 'Save and use my colors', hidden: true }))
    expect(localStorage.getItem('mosaic-theme')).toBe('custom')
    await vi.waitFor(() => expect(screen.queryByText('Your custom colors')).not.toBeInTheDocument())
    localStorage.clear()
  })
  it.each(['/', '/unknown-page'])('lands %s on usage and orders end-user navigation', async (path) => {
    mocks.api = {
      getProfile: async () => portalProfile(),
      getMyUsage: async () => ({ byResource: [] }),
      getMyBudgets: async () => [],
      getMyRoleBudgets: async () => [],
      listEnvironments: async () => [],
    } as unknown as PortalApi
    renderApp(path)
    expect(await screen.findByRole('heading', { name: 'Usage & cost' })).toBeVisible()
    const links = within(screen.getByRole('navigation', { name: 'Primary navigation' })).getAllByRole('link')
    expect(links.map((link) => link.textContent)).toEqual(['Usage & cost', 'Catalog', 'My access', 'My cost centers', 'My requests', 'Notifications'])
    expect(links[0]).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('group', { name: 'Appearance' })).toBeVisible()
    expect(screen.queryByText('Personal view')).not.toBeInTheDocument()
  })
  it.each([[true, 1], [false, 0]])('offers the contact workspace only to a contact (%s)', async (assigned, links) => {
    mocks.api = {
      getProfile: async () => portalProfile(),
      listReviewCenters: async () => assigned
        ? [{ center: { id: 'support', code: 'SUP', name: 'Customer Support' }, roles: ['billing'] }] : [],
    } as unknown as PortalApi
    renderApp('/notifications')
    expect(await screen.findByRole('heading', { name: 'Notifications' })).toBeVisible()
    await vi.waitFor(() => expect(screen.queryAllByRole('link', { name: 'Cost centers I manage' })).toHaveLength(links))
    expect(screen.queryByRole('link', { name: 'Approvals' })).not.toBeInTheDocument()
  })
  it('renders the portal no-role explanation on a 403 profile response', async () => {
    mocks.api = {
      getProfile: async () => {
        throw Object.assign(new Error('Forbidden'), { status: 403 })
      },
      listEntitlements: async () => [],
      listEnvironments: async () => [],
    } as unknown as PortalApi

    renderApp()

    expect(await screen.findByText('You do not have access to the portal yet')).toBeVisible()
    expect(
      within(screen.getByRole('group', { name: 'You do not have access to the portal yet' }))
        .getByText(/An administrator must grant you the MOSAIC User role/),
    ).toBeVisible()
  })

  it('builds the avatar initials from letters and digits only', async () => {
    mocks.api = {
      getProfile: async () => portalProfile({ displayLabel: 'Name (Team)' }),
      listEntitlements: async () => [],
    } as unknown as PortalApi

    renderApp()

    expect(await screen.findByText('Name (Team)')).toBeVisible()
    expect(screen.getByText('NT')).toBeVisible()
    expect(screen.queryByText('N(')).not.toBeInTheDocument()
  })

  it.each([
    { entitlementCount: 0, pendingRequestCount: 0, summary: '0 grants · 0 pending requests' },
    { entitlementCount: 1, pendingRequestCount: 1, summary: '1 grant · 1 pending request' },
    { entitlementCount: 2, pendingRequestCount: 2, summary: '2 grants · 2 pending requests' },
    { entitlementCount: 1, pendingRequestCount: 2, summary: '1 grant · 2 pending requests' },
    { entitlementCount: 2, pendingRequestCount: 1, summary: '2 grants · 1 pending request' },
  ])(
    'summarizes access in the header as $summary',
    async ({ entitlementCount, pendingRequestCount, summary }) => {
      mocks.api = {
        getProfile: async () => portalProfile({ entitlementCount, pendingRequestCount }),
        getRequestCounts: async () => ({ pendingResourceCount: pendingRequestCount, pendingCostCenterCount: 0, pendingCount: pendingRequestCount }),
        listEntitlements: async () => [],
        listEnvironments: async () => [],
      } as unknown as PortalApi

      renderApp()

      const summaryText = await screen.findByText(summary)
      expect(summaryText).toBeVisible()
      const header = summaryText.closest('header')
      expect(header).toBeInTheDocument()
      expect(header).not.toHaveTextContent(/entitlement/i)
    },
  )
  it('counts all three request types instead of the legacy profile resource count', async () => {
    mocks.api = {
      getProfile: async () => portalProfile({ pendingRequestCount: 1 }),
      getRequestCounts: async () => ({ pendingResourceCount: 1, pendingCostCenterCount: 2, pendingMembershipCount: 1, pendingCount: 4 }),
      listEntitlements: async () => [],
      listEnvironments: async () => [],
    } as unknown as PortalApi
    renderApp()
    expect(await screen.findByText('0 grants · 4 pending requests')).toBeVisible()
    expect(screen.getByRole('link', { name: '4 pending requests: 1 resource request, 2 cost-center requests, 1 membership request' }))
      .toHaveAttribute('href', '/requests?status=pending')
  })
  it('does not present a failed count lookup as zero pending requests', async () => {
    mocks.api = {
      getProfile: async () => portalProfile(),
      getRequestCounts: async () => { throw new Error('Counts unavailable') },
      listEntitlements: async () => [],
      listEnvironments: async () => [],
    } as unknown as PortalApi
    renderApp()
    expect(await screen.findByText('0 grants · Pending requests unavailable')).toBeVisible()
    expect(screen.queryByText('0 pending requests')).not.toBeInTheDocument()
  })
})
