import {
  Badge,
  Button,
  Card,
  Spinner,
  Text,
  Title2,
  Title3,
} from '@fluentui/react-components'
import {
  ArrowRightRegular,
  BotRegular,
  CloudDatabaseRegular,
  PeopleCommunityRegular,
  PersonAccountsRegular,
} from '@fluentui/react-icons'
import { useQuery } from '@tanstack/react-query'
import { type ReactNode, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { atLeast } from '../at-least'
import { budgetName, formatBudgetMonth } from '../budgets'
import { ErrorState } from '../components/AsyncState'
import { BudgetMeter } from '../components/BudgetEditor'
import { BarList, type BarListItem } from '../components/charts/BarList'
import { TrendChart } from '../components/charts/TrendChart'
import { EnvironmentBadge } from '../components/EnvironmentBadge'
import { PageHeader } from '../components/PageHeader'
import { formatCostCompact } from '../cost-format'
import { environmentFindingsQueryKey, useEnvironmentCatalog } from '../environments'
import { FRESHNESS_STATUS_LABELS, plural, type PrincipalTab, principalTabForKind } from '../labels'
import { poolApplyFailed, poolsNeedingAttention } from '../pools'
import { holdsApi } from '../publication-state'
import type { AnalyticsRankRow, AnalyticsSpend, BudgetOverview, ModelPoolSummary } from '../types'
import styles from './DashboardPage.module.css'

/** One supporting figure beside the headline number. */
function HeroFact({ label, value, detail }: { label: string; value: string; detail: string }) {
  return (
    <div className={styles.heroFact}>
      <dt>
        {label}
        <small>{detail}</small>
      </dt>
      <dd>{value}</dd>
    </div>
  )
}

function formatCompact(value: number | null | undefined) {
  if (value == null) return '—'
  return new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

function formatPercent(value: number | null | undefined) {
  if (value == null) return '—'
  return `${(value * 100).toFixed(1)}%`
}

function formatLatency(value: number | null | undefined) {
  if (value == null) return '—'
  return value >= 1000 ? `≈${(value / 1000).toFixed(1)} s` : `≈${Math.round(value)} ms`
}

function monthEnd(spend: AnalyticsSpend) {
  const [year, month] = spend.monthStart.split('-').map(Number)
  return new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' }).format(new Date(Date.UTC(year, month - 1, spend.daysInMonth)))
}

// This month's spend so far, with where the month is heading. The forecast is a projection, so it says so.
function spendDetail(spend: AnalyticsSpend | null | undefined) {
  if (!spend) return 'No price list'
  if (spend.forecast == null) return 'Forecast after a day of this month’s figures'
  return `Projected ${formatCostCompact(spend.forecast)} by ${monthEnd(spend)}`
}

function dayLabel(start: string) {
  return new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' }).format(new Date(start))
}

// The overview shows the leaders; Analytics has the full rankings.
const TOP = 5

// Models and callers rank by tokens, which drive spend. APIs rank by calls, because MCP servers carry no tokens.
function byTokens(row: AnalyticsRankRow): BarListItem {
  return { key: row.key, label: row.label, value: row.totalTokens, valueLabel: atLeast(`${formatCompact(row.totalTokens)} tokens`, row.bestEffort), detail: `${formatCompact(row.requests)} calls` }
}

function byCalls(row: AnalyticsRankRow): BarListItem {
  // MCP servers carry no tokens, so a token count only shows where there is one.
  const tokens = row.totalTokens ? `${formatCompact(row.totalTokens)} tokens` : null
  return { key: row.key, label: row.label, value: row.requests, valueLabel: atLeast(`${formatCompact(row.requests)} calls`, row.bestEffort), detail: [row.detail, tokens].filter(Boolean).join(' · ') }
}

function RankingPanel({ title, caption, items, loading }: { title: string; caption: string; items: BarListItem[]; loading: boolean }) {
  return (
    <div className="panel">
      <div className="panel-header">
        <div className={styles.panelHeading}>
          <Title3 as="h2">{title}</Title3>
          <Text size={200}>{caption}</Text>
        </div>
      </div>
      <div className={styles.panelBody}>
        {loading ? <Spinner size="tiny" label={`Loading ${title.toLowerCase()}`} /> : <BarList label={title} items={items} />}
      </div>
    </div>
  )
}

function statusColor(status: string): 'success' | 'warning' | 'danger' | 'subtle' {
  if (status === 'current') return 'success'
  if (status === 'failing') return 'danger'
  if (status === 'delayed') return 'warning'
  return 'subtle'
}

// The dashboard shows the budgets most at risk; each cost center's page has the rest.
const BUDGET_ROWS = 6

/** Each budget's month so far against its amount, worst first, with the organization's on top. */
function BudgetsPanel({
  overview,
  loading,
  error,
  onOpen,
}: {
  overview: BudgetOverview | undefined
  loading: boolean
  error: unknown
  onOpen: (costCenterId: string | null, budget?: boolean) => void
}) {
  const budgets = overview
    ? [...(overview.organization ? [overview.organization] : []), ...overview.costCenters.slice(0, BUDGET_ROWS)]
    : []
  const blocked = overview?.costCenters.filter((item) => item.status.blocked).length ?? 0
  const hidden = overview ? Math.max(0, overview.costCenters.length - BUDGET_ROWS) : 0
  return (
    <div className={`panel ${styles.budgetsPanel}`}>
      <div className="panel-header">
        <div className={styles.panelHeading}>
          <Title3 as="h2">Budgets</Title3>
          <Text size={200}>
            {overview
              ? `${formatBudgetMonth(overview.month)} so far, against each monthly budget${blocked ? ` · ${plural(blocked, 'cost center')} blocked` : ''}`
              : 'This month so far, against each monthly budget'}
          </Text>
        </div>
        <Button appearance="subtle" size="small" onClick={() => onOpen(null)}>
          Open cost centers
        </Button>
      </div>
      <div className={styles.panelBody}>
        {loading && <Spinner size="tiny" label="Loading budgets" />}
        {Boolean(error) && <ErrorState error={error} />}
        {overview && budgets.length === 0 && (
          <Text>
            No budgets yet. Set one on a cost center to email its owners at 80% and 100% of a monthly amount, and
            to block its calls at 100% if you choose.
          </Text>
        )}
        {budgets.length > 0 && (
          <ul className={styles.budgetRows} aria-label="Budgets">
            {budgets.map((budget) => (
              <li key={budget.id}>
                <button
                  type="button"
                  className={styles.budgetRow}
                  onClick={() => onOpen(budget.costCenter?.id ?? null, true)}
                >
                  <span className={styles.budgetName}>
                    <strong>{budgetName(budget)}</strong>
                    <small>{budget.costCenter ? budget.costCenter.code : 'Every call, warns only'}</small>
                  </span>
                  <BudgetMeter budget={budget} label={budgetName(budget)} />
                </button>
              </li>
            ))}
          </ul>
        )}
        {overview && (hidden > 0 || overview.unbudgeted > 0 || !overview.email.ready) && (
          <Text size={200} className={styles.budgetNote}>
            {[
              hidden > 0 ? `${plural(hidden, 'more budget')} on the Cost centers page.` : null,
              overview.unbudgeted > 0 ? `${plural(overview.unbudgeted, 'cost center')} without a budget.` : null,
              overview.email.ready ? null : 'Email is off, so budgets email no one. Set it up in Settings.',
            ]
              .filter(Boolean)
              .join(' ')}
          </Text>
        )}
      </div>
    </div>
  )
}

// The dashboard shows the pools most in need of attention, and a few members of each; each pool's page has the rest.
const POOL_ROWS = 4
const POOL_MEMBER_LINES = 3

function memberProblemsLabel(count: number) {
  return count === 1 ? '1 member has a problem' : `${count} members have problems`
}

/** One pool that needs attention, with the members the gateway can't use and why. */
function PoolRow({ summary, onOpen }: { summary: ModelPoolSummary; onOpen: (poolId: string) => void }) {
  const { pool } = summary
  const members = summary.memberProblems ?? []
  const shown = members.slice(0, POOL_MEMBER_LINES)
  const failed = poolApplyFailed(pool)
  return (
    <li className={styles.poolRow}>
      <div className={styles.poolRowHeader}>
        <button type="button" className={styles.poolOpen} onClick={() => onOpen(pool.id)}>
          <strong>{pool.displayName}</strong>
          <small>{summary.gatewayName ?? 'Its gateway is no longer registered'}</small>
        </button>
        <Badge appearance="tint" color="danger">
          {members.length > 0
            ? memberProblemsLabel(members.length)
            : failed
              ? 'Apply failed'
              : plural(summary.problemCount, 'problem')}
        </Badge>
      </div>
      {failed && (
        <small className={styles.poolLine}>
          {pool.status === 'rolledBack' ? 'The last apply failed and was rolled back.' : 'The last apply failed.'}
        </small>
      )}
      {!failed && members.length === 0 && (
        <small className={styles.poolLine}>Open the pool to see what to fix.</small>
      )}
      {shown.length > 0 && (
        <ul className={styles.poolMembers} aria-label={`${pool.displayName} members with problems`}>
          {shown.map((member) => (
            <li key={`${member.poolModelId}/${member.modelEndpointId}/${member.deploymentName}`}>
              <span>
                <strong>{member.deploymentName}</strong>
                {member.endpointName && ` on ${member.endpointName}`}
                {member.region && ` · ${member.region}`}
              </span>
              <small>
                {member.problems[0]}
                {member.problems.length > 1 && ` (+${member.problems.length - 1} more)`}
              </small>
            </li>
          ))}
        </ul>
      )}
      {members.length > shown.length && (
        <small className={styles.poolLine}>{`${plural(members.length - shown.length, 'more member')} on the pool’s page.`}</small>
      )}
    </li>
  )
}

/** Pools whose last apply failed, and published pools with a problem, worst first. */
function PoolsPanel({
  summaries,
  loading,
  error,
  onOpen,
}: {
  summaries: ModelPoolSummary[] | undefined
  loading: boolean
  error: unknown
  onOpen: (poolId: string | null) => void
}) {
  const attention = summaries ? poolsNeedingAttention(summaries) : []
  const shown = attention.slice(0, POOL_ROWS)
  const published = summaries?.filter((summary) => holdsApi(summary.pool)).length ?? 0
  return (
    <div className={`panel ${styles.poolsPanel}`}>
      <div className="panel-header">
        <div className={styles.panelHeading}>
          <Title3 as="h2">Pools</Title3>
          <Text size={200}>Published pools with a deployment the gateway can’t use, and applies that failed</Text>
        </div>
        <Button appearance="subtle" size="small" onClick={() => onOpen(null)}>
          Open pools
        </Button>
      </div>
      <div className={styles.panelBody}>
        {loading && <Spinner size="tiny" label="Loading pools" />}
        {Boolean(error) && <ErrorState error={error} />}
        {summaries && summaries.length === 0 && (
          <Text>
            No pools yet. A pool serves one vendor’s models from several endpoints behind one API, and portal users
            see only its models. Create one on the Pools page.
          </Text>
        )}
        {summaries && summaries.length > 0 && attention.length === 0 && (
          <Text>
            {published > 0
              ? `${plural(published, 'published pool')}, none with a problem.`
              : 'No pool is published yet, so none serves calls.'}
          </Text>
        )}
        {shown.length > 0 && (
          <ul className={styles.poolRows} aria-label="Pools that need attention">
            {shown.map((summary) => (
              <PoolRow key={summary.pool.id} summary={summary} onOpen={onOpen} />
            ))}
          </ul>
        )}
        {attention.length > shown.length && (
          <Text size={200} className={styles.budgetNote}>
            {`${plural(attention.length - shown.length, 'more pool')} to look at on the Pools page.`}
          </Text>
        )}
      </div>
    </div>
  )
}

function InventoryCard({
  icon,
  count,
  loadingLabel,
  singular,
  plural,
  onClick,
}: {
  icon: ReactNode
  /** Leave unset while the count is loading. */
  count?: number
  loadingLabel: string
  singular: string
  plural: string
  onClick: () => void
}) {
  return (
    <button className={styles.inventoryCard} onClick={onClick}>
      <span className={styles.inventoryIcon}>{icon}</span>
      <span>
        <strong>{count === undefined ? <Spinner size="tiny" label={loadingLabel} /> : count}</strong>
        <small>{count === 1 ? singular : plural}</small>
      </span>
    </button>
  )
}

export function DashboardPage() {
  const api = useMosaicApi()
  const navigate = useNavigate()
  const requestCounts = useQuery({ queryKey: ['request-counts'], queryFn: () => api.getRequestCounts() })
  const principals = useQuery({
    queryKey: ['principals'],
    queryFn: api.listPrincipals,
  })
  const groups = useQuery({ queryKey: ['groups'], queryFn: api.listGroups })
  const environmentCatalog = useEnvironmentCatalog()
  const environmentFindings = useQuery({
    queryKey: environmentFindingsQueryKey(),
    queryFn: () => api.listEnvironmentFindings(),
  })
  const analytics = useQuery({
    queryKey: ['analytics', 'dashboard', '7d'],
    queryFn: () => api.getAnalyticsOverview({ range: '7d' }),
  })
  const minimum = analytics.data?.bestEffort
  const analyticsStatus = useQuery({
    queryKey: ['analytics-status'],
    queryFn: api.getAnalyticsStatus,
  })
  const budgets = useQuery({ queryKey: ['budgets'], queryFn: api.getBudgets })
  // The same query as the Pools page, so opening it from here shows the list at once.
  const pools = useQuery({ queryKey: ['model-pools', 'summaries'], queryFn: () => api.listModelPoolSummaries() })
  const trend = useMemo(
    () =>
      (analytics.data?.trend ?? []).map((point) => ({
        label: dayLabel(point.start),
        primary: point.requests,
        secondary: point.totalTokens,
      })),
    [analytics.data],
  )
  const liveError = principals.error ?? groups.error
  const principalCounts = useMemo(() => {
    const counts: Record<PrincipalTab | 'securityGroups', number> = { users: 0, agents: 0, workloads: 0, securityGroups: 0 }
    for (const principal of principals.data ?? []) {
      counts[principal.kind === 'securityGroup' ? 'securityGroups' : principalTabForKind(principal.kind)] += 1
    }
    return counts
  }, [principals.data])

  return (
    <section className={styles.page}>
      <PageHeader
        title="Overview"
        description="Monitor MOSAIC desired state and real gateway usage from the last 7 days."
      />
      <div className={`panel ${styles.requestsStrip}`}>
        {requestCounts.data && <span className={styles.countChip} aria-hidden="true">{requestCounts.data.pendingCount}</span>}
        <div className={styles.requestsText}>
          <Title3 as="h2">Administrator requests</Title3>
          {requestCounts.isPending && <Text role="status">Loading request counts…</Text>}
          {requestCounts.data && <Text block>{requestCounts.data.pendingCount} pending requests · {requestCounts.data.pendingResourceCount} resource · {requestCounts.data.pendingCostCenterCount} cost-center creation · {requestCounts.data.pendingMembershipCount ?? 0} membership</Text>}
          <Text block size={200}>Approved membership requests with incomplete directory outcomes also need attention in the request queue.</Text>
          {requestCounts.isError && <><ErrorState title="Request counts unavailable" error={requestCounts.error} /><Button onClick={() => void requestCounts.refetch()}>Retry request counts</Button></>}
        </div>
        <Button appearance="primary" icon={<ArrowRightRegular />} iconPosition="after" onClick={() => navigate('/entitlements?tab=requests')}>Review administrator requests</Button>
      </div>

      <div className={styles.liveSection}>
        <div className={styles.sectionHeading}>
          <div>
            <Title2 as="h2" block>Service consumers</Title2>
            <Text block>People, agents, applications and groups registered to consume the service. Active callers appear in usage below.</Text>
          </div>
        </div>
        {liveError ? (
          <ErrorState error={liveError} />
        ) : (
          <div className={styles.liveGrid}>
            <InventoryCard
              icon={<PersonAccountsRegular />}
              count={principals.isLoading ? undefined : principalCounts.users}
              loadingLabel="Loading people"
              singular="person"
              plural="people"
              onClick={() => navigate('/identity?tab=users')}
            />
            <InventoryCard
              icon={<BotRegular />}
              count={principals.isLoading ? undefined : principalCounts.agents}
              loadingLabel="Loading agents"
              singular="agent"
              plural="agents"
              onClick={() => navigate('/identity?tab=agents')}
            />
            <InventoryCard
              icon={<CloudDatabaseRegular />}
              count={principals.isLoading ? undefined : principalCounts.workloads}
              loadingLabel="Loading applications"
              singular="application"
              plural="applications"
              onClick={() => navigate('/identity?tab=applications')}
            />
            <InventoryCard
              icon={<PeopleCommunityRegular />}
              count={principals.isLoading ? undefined : principalCounts.securityGroups}
              loadingLabel="Loading security groups"
              singular="Entra security group"
              plural="Entra security groups"
              onClick={() => navigate('/identity?tab=security-groups')}
            />
            <InventoryCard
              icon={<PeopleCommunityRegular />}
              count={groups.isLoading ? undefined : (groups.data?.length ?? 0)}
              loadingLabel="Loading groups"
              singular="MOSAIC group"
              plural="MOSAIC groups"
              onClick={() => navigate('/identity?tab=groups')}
            />
          </div>
        )}
      </div>

      {analytics.data?.dataSource === 'notConfigured' && (
        <Card className={styles.environmentsCard}>
          <div className={styles.environmentsHeader}>
            <div>
              <Title3 as="h2">Usage telemetry is not configured</Title3>
              <Text size={200}>Local and test runs do not read gateway telemetry. In Azure, MOSAIC reads gateways' Log Analytics data.</Text>
            </div>
            <Button appearance="primary" onClick={() => navigate('/analytics')}>Open analytics</Button>
          </div>
          {analytics.data.notes.map((note) => <Text key={note} size={200}>{note}</Text>)}
        </Card>
      )}

      <div className={styles.dashboardGrid}>
        <Card className={styles.heroCard}>
          <div className={styles.heroHeader}>
            <div className={styles.panelHeading}>
              <Title3 as="h2">Requests and tokens</Title3>
              <Text size={200}>Gateway calls in the last 7 days, rolled up from Log Analytics.</Text>
            </div>
            <Button size="small" icon={<ArrowRightRegular />} iconPosition="after" onClick={() => navigate('/analytics')}>
              Open analytics
            </Button>
          </div>
          <div className={styles.hero}>
            <div className={styles.heroFigures}>
              <div className={styles.heroLabel}>
                <Text>Requests</Text>
                <Text size={200}>Last 7 days</Text>
              </div>
              <div className={styles.heroValue}>{minimum && <span className={styles.heroMinimum}>At least </span>}{analytics.isLoading ? '—' : formatCompact(analytics.data?.kpis.requests)}</div>
              <dl className={styles.heroFacts}>
                <HeroFact label="Active callers" value={analytics.isLoading ? '—' : formatCompact(analytics.data?.kpis.activeCallers)} detail="Linked people, apps, and groups" />
                <HeroFact label="Tokens" value={analytics.isLoading ? '—' : atLeast(formatCompact(analytics.data?.kpis.totalTokens), minimum)} detail="Prompt and completion tokens" />
                <HeroFact label="Error rate" value={analytics.isLoading ? '—' : formatPercent(analytics.data?.kpis.errorRate)} detail={`${formatCompact(analytics.data?.kpis.errors)} error calls`} />
                <HeroFact label="P95 latency" value={analytics.isLoading ? '—' : formatLatency(analytics.data?.kpis.p95LatencyMs)} detail="Estimated from latency buckets" />
                <HeroFact label="This month" value={analytics.isLoading ? '—' : atLeast(formatCostCompact(analytics.data?.spend?.monthToDate, '—'), analytics.data?.spend?.bestEffort && analytics.data.spend.monthToDate != null)} detail={analytics.isLoading ? 'Loading' : spendDetail(analytics.data?.spend)} />
              </dl>
            </div>
            <div className={styles.heroChart}>
              {analytics.isLoading ? <Spinner label="Loading request volume" /> : analytics.isError ? <ErrorState error={analytics.error} /> : (
                <TrendChart title="Requests and tokens in the last 7 days" points={trend} primaryLabel="Requests" secondaryLabel="Tokens" />
              )}
            </div>
          </div>
        </Card>

        <div className="panel">
          <div className="panel-header">
            <div className={styles.panelHeading}>
              <Title3 as="h2">Telemetry health</Title3>
              <Text size={200}>How current each gateway&apos;s usage is.</Text>
            </div>
          </div>
          <div className={styles.healthList}>
            {analyticsStatus.isLoading && <Spinner size="tiny" label="Loading telemetry health" />}
            {analyticsStatus.isError && <ErrorState error={analyticsStatus.error} />}
            {analyticsStatus.data?.gateways.map((gateway) => (
              <div key={gateway.gatewayId}>
                <span className={styles.healthName}>
                  <span>{gateway.name}</span>
                  <small>
                    {gateway.status === 'notLinked'
                      ? 'Govern an API here to track its usage'
                      : plural(gateway.governedApis, 'governed API')}
                    {/* The badge already says a caught-up gateway is current, so only a real lag is spelled out. */}
                    {gateway.lagMinutes != null && gateway.lagMinutes > 0 && ` · ${gateway.lagMinutes} min behind`}
                  </small>
                </span>
                <Badge color={statusColor(gateway.status)}>{FRESHNESS_STATUS_LABELS[gateway.status]}</Badge>
              </div>
            ))}
            {analyticsStatus.isSuccess && analyticsStatus.data.gateways.length === 0 && <Text>No gateway health yet.</Text>}
          </div>
        </div>

        {analytics.isError ? <ErrorState error={analytics.error} /> : <>
          <RankingPanel title="Top models" caption="By tokens" items={(analytics.data?.topModels ?? []).slice(0, TOP).map(byTokens)} loading={analytics.isLoading} />
          <RankingPanel title="Top callers" caption="By tokens" items={(analytics.data?.topCallers ?? []).slice(0, TOP).map(byTokens)} loading={analytics.isLoading} />
          <RankingPanel title="Top APIs" caption="By calls, since MCP servers use no tokens" items={(analytics.data?.topApis ?? []).slice(0, TOP).map(byCalls)} loading={analytics.isLoading} />
        </>}

        <BudgetsPanel
          overview={budgets.data}
          loading={budgets.isLoading}
          error={budgets.error}
          onOpen={(costCenterId, budget) => navigate(costCenterId
            ? `/cost-centers/${encodeURIComponent(costCenterId)}${budget ? '?tab=budget' : ''}`
            : budget ? '/cost-centers?tab=organization' : '/cost-centers')}
        />

        <PoolsPanel
          summaries={pools.data}
          loading={pools.isLoading}
          error={pools.error}
          onOpen={(poolId) => navigate(poolId ? `/pools/${encodeURIComponent(poolId)}` : '/pools')}
        />

      </div>
      <Card className={styles.environmentsCard}>
        <div className={styles.environmentsHeader}>
          <div>
            <Title3 as="h2" block>Environments</Title3>
            <Text size={200} block>Registered resources by environment. Classification is managed in Settings.</Text>
          </div>
          <Button appearance="subtle" size="small" onClick={() => navigate('/settings?tab=environments')}>Classify</Button>
        </div>
        {environmentCatalog.isLoading && <Spinner size="tiny" label="Loading environments" />}
        {environmentCatalog.isError && <ErrorState error={environmentCatalog.error} />}
        {environmentCatalog.data && (
          <div className={styles.environmentRows} role="list" aria-label="Environment usage">
            {environmentCatalog.data.environments.map((environment) => (
              <div key={environment.key} className={styles.environmentRow} role="listitem">
                <EnvironmentBadge environment={environment.key} catalog={environmentCatalog.data} />
                <span>{plural(environment.usage.gateways, 'gateway')}</span>
                <span>{plural(environment.usage.modelEndpoints, 'model endpoint')}</span>
                <span>{plural(environment.usage.mcpEndpoints, 'MCP server')}</span>
              </div>
            ))}
            <div className={`${styles.environmentRow} ${styles.unclassifiedRow}`} role="listitem">
              <EnvironmentBadge environment={null} catalog={environmentCatalog.data} />
              <span>{plural(environmentCatalog.data.unclassified.gateways, 'gateway')}</span>
              <span>{plural(environmentCatalog.data.unclassified.modelEndpoints, 'model endpoint')}</span>
              <span>{plural(environmentCatalog.data.unclassified.mcpEndpoints, 'MCP server')}</span>
              <Button appearance="subtle" size="small" onClick={() => navigate('/settings?tab=environments')}>Review suggestions</Button>
            </div>
          </div>
        )}
        <div className={styles.findingsLine}>
          {environmentFindings.isLoading ? <Spinner size="tiny" label="Loading findings" /> :
            environmentFindings.isError ? <ErrorState error={environmentFindings.error} /> :
              <Button appearance="subtle" size="small" onClick={() => navigate('/settings?tab=findings')}>
                {plural(environmentFindings.data?.items.length ?? 0, 'environment finding')}
              </Button>}
        </div>
      </Card>
    </section>
  )
}
