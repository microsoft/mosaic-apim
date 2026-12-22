# MOSAIC workflows

[Documentation](README.md) | [Architecture](architecture.md) | [FAQ](faq.md)

The diagrams distinguish **saved intent**, **applied gateway configuration**, and **asynchronous
feedback**. Moving through one does not automatically complete the others.

- [Onboard and publish a model](#onboard-and-publish-a-model)
- [Discover a new model version](#discover-a-new-model-version)
- [Set up an Entra-backed cost center](#set-up-an-entra-backed-cost-center)
- [Inherit Automatic access](#inherit-automatic-access)
- [Request access and make it effective](#request-access-and-make-it-effective)
- [Ask for a budget change](#ask-for-a-budget-change)
- [Runtime call with an Entra security-group grant](#runtime-call-with-an-entra-security-group-grant)
- [Remove a member and finish credential revocation](#remove-a-member-and-finish-credential-revocation)
- [Usage, pricing, and dollar-budget feedback](#usage-pricing-and-dollar-budget-feedback)
- [Route a model through a pool](#route-a-model-through-a-pool)

## Onboard and publish a model

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-onboard-publish-dark.png">
  <img src="images/diagrams/workflow-onboard-publish.png" width="100%" alt="Onboard and publish a model in eight steps. Observe and save intent, with no gateway change: 1 register the gateway and model endpoint, 2 verify access and sync the inventory, 3 check cloud, environment, API shape and runtime readiness, 4 save publication intent. Review and apply: 5 generate a deterministic plan and review its impact, 6 apply explicitly on a gateway in manage mode, 7 record per-step results and applied resources, 8 configure grants and apply access changes.">
</picture>

MOSAIC needs control-plane permission to observe or change resources; the gateway separately needs
a network path and suitable credential/identity permissions to call the backend. A successful
inventory read is not proof of runtime inference access.

Import/adoption records existing APIs without taking over their policies. Optional creation of a
new Azure model deployment requires endpoint opt-in, permission/quota checks, and its own explicit
billing-aware review; it does not complete publication, grants, or pool membership.

See [gateways](gateways.md), [model endpoints](model-endpoints.md), and [model publishing](model-publishing.md).

## Discover a new model version

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-model-discovery-dark.png">
  <img src="images/diagrams/workflow-model-discovery.png" width="100%" alt="Discover a new model version. Discover and draft, with nothing changed in Azure, on a gateway or in access: 1 read the account's model catalog and deployments, 2 compare with the last complete read, 3 review a version's catalog, deployment, publication and access, 4 save a draft with an environment, gateway and cost centers. Act on it later, each with its own review: 5 deploy in Azure, 6 plan and explicitly apply the publication on a gateway, 7 grant access for each cost center that should call it.">
</picture>

Discovery reads one registered Azure account when an administrator asks. A listed version isn't a
deployment, and a deployment isn't access. A draft records intent only, so steps 5 to 7 are done
separately. A model can serve several cost centers, and publishing it needs none.

See [model endpoints](model-endpoints.md#discover-model-changes) and the
[walkthrough](walkthroughs/new-model-version.md).

## Onboard new models by policy

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-model-onboarding-dark.png">
  <img src="images/diagrams/workflow-model-onboarding.png" width="100%" alt="Onboard a new model. 1 A scheduled check reads the account's catalog. 2 Something new becomes an event, and administrators are told. 3 A policy that covers it prepares a plan from live quota, price and permission. The plan then goes one of two ways: 4 an administrator approves it, or 5 an automatic policy starts it when every safety limit is met. Either way MOSAIC checks again, then 6 creates the deployment in Azure and 7 publishes it on a gateway or adds it to a pool. 8 Giving a cost center access stays a separate step.">
</picture>

Watching and automatic deployment are separate switches, and both start off. A plan whose facts have
changed is never applied: MOSAIC shows the new one instead. An automatic policy that isn't sure hands
its plan to a person. Existing deployments are never changed.

See [Onboard new models](model-onboarding.md) and the
[walkthrough](walkthroughs/onboard-new-models.md).

## Set up an Entra-backed cost center

This is the custom-center workflow. General is exempt from the mandatory group; Government
offerings are not available in the new workflow.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-cost-center-setup-dark.png">
  <img src="images/diagrams/workflow-cost-center-setup.png" width="100%" alt="Set up an Entra-backed cost center. An optional portal request goes to an administrator, who chooses group setup and opts in to any requester addition; the center is saved before any external creation. Group setup choice: attach existing (acknowledge that real-group changes may affect other applications, then verify), create with MOSAIC (if creation consent is available, persist the operation and create an assigned security group with the API as owner; a verified identity goes to verification, an unknown or timeout outcome is retained and reconciled without blind re-creation), or finish setup later. Verification checks group identity, type and exclusive center binding; a verified binding leads to reading Entra members, choosing exact-resource modes and limits, and reviewing and applying gateway plans. No consent, denied or failed creation, finishing later, or an unsupported or conflicting group leaves the center setup-required with guidance.">
</picture>

An approved center request links to one saved center even when setup is incomplete. It does not
silently add the requester, create resource grants, or prove gateway readiness. A verified group
without membership-write consent has a read-only Members view, not an unverified binding.
Setup/capability checks are read-only; they do not create or delete sacrificial groups.
The direct member listing uses the Graph beta workaround for service principals missing from v1.0.
That preview listing dependency is not production-supported; APIM's stable JWT group-claim path
is separate. No live interoperability is established by these diagrams or fictional adapters.

See [center setup and recovery](cost-centers.md#set-up-cost-centers) and
[optional directory consent](deployment.md#optional-cost-center-group-management).

## Inherit Automatic access

Automatic is a resource mode, **not scheduled approval of personal requests**. It requires
caller-side Entra token support on the exact publication; a backend API key does not prevent it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-inherit-automatic-dark.png">
  <img src="images/diagrams/sequence-inherit-automatic.png" width="100%" alt="Sequence for inheriting Automatic access, between the administrator, MOSAIC API, Microsoft Graph, Microsoft Entra ID, the APIM gateway and a member. 1 the administrator sets the exact resource to Automatic under a verified center; 2 the API saves one managed center-group grant; 3 the administrator reviews and applies the plan; 4 the API installs the stable group grant and limits on APIM. Resource configuration needs an apply, and membership lists are not policy identity. 5 the administrator adds a direct member with optional consent; 6 the API adds the relationship to the verified bound group in Graph; 7 Graph returns the directory result; 8 the API reports the directory updated with token refresh pending. Adding a member creates no per-user Automatic grant and makes zero APIM management writes. 9 the member acquires a runtime token after propagation; 10 Entra returns the invocation permission and center group claim; 11 the member calls APIM with the JWT and optional center selector; 12 APIM validates the token and requires the center group and applied grant; 13 APIM returns an authorized result or an explicit refusal.">
</picture>

The sequence shows a successful directory write, not a guarantee of immediate claims. Failed or
unknown operations remain visible. Inherited access gives no group key or automatically generated
personal key. Explicit individual keys remain a separate eligible-grant path where enabled.

See [resource modes](cost-centers.md#resource-access-modes) and [keys](cost-centers.md#keys).

## Request access and make it effective

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-request-access-dark.png">
  <img src="images/diagrams/sequence-request-access.png" width="100%" alt="Sequence for requesting access and making it effective, between a person, the end-user portal, MOSAIC API, Cosmos DB, an administrator and the APIM gateway. 1 the person chooses an exact Request-only offering and eligible center; 2 the portal resolves the applicable versioned questions; 3 the API returns the fields and an opaque context revision; 4 the person answers and reviews, if configured; 5 the portal submits with the reviewed revision and answers; 6 the API verifies center setup, membership, resource mode and availability; 7 rejects a stale schema or invalid answers; 8 saves the request and immutable evidence in Cosmos DB. 9 the administrator reviews evidence and grant limits and confirms approval; 10 the API rechecks eligibility and mode; 11 saves linked individual grant intent. Approval alone changes no gateway policy. 12 the administrator reviews the plan and applies it; 13 the API writes reviewed authorization and limits to APIM; 14 records the result and trusted binding. 15 the person opens the applied connection details; 16 calls APIM with a membership-bearing runtime token or a separately allowed individual key.">
</picture>

A scheduled approval policy can replace the manual resource approval step only for existing
no-form requests, not the gateway apply. Phase-1 form-bearing requests explicitly require a person;
automatic preview/execution reports that their answers were not evaluated.
It still creates an individual grant and is different from a center's Automatic resource mode.
The offering, environment, and cost center remain explicit even when the portal groups visually
similar models. Not available blocks new requests/grants server-side. Security-group grants are
token-only; direct model grants can allow tokens, keys, or both according to resource and center
settings. For a custom center, an individual token grant still requires its group claim.
Default-center preferences are not membership. Government's separate key-only workflow is unchanged
and is excluded from these new center modes.

Administrator authoring uses Questions, Applicability, and Publish. The requester uses Offering,
Questions, and Review; form-bearing single/bulk approvals use Evidence, Grant, and Confirm.
Next/Back are draft navigation, never publication, submission, approval, or gateway apply.
Review shows the selected option labels and any write-in before submission. Later schema
publication does not rewrite a recorded request. A charge reference remains
informational, and self-reported answers establish no permission. See
[governance questions](access.md#governance-questions-on-access-requests) for bounds, privacy,
stale recovery, and the compatible-writer rollout boundary.

For an MCP server that calls a model, authorize two independent legs: the client's grant to the
MCP server and the server identity's grant to the model. One grant does not authorize the other.

See [grants](access.md), [approvals](approvals-and-notifications.md), and
[MCP servers that call models](mcp-servers-that-call-models.md).

## Ask for a budget change

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-contact-budget-change-dark.png">
  <img src="images/diagrams/sequence-contact-budget-change.png" width="100%" alt="Sequence for asking for a budget change, between a cost center's contact, the end-user portal, MOSAIC API, Cosmos DB and an administrator. 1 the contact opens the cost center and asks for an amount; 2 the portal submits the change and the reason; 3 the API checks that they are this center's contact right now; 4 saves the request and today's value in Cosmos DB, with one open request per budget. The budget hasn't changed. 5 the administrator gets a notice with a link to this request; 6 signs in and reviews it against today's budget; 7 approves at this amount or another; 8 the API refuses if the request or the budget changed since; 9 records the decision, who made it and why; 10 saves the budget once, as the administrator; 11 records it as applied, or why it wasn't. 12 the contact gets a notice of the decision with a link, and the portal shows whether it was applied.">
</picture>

A cost center's contact can ask, and only an administrator can change. The decision is saved before the
budget is, so a failed apply leaves an approved request marked **not applied yet** rather than a lost or
repeated change. Requests about other settings stop at the decision, because an administrator makes
those by hand. See [what a contact can see and ask for](cost-centers.md#what-a-contact-can-see-and-ask-for).

## Runtime call with an Entra security-group grant

This is the commercial token path. No directory lookup occurs during the inference call.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-runtime-group-grant-dark.png">
  <img src="images/diagrams/sequence-runtime-group-grant.png" width="100%" alt="Sequence for a runtime call with an Entra security-group grant, between the person or application, Microsoft Entra ID, the APIM gateway and the model backend. 1 the caller requests a token for the runtime audience; 2 Entra returns a signed token with the invocation permission and group IDs; 3 the caller sends the token and an optional cost-center selector to APIM. APIM then, on its own: 4 validates issuer, signature, audience, tenant and time, using Entra's public metadata and signing keys rather than Graph membership reads; 5 checks scope or app role and selects the applied grant; 6 requires the custom-center group claim, even for an individual token grant; 7 checks the blocked center and native request and token limits. If authorized and within limits: 8 forwards to the model with the backend identity or key, 9 receives the response, 10 returns it with remaining-limit headers. Otherwise: 11 refuses without forwarding to the model.">
</picture>

The backend credential is separate from the caller's token. APIM compares group **object IDs**
from the validated JWT; it does not ask MOSAIC or Graph to resolve names or membership.
Invocation scopes/app roles and the resource grant are both required. App/agent callers need
their application role directly or through supported blueprint inheritance.

Existing token claims can outlive a membership change. A group-overage token cannot prove the
required custom-center membership; a direct token grant does not bypass that check. General
retains its exempt direct-token path. An enabled eligible direct grant wins over group grants
within the selected center; group counters are per member.

See [identity boundaries](architecture.md#which-identity-needs-which-access) and
[Entra calls](call-models-with-entra-tokens.md).

## Remove a member and finish credential revocation

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-remove-member-dark.png">
  <img src="images/diagrams/sequence-remove-member.png" width="100%" alt="Sequence for removing a member and finishing credential revocation, between the administrator, MOSAIC API, Microsoft Graph, Microsoft Entra ID, the APIM gateway and a caller. 1 the administrator removes a direct center-group member; 2 the API deletes only the membership relationship in Graph. If the directory is updated: 3 Graph confirms the relationship removed; 4 the API reports the directory updated with propagation and key follow-up remaining. Issued tokens keep their claims until they expire, usually 60 to 90 minutes for people and about 24 hours with managed-identity caching. 5 the caller acquires a token after propagation or cache refresh; 6 Entra returns a token without the center group claim; 7 the caller presents it to APIM; 8 APIM denies custom-center JWT access, even with an individual grant. 9 the API identifies affected individual grants and keys and retains incomplete rechecks; 10 reports individual-key revocation pending review; 11 the administrator rechecks eligibility and reviews the revoke and apply; 12 the API applies the affected grant and key changes to APIM. Removing a member neither rebuilds the Automatic grant nor revokes an existing key. If the removal is denied, throttled, failed or unknown: 13 Graph returns the failure or uncertain result; 14 the API reports it not confirmed removed and keeps the operation and recovery guidance.">
</picture>

The relevant delay after removal is the token's **remaining** lifetime, plus directory/cache
behavior, not a universal 90-minute window. There is no immediate
JWT invalidation or CAE promise for this path.

If membership changed outside MOSAIC, explicitly recheck individual-key eligibility and finish
revoke/apply. There is no directory watcher to discover and revoke keys automatically. Removing
one direct relationship also does not remove a separate inherited membership path.

See [removal and credentials](cost-centers.md#removing-a-member).

## Usage, pricing, and dollar-budget feedback

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-usage-budgets-dark.png">
  <img src="images/diagrams/workflow-usage-budgets.png" width="100%" alt="Usage, pricing and dollar-budget feedback: 1 APIM handles calls and native limits, 2 Log Analytics ingests gateway and LLM logs, 3 usage rolls up into daily and monthly Cosmos DB rollups every 15 minutes by default, 4 measured usage is priced with sourced, dated prices and feeds the dashboard, analytics and portal, 5 a background job checks dollar budgets and sends configured alerts, 6 a cost-center budget set to block triggers an audited blocked-list update on managed gateways, so callers in a blocked center are refused. Blocking trails usage by 15 to 30 minutes and can overshoot.">
</picture>

The remaining-quota response header comes from APIM's native counter, **not this pipeline**.
The pipeline supplies reporting, price estimates, forecasts, and dollar-budget decisions.
Monthly dollar budgets aggregate gateways; pooled native quotas remain gateway-scoped.

Dollar-budget blocking normally trails usage by 15-30 minutes and can overshoot. Missing prices,
ingestion delay, worker downtime, or failed blocked-list updates weaken the protection. An
organization budget only warns. Alerts additionally depend on enabled workers, recipient
preferences, and provider readiness; saved settings do not prove delivery.

See [usage analytics](usage-analytics.md), [pricing](pricing.md), [budgets](budgets-and-alerts.md),
and [notification readiness](approvals-and-notifications.md).

## Route a model through a pool

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-pool-routing-dark.png">
  <img src="images/diagrams/workflow-pool-routing.png" width="100%" alt="Route a model through a pool: 1 the caller calls the pool API with the model name, 2 APIM authorizes the exact pool model and cost center, then the configured pool mode chooses how: A breaker uses weighted native APIM backends and circuit breakers, B preferential uses provisioned capacity first with pay-as-you-go overflow, C linear tries the first member on each request then fails over in order. 3 an eligible backend is attempted, and 4 the result returns to the caller with attempt telemetry recorded.">
</picture>

The caller sees the pool's model name and base URL, not its deployment topology. Pools do not
relax cloud, environment, API-shape, or readiness checks, and their models retain separate grants
and limits. Native breakers do not apply uniformly to every member: key-authenticated targets
are separately attempted, and linear pools do not use breakers.

This diagram summarizes routing choices, not a guarantee of successful failover. Breaker behavior,
retryable responses, token-metering support, and excluded APIs are described in [model pools](model-pools.md).
