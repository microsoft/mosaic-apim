# Onboard new models

[Documentation](README.md) | [MOSAIC](../README.md)

MOSAIC can watch your Azure model catalogs and tell you when something new appears. With an
onboarding policy, it also works out the deployment and either asks you to approve it or, inside
limits you set, does it for you.

Everything here is under **Models** > **New models**, and needs the administrator role.

- [Start watching](#start-watching)
- [What was found](#what-was-found)
- [Write a policy](#write-a-policy)
- [Approve a plan](#approve-a-plan)
- [Deploy without asking](#deploy-without-asking)
- [When something stops](#when-something-stops)
- [The AI summary](#the-ai-summary)
- [Notifications and audit](#notifications-and-audit)
- [API and settings](#api-and-settings)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-model-onboarding-dark.png">
  <img src="images/diagrams/workflow-model-onboarding.png" width="100%" alt="Onboard a new model. 1 A scheduled check reads the account's catalog. 2 Something new becomes an event, and administrators are told. 3 A policy that covers it prepares a plan from live quota, price and permission. The plan then goes one of two ways: 4 an administrator approves it, or 5 an automatic policy starts it when every safety limit is met. Either way MOSAIC checks again, then 6 creates the deployment in Azure and 7 publishes it on a gateway or adds it to a pool. 8 Giving a cost center access stays a separate step.">
</picture>

It covers commercial Azure OpenAI and Microsoft Foundry accounts registered by resource ID. You can
read an Azure Government account yourself with
[Model discovery](model-endpoints.md#what-discovery-can-read), but nothing here uses it: it isn't read
on a schedule, its models aren't listed here, and a policy can't cover it. The same goes for a
[model list read from Anthropic or OpenAI](model-endpoints.md#read-a-providers-model-list), and for
[AWS's](model-endpoints.md#read-awss-model-list). For the job step by step,
see [Onboard new models as they appear](walkthroughs/onboard-new-models.md).

## Start watching

Turn on **Check for new models** and choose how often. It's off until you do. MOSAIC then reads each
account's catalog and deployments on that schedule. The reads change nothing and cost nothing.

The first read of an account is the starting point, so nothing in it counts as new. **Discover
changes** on an endpoint finds the same things at once, whether or not watching is on.

## What was found

Each entry is one of these, on one endpoint:

| It says | Meaning |
| --- | --- |
| **New model** | The account didn't list this model before |
| **New version** | It listed another version of the model |
| **New deployment type** | A version it already listed can now be deployed another way, such as Data Zone Standard |

| Status | Meaning |
| --- | --- |
| **Told you only** | No policy covers it. Deploy it yourself, write a policy, or mark it as seen |
| **Needs your approval** | A plan is ready, or an automatic policy left it for you and says why |
| **Waiting to deploy** | An automatic policy will act later, at the time shown |
| **Deploying now** | The plan is running |
| **Deployed** or **Deployed automatically** | It's done |
| **Stopped** or **Needs attention** | See [When something stops](#when-something-stops) |
| **Deployed another way** | Someone deployed the version themselves, so the plan isn't needed |

## Write a policy

Select **Policies** > **New policy**. Each part of a policy is a sentence, and **Change** opens it.

| Part | What you choose |
| --- | --- |
| **When** | New models, new versions or new deployment types; the publisher; names such as `gpt-4*`; what the model can do; and whether to include previews |
| **On** | The endpoints it covers. Endpoints you register later aren't included |
| **Deploy as** | Deployment types in order of preference, the capacity, the name, and whether Azure may upgrade the deployment later |
| **Then** | Leave it unpublished, publish it on a gateway with a limit for each subscription, or add it to a pool |
| **Ask first?** | Prepare a plan for approval, or deploy without asking |
| **Safety limits** | What an automatic policy may do. See [Deploy without asking](#deploy-without-asking) |

**Preview** shows what the policy would do with each new model right now, and why. It counts what the
policy has already deployed against its limit. It reads Azure and changes nothing.

- **Capacity** is in Azure's own units. For most pay-as-you-go models one unit is 1,000 tokens a
  minute. With **All the free quota**, set a ceiling: otherwise the first new model takes it all.
- **The name** needs `{model}` and `{version}`, so two versions never share a deployment.
- **The gateway limit** starts at 12,000 tokens a minute for each subscription, as when you publish a
  model yourself.
- **In a pool**, a deployment of a model the pool already serves joins drained: it takes no traffic
  until you turn it on. The same version is needed, unless the pool's model allows mixed versions.
  Anything else becomes a new model in the pool.
- A policy that's turned on also covers models found in the last 30 days that nobody has dealt with.

If two policies cover the same model, the one that asks first is used, then the oldest. Two automatic
policies cancel out: neither runs, and the plan waits for you.

Policies never give anyone access. See
[Give a cost center access](cost-centers.md).

## Approve a plan

A plan says what will be created, what keeps running, and what isn't included. Under **Checked for
this plan** are the permission, quota, name and price it's based on.

**Approve and deploy** creates a billed Azure deployment. MOSAIC first checks everything again. If
something a reviewer would care about has changed, such as the capacity, price, environment or whether
the version is generally available, it deploys nothing and shows you the updated plan.

- **Check again** works the plan out again, using the policy as it is now.
- **Dismiss** closes it. **Prepare it again** brings it back. Dismissing a plan that already deployed
  leaves the deployment in Azure, still billed, and **Continue** finishes it.
- **Deploy it yourself instead** opens the endpoint, where **Deploy model** gives you every option.

A plan keeps the policy it was made with, so later edits to the policy don't change it.

The endpoint must allow deployments: turn on **Manage deployments** and see
[what permission it needs](model-endpoints.md#deploy-a-new-azure-model).

## Deploy without asking

A policy deploys by itself only when **Automatic deployment** at the top of the page is on, the policy
says not to ask, and every one of its limits is met:

| Limit | Starts as |
| --- | --- |
| **Production** | Not allowed. An endpoint with no environment always waits for you |
| **Hours** | Any time. Outside the hours you set, it waits for the next opening |
| **Wait first** | 24 hours after the model appears |
| **How many** | 3 automatic deployments in any 30 days |
| **Cost** | Any price, but there must be one. A model that isn't on the [price list](pricing.md) waits for you |
| **Provisioned capacity** | Not allowed, unless you set a monthly limit |

A warning that a person would normally read, such as a gateway and endpoint in different environments,
also makes it wait for you. So does a version that stops being generally available, unless the policy
includes previews, and another policy turned on since that covers the same model. Once a plan is
waiting for you, it never goes back to being automatic.

MOSAIC checks all of this again immediately before it asks Azure for the deployment, including after a
restart.

To stop everything, turn off **Automatic deployment**. Anything not yet sent to Azure or the gateway
stops. A deployment already being created finishes.

Automatic deployment can be turned on only when `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON` declares that an
API instance is always running.

## When something stops

| What you see | What to do |
| --- | --- |
| Azure refused the deployment | Fix what Azure names, then **Check again and start over** |
| The deployment's outcome isn't confirmed | Open the endpoint's **Deployment history** and check it. The plan continues by itself once it's confirmed. MOSAIC never creates it a second time |
| It's deployed, but publishing stopped | Fix the gateway, then **Continue** |
| It's deployed, but the gateway can't apply the plan's token limit | MOSAIC never publishes it without the limit you approved. If that's fine, publish it yourself under **Published models**, then **Continue** |
| The pool has changes nobody has applied | Apply or undo them in **Pools**, then **Continue** |
| **The last read didn't finish** | MOSAIC tries again within the hour. **Model discovery** on the endpoint says why |

**Continue** picks up after the last finished step. It never repeats the deployment.

## The AI summary

If you've set up [AI approval assistance](approvals-and-notifications.md#ai-approval-assistance), a
plan offers **Write a summary**. Your governed model says what the new model is, what it costs and how
it compares with what the endpoint already runs. It sees only facts shown on the page, never resource
IDs or people. It's advice: nothing in MOSAIC acts on it. Writing one is a normal model call, with its
usual cost.

## Notifications and audit

Administrators are notified when a read finds something new, when a plan is waiting for them, and when
a plan finishes, fails or needs attention. They come under **Operational issues**, and link to the
model. A read sends one notification however many models it found, and a plan that's only waiting for
its time sends none. See [choosing notifications](approvals-and-notifications.md#choose-personal-notifications).

Audit records use the resource type `modelOnboarding` and cover settings, policies, what was found, and
every change to a plan, with the policy and its revision. An automatic plan is attributed to
`system:model-onboarding`, and so are the deployment and publication it makes. The plan's own page
shows its history.

## API and settings

Routes are under `/api/v1/model-onboarding`.

| Route | Use |
| --- | --- |
| `GET /status`, `PUT /settings` | The two switches, how often to check, and the last read |
| `GET /events`, `GET /events/{id}` | What was found, with its plan |
| `POST /events/{id}/acknowledge` | Mark it as seen |
| `POST /events/{id}/plan/approve` | Approve the plan whose `digest` you send as `expectedDigest`. `409` means it changed |
| `POST /events/{id}/plan/refresh`, `/dismiss`, `/continue` | Check again, dismiss, or continue |
| `GET`, `POST /events/{id}/summary` | Read or write the AI summary |
| `GET`, `POST /policies`, `PUT`, `DELETE /policies/{id}` | Policies. Saving one that's on needs `enableConfirmed` |
| `POST /policies/preview` | What a policy would do now. Send a saved policy's ID as `policyId` to count its recent deployments |
| `GET /choices` | Endpoints, publishers, capabilities and deployment types to choose from |

| Setting | Default | Meaning |
| --- | --- | --- |
| `MOSAIC_MODEL_ONBOARDING_ENABLED` | `true` | Run the background worker. It does nothing until you turn on watching or save a policy |
| `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON` | `false` | Declares that an API instance is always running. Automatic deployment needs it |

[ADR 0042](adr/0042-model-catalog-watcher-and-onboarding-policies.md) explains the design, and
[Model providers](model-providers.md#5-discovery-and-deployment) says how another provider plugs in.
Automatic deployment has been tested with test doubles, not against a live Azure account.
