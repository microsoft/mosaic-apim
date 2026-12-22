import { Badge, Button, Field, MessageBar, MessageBarBody, Select, Text } from '@fluentui/react-components'
import { CheckmarkCircleRegular, DataUsageRegular, EditRegular, HomeRegular, MoneyRegular } from '@fluentui/react-icons'
import { useQuery } from '@tanstack/react-query'
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, usePortalApi } from '../api'
import { approvalsKey } from '../approvals'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { ContactChangeRequests } from '../components/ContactChangeRequests'
import { CenterBudgetViews, CenterKpis, CenterUsageViews, SharedBudgetCard, SpendByDay } from '../components/ContactCenterViews'
import { PageHeader } from '../components/PageHeader'
import { SectionLayout, usePageSection } from '../components/SectionLayout'
import { centerPath, contactCenterKey, contactLine, describeChange, type ContactSummary, type ContactUsageRange } from '../contact-centers'
import { useNotificationKeys } from '../notification-queries'
import { useManagedCenter } from '../use-managed-center'
import { ReviewQueue } from './ApprovalsPage'
import './managed-cost-centers.css'

const sections = [
  { value: 'overview', label: 'Overview', icon: <HomeRegular />, description: 'This month at a glance, and what is waiting.' },
  { value: 'usage', label: 'Usage', icon: <DataUsageRegular />, description: 'Who and what is spending under this cost center. Other cost centers are never shown here.' },
  { value: 'budgets', label: 'Budgets', icon: <MoneyRegular />, description: 'The shared budget, each person’s budget by role, and limits. An administrator sets them.' },
  { value: 'approvals', label: 'Approvals', icon: <CheckmarkCircleRegular />, description: 'Membership and resource-access requests for this cost center that you can decide.' },
  { value: 'changes', label: 'Change requests', icon: <EditRegular />, description: 'Changes you or another contact asked an administrator to make.' },
] as const

export function CenterUnavailable({ assigned }: { assigned: boolean }) {
  return <>
    <PageHeader title={assigned ? 'Cost center unavailable' : 'No cost centers to manage'}
      description={assigned ? 'You are not a contact for this cost center, or it no longer exists.'
        : 'An administrator must make you a cost center’s technical or billing contact first.'} />
    <Link to={assigned ? '/managed-cost-centers' : '/cost-centers'}>{assigned ? 'Open a cost center you manage' : 'My cost centers'}</Link>
  </>
}

export function ManagedCostCentersPage() {
  const { search } = useLocation()
  const { account, centerId, scopes, scope } = useManagedCenter()
  if (scopes.isPending) return <Loading label="Checking your cost centers" />
  if (scopes.isError) return <><ErrorState error={scopes.error} /><Button onClick={() => void scopes.refetch()}>Retry cost centers</Button></>
  if (!centerId && scopes.data.length) return <Navigate to={`${centerPath(scopes.data[0].center.id)}${search}`} replace />
  if (!scope) return <CenterUnavailable assigned={scopes.data.length > 0} />
  return <Workspace key={scope.center.id} account={account} centerId={scope.center.id}
    centers={scopes.data.map((item) => item.center)} roles={contactLine(scope.roles)} name={scope.center.name} code={scope.center.code} />
}

