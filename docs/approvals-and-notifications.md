# Approvals and notifications

MOSAIC separates an approval, directory membership, gateway enforcement, and communication about
them. A resource approval creates desired grant intent. An administrator still reviews and applies the resource's gateway
plan before the new access is usable. A sent notification does not change that boundary.

## Resource requests and cost-center requests

These are different request kinds. A resource request names one exact Request-only model,
pool-model offering, or MCP server under an eligible center. A custom center requires its
verified Entra group; tenant/personal defaults and the cost-center header do not establish
membership. Approval rechecks setup, current eligibility, mode, publication availability, and
limits. Not available is enforced server-side, not merely hidden in the portal.

An administrator can publish a bounded [governance request form](access.md#governance-questions-on-access-requests).
The selected exact offering and environment resolve its applicable questions. The requester uses
Offering, Questions, and Review; server validation and an atomic schema-revision guard determine
what can be recorded. Existing optional justification and eligible cost-center selection remain
separate. A typed charge reference or self-reported acknowledgment is not authorization.

Selected detail and **My requests** display an immutable submitted schema/answer snapshot, not
today's active form. Choice evidence shows the original selected labels and any Other write-in.
Single/bulk review of form-bearing requests uses Evidence, Grant, and Confirm;
Next and Back never create a grant or reset edited limits. Only final approval mutates intent.
Request lists and notifications contain no new answer text.

A cost-center creation request collects a proposed name, purpose/justification, and optional
existing group object ID, without granting the requester directory-wide search/write permissions.
It has its own queue/count/status/notification links rather than a fabricated model entitlement.
The administrator uses the center setup workspace, may use or ignore the group suggestion, and
explicitly chooses initial members.

Approving a center request links to exactly one saved center, even if directory setup fails or
remains incomplete. Retry/recovery must reuse that center and reconcile uncertain group creation,
not create duplicates. Neither requester membership nor resource access is implied by approval.
A notification distinguishes approved-but-setup-required from configured membership and
from an applied resource grant. See [cost-center requests](cost-centers.md#request-a-cost-center).

A **cost-center membership request** asks to join an existing administrator-published center.
It is not a resource request or a proposal for a second center. Users initiate it from
**My cost centers** and track it in **My requests**. Administrators explicitly review the
real Entra-group effect before approving, or deny with a note. Direct administrator additions
remain available independently.

The decision commits before the directory addition. Approval does not claim membership success:
pending, failed, and unknown directory outcomes remain visible with recovery guidance. A retry
uses the same retained operation; an uncertain addition must be reconciled instead of blindly
replayed. Directory-confirmed membership can still need propagation and a fresh token before
Automatic access works. Joining does not create keys or individual resource grants.

Queue totals, type filters, exact request links, personal notifications, and administrator
notifications distinguish every request kind. Membership decisions are manual; scheduled
resource approval policies, advisory AI, and bulk resource approval do not approve joins.
See [self-service settings](cost-centers.md#my-cost-centers-and-self-service-settings) for
persisted switches and opt-in discovery.

A **cost-center change request** comes from a cost center's contact, not from someone who wants
access. It proposes a budget amount or describes another setting. Only an administrator decides it,
one at a time; policies, AI and bulk approval don't touch it. Approving a budget change applies it. If
applying fails, the request stays in Pending, marked **Not applied yet**, until an administrator
applies it again or closes it. See [ask for a budget change](workflows.md#ask-for-a-budget-change).

## Automatic inheritance is not scheduled approval

A center's Automatic mode creates one stable group grant per exact resource using JWTs, with no
per-member automatic entitlements or APIM policy writes when membership changes. It requires
caller-side token support and a reviewed apply for the group grant. The portal distinguishes this
inherited access from individual approval.

Approval policies below operate on eligible individual resource requests; they neither replace
administrator group setup nor silently add a requester to Entra. Request-only approvals remain
individual and require gateway apply. Individual tokens still require a custom center's group
claim; explicit individual keys remain separate where resource and center permit them.
Government offerings are excluded from the new center workflow.

## Approve several requests

For resource access, select explicit requests in **Entitlements**, then review the batch. A submission contains at
most 100 requests; it is not a live "approve everything matching this filter" query. Review each
request's resource, current environment, cost center, effective limits, and blockers.

Shared and individual overrides include an absolute call quota and UTC calendar period separately
from the short call-rate window and token quota. The decision summary keeps inherited and proposed
limits distinct. Editing shared fields only changes the local draft; **Apply limits to compatible
selection** affects included requests, and approval remains a separate explicit action.

Do not treat a cost-center creation or membership request as an item in a resource-grant batch
or feed it to a model/MCP approval template. Their reviews configure a center or change directory
membership, not an entitlement.

Execution validates every request again. One request's conflict does not undo another's approval.
Keep successful results and retry only unresolved items. Repeating an already approved request
converges on its existing winning grant; it must not create another grant or decision.

An environment move needs explicit human confirmation. Requests that were withdrawn, denied,
changed, or made ineligible must be reviewed, not silently replaced with a different scope.

For a batch containing recorded governance forms, Evidence shows each request's original answers,
Grant retains the existing shared/per-request controls, and Confirm summarizes each independent
grant. The request's snapshot is part of the existing approval-context fingerprint; publishing a
new form does not stale the unchanged historical request. Successful items, explicit limits,
and unchanged-input retries retain their existing semantics.

## Approval policies

Policies are explicit administrator-authored rules, disabled by default. They combine structured
environment/resource/cost-center conditions, optional checks on form answers, a bounded grant template, minimum request age, and
weekly local-time approval windows. Preview a rule against pending requests before enabling it.
The persistent evaluator starts paused. After verifying hosting and reviewing the rules, an
administrator must explicitly resume it; the environment switch never resumes it automatically.

The bounded template uses the same quota controls as manual approval and preserves saved quotas
and counter metadata on unrelated edits. A wildcard template does not claim universal gateway
support: each concrete request is revalidated during preview and approval. Weekly approval windows
use the configured local time zone; a Weekly call quota instead starts Monday at 00:00 UTC.

- Choose an IANA time zone, such as `Europe/London`; the default is `UTC`. Minimum waiting time
  is elapsed time from the original UTC request timestamp, not a local clock calculation.
- Production requires explicit production opt-in. Unclassified resources, environment moves,
  unavailable eligibility evidence, and incompatible matching policies remain manual.
- A missed window does not authorize approval outside it. Disabling or revising a rule invalidates
  older evaluations. Pausing the evaluator stops future evaluations, not already committed grants.
- The decision records the policy and revision and attributes the system evaluator. It never
  impersonates the rule's author or applies a gateway plan.
- A policy that checks no answers never approves a request that has them. Those requests return
  `manualGovernanceReviewRequired` and wait for a person, even if the form is later disabled.
- While the evaluator is paused, no policy approves anything, even one that is on.

### Set up a policy

Open **Entitlements > Approval policies** and select **New approval policy**, or select a policy and
then **Edit policy**. The page describes the policy in plain sentences, one row for each part:

| Row | What it sets |
| --- | --- |
| **Which requests** | Environments, what people can ask for, specific items, and cost centers. Production needs its own confirmation. |
| **Which answers are OK** | The form answers the policy accepts. See [Check form answers](#check-form-answers). |
| **What they get** | Limits, the cost center charged, and a note. At least one limit is required. |
| **When it runs** | Approval hours, time zone, and how long to wait first |
| **Preview** | What the policy would do with the requests waiting now |

**Edit** opens one row in a pop-up. **Done** keeps the change on the page, and **Save** saves the
policy. The switch at the top turns the policy on: it shows the whole policy and asks you to confirm.
If you change a policy that's on, saving asks again.

### Check form answers

A policy can check a request's [form answers](access.md#governance-questions-on-access-requests) and
approve it only when every answer you check is OK. This narrows the policy. The other conditions
still apply, and their blockers come first.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-answer-approval-dark.png">
  <img src="images/diagrams/workflow-answer-approval.png" width="100%" alt="Approve an access request from its form answers. A request with answers recorded on one form version goes through three checks. First: is it in scope, eligible, and is production allowed? Second: can the checked answers be read? Third: is every checked answer accepted, within approval hours? If all are yes, MOSAIC saves the grant and what was checked, and an administrator reviews and applies the plan as a separate step. If a check fails, or a checked answer is missing, typed in, or from another form version, the request stays pending and a person decides.">
</picture>

| Question type | The answer is OK when |
| --- | --- |
| Single choice | They picked an option you marked OK |
| Multiple choice | They picked only options you marked OK |
| Acknowledgment | They ticked the box. This is their own statement, not proof. |

A policy can't check text questions. It can approve a request without anyone reading what was typed
there, so if a text answer matters to the decision, don't let a policy approve those requests. The
request waits for a person when:

- it has no form answers;
- a checked question wasn't asked or wasn't answered;
- someone typed their own answer under **Other** to a checked question;
- the answers were recorded on a different version of the form.

**When the form changes, recheck the policy.** A policy checks one version of the form. After you
publish a new version, requests sent on it wait for a person, and the policy shows a warning. Open
**Which answers are OK**, select **Use the new form**, look over each question, and save. Checks
carry over only where the question, its help text, and its options didn't change.

**Preview** lists each waiting request with the result and the reason. It covers up to 100 requests
and approves nothing.

When a policy approves a request, the request's page says **Approved automatically**, names the
policy, and lists the answers it checked and the options it accepts. The form version and policy
revision are under **Technical details**. A request someone else decided, or one from before this
feature, has no such list.

A cost center's contacts have [their own authority](cost-centers.md#delegated-cost-center-review).
Before enabling a required form, deploy compatible API/worker readers and admission writers;
an old writer that ignores the form is unsafe even before any populated snapshot exists.
See the [upgrade boundary](access.md#governance-questions-on-access-requests).

## AI approval assistance

AI supplies a recommendation, not an approval or denial. An administrator chooses an existing
MOSAIC-governed model and configures MOSAIC's dedicated caller grant and cost center. Model calls
pass through that model's APIM endpoint and its existing authorization, quotas, and budget.
There is no direct-backend bypass and no reuse of a requester's runtime credential.

Use the setup checks to verify the caller identity and application role, grant, cost-center
membership, required cost-center header, applied model plan, supported operation, and response
contract. An explicit model test is an operator action with possible model cost; opening Settings
does not invoke a model. Missing prerequisites leave human review available.

Recommendations show their model, generation time, evidence, uncertainty, and deterministic
blockers. Request justification is untrusted input. A recommendation cannot invoke tools, change
limits, send messages, create a policy, or mutate a decision. Changed request/context/settings
invalidate older recommendations.

Structured governance question text and answers are not added to AI evidence.
The reviewer sees that exclusion and must inspect the recorded answers themselves. Existing
advisory evidence, including optional justification, retains its current allowlist. No question
or answer is copied into notification delivery, audit/log payloads, or a new answer export.

The same configured model can also [summarise a new model](model-onboarding.md#the-ai-summary) for the
administrator reviewing its onboarding plan. That call has its own instructions and answer format, and
sees no access request.

## Choose personal notifications

Administrators and portal users have separate preferences, even when the same person has both
roles. Configure request changes, access changes, operational issues where authorized, usage and
budgets, and integration health independently. [New models and their plans](model-onboarding.md#notifications-and-audit)
come under operational issues.

In-app notifications start on. Email, private Teams, and recurring summaries start off. For each
available external channel, choose off, immediate, or an explicitly scheduled digest. Set the
time zone, delivery time, quiet hours, enabled summary periods, thresholds, and repeat cooldown.
Changing notification thresholds never changes a grant's actual quota or a budget's amount.

The inbox's read state is separate from the underlying request or incident. Reading an approval
message does not apply access; marking a failure read does not resolve the failure. Links require
sign-in and current authorization. A removed grant must not leave access to another person's
usage through an old message.

Delivery rechecks current eligibility and preferences before sending. A changed preference can
suppress work not yet accepted by a provider; it cannot recall a message already accepted.
Unavailable channels explain their missing prerequisites rather than silently forwarding content.

### Notices to cost-center contacts

When someone asks to join a cost center, or for a resource under it, its contacts are told that it
needs their review. Administrators still get their own notice, and a cost center without contacts
leaves the review to them. The person who asked is never told to review their own request.

- **Where:** the portal inbox at once. Email and private Teams follow each contact's own **Access
  requests** preference, which starts off. The contact's page reminds them.
- **The link** opens the exact request in the portal. Someone signed out signs in first and then lands
  on it. The page checks that they're the cost center's contact, and nothing can be decided from the
  message itself.
- **Afterwards:** the requester and administrators are told the outcome, and whether a contact made the
  decision. For a change request, administrators are told when it's asked, and the cost center's
  contacts when it's decided.
- **Removing a contact** drops messages still waiting to be sent to them and blanks the ones already in
  their inbox. Someone made a contact later sees waiting requests in their queue, without a notice.

## Administrator routing

Shared routes choose categories, channels, cadence, and selected administrators or all actual
MOSAIC administrators. All-admin discovery reads the API enterprise application's app-role
assignments, not just people who previously signed into MOSAIC. It needs Graph application-read
and directory/group-read permissions.

Users directly assigned to the Admin role and direct user members of a role-assigned group are
eligible. Nested-group membership does not inherit an enterprise application's group assignment.
Incomplete discovery is not a complete administrator roster: resolve the missing permissions or
explicitly configure a smaller selected-administrator route.

Personal opt-outs apply to personal delivery. They do not turn off an independently configured
shared admin Teams route. Personal request and usage details never fall back to a shared channel.
Email uses a usable directory-backed mailbox, not a fabricated address or guest UPN. Legacy
explicit budget recipient addresses remain a separate, deliberately configured audience.

### Notices about new models

Once [noticing new models](model-adoption.md#turn-it-on) is on, administrators get these. They have no link, because held
models have no page yet.

| Notice | When |
| --- | --- |
| **A new model needs your review** | Cost centers' rules matched a new model. One notice for each model, with how many cost centers hold it and how many are blocked |
| **A new model was added to a cost center** | An administrator approved it. It says when a gateway plan still has to be applied |

## Channels and functional checks

**Settings** separates saved channel configuration, routing, delivery health, and AI setup.
Readiness reports distinguish disabled, missing configuration, needs action, checking, verified,
degraded, failed, and unknown. A saved endpoint or app ID alone is not proof of functionality.
Read-only checks do not send messages or mutate Azure, Entra, Teams, or gateway resources.

| Channel or prerequisite | Setup and evidence |
| --- | --- |
| In-app | Reachable notification storage and an authenticated, self-scoped inbox. Use Cosmos for durable records; local memory is lost at restart. |
| Email | Select an Exchange Online mailbox; an Exchange administrator grants mailbox-scoped Application Mail.Send to the API managed identity. Check runtime identity, enable the channel, and explicitly send a test. The budget-email switch is separate. See [setup and remediation](notification-setup.md#microsoft-graph-email). |
| Admin shared Teams | Save an approved Teams Workflow in Key Vault, arrange owner/co-owner and Teams connection, enable a matching admin route, then use Check access and Send test. Read-only secret/URL checks cannot verify downstream execution; inspect Workflow run history and receipt. |
| Private Teams | Configure the exact single-tenant bot identity, authenticated callback and approved personal app. Check access acquires a runtime Bot Connector token without sending; installation, persona opt-in and an explicit self-test are separate. Uninstalled or blocked apps need repair; no shared-channel fallback is used. |
| Recipients | Resolve actual role assignments and directory contacts. Grant missing read permissions externally; a health check does not grant consent. |
| Scheduling | Keep at least one API instance awake and inspect current successful worker heartbeats and backlog. App Service Always On or a minimum running replica is required for reliable in-process timing. |
| Usage | Configure gateway telemetry, Log Analytics read access, successful rollups, and pricing coverage. Use the gateway's existing Telemetry checks and explicit diagnostic/apply workflows. |

An email/Teams HTTP success means **provider accepted**, not confirmed recipient delivery or
reading. Transient and uncertain outcomes retry automatically within finite attempt limits;
delivery takes priority over avoiding duplicates. Exhausted uncertainty stays indeterminate,
and manual retry needs no duplicate-risk acknowledgement. Webhook URLs and bot credentials are
secrets, not settings to expose in screenshots, audit payloads, or browser responses.

[Notification setup](notification-setup.md) explains the administrator responsibilities,
supported deployment settings, diagnostic boundaries and corrective actions for all three paths.
Checks and explicit tests are separate actions; saving settings never sends a message.

## Usage, limits, and summaries

Daily, weekly, and monthly summaries cover completed calendar periods in the preference's time
zone. Durable UTC window identities avoid duplicate local-clock deliveries, including daylight
saving transitions. Downtime is handled as a labeled catch-up rather than one message for every
missed timer tick.

Personal summaries use the portal's own caller attribution. A shared cost-center budget or
pooled quota is labeled shared; it is not a fabricated personal dollar allowance. Unpriced usage
is unknown cost, not zero. Missing or stale telemetry is incomplete evidence, not a healthy
remaining balance.

Threshold alerts use actual supported finite counters and reset periods, normally at 80% and
100% unless changed in preferences. Incidents and cooldowns prevent repeated messages on every
poll. Delayed daily rollups cannot provide precise live RPM/TPM remaining warnings; unsupported
real-time checks must say so. Notification preferences never add daily or weekly budget
enforcement: existing dollar budgets remain monthly and reset at the UTC calendar month.

## Hosting settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `MOSAIC_NOTIFICATIONS_ENABLED` | `true` | Run shared notification processing, including migrated budget mail; this does not opt anyone into external channels. |
| `MOSAIC_NOTIFICATION_INTERVAL_SECONDS` | `30` | Notification/source polling interval, 10-3,600 seconds. |
| `MOSAIC_APPROVAL_EVALUATOR_ENABLED` | `true` | Enable evaluation of explicitly enabled approval policies. No policy is enabled by this switch alone. |
| `MOSAIC_APPROVAL_INTERVAL_SECONDS` | `60` | Policy polling interval, 10-3,600 seconds. |
| `MOSAIC_MODEL_ONBOARDING_ENABLED` | `true` | Run the worker that [checks for new models](model-onboarding.md) and moves their plans along. Watching and automatic deployment stay off until an administrator turns them on. |
| `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON` | `false` | Deployment declaration only. Verify actual Always On/minimum replicas and heartbeat evidence. |
| `MOSAIC_FRONTEND_URL` | None | Administrator-console origin without credentials, path, query, or fragment; HTTPS in Azure. |
| `MOSAIC_PORTAL_URL` | None | Portal origin without credentials, path, query, or fragment; HTTPS in Azure. |
| `MOSAIC_TEAMS_WORKFLOW_ALLOWED_HOSTS` | `[]` | JSON array of exact approved Microsoft Workflows hostnames; no wildcards or arbitrary/internal URLs. |
| `MOSAIC_TEAMS_BOT_AUTH_MODE` | `disabled` | `managedIdentity` or `clientSecret` supplies outbound private-bot OAuth. It does not enable the channel or install an app. |
| `MOSAIC_TEAMS_BOT_APP_ID` | None | Exact bot application's or user-assigned managed identity's client GUID. |
| `MOSAIC_TEAMS_BOT_SECRET_REFERENCE` | None | HTTPS Key Vault secret URI for `clientSecret`; never the secret itself. |

The reference Bicep deployment enables App Service Always On and supplies both application
origins. It does not grant optional Graph consent, install Teams applications, enable recipient
opt-ins, or authorize live tests. Email and Teams originate from MOSAIC; APIM does not need a new
notification webhook or callback policy.

For `managedIdentity`, set the deployment parameter
`MOSAIC_TEAMS_BOT_MANAGED_IDENTITY_RESOURCE_ID` to the existing bot identity's Azure resource ID,
as well as its client GUID above. Provisioning attaches that identity to the API host; the bot
token source deliberately uses that identity, not the host's system-assigned identity. Creating
the Azure Bot, configuring its HTTPS messaging endpoint, publishing/installing the personal app,
and consent or policy changes remain explicit operator work.

See [the Teams package/setup guide](../apps/teams/README.md) for supported Workflow URL shapes,
personal installation, public-cloud limitations, OAuth, webhook rotation, owner continuity,
manifest packaging, and explicit acceptance tests.

Existing deployments also need item-level TTL enabled on `desired-state` (`defaultTtl: -1`).
This enables expiry only for documents carrying an explicit `ttl`; it does not make grants,
requests, policies, preferences, or unrelated desired state expire. Apply the updated Bicep
configuration through the normal reviewed deployment workflow.
Readiness reads the actual `desired-state` and `usage-rollups` container expiry metadata; saving
an application setting does not verify retention. A positive container default would also expire
ordinary documents, so these containers must use item-only expiry (`defaultTtl: -1`).
Test-environment hosts do not start notification background loops: tests and fictional demo
fixtures invoke reconciliation explicitly with doubles instead of probing real providers.
Turning off `MOSAIC_BUDGETS_ENABLED` also defers migrated budget-email jobs without using their
provider-attempt allowance. Their ownership and receipts remain intact for a later resume;
ordinary request, access, and operational notifications are independent.

## Upgrade, operations, and rollback

Use the existing tenant partition and additive document types. Approval source events belong in
the same desired-state transaction as the request, grant, and audit. Results from the operations
container are durably reconciled with deterministic event identities and paginated checkpoints;
an API crash must not turn a completed operation into a permanently lost notification.

Operational inbox/delivery data has bounded retention (90 days by default); source records and
audit history are not notification cleanup targets. Inspect dead letters, indeterminate sends,
worker failures, unavailable channels, and stale telemetry before declaring delivery functional.
An integration problem should not recursively generate an unlimited series of notifications
about its own notification failures.

### If notifications about runs stopped

One worker turns every finished run into notifications: applies, unpublishes, and gateway and
endpoint syncs. Before this was fixed, a run that was saved again with the same status and another
time stopped it for good. The usual cause is recovering an interrupted run after its notification
was recorded. Notifications about later runs then waited. Requests, budgets and usage summaries have
their own workers and kept going.

To see whether a deployment was affected:

- **In the console**, open **Notification readiness** in Settings. A `notificationWorker` check keeps
  saying "The worker reported a processing failure." The page doesn't say which worker it is.
- **In the API logs**, `scheduled_feature_worker_failed` repeats with `worker` set to
  `notificationSources` and `error_type` set to `ConflictError` or `ValidationError`.

Upgrading is enough. The worker starts again where it stopped, sends what was waiting, and clears
its error. Nobody is notified twice about the same run and status.

What was waiting can be months old. It goes to administrators, and to people whose access a run
applied or failed to apply. Somebody only hears that their access is applied if it's still the access
that run applied. The inbox shows when each run ended. **An email or a Teams message doesn't, so an
old one looks new.**

A notification that can't be recorded no longer holds up the others. The API logs
`notification_event_not_recorded` with the run, the reason, and the names of the fields, but not
what's in them:

| Reason | What it means |
| --- | --- |
| `alreadyRecordedDifferently` | This run was already notified in this status, and the details have changed since. The first notification stays. |
| `invalidFacts` | A notification couldn't be made from what the run or one person's access says, so it wasn't sent. Open the run in the console. |

If storage can't be reached, the worker still stops, and tries again from the same place.

Releasing a change lock isn't notified. Nothing was applied, and once it's released there's nothing
left to do.

An earlier version can stop again after a rollback, at the next recovered run or at a run this version
had only just notified. Upgrading again starts it.

For rollback, first disable new approval policies and pause their evaluator, then stop new
notification processing before rolling application versions back. Do not delete request/grant/
audit or legacy budget state. Already approved grants still require their normal review/apply
workflow; disabling automation does not revoke them. Preserve provider IDs and delivery records
to avoid replaying previously accepted messages during recovery.

Do not blindly downgrade a tenant with pipeline-owned budget notices to a version that does not
understand their ownership. Disable legacy budget email before such a downgrade and keep it off
until queued/unknown notices and provider receipts have been reconciled. Stopping the new worker
alone does not prevent an older inline sender from treating those notices as its own.

See [notification engine composition](notification-engine.md), [routing and digests](notification-routing.md),
and [existing budget setup](budgets-and-alerts.md) for the durable migration and operational details.
