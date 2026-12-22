# ADR 0033: Per-person budgets by role

**Status:** Accepted

**Builds on:** [ADR 0023](0023-budgets-and-notifications.md), whose cost center budgets this sits
beneath, [ADR 0022](0022-cost-centers.md), and [ADR 0019](0019-usage-telemetry.md).

## Context

A cost center's budget is one amount that everyone in it shares. Administrators also want each
person to have an amount of their own, by the kind of user they are: $50 a month for a daily user,
$80 for a power user, $100 for an engineer. Token limits on a grant don't do that. They apply to one
resource on one gateway, and not in dollars.

The constraints are ADR 0023's. The gateway decides from a compiled policy and can't call MOSAIC, and
usage arrives 15 to 30 minutes late. There are also far more people than cost centers, and what a
gateway holds about them shouldn't identify them.

## Decision

**Roles belong to a cost center, General included.**
- There's no separate organization-wide list. General is the default cost center, so its roles are
  the ones that cover whoever isn't charged elsewhere.
- Roles are optional and separate from the cost center's own budget. That budget still covers
  everyone together, and either can be set without the other. Whichever is reached first applies.
- A role names Entra groups or people, or is the default for everyone else. A person holds the first
  role, in the administrator's order, that covers them. Someone no role covers has no budget of
  their own there. A person charged to two cost centers has a budget in each.
- A role has one to six amounts, each in US dollars or tokens, per UTC day, week (from Monday), or
  month. Reaching any one of them uses the budget up.
- One action applies to all of a cost center's roles: let calls continue with a warning, or block.
- The roles are one `roleBudgets` item in `desired-state`, saved with an audit event and an etag.

**A person's use is what Analytics shows for them.** `AnalyticsService.person_use` reads the daily
`grantCaller` summaries from the start of the month or week, whichever is earlier, and prices them as
the Cost tab does. A key's calls count for the person its grant names. Applications and agents are
left out, including an agent's calls on someone's behalf, which are charged to the agent's grant.

**The budget check judges people too.**
- It runs inside ADR 0023's check, under the same lease, and once more at each UTC midnight while any
  roles exist.
- `roleBudgetState`, in `usage-rollups`, keeps only who is blocked and for which period. A block
  counts only while that period is the current one, so it ends by itself.
- When MOSAIC can't read usage or someone's groups, or can price their use only in part, a block they
  already have stays and no new one starts.
- Group membership comes from Microsoft Graph and is remembered for 30 minutes. Saving the roles
  reads it again.

**The gateway holds four lists of blocked people.**
- `mosaic-blocked-people-1` to `-4` hold keys: the first 12 hex digits of a SHA-256 over the cost
  center's key and the person's object ID. The governed policy computes the same key, so the lists
  hold no object IDs. One named value holds 315 keys; the key's first digit picks the list.
- The policy checks them after the cost center's list and before any limit counts. A listed person
  gets `403` with `r=person-budget`. Lists MOSAIC didn't write refuse every governed call with `503`
  and `r=person-budget-list`, as ADR 0023's list does.
- Every governed plan creates the lists before a policy names them.

**People see only their own.** The portal shows a person their role, amounts, use, and reset dates.
Administrators see everyone's in the cost center.
[ADR 0036](0036-cost-center-contacts.md) later let a cost center's contacts see theirs too.

## Consequences

- Blocking trails usage, so a budget can be overshot. A daily amount is overshot by the largest share.
- Publications applied before this don't check the lists until they're applied again.
- About 1,260 people can be blocked at once across every cost center. Past that the newest blocks
  don't fit, and the cost center's page says how many.
- There's no email for a person's own budget. The portal shows it.

## Alternatives considered

- **A separate organization-wide set of roles.** General already is one, and two sources would need
  precedence rules.
- **API Management's own quotas per person.** They count calls and tokens, not dollars, and each
  gateway counts alone.
- **One long list.** A named value holds 4,096 characters, so it would stop at 315 people.
