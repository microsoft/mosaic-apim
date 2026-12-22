import { Badge, Card, MessageBar, MessageBarBody, ProgressBar, Text } from '@fluentui/react-components'
import type { ReactNode } from 'react'
import {
  dollars, levelLabels, limitAmount, limitsText, usedPeriods,
  type ContactBudget, type ContactBudgets, type ContactCaller, type ContactLimit, type ContactResource,
  type ContactSummary, type ContactTrendPoint, type ContactUsage,
} from '../contact-centers'
import { formatNumber } from '../entitlement-format'
import { atLeast } from '../usage-format'

const barColor = (share: number) => (share >= 1 ? 'error' : share >= 0.8 ? 'warning' : 'success')
const UNNAMED = 'Name unavailable'
/** Money that may be missing calls is a minimum. Usage with no price has none to be one of. */
const spent = (cost: number | null, bestEffort?: boolean) => atLeast(dollars(cost), bestEffort && cost !== null)

function Kpi({ title, value, detail, minimum }: { title: string; value: string; detail?: string; minimum?: boolean }) {
  return <Card className="usage-kpi-card">
    <Text size={200} weight="semibold">{title}</Text><strong>{minimum && <span className="usage-kpi-minimum">At least </span>}{value}</strong>
    {detail && <Text size={200}>{detail}</Text>}
  </Card>
}

export function CenterKpis({ summary }: { summary: ContactSummary }) {
  const { month, budget } = summary
  const forecast = budget?.forecast ?? summary.forecast
  const over = budget && forecast !== null && forecast > budget.amount ? forecast - budget.amount : null
  return <>
    <div className="usage-kpi-grid" role="group" aria-label="This month so far">
      <Kpi title="Spent this month" value={dollars(month.cost)} minimum={month.bestEffort && month.cost !== null} detail={budget ? `of ${dollars(budget.amount)} shared budget` : 'No shared budget'} />
      <Kpi title="Forecast for the month" value={forecast === null ? 'Not enough data' : dollars(forecast)}
        detail={over !== null ? `${dollars(over)} over the budget` : 'Projected from the month so far'} />
      <Kpi title="Calls this month" value={formatNumber(month.requests)} minimum={month.bestEffort} />
      <Kpi title="Tokens this month" value={formatNumber(month.totalTokens)} minimum={month.bestEffort} />
    </div>
    {summary.dataSource === 'notConfigured' && <MessageBar intent="info"><MessageBarBody>
      MOSAIC isn’t measuring gateway usage yet, so these figures are empty rather than zero.
    </MessageBarBody></MessageBar>}
  </>
}

export function SharedBudgetCard({ budget, name }: { budget: ContactBudget | null; name: string }) {
  if (!budget) return <article className="personal-budget">
    <header><strong>Shared budget</strong></header>
    <Text>No shared budget is set for {name}. Request a change to ask for one.</Text>
  </article>
  const used = budget.used ?? 0
  const level = levelLabels[budget.level]
  return <article className="personal-budget" aria-label="Shared budget">
    <header><span><strong>Shared budget</strong><Text size={200} className="budget-banner-note"> everyone in {name}</Text></span>
      <Badge appearance="tint" color={level.color}>{level.label}</Badge></header>
    <div className="personal-budget-limit">
      <Text>{budget.monthToDate === null ? 'Not priced yet, out' : spent(budget.monthToDate, budget.bestEffort)} of {dollars(budget.amount)} this month</Text>
      <ProgressBar aria-label={atLeast(`${Math.floor(used * 100)}% of the shared budget used`, budget.bestEffort)} value={Math.min(used, 1)} max={1}
        thickness="large" color={barColor(used)} />
      <Text size={200} className="budget-banner-note">
        {budget.forecast !== null && <>Forecast {dollars(budget.forecast)} by the end of the month · </>}Resets on the 1st (UTC)
      </Text>
    </div>
    <Text size={200}>{budget.action === 'continue'
      ? 'This budget only warns. Calls continue past 100%.'
      : budget.blocked
        ? 'Calls charged to this cost center are refused until the budget is raised or the month ends.'
        : 'At 100%, calls charged to this cost center are refused until the budget is raised or the month ends.'}</Text>
    {budget.unpricedTokens > 0 && <Text size={200}>{formatNumber(budget.unpricedTokens)} tokens have no price, so more may have been spent than this shows.</Text>}
  </article>
}

