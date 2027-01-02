# ADR 0028: Reviewed creation of Azure model deployments

**Status:** Accepted

## Context

Registering an Azure endpoint previously required an operator to deploy models in Foundry and sync
MOSAIC afterward. Onboarding's Reader boundary must not silently become a cloud writer. Model
creation is also different from publishing an existing deployment through APIM.

## Decision

Support new deployments on existing Azure OpenAI and Azure AI Foundry accounts. Discovery can
start from any visible subscription's suggestion, but registration always precedes deployment.
Registration persists if an administrator subsequently cancels creation. Do not create accounts,
projects, grants, pools, role assignments, Marketplace subscriptions, agreements, or reservations.

Every endpoint defaults to `managementMode: observe`, including legacy records. Enabling `manage`
explicitly checks effective account-scoped deployment permissions. A project-scoped permission
does not authorize its parent account. API-key-only, Bedrock, and OpenAI-compatible registrations
remain outside this boundary. All reads and writes use the stored Azure cloud and connection.

Keep `CognitiveServicesClient` read-only and put the single deployment PUT in
`ModelDeploymentWriter`. Keep the tested `2024-10-01` Cognitive Services API version. The
administrator-only API provides live catalogue/access reads, persisted review plans, idempotent
plan apply, operation history/status, reconciliation, and inventory-refresh retry.

The live account catalogue preserves format, name, exact version, publisher, source, and source
account. It uses Azure-advertised SKUs rather than a hardcoded list. Validate Azure's capacity
bounds, increments and allowed values, lifecycle/deprecation, existing RAI policy selection,
version-upgrade behavior, and live name availability. Match subscription quota by the SKU's
`usageName`; do not guess quota identifiers or multiply all capacity by 1,000 TPM. When Azure
returns the same SKU name more than once for one model, collapse rows that are identical. When an
unsourced base model's two rows are its `OpenAI.` or `AIServices.` meter and that meter's paired
`-finetune` meter, use the base SKU row without merging the two. Any other duplicate SKU name is
ambiguous: leave it out of that model's choices and name it in the catalogue, without failing
the rest of the catalogue or letting an administrator pick a row (issue 230). Invalid,
ambiguous, missing, unreadable, blocked, or insufficient quota blocks apply. For provisioned SKUs,
also verify physical capacity for the selected model, version, SKU, and account region.
Unverifiable required reads fail closed; truncated catalogues are errors, not successful empty
results. An unreadable RAI-policy list disables custom policy selection but allows an explicitly
reviewed Azure-default policy with a warning.

Use a full console workspace with explicit opt-in, configuration, review, **Deploy to Azure**,
and a persisted result. Show quota/billing, residency, provisioned-idle-cost, batch limitations,
and Marketplace-prerequisite warnings without claiming to reserve quota or estimate a price.
Repeat permission, quota, catalogue, target, and name checks immediately before the write.

## Execution and recovery

Manual model lifecycle discovery and its context-only drafts are separate from this decision;
see [Discover model changes](../model-endpoints.md#discover-model-changes). Discovery does not
enable deployment management or produce an executable deployment plan. Onboarding policies
([ADR 0042](0042-model-catalog-watcher-and-onboarding-policies.md)) run this plan and apply path
unchanged, after an administrator's approval or inside an automatic policy's limits.

Persist the plan and run in the existing sync-operations container, separate from inventory sync
history. A plan has one deterministic run ID. Conditional run updates use etags. Record the
attempt before PUT; never replay an uncertain PUT, including transport retries or after restart.
Audit request and terminal outcome independently of inventory refresh. Commit terminal outcome
audit intent in the same sync-operations transaction as the run transition; the existing audit
outbox projects it idempotently and retries deferred projection during readiness checks.
Keep a lock-owning operation visible even when it falls outside recent history. Its ID is also
returned with the live catalogue so the console can open recovery instead of another create.

Hold a durable, non-expiring account-and-cloud lock across execution. Endpoint mode changes and
removal honor that same lock. Persist the recoverable run before acquiring its lock. Short,
record-only leases coordinate lock acquisition and endpoint mutations; conditional Cosmos endpoint
writes also fence stalled record writers. Catalogue reads, planning, reconciliation, and
inventory-refresh retry do not acquire anonymous durable locks that a restart could strand.
Expiring record leases are not held across ARM requests. A 201 Accepted response without polling
headers is not success: read the deployment until its terminal state and reviewed configuration
are verified.

Definite HTTP rejections are failures and expose Azure's reason. Uncertain outcomes retain the
lock and require read-only reconciliation. A denied or throttled read after an accepted PUT is not
a rejected create. Never delete a resource as rollback. An absent resource alone cannot prove an
old worker or Azure operation is finished. Finalizing an unconfirmed operation requires explicit
confirmation that its original worker stopped, even when a terminal resource exists: an old worker
could still be paused before PUT. If the resource is absent, also require confirmation that no
Azure operation is pending. Read-only outcome checks do not overwrite a potentially active worker's
run version. Refuse recovery while the local worker is active. Terminal provisioning remains
terminal even if the following inventory sync fails or is interrupted: recover the refresh
separately without issuing another create. After worker-stopped confirmation, a terminal resource
that differs from the plan records a failed operation and releases the account lock without
changing Azure; automatic mismatch handling still retains the lock.

On success, synchronize inventory automatically and invalidate endpoint, deployment, publication
candidate, pool, and pricing queries. Deployment does not publish to APIM or create access.
Existing synchronous-publishing and pool eligibility rules still exclude batch deployments.
Recheck a saved read denial before refresh and await only this endpoint's sync. Claim each refresh
conditionally on its run before synchronization, so competing API workers cannot overwrite its
outcome. Recovering a running refresh requires confirmation that its original worker stopped.

## Limits and consequences

Azure's deployment PUT is an upsert, and its contract does not document `If-None-Match` creation.
MOSAIC refuses names already present at review and immediately before PUT and serializes its own
writers, but **cannot guarantee atomic create-only behavior against external Azure writers**.
Do not claim otherwise or invent conditional-header support. Operators must avoid competing
external changes on the account during this workflow.

Account-scoped deployment actions do not automatically grant subscription-level quota or capacity
reads. Operators grant those separately; MOSAIC never elevates itself. Partner terms, capacity
availability, sovereign-cloud model availability, Azure policy, and commercial charges remain
Azure's authority. The UI reports those blockers and separates remote provisioning from refresh,
publication, gateway inference readiness, and billing.

## Amendment 2027-01-01: A deployment that's stopped before it starts

The run is saved before its lock is taken, so a lock always has a run to recover. If the API was stopped after that and
before the deployment's worker started, the run stayed pending and could keep the account's lock, until an administrator
had confirmed twice that nothing was going on. Only the worker writes to Azure. So such a run is now recorded as failed,
with the reason that nothing was sent, and the lock is let go of. Its plan can't be used again. A process that's killed
at that moment still leaves the run and its lock, and recovery is as described above.
