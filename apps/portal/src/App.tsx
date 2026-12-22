import {
  Badge,
  Button,
  Menu,
  MenuItem,
  MenuList,
  MenuPopover,
  MenuTrigger,
  Text,
  Title3,
} from '@fluentui/react-components'
import {
  BookInformationRegular,
  DataUsageRegular,
  DismissRegular,
  HomeRegular,
  NavigationRegular,
  PersonCircleRegular,
  SignOutRegular,
  ChevronLeftRegular,
  ChevronRightRegular,
  AlertRegular,
  MoneySettingsRegular,
} from '@fluentui/react-icons'
import { useMsal } from '@azure/msal-react'
import { useQuery } from '@tanstack/react-query'
import { type ReactNode, useCallback, useMemo, useState } from 'react'
import { NavLink, Navigate, Outlet, Route, Routes, useNavigate } from 'react-router-dom'
import { usePortalApi } from './api'
import { AuthGate } from './auth'
import { ErrorState, Loading } from './components/AsyncState'
import { AppearanceControl } from './components/AppearanceControl'
import { AppearanceDialog } from './components/appearance/AppearanceDialog'
import { OrganizationAppearanceLoader } from './components/appearance/OrganizationAppearanceLoader'
import { initialsFor } from './initials'
import { CatalogPage } from './pages/CatalogPage'
import { MyAccessPage } from './pages/MyAccessPage'
import { MyRequestsPage } from './pages/MyRequestsPage'
import { RequestCostCenterPage } from './pages/RequestCostCenterPage'
import { MyCostCentersPage } from './pages/MyCostCentersPage'
import { RequestCostCenterMembershipPage } from './pages/RequestCostCenterMembershipPage'
import { UsagePage } from './pages/UsagePage'
import { runtimeConfig } from './runtime-config'
import { MosaicThemeProvider } from './theme'
import { formatCount } from './usage-format'
import { MosaicMark } from './components/MosaicMark'
import { useNavigationDrawer } from './components/useNavigationDrawer'
import { NotificationBell } from './components/NotificationBell'
import { NotificationsPage } from './pages/NotificationsPage'
import { NotificationPreferencesPage } from './pages/NotificationPreferencesPage'
import { requestCountsKey } from './request-queries'
import { scopesKey } from './approvals'
import { ApprovalsPage } from './pages/ApprovalsPage'
import { ChangeRequestPage } from './pages/ChangeRequestPage'
import { ManagedCostCentersPage } from './pages/ManagedCostCentersPage'
import './index.css'
import './prism.css'

interface NavigationItem {
  to: string
  label: string
  icon: ReactNode
}

const navigation: NavigationItem[] = [
  { to: '/usage', label: 'Usage & cost', icon: <DataUsageRegular /> },
  { to: '/catalog', label: 'Catalog', icon: <BookInformationRegular /> },
  { to: '/access', label: 'My access', icon: <HomeRegular /> },
  { to: '/cost-centers', label: 'My cost centers', icon: <PersonCircleRegular /> },
  { to: '/requests', label: 'My requests', icon: <PersonCircleRegular /> },
  { to: '/notifications', label: 'Notifications', icon: <AlertRegular /> },
]

function NavigationLinks({ onNavigate, canReview }: { onNavigate: () => void; canReview: boolean }) {
  const items = canReview ? [
    ...navigation.slice(0, -1), { to: '/managed-cost-centers', label: 'Cost centers I manage', icon: <MoneySettingsRegular /> },
    ...navigation.slice(-1),
  ] : navigation
  return items.map((item) => (
    <NavLink
      key={item.to}
      to={item.to}
      className={({ isActive }) => (isActive ? 'nav-link active' : 'nav-link')}
      onClick={onNavigate}
      title={item.label}
      aria-label={item.label}
    >
      {item.icon}
      <span>{item.label}</span>
    </NavLink>
  ))
}