function SpendTrend({ points, name }: { points: ContactTrendPoint[]; name: string }) {
  const priced = points.some((point) => point.cost !== null)
  const value = (point: ContactTrendPoint) => (priced ? point.cost : point.requests) ?? 0
  const text = (point: ContactTrendPoint) => priced ? dollars(point.cost) : `${formatNumber(point.requests ?? 0)} calls`
  const top = Math.max(...points.map(value), 0)
  const day = (point: ContactTrendPoint) => new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' }).format(new Date(point.start))
  if (!points.length || top === 0) return <Text>No {priced ? 'spend' : 'calls'} in this period.</Text>
  return <>
    <div className="center-trend" role="img"
      aria-label={`${priced ? 'Spend' : 'Calls'} by day for ${name}, from ${day(points[0])} to ${day(points.at(-1)!)}. Highest: ${text(points.reduce((best, point) => value(point) > value(best) ? point : best))}.`}>
      {points.map((point) => <span key={point.start} title={`${day(point)}: ${text(point)}`}
        style={{ height: `${Math.max((value(point) / top) * 100, 1)}%` }} />)}
    </div>
    <div className="chart-axis" aria-hidden="true">
      <span className="axis-start">{day(points[0])}</span>
      <span className="axis-end" style={{ left: '100%' }}>{day(points.at(-1)!)}</span>
    </div>
  </>
}

function Section({ title, description, children }: { title: string; description: ReactNode; children: ReactNode }) {
  return <section className="usage-section" aria-label={title}>
    <div className="section-header"><div><h2>{title}</h2><p>{description}</p></div></div>
    {children}
  </section>
}

function SpendTable({ first, rows }: {
  first: string
  rows: { key: string; name: string; note: string; row: ContactCaller | ContactResource }[]
}) {
  if (!rows.length) return <Text>Nothing was used in this period.</Text>
  return <div className="table-scroll"><table className="center-table">
    <thead><tr><th scope="col">{first}</th><th scope="col">Calls</th><th scope="col">Tokens</th><th scope="col">Cost</th><th scope="col">Share of spend</th></tr></thead>
    <tbody>{rows.map(({ key, name, note, row }) => {
      const share = Math.round((row.costShare ?? 0) * 100)
      return <tr key={key}>
        <th scope="row">{name}<small>{note}</small>{row.bestEffort && <small>At least: a self-hosted gateway can lose calls</small>}</th>
        <td>{formatNumber(row.requests)}</td><td>{formatNumber(row.totalTokens)}</td>
        <td>{row.cost === null ? <span className="no-price">No price</span> : dollars(row.cost)}</td>
        <td>{row.costShare === null ? '—' : <div className="bar-cell"><div className="bar-track"><span style={{ width: `${share}%` }} /></div><span>{share}%</span></div>}</td>
      </tr>
    })}</tbody>
  </table></div>
}

const callerKinds = { person: 'Person', application: 'Application', agent: 'Agent' } as const
const resourceKinds = { model: 'Model', mcp: 'MCP server', pool: 'Model pool' } as const

export function SpendByDay({ usage }: { usage: ContactUsage }) {
  const { totals, previous } = usage
  return <Section title="Spend by day" description={<>Last {parseInt(usage.range)} days. {spent(totals.cost, totals.bestEffort)} in all
    {previous?.cost != null && <>, {spent(previous.cost, previous.bestEffort)} in the {parseInt(usage.range)} days before</>}.</>}>
    <SpendTrend points={usage.trend} name={usage.scope.center.name} />
  </Section>
}

export function CenterUsageViews({ usage }: { usage: ContactUsage }) {
  return <>
    <SpendByDay usage={usage} />
    {usage.truncated && <MessageBar intent="info"><MessageBarBody>
      Only the busiest callers are listed below. The totals above count everyone.
    </MessageBarBody></MessageBar>}
    <Section title="Who is spending" description="People, applications and agents charged to this cost center.">
      <SpendTable first="Caller" rows={usage.callers.map((row, index) => ({
        key: `${index}`, name: row.name ?? UNNAMED, note: callerKinds[row.kind], row,
      }))} />
      {usage.unidentifiedRequests > 0 && <p className="connection-note">
        {formatNumber(usage.unidentifiedRequests)} calls couldn’t be tied to one caller.</p>}
    </Section>
    <Section title="What it is spent on" description="Models and MCP servers used under this cost center.">
      <SpendTable first="Resource" rows={usage.resources.map((row, index) => ({
        key: `${index}`, name: row.name, note: `${row.kind ? resourceKinds[row.kind] : 'Resource'} · ${row.gatewayName}`, row,
      }))} />
    </Section>
    {usage.notes.length > 0 && <details className="center-notes"><summary>What these figures leave out</summary>
      <ul>{usage.notes.map((note) => <li key={note}>{note}</li>)}</ul></details>}
  </>
}

