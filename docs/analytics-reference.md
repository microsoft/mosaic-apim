# Analytics views and API reference

[Documentation](README.md) | [MOSAIC](../README.md)

- [Usage and analytics](#usage-and-analytics)
- [Measuring a gateway's usage](#measuring-a-gateways-usage)
- [Usage analytics in the console](#usage-analytics-in-the-console)
- [Pricing](#pricing)
- [Usage and cost in the portal](#usage-and-cost-in-the-portal)

## Usage and analytics

MOSAIC measures usage from API Management's own resource logs, so it never sits in the traffic
path. A background job in the API reads each gateway's logs from Log Analytics every 15 minutes
and rolls them up into the `usage-rollups` container. The portal, the Dashboard, and Analytics read
those rollups rather than querying Log Analytics per page view, and the figures outlive the
workspace's retention. Pool Health and explicit telemetry diagnostics are separate direct-log paths.
[Usage analytics](usage-analytics.md) covers setup, freshness, retention, privacy, and what
each figure means. [ADR 0019](adr/0019-usage-telemetry.md) records the design.

## Measuring a gateway's usage

MOSAIC can measure a gateway's usage when:
- a diagnostic setting sends the gateway's `GatewayLogs` and `GatewayLlmLogs` categories to a Log
  Analytics workspace as resource-specific tables;
- MOSAIC's managed identity holds Monitoring Reader on the API Management service; and
- each API MOSAIC governs logs every call at Information through the `azuremonitor` logger, with
  LLM logs on for model APIs.

`azd provision` sets up the first two, and the logger, on the gateway it deploys. For every
gateway, the **Telemetry** section of its page checks each condition and shows the `az` command
that fixes what's missing. MOSAIC never creates or changes a diagnostic setting.

On a gateway in manage mode, **Enable API diagnostics** creates the logger and sets the
`azuremonitor` diagnostic on every API MOSAIC published. Once the logger exists, whoever created
it, the rollup job sets the diagnostic on each new publication too. MOSAIC doesn't change adopted
APIs, so their owners set their diagnostics, or the one for All APIs, which an API without its own
inherits. **Refresh now** runs a rollup straight away, at most once a minute. A gateway's first
rollup reads back 90 days by default, and **Backfill** reads older days again from what the
workspace still holds. Days whose calls or token counts the workspace has since deleted
[keep what MOSAIC rolled up](usage-analytics.md#history-backfill-and-retention).

Each call a governed policy authorizes carries a trace naming the grant it matched, the member
for a security-group grant, the calling client, and
[how its cost center was chosen](#how-a-calls-cost-center-was-chosen):
`mosaic-attribution v=1 g=<grant> m=<object ID> a=<client ID> s=<source> w=<reason>`. A call the policy refuses carries
`mosaic-deny v=1 r=<reason>`, plus the caller's object ID and client once its token was validated.
Both are API Management `trace` policies with source `mosaic` at `information` severity, which
`ApiManagementGatewayLogs` records in `TraceRecords`. A call MOSAIC can link neither by its trace
nor by a grant's APIM subscription is reported as unattributed, never dropped. The traces hold
Entra object and client IDs, which are personal data, so apply your retention and access rules to
the workspace. The bootstrap gateway's Application Insights diagnostic logs at Information too, so
each governed call also adds one trace there, whatever the sampling rate. To stop them, set that
diagnostic's verbosity to Error, unless self-hosted gateways use it.

A [self-hosted gateway](self-hosted-gateways.md) sends no resource logs, so MOSAIC reads its traces
from Application Insights instead. There, each trace also names the call (`c=`), the API (`n=`) and
the gateway (`f=`, as MOSAIC's ID for its API Management service, a slash, and its own name), and
`mosaic-outcome v=1` records how the call ended. `integrations/trace_keys.py` lists every key.
Tokens come from the policy's token metric.
[Count its usage](self-hosted-gateways.md#count-its-usage) sets this up.

### How a call's cost center was chosen

`s=` says who chose, and `w=` why the gateway did. Both are fixed words, never anything a caller sent.

| `s=` | The cost center was |
| --- | --- |
| `header` | Named by the call |
| `key` | The key's own |
| `inferred` | Chosen by the gateway, because the call named none |
| `ignored` | Chosen by the gateway, although the call named one, because a grant the caller holds [ignores the header](cost-centers.md#what-the-header-does) |

| `w=` | The gateway chose it because |
| --- | --- |
| `priority` | An administrator put it first for the caller or one of their groups |
| `default` | It's the caller's default, or the organization's |
| `order` | It comes first in the organization's order |
| `oldest` | It's the caller's oldest individual grant |
| `generous` | It's the most generous of the caller's group grants |

`w=` is empty when the call or its key chose. **Consumers > Grants** counts `inferred` and `ignored`
calls under **No cost center named**, and the CSV under **Requests without a named cost center**. Calls
from before a gateway was applied with this trace count as neither. `oldest` and `generous` are the
ones nobody decided. To list who made them:

```kusto
ApiManagementGatewayLogs
| where TimeGenerated > ago(7d)
| extend trace = extract(@"mosaic-attribution ([^""\\]*)", 1, tostring(TraceRecords))
| extend source = extract(@"(?:^| )s=([^ ]*)", 1, trace), reason = extract(@"(?:^| )w=([^ ]*)", 1, trace)
| where source == "inferred" and reason in ("oldest", "generous")
| summarize calls = count() by ApiId, reason, client = extract(@"(?:^| )a=([^ ]*)", 1, trace)
```

`t=` holds the call's [tags](tags.md) read from the caller's token, as `key:value` pairs joined by
commas, such as `t=department:finance,app:cli`. A gateway with none leaves it out.

### Whether a Bedrock call could have cached

A Claude model on [AWS Bedrock published on its own](model-publishing.md#standalone-bedrock) keeps
Anthropic's prompt caching. Tokens written to the cache cost more than ordinary input and tokens read from
it cost less, and the gateway's logs don't say how many were either. A call can use the cache only if it asks
to, with `cache_control`, so the policy records whether it did:

| `p=` | The call |
| --- | --- |
| `0` | Can't have used the cache. All its input is ordinary input |
| `1` | May have used it. The body has `cache_control` somewhere, even in a message that only mentions it, or an escape that could spell part of the name |
| Missing | Was made before the publication was applied with this trace, or is on another route |

`p=` is only ever `0` or `1`, never anything a caller sent. The rollups count the `0` calls that have both a
prompt and a completion count, with their tokens. No report shows or prices them yet, so a standalone Bedrock
model's cost is still unknown. An Azure Government gateway doesn't record `p=`, because it can't count
Claude's tokens. To see how many calls ask for caching:

```kusto
ApiManagementGatewayLogs
| where TimeGenerated > ago(7d)
| extend trace = extract(@"mosaic-attribution ([^""\\]*)", 1, tostring(TraceRecords))
| extend cache = extract(@"(?:^| )p=([^ ]*)", 1, trace)
| where isnotempty(cache)
| summarize calls = count() by ApiId, cache
```

A governed [model pool](model-pools.md) traces its calls the same way. MOSAIC places each call on the
member deployment that served it, from the backend the gateway logged, and prices it at that
deployment. Calls it can't place stay with the pool, unpriced. Every pool, governed or not, also
writes a `mosaic-attempt v=1` trace after each attempt, naming the pool model, the backend, host,
and path it called, and the status it got, but no caller. The pool's **Health** card reads them.
Application Insights at Information records them too, so a retried call adds a trace there for
each attempt.

## Usage analytics in the console

The **Dashboard** shows the last 7 days: requests, tokens, active callers, error rate, and p95
latency, spend this month and its month-end forecast, the daily trend, how current each gateway's
telemetry is, and the top five models, callers, and APIs. **Analytics** covers the last 24 hours, 7,
30, or 90 days, 12 months, or chosen dates, and filters by gateway, environment, resource (a model
API, [model pool](model-pools.md), or MCP server), kind of subject, [cost center](cost-centers.md), and
[tag](tags.md):

| Tab | What it shows |
| --- | --- |
| Overview | Requests, tokens, active callers, errors, p95 latency, and cost against the previous period, the trend, and the top models, callers, and APIs |
| Cost | Estimated cost at applicable approved/manual/public rates: total and trend, spend this month and month-end forecast, and cost by model, deployment, caller, and API, with provisioned monthly cost and utilization |
| Consumers | Each person, agent, application, and Entra security group, with requests, tokens, cost, grants, resources, and when they were last seen; the model calls MCP servers' applications made for each person, which those applications already count; then each grant, and each client application |
| Tags | Calls, tokens and cost by each value of one [tag](tags.md#see-usage-by-tag), and the cost centers each was charged to |
| Models | Each model, each deployment's busiest minute against its capacity, and each API and MCP server, with their cost |
| Reliability | Successful, gateway-throttled, backend 429, and denied calls, an estimated latency histogram, denials by reason, and each API's reliability |
| Limits | How close each grant is to each quota and rate limit, and the calls the gateway throttled or refused for quota |
| Access hygiene | Grants nobody used in the last 30 days, keys nobody used because every call brought a token, and grants MOSAIC can't track |
| Unattributed | Calls MOSAIC couldn't link to a grant, such as those made with a publication's or model pool's shared key, and what they cost |

Every tab exports CSV, and tables that show cost export it too. The Cost tab exports a chargeback by
month, person, application, or group, cost center, and model, with a column for each
[tag set by hand](tags.md). It splits an MCP server's
application's rows by the person each model call was made for, still charged to the application's
cost center. These routes need `Admin`:

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| GET | `/analytics/status` | Where the figures come from, and how current each gateway's rollup is |
| POST | `/analytics/refresh` | Roll up every gateway now; 202, or 429 within a minute of the last |
| GET | `/analytics/{view}` | `overview`, `cost`, `consumers`, `tags`, `models`, `reliability`, `limits`, `hygiene`, or `unattributed`, filtered by `range` (`24h`, `7d`, `30d`, `90d`, `12m`, or `custom` with `start` and `end`), `gatewayId`, `environment`, `resourceId`, `subjectKind`, `costCenterId`, and `tag` (as `key:value`). `tags` also takes `splitBy`, a tag's key |
| GET | `/analytics/export?view=` | One table as CSV, with the same filters; `chargeback` is the chargeback by month, `costDeployments` the cost of each deployment, and `onBehalf` the model use through MCP servers |
| GET | `/gateways/{id}/telemetry` | The gateway's telemetry checks and each governed API's diagnostic |
| POST | `/gateways/{id}/telemetry/enable` | Create the logger and set API diagnostics on what MOSAIC published; audited |
| POST | `/gateways/{id}/telemetry/refresh` | Roll up this gateway now; 202, or 429 within a minute of the last |
| POST | `/gateways/{id}/telemetry/backfill` | Re-read `days` of older logs, 1 to 730, or `MOSAIC_USAGE_ROLLUP_BACKFILL_MAX_DAYS` when omitted; 202, audited |
| GET | `/gateways/{id}/self-hosted/{runtimeId}/usage` | Whether a self-hosted gateway is counted, from where, and what it reported in the last 30 days |
| GET | `/gateways/{id}/self-hosted/{runtimeId}/usage/resources` | The Application Insights resources API Management sends to |
| POST | `/gateways/{id}/self-hosted/{runtimeId}/usage/check` | Check whether calls can be counted from `resourceId`; changes nothing |
| PUT | `/gateways/{id}/self-hosted/{runtimeId}/usage` | Count this gateway from `resourceId`; audited |
| DELETE | `/gateways/{id}/self-hosted/{runtimeId}/usage` | Stop counting it, keeping the figures it has; audited |

## Pricing

MOSAIC prices usage from a sourced, dated price list each time a view is read. It
ships list prices for Azure Commercial and Azure Government, read from the public Azure Retail
Prices API, and every price cites its source. On the console's **Pricing** page, administrators add
prices for custom clouds and other providers, such as the Anthropic API, the OpenAI API or AWS Bedrock,
or override one from a date. Each is a new version, audited, and never changes the days before it.

**Billing data** also accepts supported Azure Cost Details, AWS CUR/CUR 2.0, and GCP BigQuery
extractions or read-only connections. It derives quantity-weighted USD rates from a completed
month's contract-discounted, amortized consumption, excluding tax and one-off credits.
Administrators review evidence and deployment bindings before **Publish rates**; monthly
refreshes create drafts, never approvals. Activation defaults to the UTC approval date, while
explicitly acknowledged backdating can revise reports and budget blocking at the next check.
Provider queries/object reads can cost money; customers configure exports, least-privilege
permissions, federation or API-only management-vault credentials. This is not invoice
reconciliation, FX, or an administrator percentage/fixed-dollar markup feature.

A managed Azure deployment's default pricing cloud comes from its explicit resource cloud; a
URL-only endpoint uses its verified host family, where `.azure.us` means Azure Government.
An administrator can override the pricing cloud, or name one for a host outside Azure such as
AWS Bedrock, without changing management credentials or runtime cloud. The most specific price wins, by deployment, model, version,
region, deployment type, and publisher. Provisioned throughput costs its PTUs by the hour, or a
monthly amount, shared among its callers by their share of its tokens. A
[model pool](model-pools.md)'s calls are priced at the member deployment that served each one. Usage
MOSAIC can't price shows **No price**, never $0, and the **Unpriced deployments** tab says what
would price it, including a pool's calls MOSAIC couldn't place on a member.
[Pricing](pricing.md) covers sources, matching, overrides, PTUs, chargeback, and refreshing the
seed, billing setup and its [limits](pricing.md#limits).
[ADR 0020](adr/0020-price-list.md) records the original design and
[ADR 0031](adr/0031-billing-derived-pricing.md) extends it. These routes need `Admin`:

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| GET | `/pricing` | Each cloud, the seed's sources, and how many deployments have a price |
| GET | `/pricing/prices?cloud=` | A cloud's prices, each with the version in effect today, the next one scheduled, and their sources |
| POST | `/pricing/prices` | Add a price, or a new version of one, from a date, with a source URL and a note; audited |
| GET | `/pricing/prices/{lineId}/history` | Every version of a price |
| GET | `/pricing/unpriced` | Deployments with no price today, and adopted model APIs with calls, with why |
| GET | `/pricing/endpoints` | Each endpoint's cloud, region, and deployments, as MOSAIC prices them |
| PATCH | `/pricing/endpoints/{id}` | Override an endpoint's cloud or region, or set a declared deployment's type and PTUs; audited, and refused with 409 if the facts changed since the `version` sent |
| GET | `/pricing/billing/templates` | Supported source schemas, sample CSV, and GCP extraction SQL |
| POST | `/pricing/billing/imports` | Normalize a supported upload into a draft; no rate activation |
| GET | `/pricing/billing/connections`, `/pricing/billing/connections/{id}` | Source configuration, never secret values |
| POST / PATCH / DELETE | `/pricing/billing/connections` (POST), `/pricing/billing/connections/{id}` (PATCH/DELETE) | Manage a connection and opt-in schedule; audited, version-protected updates |
| POST | `/pricing/billing/connections/{id}/check`, `/pricing/billing/connections/{id}/runs` | Check dataset access or start a completed month's retrieval |
| GET / POST / PATCH / DELETE | `/pricing/billing/anthropic-connections`, `/pricing/billing/anthropic-connections/{id}` and its `/check` and `/runs` (POST) | The same for a connection that [signs in to Anthropic](pricing.md#anthropic-let-mosaic-fetch-a-month). It holds no secret, and the routes above don't list it |
| GET | `/pricing/billing/runs`, `/pricing/billing/runs/{id}` | Acquisition history, normalized evidence, candidates and issues |
| POST | `/pricing/billing/runs/{id}/poll` | Advance a queued/running provider operation |
| PATCH | `/pricing/billing/runs/{id}/mappings` | Save reviewed candidate bindings/exclusions against the preview revision |
| POST | `/pricing/billing/runs/{id}/publish` | Explicitly approve dated rates; stale previews fail and backdating requires acknowledgement |
| GET | `/pricing/billing/publications`, `/pricing/billing/scheduler` | Published-list provenance or worker readiness/status |

## Usage and cost in the portal

The portal's **Usage & cost** page shows people their own requests, tokens, errors, and
throttling for each grant they hold. It breaks them down by day, by hour over the last 24 hours, by
environment, and by resource, and shows each quota's use within that quota's own window and the
busiest minute against each rate limit. It reads `GET /api/v1/me/usage?period=7d|30d|90d`, which
returns only the caller's own usage. A security-group grant's figures count only the caller's own
calls. For each [cost center](cost-centers.md) the caller holds an enabled grant under, the page adds
the cost center's total this month, everyone's calls together, and the total on each resource they
hold there that has a pooled quota, against that quota. It never shows who else called or how much.
When one of those cost centers is at 80% of its [budget](budgets-and-alerts.md), past 100%, or
blocked, this page and **My access** show a banner with the cost center's share of its budget,
from `GET /api/v1/me/budgets`.

When an MCP server's application calls models for someone, as
[MCP servers that call models](mcp-servers-that-call-models.md) describes, the page adds
**Model use through MCP servers**: their own share of those calls, by MCP server and model, with
its estimated cost and the cost center of the application's grant, which paid for it. It never
shows the application's own calls or anyone else's, and it's left out of the person's totals.

In Azure the figures are measured, and the page says how current they are. The gateway applies
limits as calls arrive, so someone can reach one before the page shows it. A row with nothing to
link its calls has null figures, not zero. Cost is the person's own calls at the applicable rates from the
[price list](analytics-reference.md#pricing). A resource MOSAIC can't price shows **No price**, and the totals say how
many resources they exclude.

Local and test runs simulate the report instead, from the caller's real grants and limits. The
figures are deterministic and never exceed a quota, costs are illustrative estimates, and the page
is labeled **Sample figures**. An Azure deployment refuses to simulate, and a failure to read the
rollups is reported, never replaced with simulated data. See
[ADR 0015](adr/0015-end-user-usage-report.md).

The **Usage tracking** column says how each grant's calls are found:
- **Linked from gateway log traces:** a model or MCP publication MOSAIC applied tags every call it
  authorizes with the grant it matched. This links Entra-token, security-group, and MCP grants,
  which have no APIM subscription.
- **Linked from the APIM subscription:** the grant's binding names the subscription that carries
  its calls. Imported model APIs, imported MCP servers, products, and model deployments can be
  linked only this way.
- **Not linked yet:** nothing links the grant, so MOSAIC can't measure its usage. A publication
  applied before gateway tagging existed starts tagging on its next apply.