function PortalShell() {
  const navigate = useNavigate()
  const { instance, accounts } = useMsal()
  const api = usePortalApi()
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false)
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('mosaic.portal.primary.collapsed') !== 'false')
  const [appearanceOpen, setAppearanceOpen] = useState(false)
  const profile = useQuery({ queryKey: ['portal', 'profile'], queryFn: api.getProfile })
  const scopes = useQuery({
    queryKey: [...scopesKey, accounts[0]?.homeAccountId],
    queryFn: () => api.listReviewCenters(),
    enabled: profile.isSuccess && Boolean(api.listReviewCenters),
    retry: false,
  })
  const counts = useQuery({ queryKey: requestCountsKey, queryFn: api.getRequestCounts, enabled: profile.isSuccess })
  const accountName = profile.data?.displayLabel ?? accounts[0]?.name ?? 'MOSAIC user'
  const initials = useMemo(() => initialsFor(accountName), [accountName])
  const grants = formatCount(profile.data?.entitlementCount ?? 0, 'grant')
  const pendingRequests = counts.data ? formatCount(counts.data.pendingCount, 'pending request') : null
  const requestSummary = pendingRequests ?? (counts.isError ? 'Pending requests unavailable' : 'Checking request counts')
  const closeNavigation = useCallback(() => setMobileNavigationOpen(false), [])
  const navigationRef = useNavigationDrawer(mobileNavigationOpen, closeNavigation)
  const signOut = () => void instance.logoutRedirect()

  if (profile.isError) {
    return (
      <div className="centered-page">
        <div className="access-denied-card">
          <ErrorState error={profile.error} />
          {runtimeConfig.authMode === 'entra' && (
            <Button className="standalone-signout" onClick={signOut}>
              Sign out
            </Button>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className={`app-shell ${collapsed ? 'rail-collapsed' : ''}`}>
      <a className="skip-link" href="#main-content">Skip to content</a>
      <aside ref={navigationRef} className={mobileNavigationOpen ? 'sidebar open' : 'sidebar'}
        role={mobileNavigationOpen ? 'dialog' : undefined} aria-modal={mobileNavigationOpen || undefined}
        aria-label={mobileNavigationOpen ? 'Navigation' : undefined}>
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true"><MosaicMark /></div>
          <div>
            <Title3 as="span">MOSAIC</Title3>
            <Text size={200}>End-user portal</Text>
          </div>
          <Button className="rail-toggle" appearance="subtle" icon={collapsed ? <ChevronRightRegular /> : <ChevronLeftRegular />}
            aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} aria-expanded={!collapsed}
            onClick={() => {
              const next = !collapsed
              localStorage.setItem('mosaic.portal.primary.collapsed', String(next))
              setCollapsed(next)
            }} />
          <Button
            className="sidebar-close"
            appearance="subtle"
            icon={<DismissRegular />}
            aria-label="Close navigation"
            onClick={closeNavigation}
          />
        </div>
        <nav className="primary-navigation" aria-label="Primary navigation">
          <NavigationLinks onNavigate={closeNavigation} canReview={scopes.isSuccess && scopes.data.length > 0} />
        </nav>
        <div className="utility-navigation">
          <AppearanceControl onCustomize={() => { closeNavigation(); setAppearanceOpen(true) }} />
          <Menu>
            <MenuTrigger disableButtonEnhancement>
              <Button className="profile-quick-link" appearance="subtle" aria-label={`Account menu for ${accountName}`} title={accountName}>
                <span className="topbar-avatar">{initials}</span>
                <span>{accountName}</span>
              </Button>
            </MenuTrigger>
            <MenuPopover><MenuList>
              <MenuItem>{accountName}</MenuItem>
              <MenuItem onClick={() => { closeNavigation(); navigate('/notifications') }}>Notifications</MenuItem>
              <MenuItem onClick={() => { closeNavigation(); navigate('/notification-preferences') }}>Notification preferences</MenuItem>
              <MenuItem onClick={() => { closeNavigation(); setAppearanceOpen(true) }}>Custom colors</MenuItem>
              {runtimeConfig.authMode === 'entra' && <MenuItem icon={<SignOutRegular />} onClick={signOut}>Sign out</MenuItem>}
            </MenuList></MenuPopover>
          </Menu>
        </div>
      </aside>
      {mobileNavigationOpen && (
        <button className="navigation-scrim" aria-label="Close navigation" onClick={closeNavigation} />
      )}
      <header className="topbar" inert={mobileNavigationOpen}>
        <Button
          className="mobile-menu"
          appearance="subtle"
          icon={<NavigationRegular />}
          aria-label="Open navigation"
          onClick={() => setMobileNavigationOpen(true)}
        />
        <span className="topbar-brand">MOSAIC</span>
        <div className="signed-in-summary">
          <span>
            <strong>Your workspace</strong>
            <small>{profile.isLoading ? 'Checking access' : `${grants} · ${requestSummary}`}</small>
          </span>
        </div>
        <div className="topbar-actions">
          <NotificationBell enabled={profile.isSuccess} />
          {profile.isLoading && <Loading label="Loading profile" />}
          {profile.isSuccess && counts.data && counts.data.pendingCount > 0 &&
            <NavLink className="pending-link" to="/requests?status=pending"
              aria-label={`${pendingRequests}: ${formatCount(counts.data.pendingResourceCount, 'resource request')}, ${formatCount(counts.data.pendingCostCenterCount, 'cost-center request')}, ${formatCount(counts.data.pendingMembershipCount ?? 0, 'membership request')}`}>
              <Badge appearance="tint">{pendingRequests}</Badge>
            </NavLink>}
        </div>
      </header>
      <main id="main-content" className="content" inert={mobileNavigationOpen}>
        <div className="content-inner">
          <Outlet />
        </div>
      </main>
      <OrganizationAppearanceLoader load={api.getAppearance} />
      <AppearanceDialog open={appearanceOpen} onClose={() => setAppearanceOpen(false)} />
    </div>
  )
}

export default function App() {
  return (
    <MosaicThemeProvider>
      <AuthGate>
        <Routes>
          <Route element={<PortalShell />}>
            <Route index element={<Navigate to="/usage" replace />} />
            <Route path="/access" element={<MyAccessPage />} />
            <Route path="/usage" element={<UsagePage />} />
            <Route path="/catalog" element={<CatalogPage />} />
            <Route path="/requests" element={<MyRequestsPage />} />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/approvals/:kind/:requestId" element={<ApprovalsPage />} />
            <Route path="/managed-cost-centers" element={<ManagedCostCentersPage />} />
            <Route path="/managed-cost-centers/:centerId" element={<ManagedCostCentersPage />} />
            <Route path="/managed-cost-centers/:centerId/change" element={<ChangeRequestPage />} />
            <Route path="/requests/new-cost-center" element={<RequestCostCenterPage />} />
            <Route path="/cost-centers" element={<MyCostCentersPage />} />
            <Route path="/cost-centers/new" element={<RequestCostCenterPage />} />
            <Route path="/cost-centers/:id/join" element={<RequestCostCenterMembershipPage />} />
            <Route path="/notifications" element={<NotificationsPage />} />
            <Route path="/notification-preferences" element={<NotificationPreferencesPage />} />
            <Route path="*" element={<Navigate to="/usage" replace />} />
          </Route>
        </Routes>
      </AuthGate>
    </MosaicThemeProvider>
  )
}