export function CenterBudgetViews({ budgets }: { budgets: ContactBudgets }) {
  const { roleBudgets, limits, scope } = budgets
  return <>
    <SharedBudgetCard budget={budgets.budget} name={scope.center.name} />
    <Section title="Budgets by role" description={roleBudgets.roles.length === 0
      ? 'No roles are set, so nobody has a budget of their own here.'
      : `Each person has their role’s amounts to themselves. ${roleBudgets.action === 'block' ? 'Reaching one blocks only that person.' : 'Reaching one shows them a warning; calls continue.'}`}>
      {roleBudgets.roles.length > 0 && <>
        <div className="table-scroll"><table className="center-table">
          <thead><tr><th scope="col">Role</th><th scope="col">Each person gets</th><th scope="col">Who has it</th></tr></thead>
          <tbody>{roleBudgets.roles.map((role) => <tr key={role.id}>
            <th scope="row">{role.name}</th><td>{limitsText(role.limits)}</td>
            <td>{role.default ? 'Everyone else in the cost center' : 'People or groups an administrator chose'}</td>
          </tr>)}</tbody>
        </table></div>
        <h3>Where each person stands</h3>
        {roleBudgets.people.length === 0 ? <Text>Nobody with a role has used this cost center this month.</Text>
          : <div className="table-scroll"><table className="center-table">
            <thead><tr><th scope="col">Person</th><th scope="col">Role</th><th scope="col">Used</th><th scope="col">Status</th></tr></thead>
            <tbody>{roleBudgets.people.map((person, index) => <tr key={index}>
              <th scope="row">{person.name ?? UNNAMED}</th><td>{person.roleName}</td>
              <td><div className="quota-stack">{person.limits.map((limit) => <div key={`${limit.unit}:${limit.period}`} className="bar-cell">
                <span>{limit.used === null ? 'Not priced' : `${atLeast(limit.unit === 'usd' ? dollars(limit.used) : formatNumber(limit.used), limit.lowerBound || limit.bestEffort)}`} of {limitAmount(limit)} {usedPeriods[limit.period]}</span>
                <ProgressBar aria-label={`${person.name ?? UNNAMED}, ${usedPeriods[limit.period]}`} value={Math.min(limit.share ?? 0, 1)} max={1} color={barColor(limit.share ?? 0)} />
              </div>)}</div></td>
              <td><Badge appearance="tint" color={levelLabels[person.level].color}>{levelLabels[person.level].label}</Badge></td>
            </tr>)}</tbody>
          </table></div>}
        {roleBudgets.peopleTotal > roleBudgets.people.length && <p className="connection-note">Showing the {roleBudgets.people.length} nearest their budgets, of {formatNumber(roleBudgets.peopleTotal)}.</p>}
        {roleBudgets.uncovered > 0 && <p className="connection-note">{formatNumber(roleBudgets.uncovered)} more used this cost center without a role, so they have no budget of their own.</p>}
      </>}
      {roleBudgets.notes.map((note) => <p key={note} className="connection-note">{note}</p>)}
    </Section>
    <Section title="Limits and pooled quotas" description={limits.length ? 'Set by an administrator, for each model or MCP server.' : 'No limits are set for this cost center’s models or MCP servers.'}>
      {limits.length > 0 && <div className="table-scroll"><table className="center-table">
        <thead><tr><th scope="col">Resource</th><th scope="col">Each person</th><th scope="col">Shared each month</th></tr></thead>
        <tbody>{limits.map((limit, index) => <tr key={index}>
          <th scope="row">{limit.name ?? UNNAMED}</th><td>{personLimit(limit)}</td><td><PooledQuota limit={limit} /></td>
        </tr>)}</tbody>
      </table></div>}
    </Section>
  </>
}

function personLimit({ person }: ContactLimit) {
  if (!person) return 'No limit of their own'
  return [
    person.tokensPerMinute && `${formatNumber(person.tokensPerMinute)} tokens a minute`,
    person.tokenQuota && `${formatNumber(person.tokenQuota)} tokens, ${person.tokenQuotaPeriod?.toLowerCase()}`,
    person.callsPerMinute && `${formatNumber(person.callsPerMinute)} calls a minute`,
    person.callQuota && `${formatNumber(person.callQuota)} calls, ${person.callQuotaPeriod?.toLowerCase()}`,
  ].filter(Boolean).join(' · ')
}

function PooledQuota({ limit }: { limit: ContactLimit }) {
  const { pool } = limit
  if (!pool) return <>No pooled quota</>
  const parts = [
    pool.monthlyTokens && { allowed: pool.monthlyTokens, used: limit.usedTokens, unit: 'tokens' },
    pool.monthlyCalls && { allowed: pool.monthlyCalls, used: limit.usedCalls, unit: 'calls' },
  ].filter((part) => !!part)
  return <div className="bar-cell">
    {parts.map((part) => <span key={part.unit}>{part.used === null ? '' : `${atLeast(formatNumber(part.used), limit.bestEffort)} of `}{formatNumber(part.allowed)} {part.unit}</span>)}
    {limit.used !== null && <ProgressBar aria-label={`${limit.name ?? UNNAMED} pooled quota used`} value={Math.min(limit.used, 1)} max={1} color={barColor(limit.used)} />}
  </div>
}

