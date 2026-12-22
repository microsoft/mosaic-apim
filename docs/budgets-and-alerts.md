# Budgets and alerts

A budget sets a cost center's monthly AI spending target. MOSAIC emails its owners and anyone else
at 80% and 100% of it, and, if the cost center chooses, updates the gateway to refuse calls after
priced usage reaches it. This is delayed feedback, not a hard financial cap: blocking normally
trails usage by 15-30 minutes and can overshoot. An organization budget covers everything and only warns.

Beneath its shared budget, a cost center can also give each person a budget of their own
[by role](#budgets-by-role). [ADR 0023](adr/0023-budgets-and-notifications.md) and
[ADR 0033](adr/0033-role-budgets.md) record the design.

Personal request/status messages, configurable notification channels, and daily/weekly/monthly
usage summaries are described in [Approvals and notifications](approvals-and-notifications.md).
Those summary periods do not add new budget enforcement periods: a cost center's shared budget is
a monthly UTC budget. Its spend is never described as one person's private allowance; that's what a
role's budget is.

- [What a budget holds](#what-a-budget-holds)
- [Set up email](#set-up-email)
- [Set a budget](#set-a-budget)
- [What counts against a budget](#what-counts-against-a-budget)
- [Budgets by role](#budgets-by-role)
- [When MOSAIC checks budgets](#when-mosaic-checks-budgets)
- [Emails](#emails)
- [Blocking](#blocking)
- [What people see](#what-people-see)
- [Settings](#settings)
- [API](#api)
- [Limits of the design](#limits-of-the-design)

## What a budget holds

| Field | What it is |
| --- | --- |
| Amount | US dollars a month, using MOSAIC's applicable approved/manual/public rates, across every gateway. At least $0.01. |
| Warn at | One to five whole percentages from 1 to 1,000. 80 and 100 by default. |
| Email the owners | Whether the cost center's owners get its emails. On by default. |
| Also email | Up to 20 more email addresses. They needn't belong to anyone who uses MOSAIC. |
| At 100% | **Let calls continue, and email**, or **Block calls at the gateway** until the budget is raised or the month ends. |

The month is the UTC calendar month. The organization's budget has an amount, thresholds, and
addresses, and always lets calls continue.

## Set up email

MOSAIC sends email through Microsoft Graph as the API's system-assigned managed identity, with
Exchange Application RBAC scoped to one existing Microsoft 365 mailbox. It keeps no email key.
See [notification setup](notification-setup.md#microsoft-graph-email) for the administrator-run
Exchange commands, exact identity distinctions, diagnostic meanings, and cloud requirements.

1. Provision or select an approved Exchange Online sender mailbox. An Exchange administrator
   grants the API identity **Application Mail.Send** scoped only to that mailbox, not an
   organization-wide Entra Mail.Send grant.
2. In **Settings > Notifications > Email**, save the sender mailbox's Entra user object ID.
   Existing ACS records explicitly require migration; old endpoints are never reused.
3. Run **Check email access**, review the mailbox authorization simulation guidance, then
   explicitly send a synthetic test. Token acquisition is not proof of send access; an empty
   Graph 202 response proves acceptance, not recipient delivery.
4. Turn on **Send budget email** and save. General notification email separately uses the
   Channels switch, routing, and recipient preferences.

With email off, budgets still reach their thresholds, show on the Dashboard, and block, but the
emails are recorded as not sent.

## Set a budget

- **A cost center's:** open it under **Cost centers** and fill in **Budget**. The card shows the
  month's spend against the amount, the month-end forecast, the thresholds reached, the emails
  sent, and, for a budget that blocks, whether each gateway is refusing its calls.
- **The organization's:** under **Cost centers > Organization budget**.

Saving judges the budget at once, so a budget set below what's already spent queues its email
and, if it blocks, blocks within seconds; a raised budget lifts its block in the same request.
**Remove budget** lifts any block too. Budgets are audited as `budget.created`, `budget.updated`,
and `budget.deleted`.

### When a contact asks for a change

A cost center's contact can ask for a different shared amount, a different action at 100%, or new
amounts for one role. The request waits in **Entitlements > Requests** and changes nothing until an
administrator approves it. Approval saves the new value as that administrator, with the request's ID in
the audit event, and keeps the warning levels, the addresses, and everyone's role. A raised amount
lifts a block as any other save does. See
[Look after a cost center as its contact](walkthroughs/contact-reviews-a-cost-center.md).

## What counts against a budget

- A cost center's spend is exactly what **Analytics > Cost** shows for it: the calls of its
  grants, priced by deployment and day from the shared price book. Provisioned throughput is shared among its
  callers by their share of its tokens. See [Pricing](pricing.md). A grant on a
  [model pool](model-pools.md)'s model counts the same way, each call priced at the
  deployment that served it, whichever region that was.
- Reserved capacity nobody called, and calls MOSAIC couldn't link to a grant, belong to no cost
  center. They count only toward the organization's budget, which counts every priced call.
- Tokens MOSAIC can't price don't count, and the budget says how many there were. A budget can't be
  judged until usage is priced: without prices, no threshold is reached and no block lifts, except
  when the month ends or an administrator changes the budget.
- The forecast is this month's spend so far, times the days in the month, over the days elapsed,
  labelled projected. It shows once a day of figures exists.

## Budgets by role

A cost center, General included, can define roles, such as Daily user at $50 a month, Power user at
$80, and Engineer at $100. Each person who holds a role gets those amounts to themselves. Roles are
optional, and the cost center's shared budget still covers everyone together: whichever is reached
first applies.

Open the cost center under **Cost centers**, then **Budget**, and use **Budgets by role**. For a
worked example with $50, $80 and $100 roles, see the
[role budgets walkthrough](walkthroughs/role-budgets.md).

| Field | What it is |
| --- | --- |
| Who has it | Entra groups or people. The default role is everyone else in the cost center. |
| Each person's budget | One to six amounts, in US dollars or tokens, per day, week, or month. Reaching any one uses the budget up. |
| When a person reaches their budget | **Let their calls continue, and show a warning**, or **Block only that person** under this cost center until the budget resets. |

- A person has the first role, from the top, that names them or a group they belong to. Someone no
  role covers has no budget of their own, and the page says how many there are.
- Days, weeks, and months are UTC, and weeks start on Monday.
- Someone charged to two cost centers has a separate budget in each.
- A person's use is what Analytics shows for them under the cost center, priced as the Cost tab
  prices it. A key's calls count for the person its grant names. Applications and agents have no role
  budget, and an agent's calls on someone's behalf count for the agent's grant. An
  agent's own user account counts as a person, as it does in Analytics.
- MOSAIC reads group membership from Microsoft Graph and remembers it for 30 minutes, so a change of
  group takes up to that long to count. Saving the roles reads it again.
- Tokens MOSAIC can't price don't count toward a dollar budget. The page and the portal then show the
  spend as *at least* that much, marked **Not fully priced** rather than on track.
- MOSAIC looks up callers it has no record of in Microsoft Graph, up to 5,000 at each check, busiest
  first, and remembers them for a day. In a very large estate the first checks may not reach everyone,
  and the page counts those it couldn't identify.
- When MOSAIC can't read someone's groups or price their use, a block they already have stays, and no
  new one starts.
- MOSAIC sends no email about a person's own budget. The portal shows it to them.

The page lists the people who have used the cost center, nearest their budgets first. Changes are
audited as `roleBudgets.created`, `roleBudgets.updated`, and `roleBudgets.deleted`, and blocks as
`budget.personBlocked` and `budget.personUnblocked`. Removing the roles, or deleting the cost center,
records an unblock, with the reason, for each person who was blocked.

## When MOSAIC checks budgets

A background job in the API judges every budget:
- every 15 minutes, and after each rollup of the gateways' logs;
- every 5 minutes for a budget that has spent 90% or more and still has a threshold or a block to
  come;
- at the start of each UTC month, which starts every budget afresh, and of each UTC day while any
  cost center has roles;
- when an administrator saves a budget, or calls `POST /budgets/check`, at most once a minute.

It runs only where usage comes from the gateways' logs (`MOSAIC_USAGE_SOURCE` `rollups`) and
`MOSAIC_BUDGETS_ENABLED` is on, one check at a time across the API's instances. A threshold the
budget stops warning at and starts again isn't emailed twice in a month, and an amount changed
while MOSAIC can't price the month waits for the next check that can.

## Emails

| Email | When |
| --- | --- |
| *Research (RES) has reached 80% of its March 2026 budget* | The spend reaches a threshold, once a month |
| *Calls charged to Research (RES) are now blocked* | A budget that blocks is used up |
| *Calls charged to Research (RES) are allowed again* | The block lifts, and why |

Each email gives the month's spend and the amount, and a threshold's email the forecast and what
happens at 100%. A block or unblock email also says how many of the gateways MOSAIC manages already
refuse, or allow, the cost center's calls, so a gateway MOSAIC couldn't write yet isn't hidden. None
says who spent it. Thresholds reached by one check send one email, for the highest.

Conditional claims fence concurrent workers, but external delivery is not exactly once.
Refusals, transient failures, uncertain outcomes and expired send leases retry with bounded
delay, three attempts in all. Delivery is preferred over duplicate avoidance; a timeout can
produce a duplicate. Graph client-request-id is correlation, not a deduplication guarantee.
Each budget's card lists its notices this month and how each went.

With the notification worker configured, judging queues the email durably rather than waiting
for Graph inside the budget request. The budget state and its send-ownership outbox commit together
in `usage-rollups`; replay creates the shared event and delivery together in `desired-state`.
The inline budget sender does not also send it. Block/unblock notices wait for the gateway-sync
attempt and retain its actual enforcement counts.

Migration preserves the explicitly configured owner/recipient audience, original message
content, original notice IDs, and correlation identity. Previously sent or skipped notices
are not emailed again. Old uncertain in-flight notices transfer to the normal worker and retry
automatically while attempts remain. Refused and uncertain sends retain their consumed attempts,
with three in total. Exhausted uncertainty stays visible rather than claiming failure or delivery.
Pending legacy configuration defers until a Graph sender is selected. Provider acceptance is not
confirmation that the email reached its recipient.

Immediately before sending, MOSAIC rechecks the budget, its current recipients, and the legacy
budget-email switch. Those explicitly enabled budget emails do not silently opt their recipients
into new personal or shared-route emails. Generic email routing excludes these compatibility
events, preventing duplicate email; independently authorized in-app and Teams routing can still
use the same events. Expired accounting-period notices are suppressed, while a removed budget's
unblock notice survives deletion of its monthly state. Source outboxes retain their receipt for
90 days with document-level Cosmos TTL.

For worker composition and migration ownership, see [Notification engine](notification-engine.md).

## Blocking

A cost center whose budget blocks is refused at every gateway MOSAIC manages, about 15 to 30
minutes after its spend passes the amount. That's the time the gateway's logs take to arrive,
the rollup's 15 minutes, and the time API Management takes to apply a change, so a block lets a
little more through than the amount. A block refuses calls and nothing else: grants, keys, and
limits stay as they are.

- Each managed gateway holds the named value `mosaic-blocked-cost-centers`, a comma-separated list
  of the blocked cost centers' keys, or `-` when none is. A cost center's key is the first 12 hex
  digits of a SHA-256 of its ID.
- MOSAIC creates it with the first plan that publishes to the gateway, before any policy refers to
  it, and writes it when a block starts or lifts. It's audited as
  `gateway.blockedCostCentersUpdated`. Don't edit or delete it: unpublishing leaves it, and API
  Management won't delete it while a policy refers to it.
- The governed policy checks it after it has matched the caller's grant and cost center, a
  governed model pool's included. A call charged to a blocked cost center gets `403 Forbidden`
  with this body, which names the cost center by its code, in lowercase:

  ```text
  Access denied. Cost center ci-204 has used its monthly budget, so its calls are refused until an administrator raises the budget or the month ends.
  ```

  The gateway's trace records `mosaic-deny v=1 r=budget`, which **Analytics > Reliability** counts
  as a denial reason. The same person's calls under another cost center still work: with a
  Microsoft Entra token, `x-mosaic-cost-center` can name another cost center they hold. When the
  gateway chose the blocked cost center because the call named none, the message says so.
- If the list isn't one MOSAIC wrote, every governed call on that gateway is refused with `503`
  and `r=budget-list`, rather than risk letting a blocked cost center through. The next check
  writes it again.
- The block lifts when the month ends, or when an administrator raises the amount above the spend,
  turns blocking off, or removes the budget. Removing it deletes only the state it found, so a
  budget set again for the same cost center meanwhile keeps its own block.

Publications applied before budgets existed don't check the list until they're applied again.

### Blocking one person

A person whose role's budget is used up is refused only for calls charged to that cost center. Their
calls under another cost center, and everyone else's, still work.

- Each managed gateway holds `mosaic-blocked-people-1` to `mosaic-blocked-people-4`. They list keys,
  the first 12 hex digits of a SHA-256 over the cost center's key and the person's object ID, so no
  identity is stored there. MOSAIC creates and writes them as it does the cost centers' list, audited
  as `gateway.blockedPeopleUpdated`. Don't edit or delete them.
- The refusal is `403 Forbidden` with `r=person-budget`. If a list isn't one MOSAIC wrote, every
  governed call on the gateway is refused with `503` and `r=person-budget-list`.
- The block lifts when the day, week, or month ends, or when an administrator raises the amount,
  gives the person another role, turns blocking off, or removes the roles.

**Publications applied before role budgets existed don't check these lists.** Apply each one again
before relying on a role to block.

## What people see

- **Dashboard:** a **Budgets** card with the organization's budget and each cost center's
  progress, forecast, and level: **On track**, **Near its limit**, **Over budget**, or
  **Blocked**.
- **Cost centers:** a badge on each cost center near or past its budget.
- **Portal:** when a cost center someone holds an enabled grant under has reached 80%, passed
  100%, or is blocked, **My access** and **Usage & cost** show a banner with its share of its budget
  and what happens at 100%. The banner never shows anyone's own use.
- **Portal, a person's own budget:** **Usage & cost** shows someone with a role what they've used of
  each amount and when it resets, and **My access** shows it from 80%. In the portal, only they and the
  cost center's contacts see it.
- **Portal, a cost center's contacts:** **Cost centers I manage > Budgets** shows the shared budget
  with its spend and forecast, and where each person stands against their role's budget. See
  [what a contact can see](cost-centers.md#what-a-contact-can-see-and-ask-for).

## Settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `MOSAIC_BUDGETS_ENABLED` | `true` | Runs the background check. Off, budgets are kept but never judged: saving one doesn't judge it, `POST /budgets/check` is refused, and no one is emailed or blocked. A block already on a gateway stays until checks are back on or its budget is removed. |
| `MOSAIC_BUDGET_INTERVAL_SECONDS` | `900` | How often every budget is checked, from 60 to 86,400 seconds. |
| `MOSAIC_BUDGET_FAST_INTERVAL_SECONDS` | `300` | How often a budget at 90% or more, with a threshold or block to come, is checked, from 60 to 3,600 seconds. |
| `MOSAIC_GRAPH_ENDPOINT` | `https://graph.microsoft.com` | Supported Microsoft Graph cloud origin; also used by directory integration. The sender mailbox is configured in Notifications, not an environment variable. |

## API

Administrators (`Admin`):

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| GET | `/budgets` | Every budget, worst first, with how many cost centers have none and whether email is ready |
| POST | `/budgets/check` | Check every budget now; 429 within a minute of the last check, 409 while another runs |
| GET, PUT, DELETE | `/budgets/organization` | The organization's budget; 422 for `"action": "block"` |
| GET, PUT, DELETE | `/cost-centers/{id}/budget` | A cost center's budget: `amount`, `thresholds`, `recipients`, `notifyOwners`, `action` |
| GET, PUT, DELETE | `/cost-centers/{id}/role-budgets` | A cost center's `roles` and `action`, and where each person stands |
| GET, PUT | `/settings/email` | Graph mailbox settings, configuration revision, budget-email switch, migration/readiness state, and last explicit test |
| GET | `/settings/email/checks` | Read-only runtime identity and configuration checks; never sends email or grants access |
| POST | `/settings/email/test` | Explicitly send a test email: `{"to": "..."}`; reports provider acceptance or failure, not proof of recipient delivery |

People (`User`), for themselves only:

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| GET | `/me/budgets` | Their cost centers whose budgets are at 80%, past 100%, or blocked, with each one's share of its budget |
| GET | `/me/role-budgets` | Their own role, amounts, use, and reset dates in each of their cost centers |

## Limits of the design

- Budgets are as current as the rollups, and a block lands after the spend that triggers it.
- The list holds 315 blocked cost centers. Past that, the newest blocks don't fit, the gateways
  still allow their calls, and the Dashboard's budget overview says how many. The four lists of people
  hold about 1,260 between them, across every cost center, and the cost center's page says how many
  don't fit.
- A daily budget is overshot by the largest share, because blocking takes as long as it does for a
  month's.
- Budgets use the same USD approved billing-derived/manual/public rates as the Cost tab, not an
  invoice. Billing-derived rates can reflect negotiated discounts and attributable commitments;
  taxes, one-off credits and FX are excluded. Publishing/backdating rates can raise or lower spend
  and make the next budget check block or unblock a center. Draft retrievals have no such effect.
  See [Pricing](pricing.md#billing-data-import-review-publish) before approving a correction.
- A blocked cost center's calls are refused on every gateway MOSAIC manages. A gateway MOSAIC only
  observes doesn't check the list.
- Exchange/Graph mailbox sending in the chosen cloud, and how long API Management takes to apply a named
  value, still need checking on a live deployment. See [the end-to-end roadmap](e2e/roadmap.md).
