# ADR 0024: Serve each model from a pool of deployments behind one governed endpoint

**Status:** Accepted

**Fallback amendment:** [ADR 0032](0032-cross-model-fallback-pools.md) adds a fallback pool
type, whose pool models chain different models of one vendor and API shape in tiers. Each member is
a target of its own, with a circuit breaker where the gateway has them, and each response names the
model that served it.

**Cost-center amendment:** [ADR 0030](0030-entra-backed-cost-centers.md) requires a verified
exclusive Entra group for each custom center and applies Automatic, Request-only, or Not available
to each exact pool model, including its pool scope. Automatic uses a stable group JWT grant,
not per-member entitlements or inherited keys. Individual token grants also require the center
group claim. General is exempt; Government is excluded from that new workflow.

**Request-body amendment, 22 December 2026:** the gateway sets a member's model inside the caller's own
text, instead of writing the body back from parsed JSON, and refuses a body that could be read two
ways. See [Setting a field in a request body](#setting-a-field-in-a-request-body).

Phases 1 to 4 are implemented. Administrators create, publish, unpublish, and recover breaker,
linear, and preferential pools, and the console lists and shows them. A pool's members are Azure
deployments, reached with the gateway's Microsoft Entra ID or with a key, and Claude models on AWS
Bedrock, reached with a Bedrock API key. A governed pool admits only callers granted one of its
models under a cost center, each with their own key or a Microsoft Entra token. Its calls count
toward the cost center's limits, pooled quotas, spend, and budget, and they're priced at the
member that served each one. An MCP server's application can call a pool model on a person's
behalf, and that person's share is priced the same way. The portal lists a governed pool's models
by display name, unless they're hidden, and never names the pool or its members. Each pool's page
shows how its members answered, from a trace the policy writes for every attempt, and a re-plan
warns when someone changed the pool's resources outside MOSAIC. The console suggests pools, lists
the pools that use each endpoint, warns when portal users would see a model twice, and puts pools
with problems on the dashboard. Phase 5, a model router, isn't built. The
[README](../model-pools.md) describes what is built.

For pools only, this record amends [ADR 0011](0011-governed-model-access.md), as
[ADR 0022](0022-cost-centers.md) amended it: a person or application gets one key per pool and
cost center, rather than one key per grant.

In everything else, pools follow these records unless this one says otherwise:

- [ADR 0009](0009-entitlement-subjects-resources-and-apim-binding.md)
- [ADR 0010](0010-publishing-models-into-apim.md)
- [ADR 0012](0012-format-aware-model-publishing.md)
- [ADR 0013](0013-runtime-readiness-by-data-actions.md)
- [ADR 0014](0014-environments.md)
- [ADR 0015](0015-end-user-usage-report.md)
- [ADR 0016](0016-agent-identities-and-security-group-grants.md)
- [ADR 0018](0018-key-authenticated-backends.md) and [ADR 0021](0021-keys-mosaic-keeps.md)
- [ADR 0019](0019-usage-telemetry.md)
- [ADR 0020](0020-price-list.md)
- [ADR 0022](0022-cost-centers.md)
- [ADR 0023](0023-budgets-and-notifications.md)
- [ADR 0025](0025-mcp-model-calls-on-a-persons-behalf.md)

**Revised 2026-10-01** after cost centers, budgets, measured usage, the price list, and
key-authenticated endpoints were merged. What changed in this record:

- Keys are per pool and cost center, and created on request, never by an apply.
- The pool policy selects a grant by cost center, checks budgets, and writes ADR 0019's traces.
- Cost center limits and pooled quotas can name a pool model.
- A pool's calls are priced per member, not per API.
- Endpoints reached with a key can be members, through ADR 0018's named values.
- Pools are unpublished through a reviewed plan.

**Revised 2026-10-02** after phase 3 was built. *Members reached with a key* now records how
AWS Bedrock members are registered, routed, disclosed, and priced, and answers the questions
phase 3 had left open.

**Revised 2026-10-03** after phase 4 was built. *Health and drift (phase 4)* records what was
built. Where it differs from the plan:

- Each attempt writes a trace, not a custom metric. Traces land in the gateway's resource logs,
  which MOSAIC already reads, and `emit-metric` would need Application Insights.
- The helper that creates a pool became *Suggested pools*. It starts from models deployed on two
  or more endpoints, published or not, rather than from publications alone.
- The dashboard lists pools with problems, not every degraded member, and leaves health to each
  pool's page.
- Drift covers the pool's API policy and fragment, and resources removed outside MOSAIC, but not
  backends or API settings.

**Revised 2026-10-03, again,** after [ADR 0025](0025-mcp-model-calls-on-a-persons-behalf.md) was
merged. A pool takes part in model use through MCP servers as a governed model API does. See
*Model use through MCP servers*, under *Access*.

**Accepted 2026-10-03.** *What a pool writes to API Management* now says what phase 1 built: one
fragment for the inbound section, with the backend and outbound sections in the API policy. The
behaviors under *Verify on a real gateway* still need a real gateway, and the end-to-end roadmap
tracks them.

## Context

ADR 0010 publishes one deployment, on one model endpoint, as one API Management API. That is the
only way MOSAIC exposes a model today. It falls short as soon as an organization runs the same
model in more than one place.

Take Claude Opus deployed on three Foundry accounts, in East US, North Central US, and West US:

- **Users see infrastructure.** Each deployment is its own publication, so the catalog lists
  three Opus entries with three URLs and three keys. A user picks a region they don't care about.
  To get any resilience, they ask for access three times.
- **Nothing balances or fails over.** When East US answers 429, the caller gets the 429. The
  other two deployments may be idle at the time.
- **Provisioned capacity can't come first.** A provisioned throughput (PTU) deployment is paid for
  whether it's used or not. It should take traffic first, with pay-as-you-go deployments taking
  the overflow.
  - MOSAIC doesn't record which deployments are provisioned.
  - Azure's own spillover (`spilloverDeploymentName`) overflows only to a standard deployment in
    the same account.
- **Access follows deployments, not models.** People ask for "Opus", not for "Opus in West US".
  Approving the same model three times is noise, and it multiplies keys.

API Management already has the runtime pieces
([API Management backends](https://learn.microsoft.com/azure/api-management/backends)):

- A backend of `type: Pool` spreads requests over up to 30 single backends. It balances them
  round-robin, by weight, or by priority.
- A single backend can carry a circuit breaker. It trips on chosen status codes, including 429.
- With `acceptRetryAfter`, a tripped breaker stays open for as long as the model service's
  `Retry-After` says.
- All of this is in the `2024-05-01` contract MOSAIC writes against.

These pieces have limits:

- A backend has at most one breaker rule.
- Breakers aren't available on the Consumption tier.
- Each gateway instance keeps its own breaker and balancing state. On a gateway with several
  units or regions, both are approximate.
- An open breaker makes API Management answer 503, and so does a pool with no available member.
  API Management doesn't then try another member by itself. A policy `<retry>` that forwards the
  buffered request again is what reaches a healthy member. Microsoft's
  [AI gateway lab](https://github.com/Azure-Samples/AI-Gateway/tree/main/labs/backend-pool-load-balancing)
  uses that pattern.

API Management's
[unified model API](https://learn.microsoft.com/azure/api-management/unified-model-api) goes
further:

- One OpenAI-compatible endpoint that translates requests to OpenAI or Anthropic backends.
- Model aliases.
- Failover across providers.

It's still in preview. Mixing vendors behind one model name isn't wanted yet.

## Decision

### What users and administrators see

| Term | Meaning | Seen by |
| --- | --- | --- |
| **Pool** | One API on one gateway that serves one vendor's models through one API shape. It has a name, such as "Anthropic", and takes its gateway's environment, such as Production. It has one base URL and one plan and apply lifecycle. | Administrators |
| **Pool model** | A model the pool offers, under the name clients send, such as `claude-opus-4-5`. People request it, are approved for it, and are limited on it. | Administrators; users see it as "Claude Opus 4.5", with its environment |
| **Member** | One deployment on one registered model endpoint that serves a pool model. | Administrators only |
| **Pool type** | How a pool model spreads requests over its members: breaker, preferential, or linear. | Administrators |
| **Capacity type** | Whether a deployment is provisioned (PTU), pay-as-you-go, or batch, read from its SKU. | Administrators; users see a badge if the pool shows it |

**A model pool isn't a pooled quota.** ADR 0022 gives a cost center a *pooled quota*: a monthly
limit that every grant under it on one model shares, and that its text and code call a pool. That
has nothing to do with this record.

- The code names this record's pools `ModelPool` and `model_pool`, never a bare `pool`.
- The console says **Pools** only for model pools. Cost center pages keep saying *pooled quota*.

**Users see models; administrators see pools.**

- The admin console gets a top-level **Pools** section, between Models and MCPs.
- The portal never shows the word "pool", nor a pool's endpoints, regions, or members.
- A user sees "Claude Opus 4.5" and "Claude Sonnet 4.5" as two models, each with the portal's
  environment badge, such as Production. They request each one, and are approved for each one,
  separately.
- The connection details of both show the same endpoint. Under one cost center, they also show
  the same key.

**A pool serves one vendor through one API shape, on one gateway.**

- Claude pools with Claude, never with GPT, Llama, or Grok.
- The vendor is the deployments' model format.
- Every member must be assessed (ADR 0012) to the pool's shape.

**A pool takes its gateway's environment.** It has no environment of its own, for the reasons
ADR 0014 gives for imported model APIs: a pool is served by exactly one gateway, and a second
label would drift. Its pool models, and the grants on them, take the same environment. Each
member's endpoint must be one the gateway may front; see *Environments* below.

**A pool is desired state, like a publication.** Saving one writes only to Cosmos. API Management
changes only through a reviewed plan and an explicit apply, on a gateway in `manage` mode
(ADR 0010).

**Publications stay.** A publication keeps exposing one deployment exactly as it does today. The
catalog lists models from both publications and pools. A publication isn't converted into a pool
in place, because that would change every caller's URL and key.

### Pool types

Each pool model has an ordered list of **targets**. A target is one API Management backend:
either a single member's backend, or a backend pool over several members.

A request goes to the first target. After a cascading failure, the policy sends it again:

- to the same target, if it's a backend pool. Its balancing skips any member whose breaker is
  open;
- otherwise, to the next target.

Administrators choose a type, and MOSAIC derives the targets from it.

| Type | Targets | Behavior |
| --- | --- | --- |
| **Breaker** | One backend pool over every member, all at the same priority, round-robin or weighted. Every member has a circuit breaker. | Requests spread across members. A member that answers 429 is taken out for its `Retry-After`, and the request is retried on another member. |
| **Preferential** | One backend pool with two priority groups: provisioned members at priority 1, pay-as-you-go members at priority 2. Every member has a circuit breaker. | Provisioned capacity takes all traffic while any provisioned member's breaker is closed. A provisioned member that answers 429 is skipped for its `Retry-After`, and the overflow spreads over the pay-as-you-go members. Traffic returns to provisioned capacity when the breaker closes. |
| **Linear** | One target per member, in the order the administrator sets. No circuit breakers. | Every request starts at the first member and moves down the list on each cascading failure. Nothing is taken out, so the next request starts at the top again. |
| **Fallback** ([ADR 0032](0032-cross-model-fallback-pools.md)) | One target per member, tier by tier. Each tier serves a different model. Members reached with the gateway's identity have circuit breakers. | Every request starts at tier 1 and moves to the next member, then the next tier, on each cascading failure. A tripped member is skipped until its breaker closes. |

**Breaker and preferential pools use API Management's own balancing, priority groups, and
breakers.** Priority groups are API Management's documented way to prefer some backends and fall
back to others.

**Linear pools need the policy to choose each attempt's member.** A native pool moves to a lower
priority only when every higher-priority member's breaker is open. It can't express "always start
at the top" without taking members out of rotation.

Choosing the member per attempt has a second benefit. The policy can rewrite the model name for
that member, so linear members can use different deployment names. Later, the same mechanism
carries different Bedrock model IDs.

**429 is a trip condition, and retries are immediate.** Circuit breaker rules match any status
range, including 429. MOSAIC offers two breaker presets:

- **Throttling** (default): trip on one 429. Stay open for the response's `Retry-After`, or for
  10 seconds when it sends none.
- **Throttling and errors**: trip on three 429 or 5xx responses within a minute. Stay open for
  the `Retry-After`, or for 30 seconds.

These numbers are starting points. Load testing tunes them before phase 1 ships.

A cascading failure is a 429 or a 503 by default, and the errors preset adds 500, 502, and 504.
503 is included for two reasons:

- API Management answers 503 for an open breaker or an exhausted pool.
- Model services answer 503 when they're overloaded.

Retries follow these rules:

- **They happen immediately** (`interval="0"`, `first-fast-retry="true"`). Waiting out
  `Retry-After` is the breaker's job, not the caller's.
- **They forward with `buffer-request-body="true"`**, so the body can be sent again.
- **They use `buffer-response="false"`**, so streamed responses aren't held back. A retry is
  decided on the status code, before any of the response reaches the caller.
- **They're capped.**
  - By default, a breaker or preferential pool retries up to three times.
  - By default, a linear pool tries each member once.
  - No request makes more than 10 attempts, so a linear pool model has at most 10 members.
- **They don't multiply limits.** Call and token limits count the caller's request once. A
  throttled attempt consumes no tokens.

When every attempt fails, the caller gets the last status, and a 429 keeps its `Retry-After`. The
response body is generic and names no member.

**Azure's own spillover is shown, not fought.** A provisioned deployment with
`spilloverDeploymentName` set overflows to a standard deployment in the same account. That happens
before the gateway sees a 429, so a pool's overflow starts only after Azure's spillover has also
failed.

- Inventory reads the property, and the console shows it on the member.
- The console explains the interaction. An administrator who wants the pool to decide where
  overflow goes turns Azure's spillover off.

A client can also ask for spillover on a single request, with an `x-ms-spillover-deployment`
header. The header names a standard deployment in the same account, possibly one the
administrator never put behind the API.

- Pools remove that header.
- Publications don't remove it today. That's a follow-up.

### Capacity type and processing scope

Inventory already records each deployment's SKU (`ObservedModelDeployment.sku_name`). Two
attributes are derived from it:

| SKU | Capacity type | Processing scope |
| --- | --- | --- |
| `Standard` | Pay-as-you-go | Regional |
| `GlobalStandard` | Pay-as-you-go | Global |
| `DataZoneStandard` | Pay-as-you-go | Data zone |
| `ProvisionedManaged` | Provisioned | Regional |
| `GlobalProvisionedManaged` | Provisioned | Global |
| `DataZoneProvisionedManaged` | Provisioned | Data zone |
| `GlobalBatch` | Batch | Global |
| `DataZoneBatch` | Batch | Data zone |
| Anything else | Unknown | Unknown |

- **Where administrators see them.** The Models page shows both attributes on every deployment,
  and a pool shows them on every member.
- **Batch deployments can't be members**, because they don't answer synchronous calls.
- **Preferential placement.** A preferential pool places members by capacity type. A member whose
  capacity type is unknown can't join the provisioned group.
- **Mixed geographies.** Members of one pool model with different processing scopes raise a plan
  warning, because requests may be processed in different geographies.
- **What users see.** When the pool shows capacity, each of its pool models carries one of these
  badges:
  - "Provisioned"
  - "Pay-as-you-go"
  - "Provisioned, with pay-as-you-go overflow"

  Pools show the badge by default, and an administrator can hide it.

### Members, and what a pool refuses

- **Same model.** Every member of a pool model has the same model name and format. A version
  mismatch is a warning the administrator must acknowledge.
- **Deployment names, for body-routed shapes.** The Foundry Models and Anthropic Messages shapes
  name the deployment in the request body.
  - API Management picks a pool member only after the body is final, so members that share a
    backend pool must share a deployment name.
  - A member that is a target on its own can use a different name, because the policy rewrites
    the name for its attempt.
- **Deployment names, for the Azure OpenAI shape.** This shape names the deployment in the route
  instead.
  - Each member backend's URL ends in its own `/openai/deployments/{deployment}`.
  - The pool rewrites the route to the part after that.
  - So these members' deployment names may differ anywhere.
  - This depends on a behavior listed under *Verify on a real gateway*. If it doesn't hold,
    the rule for body-routed shapes applies to this shape too.
- **Public model name.** When the members share a deployment name, the public name defaults to
  it. Otherwise, or to set an alias, the administrator chooses it. Clients send this name, so it
  can't change once it's published. A rename is a new pool model, and grants don't move to it.
- **Readiness.** ADR 0013's verdict is shown for each member. *Cannot invoke* blocks apply. *Not
  confirmed* is a warning.
- **Authentication.** Members that share a backend pool must authenticate the same way, because
  the policy doesn't know which of them API Management will pick.
  - A member on an Azure endpoint registered by resource ID is reached with the gateway's managed
    identity, as a publication's deployment is.
  - From phase 3, a member reached with a key, on an Azure endpoint (ADR 0018, ADR 0021) or on
    AWS Bedrock, is a target on its own, and the policy sets that member's key for its attempt.
    See *Members reached with a key*.
- **Live deployment.** A member's deployment must appear in the endpoint's latest inventory, and
  its provisioning must have succeeded. On an endpoint reached with a key, MOSAIC can't list
  deployments, so the member must be one the administrator declared for the endpoint.
- **Environment.** The gateway's environment must permit the member's endpoint. See
  *Environments* below.
- **Size.** A backend pool holds at most 30 members, which is API Management's limit.
- **Draining.** A drained member stays in the pool's definition, and leaves routing at the next
  apply.
- **Stateless operations only.** A pool model gets the operations its capability supports within
  its shape (ADR 0012), except stateful ones.
  - The Responses API is excluded. A stored response lives in one account, so a call that
    continues or retrieves it could land on a member that doesn't have it.
  - Governed access then narrows the operations exactly as ADR 0011 and ADR 0012 narrow a
    publication's. For Anthropic, that leaves `messages`.
- **Gateway tier.**
  - Breaker and preferential pools need circuit breakers, so a Consumption-tier gateway offers
    linear pools only.
  - On classic tiers, an Anthropic pool can't be token-limited, as ADR 0012 already says.
- **Shared deployments.** A deployment can be a member of several pools. Its capacity is then
  shared, and the plan warns about it. Each pool has its own member backends, so their breakers
  are independent.
- **Ownership guards.**
  - An endpoint can't be removed while a pool may own gateway state for one of its deployments.
    The same rule already applies to publications.
  - A pool model with applied grants can't be removed until those grants are revoked, and the
    revocation is applied.
- **Import.** A pool's API isn't offered for import as a model API. Access to a pool is granted
  per pool model, never to its API as a whole.

### Environments

A publication pairs its gateway with one endpoint. A pool pairs its gateway with every member's
endpoint, so ADR 0014's rules apply to each of those pairings:

- **Every member is judged.** `permits()` judges the gateway against each member's endpoint.
  - A *blocked* member is refused at plan time, and apply re-checks it under the pool's lock.
  - A *warning* is listed in the plan.
  - A drained member isn't judged, because it isn't written.
- **Plans pin every verdict.** A pool's plan digest includes the compatibility fingerprint of
  each member it writes. Apply rejects the plan if any of them has changed.
- **No change may leave an applied member blocked.** ADR 0014 refuses a re-classification or rule
  change that would leave an applied publication blocked. It also refuses one that would block a
  member whose backend a pool may own, and names the pool and the member.
  - Members that haven't been applied may be left behind. They fail at plan time.
  - To move an applied member's endpoint to an environment the gateway can't front, drain the
    member and apply first.
- **Locks.** Pool locks sit beside publication locks, last in ADR 0014's order.
  - Creating a pool, or adding a member, holds the tenant `environments` scope, the gateway's
    scope, and each new member's `endpoint:{id}` scope, as creating a publication does.
  - A re-classification locks every pool it could newly block.
- **Grants and requests.** Grants on a pool model take the gateway's environment.
  - ADR 0014's acknowledgement for grants that move into or out of a production-class
    environment covers them.
  - An access request records the environment.
  - Portal requests accept a pool model only if the caller's catalog shows it.
- **One environment per pool.** A pool doesn't relate the same model across environments. A
  Production pool and a Test pool of one model are two pools, on two gateways. Relating them is
  left to environment chains, which ADR 0014 defers.

### What a pool writes to API Management

A pool owns these resources:

- **Member backends.** One single backend for each member. In breaker and preferential pools, each
  one has a circuit breaker.
- **Backend pools.** One for each target that balances several members.
- **Named values for key members** (from phase 3). One Key Vault-backed secret named value for each
  member reached with a key, `<member backend>-key`, as ADR 0018 gives each publication.
- **A `mosaic-*` policy fragment** for the inbound section: authentication, model resolution,
  authorization, limits, request hygiene, and the target list.
- **The API, its curated operations, and the API policy.** The API policy includes the fragment,
  and holds the backend section, the retry and forward, and the outbound section, response
  hygiene. API Management might not accept `forward-request` in a fragment, so the backend section
  stays in the API policy. That section takes only one policy, so the steps of an attempt are always
  inside a `retry`, even in a pool where no model has a second attempt. Its condition is then never met. MOSAIC owns a pool's API outright, so the policy ownership boundary in
  [ADR 0004](0004-gateway-onboarding-and-policy-abstraction.md) still holds.
- **A product, the product/API link, and the bootstrap subscription.**
- **The keys people asked for.** Each is an API-scoped subscription on the pool's API. A plan never
  creates one; see *Access*.

As ADR 0010 requires, everything is created after what it names:

1. For a governed pool, ADR 0023's `mosaic-blocked-cost-centers` named value: *create* when the
   gateway lacks it, *no change* when it has it. It's the gateway's, not the pool's, so unpublish,
   rollback, and recovery never delete it.
2. Key members' named values. Each is read back after it's written, and the step fails if API
   Management couldn't read the secret, as ADR 0018 requires.
3. Member backends
4. Backend pools
5. The fragment
6. The API
7. Operations
8. The API policy
9. The product
10. The product/API link
11. The bootstrap subscription
12. Suspending, activating, and deleting existing keys, in ADR 0011's order

Deletes run after every create and update, in reverse. Removing a member updates its backend pool
first, and only then deletes the member's backend. A key member's named value is deleted last,
after the API policy that names it.

Plans, runs, ownership, rollback, and recovery follow ADR 0010 and ADR 0011. When a governed apply
fails, the pool goes back to
[what was live](0011-governed-model-access.md#amendment-2026-12-23-a-failed-apply-puts-back-what-was-live),
members included. A plan
resolves anything derived from observed state that shapes a written resource, so apply writes what
was reviewed. For example, a member's priority comes from its capacity type.

The policy resolves the requested model from the body's `model`. For the Azure OpenAI shape, it
resolves the model from the route instead.

#### Setting a field in a request body

A pool sets `model` when its deployments have names of their own, and `inference_geo` for a member that
requires US processing ([ADR 0039](0039-anthropic-api.md)). Every other character has to reach the
provider as the caller sent it.

The policy used to read the body as JSON, set the field, and write the result back. That could change a
prompt. API Management's JSON library reads a message that is only a timestamp as a date, and writes it
in another form: `2026-12-22T10:00:00.000Z` became `2026-12-22T10:00:00Z`. It changed numbers and
spacing too, and dropped the first of two fields with one name.

Now the policy finds the field in the caller's own text and changes only that. It reads the body as JSON
to decide and to check, and never writes it back. `integrations/body_fields.py` is the one place that
does this, and US-only processing on a published model and OpenAI's streamed calls
([ADR 0045](0045-openai-api.md)) use it as well.

A body that two servers could read differently is refused with `400`. Otherwise the gateway could check
one model while the provider ran another. A body is refused when it has:

- two top-level fields with one name;
- a top-level name with an escape in it, or without double quotes;
- a name that differs only by case from one the gateway sets, such as `Model` beside `model`;
- a comment, a single quote or a parenthesis outside a string. API Management's library accepts them,
  and strict JSON doesn't.

The work is done once, before the first attempt, because an attempt can't refuse a call. Each attempt
then puts two texts together: MOSAIC's own fields, and the rest of the caller's body. A retry starts
from the same text, so a setting for one member never follows the call to another. If one of a pool's
models needs this, every call to the pool is checked. A pool that sets no field isn't affected.

**Cost.** The body is read as JSON twice, and its text is kept until the call ends. A pool with a member
that requires US processing does both twice. Attempts no longer read or write JSON. On a workstation, a
10 MB body took about a quarter of a second and 270 MB of short-lived memory, once per call, or twice
with such a member. Writing it back took about 0.15 seconds and 125 MB for every attempt.

A gateway is much slower. At first the check read every character. On 23 December 2026, on a
Developer-tier gateway, a 10 MB image then cost 6.8 seconds of the gateway's own work, against 0.4
without the check. Another 10 MB request was refused after 10.6 seconds, as if its JSON were ambiguous
([results](../verification.md#how-large-a-request-the-check-can-read)). The check now searches for the
next character that matters, and the same image costs 1.1 to 1.7 seconds. Why that one request was refused
isn't known.

**A check that stops.** Any exception used to count as an ambiguous body. Now only a body that can't be
read as JSON does. If the check stops after that, the caller gets a `500` that says it isn't their JSON,
and a `mosaic-unfinished` trace says where it stopped and after how long. The trace also has the
exception's `HResult`, a number that tells one kind of failure from another. It has the exception's
message only for the walk, because JSON.NET's own messages can quote the body.

**Not covered.** A policy that sets no field also decides from the body. The next section covers those.

#### Checking a body before deciding from it

*Added 23 December 2026.*

Most policies decide something from a body they don't change, such as which model it names or which tools
it uses. They read it with API Management's JSON library, which keeps the last of two fields with one name.
The gateway then forwards both. A tool written as `"type":"web_search","type":"function"` looks like a
function to the gateway, and a provider that keeps the first would see a web search. No provider was
tested. The check exists because MOSAIC can't know which of the two each one keeps.

So every policy that decides from the body first checks that no object in it names a field twice, at any
depth. A policy that decides nothing from the body has no check: Azure models without governed access, and
Azure OpenAI pools, whose address names the model. A governed Azure OpenAI model checks only the calls whose
address doesn't name the deployment.

The check, `repeated_names` in `integrations/body_fields.py`, goes through the caller's text once. Like the
check above, it searches for the next character that matters. It refuses with `400`:

- two fields with one name in one object, after their escapes are read;
- two top-level names that differ only in case. The long s (`ſ`) and the Kelvin sign count as `s` and `k`,
  because Go's JSON library reads them that way and .NET's comparison doesn't. Deeper down case counts,
  because a tool's schema can have both `id` and `ID`;
- comments, single quotes, parentheses and names without quotes, outside a string;
- an unfinished string, brackets that don't match, or anything after the body;
- half of an emoji's two-part escape in a name, because the library reads it as another character.

**Nesting.** A body with more than 64 objects and lists open at once gets a `400` of its own, which names the
limit. JSON.NET reads that deep by default and no deeper. Without this rule, each later step would answer for a
body it couldn't read as if something else were wrong: a pool would say it has no such model, and a governed
model that the request must name its deployment. If a gateway's library read deeper, a policy that sets a field
would answer `500`, because it reads back what it built with the default limit. No gateway has shown which it does.
The cost is that a deeper body is refused even by a policy that could have forwarded it. The maintainer chose the
limit on 23 December 2026.

It's more lenient than the check for a field MOSAIC sets, which also refuses escapes in top-level names. An
escaped name on its own is fine here: Python writes `größe` that way. Loose JSON that changes no name, such
as a comma after the last field, still gets through for the provider to answer. So does a call with no body,
which the policy's other checks answer as before.

**Order.** It runs right before the first step that reads the body as JSON. In a governed pool that's before
the caller's grant is looked up, because the grant depends on the model the body names.

**If the check stops**, the call gets the same `500` and `mosaic-unfinished` trace as above. The step is
`read` while the check gets the body's text, and `names` while it searches it. A `400` would tell every caller
that their request was wrong. Nothing is forwarded either way. As above, the trace has the exception's
message only for the search, which only looks through text and copies names, so its messages can't quote the
body.

**Cost.** The table has the best of seven runs on a workstation. A gateway is much slower. On a Developer-tier one,
this check added 0.25 seconds on average to a request with a 10 MB image. Requests differed by more than that, so it
could be anything from nothing to 0.6 seconds
([results](../verification.md#names-check-cost-2026-12-24)).

| Body | Reading it as JSON | The check | Reading every character, as it first did |
| --- | --- | --- | --- |
| 12 KB, 6 tools | 0.10 ms | 0.08 ms | 0.09 ms |
| 173 KB, 40 tools | 1.3 ms | 0.6 ms | 1.0 ms |
| 4 MB of source code in one message | 21 ms | 7 ms | 20 ms |
| 10 MB, one image | 35 ms | 1.6 ms | 50 ms |

**How it was checked.** The first version's C# ran beside JSON.NET 13 on 1.5 million random bodies. It let no
repeated name through, and refused no strict JSON except for the reasons above. The version that searches
gave the same answers on 30,000 random bodies, and the tests run it beside JSON.NET on 4,500 more. A pool and two
governed models then [ran it on a gateway](../verification.md#pool-body-proof-2026-12-24) on 24 December 2026. The
[gateway checks](../verification.md#policies-that-check-a-body-for-repeated-names) say what's still to run.

**Still not covered.** The check compares names within one object. It can't know that a provider also
accepts a field under another name.

- **One name in another case.** Some checks act only when a field has its usual name. If a provider ignored
  case, it would act on a field the gateway never looked at. No provider was tested.

  | Check | Where | Names it looks for |
  | --- | --- | --- |
  | Governed Bedrock | top level | `anthropic_beta`, `anthropic_version`, `service_tier`, `thinking`, `tools`, `stream` |
  | Governed Bedrock | `thinking` | `budget_tokens` |
  | Governed Bedrock | a tool | `type`. A tool without it is taken for a custom tool |
  | Governed Vertex AI | `generationConfig` | `speechConfig`, `responseModalities` |
  | OpenAI, OpenAI-compatible and self-hosted servers | a message | `audio`, `video`, `input_audio`, `file`, `attachments`, and `content`, whose parts are checked only when it's there |

- **Two names in different cases, below the top level.** To the gateway,
  `{"type":"text","Type":"image_url","image_url":{"url":"..."}}` is a text part, so it never checks the
  address. A server that ignores case, as Go's standard library does, could read an image. Listing the
  names a tool and a message part may have would close this.
- **The token limit's own reading.** API Management's `llm-token-limit` reads the body itself when it
  estimates a prompt. Where a policy has the check, the check runs first.

On the way in, after authorization, the policy removes what a caller sent that could authenticate
to or steer the backend:

- the caller's key, token, and `x-mosaic-cost-center` header, as the governed policy already does
  (ADR 0011, ADR 0022)
- `x-api-key`, as ADR 0012 already does
- `x-ms-spillover-deployment`

On the way out, it removes headers that identify a member:

- Region and deployment headers, such as `x-ms-region` and `x-ms-deployment-name`
- Spillover headers, such as `x-ms-spillover-from-deployment` and `x-ms-spillover-error`
- The member's own rate-limit headers, such as `x-ratelimit-*` and `anthropic-ratelimit-*`. They
  describe one member, not the pool.

`Retry-After` and `retry-after-ms` are kept.

Token metrics carry Pool and Model dimensions, instead of Publication and Deployment.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../images/diagrams/adr-0024-pool-request-path-dark.png">
  <img src="../images/diagrams/adr-0024-pool-request-path.png" width="100%" alt="A pool's request path: 1 the client calls with the pool URL, a key or token, and the model name; 2 the pool's API on the gateway runs inbound (authenticate, resolve the model, authorize, apply limits), backend (retry over the targets) and outbound (remove member headers) steps; 3 the backend pool with circuit breakers sends to the provisioned member at priority 1 and to pay-as-you-go members in regions A and B at priority 2.">
</picture>

### Unpublishing a pool

A pool is unpublished the way ADR 0010's 2026-09-30 amendment unpublishes a publication:

- **It has a plan.** `POST /api/v1/model-pools/{id}/unpublish-plan` returns a delete step for every
  resource the pool created, in the order unpublish removes them, and the access the gateway
  applied last. The review lists who loses access, model by model.
- **It runs only that plan.** `POST /api/v1/model-pools/{id}/unpublish` requires the plan. Without
  one it refuses with `409` and `planRequired`; with one whose digest no longer matches, `409` and
  `stalePlan`.
- **An unpublished pool says so.** It records `unpublishedAt`, and the console shows it as
  **Unpublished**. The next successful apply clears it.
- **Its models leave the catalog.** As ADR 0009 now requires, the catalog lists a pool model only
  while its pool holds its API in API Management. A request for one refuses with `409` and
  `notPublished`, and so do its grants' connection and key routes.

### Records

- **`ModelPool`** is a desired-state entity, alongside `Publication`. It holds:
  - the gateway, name, summary, visibility, vendor, API shape, and pool type;
  - resilience settings: the breaker preset, the cascade statuses, and retries;
  - whether users see capacity;
  - API and resource names;
  - the pool model safeguard;
  - its models;
  - the same plan, run, resource-ownership, access-state, and `unpublishedAt` fields a
    publication has.

  Its ID is deterministic on the gateway and API name. It stores no environment; plans read the
  gateway's and each endpoint's.
- **`PoolModel`** holds its public name, display name, model name and format, expected version,
  whether the catalog shows it, and its members. Its ID is deterministic on the pool and the
  public name.
- **`PoolMember`** holds:
  - the endpoint and deployment (from phase 3, a Bedrock endpoint and model ID instead);
  - its order, weight, and whether it's drained;
  - a deterministic backend name.

  Region, capacity type, and processing scope aren't stored as intent. The plan reads them from
  inventory.
- **`ObservedModelDeployment`** carries the derived capacity type and processing scope, and the
  deployment's `spilloverDeploymentName`. The two derived attributes are worked out whenever a
  deployment is read, so they're right even for a deployment synced before they existed. Azure
  spillover appears at the endpoint's next sync.

### Access: granted per model and cost center, with one key per pool and cost center

Under ADR 0030, defaults and the cost-center header only select among eligible grants, not
membership. Member edits update actual Entra relationships through optional API-identity consent;
they do not rebuild Automatic policy or create per-user automatic grants. Existing JWT claims can
outlive removal, and individual keys require explicit eligibility recheck and revoke/apply. For
out-of-band directory edits, recheck explicitly; no continuous directory watcher is introduced.

- **Entitlements name a pool model.** A new resource kind, `poolModel`, carries the pool model's
  ID, with the pool's ID as its scope.
  - ADR 0009's rules are unchanged, and ADR 0022's cost center is part of the grant's identity.
    The same model under two cost centers is two grants, each with its own limits, counters, and
    usage.
  - Approving a request creates the requester's direct grant under the request's cost center.
    Approval is refused if they already hold one for that model under that cost center.
  - A grant takes effect at the pool's next apply.
  - Security-group grants on a pool model work as they do on a publication (ADR 0016). They're
    token-only, so they have no key, and their limits count per member. MOSAIC-local groups stay
    informational.
  - Precedence and the overlap report work per pool model and cost center, as ADR 0022 says.
- **One key per subject, pool, and cost center.** A pool accepts keys, Entra tokens, both, or
  neither, as ADR 0011 allows a governed publication to.
  - A key is an API-scoped subscription on the pool's API. Its name is deterministic on the
    tenant, subject, pool, and cost center, and its display name ends with the cost center's code.
  - It serves every model the subject holds directly in the pool under that cost center. A person
    who holds Opus and Sonnet under one cost center has one key for both.
  - **It's created on request, never by an apply**, as ADR 0022 requires. A person creates,
    rotates, or deletes it from any of their applied direct grants in the pool. An administrator
    does the same for any direct grant, such as an application's or an agent's. The policy already
    recognizes the name, so nothing is applied again.
  - **An apply suspends, activates, and deletes.** It suspends the pool's existing keys while it
    replaces the policy. It activates a key again when at least one of the key's grants is enabled
    and applied, the pool accepts keys, and the cost center allows them. It deletes a key once
    every grant the key served has been revoked by ADR 0022's recheck, or removed.
  - **Each change holds the pool's lock.** It's audited as
    `credential.{created|rotated|deleted}.{requested|succeeded|denied|failed}`, naming the pool
    and the cost center.
  - **The key is shared.** Rotating or deleting it from one model's grant changes it for every
    model it serves. The portal names those models, and asks before it deletes a key that other
    models still use.
  - **It's only a bearer credential.** The policy accepts it only for a model the subject holds an
    enabled grant for, under the key's cost center.

  For pools only, this replaces ADR 0011's one subscription per grant.
- **Authorization is caller, cost center, then model.** The pool's policy reuses the governed
  policy's steps, and resolves the model before it chooses a grant:
  1. Authenticate the caller. A key maps through its subscription to a subject and a cost center.
     A token gives the caller's `oid` and, for security-group grants, its `groups` claim. If both
     are sent, both must be valid and name the same subject, as ADR 0011 requires.
  2. Read `x-mosaic-cost-center` once, by ADR 0022's rules.
  3. Resolve the model.
  4. Choose the caller's grant for that model, in ADR 0022's order:
     - With the header, only grants under that cost center are considered.
     - Without it, the direct grant under the caller's default cost center comes first, then
       their other direct grants, oldest first, then security-group grants by ADR 0016's
       precedence.
     - A key considers only its own cost center.

     The policy then sets `mosaic-cost-center` and `mosaic-cost-center-id`.
  5. Check the cost center's budget (ADR 0023).
  6. Guard the operation, write the attribution trace, and count limits.
  7. Remove the caller's credentials and the header, and route the request.

  Refusals use ADR 0019's denial reasons, so Analytics shows them as it shows a publication's:
  - An unknown model and a model the caller holds no grant for get the same 403. A key doesn't
    reveal what else the pool serves. The trace tells administrators which it was: `model` or
    `no-grant`.
  - A cost center is judged only for a model the caller holds. A header naming a cost center the
    caller holds no grant for that model under gets `cost-center`. A key sent with a header naming
    another cost center gets `cost-center-mismatch`.
  - A blocked cost center gets `budget`, and a damaged block list gets `budget-list`.
- **Limits stay per grant, and a cost center can limit a pool model.**
  - Each grant counts on its own counter, identified from the tenant, pool, and grant, as ADR 0011
    requires. A security-group grant counts per member, as ADR 0016 requires. A person who holds
    Opus and Sonnet has two limits behind one key.
  - A grant that sets no limits takes its cost center's per-person defaults for the pool model, as
    ADR 0022 does for a model API. So cost center limits accept `poolModel` resources.
  - A cost center's pooled quota on a pool model is counted per cost center and pool model. Every
    grant under the cost center on that model draws on it.
  - The pool model's safeguard counts last.
  - Responses carry ADR 0022's remaining-quota headers.
- **Revocation is per model.** Revoking the Opus grant ends Opus at the next apply, and the key
  keeps working for Sonnet.
  - ADR 0022's recheck revokes pool model grants as it revokes others. Revoking one needs its
    pool's lock, as revoking a publication's grant needs the publication's lock.
  - Until a recheck finishes, a pool's plans leave out the grants it covers, with a warning that
    says why.
- **The portal stays model-first.**
  - A new catalog entry kind, `poolModel`, carries the model's display name, the gateway's
    environment, the API style, and the capacity badge. The portal shows the environment with
    the badge it already uses.
  - A grant or access request for a pool model is named by the model's display name, through
    ADR 0009's `resourceDisplayName`. A request names a cost center, as ADR 0022 requires.
  - The existing `/api/v1/me/entitlements/{id}/connection` and `/api/v1/me/entitlements/{id}/keys`
    routes serve pool model grants too.
  - The connection gives the pool's base URL, the model name to send, and code samples. When the
    person holds the model under more than one cost center, it shows the cost center header too.
  - The key panel says which models share the key.
- **Usage is attributed by grant, through the trace.** ADR 0019 reads usage from the gateway's
  logs, and every governed call carries `mosaic-attribution v=1 g=<grant key>`.
  - A pool model grant's key is its counter identity. Its binding records that as its attribution
    key, so the rollup links a pool's calls to grants as it links a publication's.
  - The pool's API is one MOSAIC governs, so the rollup sets its diagnostic and turns on LLM logs,
    as it does for a publication's API.
  - The pool's rolled-up API, and its grants' attribution records, are of a new `pool` kind.
  - The usage report keeps one row per grant. A person who holds Opus and Sonnet in one pool sees
    two rows.
- **Calls are priced per member.** ADR 0020 prices an API's calls at the one deployment it
  fronts. A pool's API fronts many, so the rollup prices each call at the member that served it.
  - The pool's rolled-up API remembers its members: each one's deployment, the backend MOSAIC
    wrote for it, and the host that backend calls. Members since removed stay, so their calls are
    still priced while their day is re-aggregated.
  - For a pool's calls, the rollup also groups `ApiManagementGatewayLogs` by `BackendId` and by
    `BackendUrl`'s host and deployment path. It places a call on a member by the first of these
    that names exactly one:
    1. the backend, which MOSAIC wrote for one member;
    2. the backend URL's host and deployment;
    3. the host alone;
    4. for a host no member's backend calls, the deployment alone. The deployment comes from the
       URL, or from `ApiManagementGatewayLlmLog`'s `DeploymentName` for routes whose URL names
       none.

    A host that several members share is never placed by deployment alone.
  - Each deployment's busiest minute, which Analytics compares with its capacity, counts the pool
    calls placed on it. The peaks query repeats the same placement in KQL.
  - Provisioned members' reservations are shared by token share, as ADR 0020 shares a
    publication's. A member's share starts when MOSAIC first saw it behind the pool.
  - A call MOSAIC can't place on a member stays unpriced. Reports count it with the calls they
    leave out, never as $0:
    - Pricing's list of unpriced usage names the pool, as it names an API with no deployment.
    - The chargeback export bills it to "Unknown model", unpriced.
    - A user's usage report says only that MOSAIC can't price all of the model's calls. It never
      names the pool's deployments, endpoints, or regions.
  - A cost center's spend, and the budgets that compare it, include its grants' pool calls.
- **Model use through MCP servers.** ADR 0025 lets an MCP server's application call models on
  behalf of the person who called the server. A governed pool takes part as a governed model API
  does:
  - The pool's fragment reads `x-mosaic-on-behalf-of` with the same expression, so only from a
    validated application token. It records the value as `r=` in the pool's attribution trace, and
    removes the header with the caller's credentials and the cost center header.
  - The MCP server's plan counts the application's enabled grant on a pool model, as it counts one
    on a model API. The pool must be governed and on the server's gateway, because only then does
    its policy enforce grants and attribute calls.
  - A person's share of the application's pool calls is priced at the member that served each
    call, like the application's own. The chargeback splits a pool grant's rows by person, and
    each part by member, the same way.
  - The person's portal names their share by the pool model's display name, never by the pool.
    A share whose pool model was deleted is still priced, and is named "Unknown model".
- **Without governed access**, a pool is reachable only through its bootstrap subscription, like a
  publication without governed access. As ADR 0010 says, the operator retrieves that key from
  Azure. The pool isn't in the portal catalog, and its calls are attributed to no grant. Phase 2
  opts pools into governed access the same way ADR 0011 opted publications in, which suspends the
  bootstrap subscription. Once set, governed access can't be cleared.

### Administrator console

- **Pools list.** For each pool:
  - name and environment, vendor and API style, and type;
  - how many models and members it has;
  - its mix of provisioned and pay-as-you-go capacity;
  - status and readiness;
  - from phase 2, its grants.

  Below the pools, a *Suggested pools* list names models deployed on two or more endpoints that a
  managed gateway may front, when no pool on that gateway serves them yet. There is one suggestion
  per gateway, vendor, and API style, and it names the gateway's pools that already serve that
  vendor through that API. *Create pool* opens the wizard named for the vendor, with the models and
  every deployment of them the gateway can use already chosen.
- **Pool detail.**
  - The base URL, and Plan, Apply, and Unpublish.
  - Each model, with a diagram of its targets and a table of its members.
  - For each member: order or priority, endpoint, region, deployment, capacity type and size,
    processing scope, version, readiness, Azure spillover, and a drain toggle.
  - Resilience and access settings, and run history.
  - From phase 4, a *Health* card: how the pool's calls ended, and how each member answered.
- **Create wizard.**
  1. Basics: gateway, vendor and API style, name, path, and visibility. The gateway's environment
     is shown, and becomes the pool's.
  2. Type: three cards, each with a small diagram. A type the gateway can't run is shown with the
     reason.
  3. Models: members are preselected from every endpoint that deploys the model and that the
     gateway may front. Endpoints the gateway can't front are listed with ADR 0014's reason.
     Warnings are shown.
  4. Order and weights. Suggested weights come from each deployment's capacity.
  5. Resilience preset.
  6. Limits and access.
  7. The reviewed plan.
- **Models page.**
  - Capacity type and processing scope on every deployment, and which pools use it.
  - A warning when users would see one model twice on one gateway:
    - a deployment that is published on its own and is in a pool the catalog shows;
    - two pools the catalog shows that offer the same public model name.
- **Endpoint detail.** A "Used by pools" list.
- **Entitlements and access requests** (from phase 2). Pool models appear by display name, with
  their environment and cost center, like any other resource. A direct grant's key actions say
  which other models share the key.
- **Cost centers** (from phase 2). Per-person defaults and pooled quotas can name a pool model.
- **Analytics** (from phase 2). A pool's API appears as any API does, its grants as any grants
  do, and its members as the deployments its calls were priced at. The resource filter offers the
  pool once its API is in API Management, and calls made with its shared key are unattributed.
- **Dashboard** (from phase 4). A *Pools* panel lists the published pools with a problem, worst
  first, and the members behind it. See *Health and drift (phase 4)*.

### Members reached with a key (phase 3)

Phase 1 members are reached with the gateway's managed identity. Phase 3 adds members that are
reached with a key, in two steps.

**Azure endpoints registered with a key.** ADR 0018 and ADR 0021 already publish a deployment on
such an endpoint. For a publication, API Management reads the key through a Key Vault-backed named
value, which the publication owns and the policy sets after authorization. Pools reuse that
mechanism, unchanged, for each such member:

- The pool owns one named value per key member, `<member backend>-key`, created as a plan step,
  read back, and deleted last. Errors that name the secret are redacted.
- A deployment declared on such an endpoint has no SKU. Its capacity type comes from the pricing
  facts the administrator sets for it (ADR 0020), so it can still be placed in a preferential
  pool.
- A key member is a target on its own, and its attempt sets its key after removing every caller
  credential, as ADR 0018 requires.

**AWS Bedrock.** Amazon Bedrock serves Claude through the Anthropic Messages API
([Amazon Bedrock documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-messages-api.html)):

- Two hosts serve it at `/anthropic/v1/messages`: `bedrock-runtime.{region}.amazonaws.com`, which
  AWS recommends, and `bedrock-mantle.{region}.api.aws`.
- Both take a Bedrock API key in `x-api-key`, with `anthropic-version: 2023-06-01`. Both stream
  when the request sets `stream`, in Anthropic's server-sent events.
- The request's `model` is a Bedrock model ID or inference profile, such as
  `us.anthropic.claude-sonnet-5`, not an Azure deployment name.
- AWS documents counting tokens only on `bedrock-mantle` hosts.

So a Claude pool can take Bedrock members, like this:

- **Registration.** MOSAIC can't discover AWS, so an administrator registers a Bedrock endpoint by
  URL, as [ADR 0006](0006-model-endpoint-onboarding.md) registers `openAiCompatible` endpoints.
  - Its provider is `awsBedrock`. MOSAIC also infers it from a Bedrock host given with a key or
    with model IDs. The host alone isn't enough, because Bedrock hosts also serve
    OpenAI-compatible routes.
  - The region is read from the URL. FIPS, China, and control-plane hosts are refused, and so is
    a resource ID.
  - The administrator gives a Bedrock API key, which MOSAIC stores in its own Key Vault
    (ADR 0021), or the URI of a Key Vault secret that holds one. Exactly one of the two.
  - A host is registered once. To use another key, the administrator replaces the existing
    endpoint's key.
  - The administrator declares the model IDs the host serves, up to 50, each with the Anthropic
    Messages shape. Provisioned-throughput ARNs aren't accepted.
  - MOSAIC can't list Bedrock's models with an API key, so model sync is refused.
- **Capacity** is read from the model ID, and every accepted ID is pay-as-you-go:
  - `anthropic.` is regional;
  - `global.` is a global inference profile;
  - another geography prefix, such as `us.` or `eu.`, is a data zone;
  - anything else has an unknown scope.
- **The key stays in Key Vault**, behind a named value the pool owns, exactly as for an Azure key
  member. The gateway's system-assigned identity needs Key Vault Secrets User on the vault.
  - MOSAIC reads the secret only to check that it's there and has no stray whitespace. That check never
    sends the key to AWS, so a Bedrock member's readiness stays *not confirmed*. The first request
    through the pool tells whether AWS accepts the key.
  - Key expiry and rotation are operator-managed. AWS recommends short-term keys for production;
    long-term keys are for exploration. Since [ADR 0050](0050-bedrock-key-renewal.md), MOSAIC can
    renew the ones it keeps.
  - Replacing a key MOSAIC stores writes a new version of the same secret. MOSAIC reads it at
    once, and API Management within four hours.
- **Standalone amendment (#131).** The existing pool route remains unchanged. A separately
  reviewed governed standalone route admits only Sonnet 5 on Mantle in us-east-1, with an
  operator-managed key, native Messages and an APIM v2 gateway.
  [Standalone Bedrock publication](../model-publishing.md#standalone-bedrock) records its
  stricter inheritance/streaming contract, cost uncertainty and separate live-proof gate.
- **Routing.** A key member, on Azure or on Bedrock, is always a target on its own.
  - The inbound policy puts the gateway's managed identity token in a variable, and acquires it
    only when some member is reached with it.
  - Each attempt sets its member's credential and deletes the other kind: the token, or the
    member's named value, in `x-api-key` for the Anthropic shape and `api-key` for the others.
  - When a member's model ID differs from the model's name in the pool, as a Bedrock ID usually
    does, each attempt also sets its own member's ID in the body.
  - A Bedrock member's backend is the host's origin.
  - In breaker and preferential pools, the gateway tries each key target once, in the pool's
    order, with no breaker. It does so after the backend pool's attempts, or as soon as the
    backend pool answers that no member is left. In a preferential pool, the plan warns when a
    provisioned member is reached with a key, because it's tried only after the backend pool.
  - In a linear pool, key members keep their place in the order.
  - The plan refuses a model that would need more than 10 attempts.
  - The gateway removes the headers AWS adds to a response, such as `x-amzn-requestid` and the
    `x-amzn-bedrock-*` latencies and token counts, which would tell a caller that AWS answered.
- **Disclosure.** For each Bedrock member, the plan tells the administrator that AWS processes
  the requests it serves, prompts included, outside Azure.
  - For a global or data zone profile, it adds that AWS may process them in other regions too.
  - For a `bedrock-runtime` host, it adds that a token count may fail. A governed Claude pool
    offers only `messages`, so this affects only a pool without governed access.
  - Users aren't told. A pool hides its members, and the portal never shows the pool's
    description, because it may name them. An administrator who must tell users can say so in
    the model's display name, or outside MOSAIC.
- **Pricing.** MOSAIC can't tell an AWS host's cloud, so a Bedrock member's calls stay unpriced
  until an administrator names its cloud and adds a price (ADR 0020).
- **Metering.** A Bedrock response reports usage in the Anthropic format, as a Foundry Claude
  response does. That the token policies and the LLM log read it is still to be confirmed (see
  *Verify on a real gateway*).
- **Features.** A member that lacks a feature the request uses answers with a 4xx status, which
  the pool doesn't retry. A pool should mix only members that serve the same features.

If backend credentials prove to work (see *Verify on a real gateway*), key members can share
a backend pool with each other, each carrying its own key on its backend. That doesn't put the
key anywhere new: ADR 0018 already notes that anyone who can edit policies can read any named
value. The pool would still own those backends, so no other API routes to them.

### Health and drift (phase 4)

Phase 4 tells administrators how a pool's members are answering, and when its resources changed
outside MOSAIC.

**Attempt traces.** Inside `retry`, after each `forward-request`, the pool's policy writes a trace
with source `mosaic`:

```text
mosaic-attempt v=1 m=<pool model> n=<attempt> b=<backend> s=<status> e=<exhausted> h=<host> p=<path>
```

- `b` is the backend the attempt was sent to: a member's own backend, or the model's backend pool.
- `s` is the status the attempt got, or 0 when no response came back.
- `e` is 1 when the backend pool answered that no member was left to try.
- `h` and `p` are the host and path the attempt called. They place an attempt that went through a
  backend pool on a member. The path comes last, because part of it is the caller's, and readers
  take the first value of each key.
- It never records a query string, a header, or a request or response body.
- Readers split the message into `key=value` pairs and ignore keys they don't know. Only a change
  that breaks them bumps `v`.

The traces land in `ApiManagementGatewayLogs.TraceRecords` when the gateway's Azure Monitor
diagnostic logs at Information, as ADR 0019 already requires. A custom metric was rejected,
because `emit-metric` needs Application Insights. If the gateway also logs to Application Insights
at Information, it records one trace per attempt, and setting that verbosity to Error stops it.
The plan's policy facets describe the trace.

**Health.** `GET /api/v1/model-pools/{id}/health?hours=` reads the pool's traces over the last 1 to
168 whole hours, 24 by default, up to the next hour. Only administrators can read it.

- For each pool model:
  - its calls;
  - how many succeeded, and how many were unavailable, because their last attempt was throttled
    or failed;
  - the rest, which got a client error;
  - how many were retried;
  - how many attempts the gateway answered itself, because the backend pool had no member left;
  - how many attempts couldn't be placed on a member;
  - and how many calls its overflow members answered successfully.
- For each member:
  - its attempts, and how many succeeded, were throttled (429), failed (a server error or no
    response), or got a client error;
  - the calls it answered, and the time of its last attempt;
  - and, for a member in a backend pool, the minutes in which its breaker would have tripped.
- An attempt is placed on a member by its backend, when that's the member's own: a linear
  member's, or a key member's. An attempt through a backend pool is placed by the host it called
  and, for the Azure OpenAI shape, the deployment in its path. When that doesn't name exactly one
  member, the attempt is unplaced.
- Overflow members are those a call reaches only once the others can't take it. In a linear pool,
  they're every member after the first. In a preferential pool, they're the priority 2 members and
  the key members. In a breaker pool, they're the key members. A drained member is never overflow.
- *Throttling* trips a breaker on one 429. *Throttling and errors* trips it on three 429s or server
  errors in a minute. The query counts the minutes in which a member's attempts met its pool's
  rule. That's an estimate: API Management's window rolls, and the query's minutes are fixed.
- A status says why there's nothing to show:
  - `notConfigured`: MOSAIC reads no gateway telemetry.
  - `notPublished`: the pool isn't on its gateway.
  - `noData`: no calls reached the pool in the range.
  - `accessDenied`: MOSAIC may not read the gateway's logs. The answer includes the command that
    grants Monitoring Reader.
  - `error`: the gateway is gone, or the query failed.
- Calls that reached a backend without writing a trace are counted apart. When no call carries a
  trace, the pool's policy predates it, and the answer says to apply the pool again.

The pool's page shows this in a *Health* card below its models, for the last hour, 6 hours,
24 hours, or 7 days.

**Drift.** After a successful apply, MOSAIC reads the pool's API policy and fragment back and
records each one's digest. Every run clears them when it starts, and so does an unpublish. If
they can't be read, MOSAIC records none, and the next plan doesn't compare them. A plan then adds
two kinds of warning:

- A resource MOSAIC created for the pool is missing. Someone removed it outside MOSAIC, and
  applying creates it again.
- The live API policy or fragment no longer matches its digest. Someone changed it after the last
  apply, and applying replaces those changes.

Backend URLs and API settings aren't compared, because every apply writes them again.

**Models offered twice.** For a pool the catalog shows, the pool's detail and its plans warn when
portal users would see one of its listed models twice on the gateway: the model's member
deployment is also published on its own, or another pool the catalog shows offers a listed model
with the same public name. Imported model APIs aren't compared.

**Pools that use an endpoint.** `GET /api/v1/model-endpoints/{id}/pools` lists the pools with
members on the endpoint, the deployments each one uses there, and, for a deployment also
published on its own, why portal users would see its model twice. The endpoint's page in the
console shows them, and names the pools on each deployment row.

**Suggested pools.** `GET /api/v1/model-pool-suggestions` proposes one pool per managed gateway,
vendor, and API shape.

- It names the models deployed on two or more endpoints the gateway can use, when no pool on the
  gateway uses any of their deployments yet.
- It names the gateway's pools that already serve that vendor through that shape.
- It leaves out observe-mode gateways, gateways that can't run any pool type, and deployments with
  no API shape.

The Pools page lists the suggestions. *Create pool* opens the editor with every deployment the
gateway can use already chosen. When a model's deployments run more than one version, the editor
names them, and the administrator allows mixed versions or removes deployments until one is left.

**Dashboard.** A *Pools* panel lists the published pools with a problem, worst first:

- active members that can't be used, named with the problem;
- a plan problem;
- an apply that failed or was rolled back, even on a pool not yet published.

It shows up to four pools, and three members of each, and links to each pool. It shows problems
only: a *not confirmed* member, such as one on Bedrock, isn't one. Health stays on each pool's
page, because each read is a Log Analytics query.

### Phases

1. **Pools on Azure members reached with the gateway's identity:**
   - capacity type and processing scope (already implemented);
   - the pool definition and the three pool types;
   - environment checks on every member;
   - plan, apply, and the reviewed unpublish;
   - the admin console.

   A pool is reachable only through its bootstrap subscription.
2. **Per-model access, cost, and budgets:**
   - `poolModel` entitlements and access requests, under a cost center;
   - one key per subject, pool, and cost center, created on request;
   - cost center limits and pooled quotas on pool models, and rechecks that cover pool grants;
   - the budget check and ADR 0019's traces in the pool's policy;
   - the model-first portal and the entitlements picker;
   - pool calls in the rollup, attributed by grant and priced per member, so Analytics, the usage
     report, and budgets include them.
3. **Members reached with a key:** first Azure endpoints registered with a key, then AWS Bedrock.
4. **Health and drift:**
   - a trace for each attempt that names the member;
   - a pool health view: how calls ended, throttling, breaker trips, and overflow;
   - the dashboard's *Pools* panel;
   - drift, shown on re-plan;
   - suggested pools, built from models deployed on two or more endpoints;
   - the pools that use each endpoint, and the warning about a model offered twice.

   See *Health and drift (phase 4)*.
5. **Later:** a model router pool type, on API Management's unified model API, once that's
   generally available.

### Verify on a real gateway

These behaviors decide details above. Unit tests cover the policy MOSAIC renders, but each of
these still needs a real gateway to confirm it.

Phase 1:

- Whether `retry` and `forward-request` work inside a policy fragment, which would let the backend
  section move out of the API policy.
- Whether a single backend with an open breaker answers 503 without calling the backend.
- How an exhausted backend pool's 503 can be told apart from a member's 503.
- Whether `retry` sees connection failures and timeouts, or only responses.
- `set-body` and `set-header` for each attempt, inside `retry` in the backend section.
- Setting a field in the caller's own text: what the caller and the log get when a check stops partway, and
  why one 10 MB request was refused. The rest was
  [confirmed on 23 December 2026](../verification.md#pools-and-us-only-models-that-set-a-field).
- `rewrite-uri` with deployment-path backend URLs for the Azure OpenAI shape, including the query
  string.
- Streaming through `retry` with `buffer-response="false"`.
- Whether API Management refuses to delete a backend that a pool still references.
- Whether `credentials.managedIdentity` on a member backend could replace the policy's
  authentication. The `2024-05-01` contract accepts it, but its published specification omits it.

Phase 2:

- Policy size with many subjects, models, and cost centers, against API Management's limit.
- Whether `ApiManagementGatewayLogs.BackendId` and `BackendUrl` name the member that served the
  final attempt when the backend is a pool. If they don't, the outbound policy traces the member's
  host itself.
- What `ApiManagementGatewayLlmLog`'s `ModelName` and `DeploymentName` carry when the policy
  rewrites the model for a member.
- That a call through two `llm-token-limit` policies, the grant's and the cost center's pooled
  quota on a pool model, counts against both. ADR 0022 lists the same check for publications.

Phase 3:

- `credentials.header` naming a Key Vault-backed named value, for key members. If it and
  `credentials.managedIdentity` both work, members that authenticate differently could share one
  backend pool.
- Whether an endpoint that gets both a bearer token and a key refuses the call. If it does, the
  policy must never send both.
- That `llm-token-limit`, `llm-emit-token-metric`, and `ApiManagementGatewayLlmLog` read the usage
  in a Bedrock response, streamed and not, on every tier that runs them.
- Whether API Management refuses a policy that names a named value that doesn't exist. After a
  governed apply that removes someone fails, MOSAIC first tries a policy for the planned members, and
  the run may not have created their named values. If it's refused, what was live goes back.
- Whether API Management takes back a backend's circuit breaker as it returned it. If it doesn't, and
  an apply that changed one fails, the old policy can't go back.
- That both Bedrock hosts accept the request the gateway forwards, with the member's key in
  `x-api-key` and its model ID in the body, streamed and not.

Phase 4:

- That a `trace` after `forward-request` inside `retry` runs once for each attempt.
- Whether a connection failure or timeout writes a trace, with `s=0`, or ends the call in
  `on-error` before the trace runs. If it's the latter, a member that can't be reached shows no
  failed attempts.
- Whether `context.Request.Url` names the member a backend pool chose, and whether its `Path`
  includes the backend URL's base path.
- That the trace's expression compiles on every tier that runs pools.
- How `TraceRecords` serializes a message: whether it escapes `/` as `\/`, as the query allows.
- That reading a policy or fragment back in `rawxml` returns the same text each time, so its
  digest only changes when someone changes it.

[docs/e2e/roadmap.md](../e2e/roadmap.md) tracks these as A19 and R15 to R18.

## Alternatives considered

- **Build on the unified model API.** It's in preview, and mixing vendors isn't wanted yet. It's
  the likely basis of a later model router pool type.
- **Native backend pools only.** They can't express a linear order without taking members out.
  They also can't route to members with different deployment names, or to Bedrock.
- **Policy-only routing for every type.** It gives up API Management's own balancing and breakers,
  and puts more logic into every request.
- **One grant per pool, with a list of allowed models.** Users ask for models, and each model
  needs its own approval and limits.
- **One subscription per model grant.** Keys are now created only on request, so this would mint
  fewer keys than it once would have. But a person who uses Opus and Sonnet through one endpoint
  would still switch keys to switch models.
- **One key per subject and pool, across cost centers.** A key charges its own grant's cost
  center (ADR 0022). A key spanning cost centers would need the header on every call, and one cost
  center's keys switch couldn't turn it off.
- **A `ModelApi` record per pool model.** A `ModelApi` stands for one API Management API, and
  every pool model shares one API.
- **Fold publications into pools.** Every existing caller's URL and key would change.
- **One member backend per endpoint, shared by its models.** A 429 from one deployment would take
  every model on that endpoint out of rotation.
- **Member backends shared across pools, so a deployment's breaker state is shared.** Ownership,
  plans, and rollback would then span pools. Instead, each pool owns its own member backends.
- **A label or environment of the pool's own.** A pool is served by exactly one gateway, so its
  own label would drift from the gateway's environment. ADR 0014 rejects a second label on
  imported model APIs for the same reason.

## Consequences

- People request, and are approved for, models, not deployments or regions. Every model they hold
  in a pool uses one endpoint. Every direct grant among them under one cost center uses one key.
- Administrators can spread a model over deployments in several regions, fail over on throttling,
  and put provisioned capacity first, without writing policy.
- Resilience costs latency:
  - Each cascading failure adds another round trip.
  - In a linear pool, a saturated first member adds one to every request.
- Balancing and breakers are approximate on gateways with several units or regions, because each
  gateway instance keeps its own state.
- Balancing Foundry Models or Anthropic Messages deployments requires them to share a deployment
  name. Some may have to be redeployed under a new name.
- Stateful APIs, including the Responses API, can't be pooled.
- A pool writes more API Management resources than a publication: a backend for each member and
  for each backend pool, and more policy. The plan lists all of them.
- For pools, ADR 0011's one key per grant becomes one key per subject, pool, and cost center.
  Rotating or deleting it affects every model the subject holds in that pool under that cost
  center.
- A capacity badge tells users something about the organization's capacity purchases. Pools show
  it by default, and an administrator can hide it.
- A pool is in its gateway's environment. Serving a model in two environments takes two pools, on
  two gateways.
- An endpoint can't be re-classified into an environment its gateway can't front while an applied
  pool member uses it. Draining the member and applying frees the endpoint.
- Pricing a pool's calls depends on the gateway's logs naming the member that served each call.
  Calls MOSAIC can't map stay unpriced, so a cost center's spend, and the budget that compares it,
  can run low until they're mapped. Reports say how many calls they left out.
- "Pool" now means two things in MOSAIC: a model pool, and a cost center's pooled quota. The code
  and the console keep the names apart.
- Every attempt a pool makes writes a trace, so retries add rows to the gateway's logs. A gateway
  that also logs to Application Insights at Information records them there as well.

Known limitations:

- **Breaker state is per pool, not per deployment.** Two pools that share a deployment don't
  share trips.
- **One vendor per pool.** GPT deployments on Azure OpenAI accounts and on AI Services accounts
  can't share a pool yet, because ADR 0012 gives them different shapes. Letting a pool use the
  Azure OpenAI shape for AI Services members is a follow-up.
- **No region-aware routing** on gateways deployed to several regions.
- **A caller in more than 200 groups needs a direct grant**, because the token then carries no
  `groups` claim (ADR 0016).
- **The `x-ms-spillover-deployment` gap is closed for pools only.** It's still open for
  publications.
- **Members reached with a key aren't balanced** unless backend credentials prove to work. Until
  then each is a target on its own, tried in order after the balanced targets.
- **Users can't be told a model may be served outside Azure.** A pool hides its members, so the
  portal can't say that AWS may process a request. Only the administrator sees the plan's warning.
- **A Bedrock key isn't checked until it's used.** Registering or publishing never sends it to AWS.
  [ADR 0050](0050-bedrock-key-renewal.md) adds a check on `bedrock-mantle` hosts. On other hosts a
  wrong key shows only as failed calls.
- **Health lags and estimates.** Logs take a few minutes to arrive, so the newest calls are
  missing. Breaker trips are counted in fixed minutes, not API Management's rolling window.
- **Some attempts can't be placed.** An attempt through a backend pool is placed by the host it
  called. When several of a model's members share a host and the path doesn't name the
  deployment, as it does for Azure OpenAI, the attempt is unplaced.
- **Drift shows only on re-plan,** and doesn't cover backends or API settings.
- **The offered-twice warning ignores imported model APIs.**
- **Suggestions need two endpoints.** A model deployed on one endpoint, or a gateway in observe
  mode, gets none.
- **The dashboard shows problems, not health.** A pool whose members throttle often, but can all
  be used, isn't listed there.