function Workspace({ account, centerId, centers, name, code, roles }: {
  account: string | undefined; centerId: string; centers: { id: string; name: string }[]; name: string; code: string; roles: string
}) {
  const api = usePortalApi()
  const navigate = useNavigate()
  const [section, select] = usePageSection(sections)
  const summary = useQuery({
    queryKey: [...contactCenterKey(account, centerId), 'summary'],
    queryFn: () => api.getContactSummary(centerId), retry: false,
  })
  if (summary.error instanceof ApiError && summary.error.status === 404) return <CenterUnavailable assigned />
  return <>
    <PageHeader title={name} description={`${code} · ${roles} · Only this cost center is shown`} actions={<div className="center-actions">
      {centers.length > 1 && <Field label="Cost center">
        <Select value={centerId} onChange={(_, data) => navigate(`${centerPath(data.value)}?tab=${section}`)}>
          {centers.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </Select>
      </Field>}
      <Link className="workspace-primary-link" to={`${centerPath(centerId)}/change`}>Request a change</Link>
    </div>} />
    {summary.isPending && <Loading label="Loading this month" />}
    {summary.isError && <div className="request-load-error"><ErrorState error={summary.error} /><Button onClick={() => void summary.refetch()}>Retry this month</Button></div>}
    {summary.isSuccess && <CenterKpis summary={summary.data} />}
    <SectionLayout label="Cost center" sections={sections} active={section} onSelect={(value) => select(value)}>
      {section === 'overview' && <Overview account={account} centerId={centerId} summary={summary.data} onOpen={select} />}
      {section === 'usage' && <Usage account={account} centerId={centerId} />}
      {section === 'budgets' && <Budgets account={account} centerId={centerId} />}
      {section === 'approvals' && <ReviewQueue centerId={centerId} account={account} />}
      {section === 'changes' && <ContactChangeRequests centerId={centerId} account={account} />}
    </SectionLayout>
  </>
}

function Overview({ account, centerId, summary, onOpen }: {
  account: string | undefined; centerId: string; summary: ContactSummary | undefined; onOpen: (section: string) => void
}) {
  const api = usePortalApi()
  const waiting = useQuery({
    queryKey: [...approvalsKey, account, 'waiting', centerId],
    queryFn: () => api.listApprovals(centerId, 'pending'), retry: false,
  })
  const changes = useQuery({
    queryKey: [...contactCenterKey(account, centerId), 'changes'],
    queryFn: () => api.listContactChangeRequests(centerId), retry: false,
  })
  const usage = useCenterUsage(account, centerId, '30d')
  const count = waiting.data?.items.length ?? 0
  const toReview = `${count}${waiting.data?.nextCursor ? '+' : ''}`
  const pending = changes.data?.filter((request) => request.state === 'pending') ?? []
  return <>
    <div className="center-cards">
      {summary && <SharedBudgetCard budget={summary.budget} name={summary.scope.center.name} />}
      <article className="personal-budget" aria-label="Waiting for you">
        <header><strong>Waiting for you</strong>{count > 0 && <Badge appearance="tint" color="informative">{toReview} to review</Badge>}</header>
        <Text>{waiting.isError ? 'The approval queue is unavailable right now.' : waiting.isPending ? 'Checking requests…'
          : count ? `${toReview} membership or resource-access ${count === 1 ? 'request needs' : 'requests need'} a decision.` : 'No request needs your decision.'}</Text>
        <div><Button onClick={() => onOpen('approvals')}>Open approvals</Button></div>
      </article>
      <article className="personal-budget" aria-label="Change requests">
        <header><strong>Change requests</strong>{pending.length > 0 && <Badge appearance="tint" color="informative">{pending.length} waiting</Badge>}</header>
        <Text>{changes.isError ? 'Change requests are unavailable right now.' : changes.isPending ? 'Checking requests…'
          : pending.length ? `${describeChange(pending[0]).title}. An administrator reviews it.` : 'Nothing is waiting for an administrator.'}</Text>
        <div><Button onClick={() => onOpen('changes')}>Open change requests</Button></div>
      </article>
    </div>
    <NoticeHint />
    {usage.isPending && <Loading label="Loading spend by day" />}
    {usage.isSuccess && <SpendByDay usage={usage.data} />}
  </>
}

/** Email and Teams start off for everyone. Say so once, where a contact would wonder. */
function NoticeHint() {
  const api = usePortalApi()
  const keys = useNotificationKeys()
  const preferences = useQuery({ queryKey: keys.preferences, queryFn: api.getNotificationPreferences, retry: false, staleTime: 60_000 })
  const requests = preferences.data?.categories.find((item) => item.category === 'requestLifecycle')
  if (!requests || requests.email.mode !== 'off' || requests.teams.mode !== 'off') return null
  return <MessageBar intent="info"><MessageBarBody>
    New requests appear in your MOSAIC notifications. To also get them by email or Teams, turn on access requests in{' '}
    <Link to="/notification-preferences">Notification preferences</Link>.
  </MessageBarBody></MessageBar>
}

const ranges: { value: ContactUsageRange; label: string }[] = [
  { value: '7d', label: 'Last 7 days' }, { value: '30d', label: 'Last 30 days' }, { value: '90d', label: 'Last 90 days' },
]

function useCenterUsage(account: string | undefined, centerId: string, range: ContactUsageRange) {
  const api = usePortalApi()
  return useQuery({
    queryKey: [...contactCenterKey(account, centerId), 'usage', range],
    queryFn: () => api.getContactUsage(centerId, range), retry: false, staleTime: 60_000,
  })
}

function Usage({ account, centerId }: { account: string | undefined; centerId: string }) {
  const [params, setParams] = useSearchParams()
  const range = ranges.find((item) => item.value === params.get('range'))?.value ?? '30d'
  const usage = useCenterUsage(account, centerId, range)
  return <>
    <div className="filter-row"><label><span>Period</span>
      <select value={range} onChange={(event) => {
        const next = new URLSearchParams(params)
        next.set('range', event.currentTarget.value)
        setParams(next)
      }}>{ranges.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select>
    </label></div>
    {usage.isPending && <Loading label="Loading usage" />}
    {usage.isError && <div className="request-load-error"><ErrorState error={usage.error} /><Button onClick={() => void usage.refetch()}>Retry usage</Button></div>}
    {usage.isSuccess && (usage.data.totals.requests === 0
      ? <EmptyState title="No calls in this period">Nobody has charged a call to this cost center in this period.</EmptyState>
      : <CenterUsageViews usage={usage.data} />)}
  </>
}

function Budgets({ account, centerId }: { account: string | undefined; centerId: string }) {
  const api = usePortalApi()
  const budgets = useQuery({
    queryKey: [...contactCenterKey(account, centerId), 'budgets'],
    queryFn: () => api.getContactBudgets(centerId), retry: false, staleTime: 60_000,
  })
  if (budgets.isPending) return <Loading label="Loading budgets" />
  if (budgets.isError) return <div className="request-load-error"><ErrorState error={budgets.error} /><Button onClick={() => void budgets.refetch()}>Retry budgets</Button></div>
  return <CenterBudgetViews budgets={budgets.data} />
}
