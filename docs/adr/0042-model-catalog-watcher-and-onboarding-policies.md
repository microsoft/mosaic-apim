# ADR 0042: Watching model catalogs and onboarding new models by policy

**Status:** Accepted

**Extended by:** [Which catalogs MOSAIC reads](0049-discovery-sources.md), which names the paths
this may watch.

**Builds on:** [ADR 0028](0028-reviewed-azure-model-deployment.md), whose reviewed deployments this
runs; [ADR 0027](0027-approvals-and-personal-notifications.md), whose policies and notifications it
follows; [ADR 0010](0010-publishing-models-into-apim.md) and [ADR 0024](0024-model-pools.md), whose
plans it applies; and the manual
[discovery](../model-endpoints.md#discover-model-changes) of #168.

## Context

Keeping a model catalog current is routine work. Someone has to notice a new version, check its
quota, deploy it, publish it and tell people. [#209](https://github.com/microsoft/mosaic-apim/issues/209)
asks MOSAIC to do that under rules an administrator writes, first for Azure and later for other
providers.

Creating a deployment is billed, and a deployment can't always be undone cheaply. So the hard part
isn't finding models. It's making sure that automation does only what someone agreed to, once, and
stops when it isn't sure.

## Decision

### Watching reuses discovery

A scheduled worker calls the discovery read that already exists, one endpoint at a time, and keeps no
catalog of its own. A read by an administrator and a scheduled one save the same records and raise the
same events. The first complete read of an endpoint is its baseline and raises nothing.

A **catalog event** says one endpoint newly lists a model, a version, or a deployment type for a
version. An endpoint is one account in one region, so events are per region and per deployment type.
An event's ID comes from the account and the exact model, so reading again, running two workers, or
restarting between a read and its events never makes a second one.

### Two switches, both off

**Check for new models** controls scheduled reads. **Automatic deployment** controls whether any
policy may act without asking. Both start off. Turning the second one off stops automation at once,
whatever the policies say. It can't be turned on unless the deployment declares that an API instance
is always running, as for approval policies.

### A policy names its endpoints and starts by asking

A policy has match rules, the endpoints it covers, how to deploy, what to do next, whether to ask, and
limits. It covers only the endpoints it names, so registering another account never widens it. New
policies ask first, publish nothing, forbid production, and tell Azure not to upgrade the deployment
by itself. Saving a policy that is on needs an explicit confirmation of what it may do.

### One event, one plan

Whatever policies cover an event, it gets at most one **onboarding plan**. A policy that asks beats an
automatic one, then the oldest wins. If two automatic policies cover the same model, neither runs and
a person decides.

A plan holds the exact deployment, the next step, every check and its result, and a digest of what a
reviewer would weigh: the account, environment, configuration, lifecycle status, price, gateway or
pool, and anything that needs attention. It keeps the policy as it was, so editing the policy later doesn't change a plan
someone is reading.

### Approval and automation run the same path

Approving names the digest. MOSAIC reads the account again, works the plan out again, and refuses if
the digest moved. The refused plan is replaced with the current one, to be read again. A stale plan
never applies.

An automatic plan starts only when all of these hold at that moment: the switch is on, the host is
always running, the policy is on and still covers the model, production or the environment is allowed,
the model is old enough, it's inside the policy's hours, the policy hasn't reached its 30-day limit,
the price is known and within its ceilings, no other policy that is on covers the model, the version's
lifecycle status is still one the policy accepts, and no check needs a person's judgment. If its time
hasn't come, it waits. If anything else is missing, it's handed to a person, and stays with a person.

Starting isn't the same as writing. The account is checked again in between, and a restart can put
hours there. So the deployment service asks once more immediately before its request to Azure, and
every one of those limits must still hold for the exact deployment that was reviewed. The switches are
read last. Gateway writes ask again about the switches and the policy. A deployment run that already
exists is followed whatever the limits say, because it may already have written.

An unknown price stops automation. So does provisioned capacity without a monthly ceiling, because it's
billed while idle.

### Steps go through the services that own them

The plan runs up to two steps: create the deployment, then publish it or add it to a pool. Each calls
the existing plan and apply, with its own live checks, locks and audit. MOSAIC writes nothing of its
own to Azure or a gateway.

- The plan is saved before each write that uses it. A restart continues from what was saved.
- A deployment whose outcome isn't known is never created again. The plan stops and asks for the
  reconciliation ADR 0028 defines, then continues from it.
- Publish and pool runs have random IDs. The plan records that it's about to apply before it does, so
  after a restart it looks for that run and otherwise asks. It never applies twice.
- Existing deployments are never resized, replaced, upgraded or removed. Dismissing a plan doesn't
  remove its deployment, so such a plan can still be continued and is never started over.
- A model is published only with the token limit in the plan. If the gateway can't apply one, publishing
  without it is a separate decision for a person.
- Adding to a pool replaces the pool's whole list of models, so it's refused if anything in that list
  changed after it was read, including what only the portal shows.
- A deployment joining a model the pool already serves joins **drained**, so nothing changes for its
  callers until a person turns it on. A model new to the pool becomes its own entry, which nobody has
  a grant for. A pool with someone else's unapplied changes is left alone.
- Publishing gives nobody access. Granting it is a separate decision, and
  [#210](https://github.com/microsoft/mosaic-apim/issues/210) covers cost centers adopting models.

### Records and notifications commit together

Events, policies, plans and settings live in `desired-state`, the container that holds notification
events. So a plan that needs someone, its audit entry, and the notification about it are saved in one
transaction or not at all. Discovery's own records stay in `sync-operations`.

One read sends one notification, however many models it found.

### The advisor only writes

An administrator can ask the governed model configured for approval assistance to summarise a new
model. It gets catalog facts, the price and the names of models already deployed, and answers in a
fixed shape that has no decision in it. No rule reads the answer.

### Two interfaces for another provider

| Interface | Does | Azure's |
| --- | --- | --- |
| `LifecycleSource` in `model_lifecycle.py` | Reads one account: exact versions, capabilities, deployment types, and what is deployed. Never writes | `AzureAccountLifecycleSource` |
| `DeploymentExecutor` in `model_onboarding.py` | Creates a deployment through a reviewed plan | `ModelDeploymentService` |

An executor must keep four promises: planning writes nothing; applying a plan twice does the work
once and checks live facts immediately before writing; the last thing before the write is asking
`authorize`, which may still refuse; and an outcome it can't confirm is reported as interrupted. Matching, limits, plans, notifications and the console know nothing about Azure. A
provider with only a source gets events and no plans.

## Consequences

- An administrator can approve a new model with one click, and the checks run at that moment.
- Automation stops often, by design. A model that isn't on the price list always waits for a person.
- Each supported endpoint costs one catalog read and one deployment read per interval.
- `MOSAIC_MODEL_ONBOARDING_ENABLED=false` stops the worker. Approving a plan still works.
- Azure's deployment write can still race another tool that claims the same name, as ADR 0028 says.
- The shapes a plan uses for a deployment are Azure's today: a deployment type, capacity and quota.
  [#212](https://github.com/microsoft/mosaic-apim/issues/212) will need to generalise them for Bedrock
  and Vertex AI.

## Not covered

Endpoints reached with an API key, and other providers, have no source yet
([#188](https://github.com/microsoft/mosaic-apim/issues/188)). Azure Government accounts can be read by
an administrator, but aren't watched and can't be in a policy. [The ADR on discovery
sources](0049-discovery-sources.md) says why, and how a path joins. Automatic deployment has been
tested only against test doubles, not against Azure.
