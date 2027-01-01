# Upgrade MOSAIC and recover safely

[Documentation](README.md) | [MOSAIC](../README.md)

Use this runbook for an **existing** reference deployment. For first-time provisioning, use
[Deployment](deployment.md). Updating MOSAIC is separate from reviewing and applying a model,
pool, MCP, or access plan to API Management.

**Validation boundary:** the instructions below have been checked against repository source and
local CLI help, not a live upgrade or recovery exercise. Deployment, authentication, worker
continuity, runtime access, and restore outcomes remain unverified until separately exercised on
an approved non-production target. See [Evidence and unverified exercises](#evidence-and-unverified-exercises).

- [Choose the update mechanism](#choose-the-update-mechanism)
- [Before the upgrade](#before-the-upgrade)
- [Deploy application images](#deploy-application-images)
- [When provisioning is required](#when-provisioning-is-required)
- [Verify the upgrade](#verify-the-upgrade)
- [Roll back or recover](#roll-back-or-recover)
- [Evidence and unverified exercises](#evidence-and-unverified-exercises)

## Choose the update mechanism

[`azure.yaml`](../azure.yaml) defines three Docker services: `api`, `web` (administrator console),
and `portal`. Each uses an App Service host and a remote ACR build. The normal application update
is a service-specific `azd deploy` from a reviewed source checkout. A retained container image
can instead be supplied with `azd deploy <service> --from-package <image-reference>`.

The command forms in this guide were checked with `azd` 1.37.3. Check your installed CLI's help
and the [azd reference](https://learn.microsoft.com/azure/developer/azure-developer-cli/reference#azd-deploy)
before using them. A CLI accepting a command is not evidence that the deployment has succeeded.

Choose an explicit source commit approved for your environment and review its changes and
applicable [quality checks](development.md#quality-checks). Take it from `main` or a
[release](https://github.com/microsoft/mosaic-apim/releases): `main` only receives changes that
have been through `staging`, while `development`, the default branch, holds unreleased work. This
repository does not document a supported-version/downgrade matrix or an automatic release channel.
Do not invent a tag name, follow a moving `latest` tag, or assume every commit on `main` is
compatible with your state.

| What changes | Update boundary |
| --- | --- |
| Application code/images | Deploy the reviewed API, console, and portal. Check client/API and persisted-state compatibility first: application startup can resume work and write state. |
| Infrastructure, configuration, or identity | Review Bicep, parameters, host settings, and Entra hooks separately. `azd deploy` is not `azd provision`; deploying code does not apply the latter's changes. |
| Persisted state or external effects | Establish compatible readers/writers and a recovery path before allowing writes. Cosmos, APIM, Entra, Key Vault, and provider receipts do not roll back together. |

These categories can overlap. There is no atomic three-service update, deployment-slot swap, or
zero-downtime guarantee in this runbook. If old/new frontends and API cannot safely coexist,
arrange a maintenance window that excludes incompatible clients and writers before proceeding.
An azd environment selects the deployment; MOSAIC's [resource environments](environments.md)
classify offerings inside it and do not select the deployment target.

## Before the upgrade

### Select a reviewed revision and the existing target

Use the existing deployment's operator checkout, with its approved azd environment configuration
available. Obtain Azure/Entra access through your normal authorized process; this guide does not
grant permissions or acquire credentials. Review the [prerequisites](development.md#prerequisites).

All angle-bracketed values below are placeholders. Replace them with approved values locally,
never real inventory or secrets in a repository edit. Run commands from the repository root.
These are operator steps, not an unattended script: run one command at a time and check success
before continuing. For native `git`, `az`, and `azd` commands, require `$LASTEXITCODE -eq 0`.

First inspect the current checkout and the proposed change range:

```powershell
Set-Location "<mosaic-checkout>"
git status --short
git rev-parse HEAD
git --no-pager diff --stat "<current-source-commit>" "<approved-source-commit>"
git --no-pager diff "<current-source-commit>" "<approved-source-commit>" -- azure.yaml infra apps\api\src\mosaic_api\config.py docs
```

Inspect the complete relevant code/data/configuration diff, not just that summary or the selected
paths. Record unknown running-source provenance honestly and resolve compatibility before
proceeding. Health responses and the OpenAPI version, which is the application's version, do not identify a source commit.
Stop if the checkout has unreviewed changes; do not discard someone else's work.

With the approved commit available locally, select it in this operator checkout, then select the
**existing** azd environment:

```powershell
git switch --detach "<approved-source-commit>"
git rev-parse HEAD
azd env select "<existing-environment>"
azd env get-value AZURE_SUBSCRIPTION_ID --environment "<existing-environment>"
azd env get-value API_APP_RESOURCE_ID --environment "<existing-environment>"
azd env get-value WEB_APP_RESOURCE_ID --environment "<existing-environment>"
azd env get-value PORTAL_APP_RESOURCE_ID --environment "<existing-environment>"
azd env get-value AZURE_CONTAINER_REGISTRY_NAME --environment "<existing-environment>"
```

This checkout selection is not a change to the contribution branch strategy. Compare the exact
source revision, subscription, resource groups, app resource IDs, and registry with the approved
deployment record and actual targets. Saved azd outputs can be stale. Stop on any missing or
unexpected target, failed command, or prompt to initialize/create another environment. Recover
the existing environment configuration through your approved process; do not use `azd env new`
or `azd init` to work around missing configuration.

### Record images and configuration

Keep a pre-upgrade change record in your protected operational records, not source control:

| Record | What to preserve |
| --- | --- |
| Version and tools | Current/target source revisions where known, reviewed changes, CLI versions, deployment time, and the intended three-service image set. |
| Container artifacts | Actual fully qualified image references and resolved digests for API, console, and portal; retained availability and managed-identity pull access. Do not infer repository/tag names from the environment name. |
| Remote-build inputs | The API's `MOSAIC_PYTHON_INDEX_URL` and required registry/build access. Use an approved package source without credentials embedded in its URL or build arguments. |
| Hosting/configuration | App targets, ports, health paths, Always On/minimum running instances, selected non-secret settings, worker enablement/intervals, and intended changes. |
| Identity and browser configuration | API tenant/audience, separate runtime audience/model client, console and portal registrations/scopes/redirects, CORS, and application origins. |
| Backing services | Cosmos endpoint/database/container mappings; backend and API-only management vault references; monitoring configuration. Record secret references, never secret values. |
| Governance/operations | Existing grants and applied access, publication/run/lock owners, pricing effective dates and History, approved billing publications, budgets/blocks, worker state, backlog, and provider receipts. |

For the reference App Service container configuration, inspect one known app at a time:

```powershell
az webapp config show `
  --subscription "<existing-subscription-id>" `
  --resource-group "<existing-resource-group>" `
  --name "<existing-app-name>" `
  --query "{image:linuxFxVersion,alwaysOn:alwaysOn,managedIdentityPull:acrUseManagedIdentityCreds,healthCheckPath:healthCheckPath}" `
  --output json
```

Repeat for all three apps. The reference template writes a `DOCKER|...` image in `linuxFxVersion`;
the prefix is App Service configuration, not part of an image reference passed to azd. If the
actual host uses a different container schema or returns an unexpected value, resolve that
configuration before treating it as a rollback artifact.

Resolve each actual retained repository/tag against the existing registry:

```powershell
az acr repository show `
  --subscription "<existing-subscription-id>" `
  --name "<existing-acr-name>" `
  --image "<actual-image-repository>:<actual-image-tag>" `
  --query digest --output tsv
```

A configured tag and its **current** registry digest do not prove which digest a running instance
last pulled. Reconcile them with the last successful deployment/artifact record. Preserve a
retained reference whose digest you can verify again before rollback. A moved tag or deleted image
is not an exact rollback. Rebuilding an old commit isn't one either. Commits from before the
Dockerfiles pinned their base images by digest can pick up changed base images, and the web and
portal images upgrade an Alpine package at build time.

Compare host settings through your protected configuration-management process. Do not dump
`azd env get-values`, all app settings, tokens, or credential-bearing output into this guide,
logs, or issue comments. In Azure, preserve `MOSAIC_ENVIRONMENT=azure`,
`MOSAIC_AUTH_MODE=entra`, and `MOSAIC_REPOSITORY_BACKEND=cosmos`; local authentication and in-memory
storage are not recovery substitutes.

### Check durable-state compatibility and backup prerequisites

Review changes to document shapes, enum/ownership semantics, tenant partitioning, container names,
TTL, price seeds, and settings. Do not assume additive fields make an old reader/writer safe.
There is no general schema-downgrade command or automatic production migration promised here.

The reference [Cosmos template](../infra/modules/cosmosdb.bicep) uses database `mosaic` and
`/tenantId` partitions:

| Container | Recovery consideration |
| --- | --- |
| `desired-state` | Governance intent and additional durable records, including coordination, approval/notification, and pricing state. Preserve record relationships and ownership, not just model definitions. |
| `sync-operations` | Sync/publish runs and recovery evidence. A restored desired-state record alone cannot establish what an external operation completed. |
| `audit-events` | Configured audit history; preserve audit records wherever the current writer stores them. Do not erase history to make an older image start. |
| `observed-state` | Disposable observed inventory can be rebuilt by sync, unlike administrator-authored intent. Rebuilding it is not proof of runtime access or reconciliation. |
| `usage-rollups` | Usage/history, budget state, and compatibility ownership/outboxes. Restore/reconcile consistently with governance, pricing, and delivery state. |

`desired-state` and `usage-rollups` must have `defaultTtl: -1`: only items with an explicit `ttl`
expire. A positive default can delete ordinary settings, grants, or monthly history. Check actual
container metadata, not an application setting or just `/readyz`. See
[notification retention](approvals-and-notifications.md#hosting-settings) and
[usage retention](usage-analytics.md#history-backfill-and-retention).

The template does not select an explicit Cosmos backup policy or supply a restore procedure.
Cosmos has automatic backups, but the account's actual backup mode, retention, restorable point,
restore permissions, and supported restore route must meet your recovery requirements. Record
the recovery owner, acceptable data loss/recovery objectives, a consistent scope for related
containers, and the network/RBAC/configuration work a restore would require. See Microsoft's
[backup and restore guidance](https://learn.microsoft.com/azure/cosmos-db/online-backup-and-restore).
Do not assume point-in-time restore is available for every account or that independent exports
form a consistent backup. If compatibility or necessary recovery prerequisites are unknown, stop.

### Review in-flight work and quiescence

Arrange an operator-controlled pause in new administrative writes, applies/unpublishes, approvals,
billing publication, and credential operations during the compatibility-sensitive window.
Review existing run/lock owners, syncs, pending billing retrievals, notifications, and budget work.
Prefer allowing known work to finish before changing the host.

Use existing controls deliberately, retaining their previous values for later resumption:

| Work | Existing control and limitation |
| --- | --- |
| Approval policies | An API or worker from before answer checks rejects a policy that has them instead of ignoring them. Deploy the API and workers everywhere before saving the first such policy, and remove the checks before rolling back. Disable new policies and pause evaluation through `PUT /api/v1/approval-evaluator` with `{"paused":true}` where required. `MOSAIC_APPROVAL_EVALUATOR_ENABLED` controls the hosted loop. Pausing does not revoke already approved grants or apply their access plans. |
| Notification processing | `MOSAIC_NOTIFICATIONS_ENABLED` controls the new processing loops. Preserve delivery/provider IDs, unresolved outcomes, attempts, and budget-notice ownership. Follow the [feature rollback protocol](approvals-and-notifications.md#upgrade-operations-and-rollback). |
| Model onboarding | Turn off **Automatic deployment** in **Models** > **New models** to stop new automatic deployments, and set `MOSAIC_MODEL_ONBOARDING_ENABLED=false` to stop the worker. Neither stops a deployment Azure already accepted. Check each endpoint's **Deployment history** before you stop the API. |
| Billing retrieval | `MOSAIC_BILLING_REFRESH_ENABLED` controls background polling/schedules, not interactive **Check status** or a provider job already submitted. Stop new interactive work too. Persisted runs/renewable leases coordinate ownership; cancellation or ownership loss does not mean an external query/export stopped. |
| Usage and budgets | `MOSAIC_USAGE_ROLLUP_ENABLED` and `MOSAIC_BUDGETS_ENABLED` control those loops. Suspending them delays freshness and enforcement; a block already written to APIM remains. Do not disable them casually or infer that existing calls are now unblocked. |

These host settings take effect in the application's configuration at startup; changing them can
restart it. They are **not a global maintenance switch** and do not necessarily interrupt admitted
work. Startup also resumes automatic-key recovery and gateway bootstrap, independently of those
loop switches. Exclude new control-plane actions and stop old writers where true quiescence is
required, across all relevant instances; do not assume one recycled instance proves this.

Publication write locks do not expire automatically. They are not renewable scheduler/billing
leases, and neither a timeout nor a restart authorizes deleting or stealing one. Before confirmed
recovery, stop the original worker and establish that **every ARM operation it submitted is
terminal**. `azd deploy --timeout` only stops azd waiting; it does not cancel Azure-side deployment.
See [interrupted-operation recovery](access.md#recovering-an-interrupted-operation).

## Deploy application images

### Rebuild for a base-image security fix

A source-code update, moving base-image tag, or App Service restart does not patch an
already-built image. Rebuild the affected services from an explicitly reviewed source revision
and patched image inputs, then deploy the resulting immutable digests. A commit or push is not
required to perform an operator-controlled remote build, but retain the Dockerfile fix in source
control so later builds do not reintroduce the affected package.

The console and portal use Node.js only in their build stages; their deployed runtime is nginx
on Alpine. Their Dockerfiles pin a patched Node.js builder and explicitly upgrade the runtime's
`brotli-libs` to at least `1.2.1-r0` for
[CVE-2026-111497](https://github.com/google/brotli/releases/tag/v1.2.1).
Keep these inputs maintained as newer security updates become available. An npm dependency
update alone does not patch a native library inherited from the runtime base image.

Inspect the final image's installed package versions, not just its build stage or successful
build status. On the current Alpine release, require `brotli-libs >= 1.2.1-r0`; confirm the
distribution's advisory if the base distribution changes. Exercise unprivileged startup,
generated `config.js`, health, and static/SPA routes before rollout. Update one affected service
at a time, verify the actual running image and frontend behavior, and preserve the existing
registry identity and application configuration. A security scanner can take time to refresh:
record verified package remediation separately from scanner or incident closure. Rolling back
to an affected image reintroduces the vulnerability and requires explicit risk acceptance.

### Deploy the reviewed services

Proceed only after target, artifact, compatibility, backup, and maintenance decisions are recorded.
For an application-only change, **skip provisioning and bootstrap**.

From the reviewed repository-root checkout, deploy the API first only if it can safely coexist
with the current frontends, or incompatible clients have been excluded for maintenance:

```powershell
azd deploy api --environment "<existing-environment>"
```

Check command success, the actual selected image, and API health/readiness before continuing.
Then update the administrator console:

```powershell
azd deploy web --environment "<existing-environment>"
```

Check its image, fresh runtime configuration, and authorized access, then update the portal:

```powershell
azd deploy portal --environment "<existing-environment>"
```

Run each step separately and stop on failure. Remote builds can incur ACR charges. A partial
rollout is not success: keep the maintenance boundary and choose a compatible forward completion
or [rollback/recovery](#roll-back-or-recover). Do not blindly retry while a deployment or writer
may still be active. A successful image deployment is not proof that workers, authentication, or
existing publications still work.

## When provisioning is required

Use this path only for reviewed infrastructure/configuration/identity changes, not as the default
image update. Review [`infra\main.bicep`](../infra/main.bicep), its parameters/modules,
[`azure.yaml`](../azure.yaml), and [`scripts\mosaic_entra.py`](../scripts/mosaic_entra.py).

**Preserve the gateway choice explicitly.** APIM creation now defaults to off. If this environment
already owns a provisioned gateway, set `azd env set MOSAIC_DEPLOY_APIM true` before provisioning
(native Bicep: `deployApim=true`) to retain its bootstrap/permission/telemetry configuration.
For an existing Terraform deployment, persist `"deploy_apim": true` before planning; otherwise
the new default plans destruction of the owned APIM and its gateway-specific resources.
Switching to an external reference is not an ownership migration. See
[gateway deployment choices](deployment.md#gateway-deployment-choices) before changing this flag.

Authorize the specific resource and permission effects before executing:

```powershell
azd provision --environment "<existing-environment>"
```

Provisioning invokes Entra hooks. They can create/update registrations and service principals,
assign the deploying user's initial Admin role, consent the model client, patch console/portal
redirects, and request the API identity's Graph permissions. Bicep can change resources, managed
identities, Azure role assignments, diagnostics, container settings, and Cosmos TTL. A provision
preview must not be assumed to be a hook-free/read-only check.

Review preserved identity IDs and optional behavior as well as additions. For example, leaving
model-client bootstrap enabled can grant its consent again on the next provision. Optional
group-write permissions need separate deliberate consent; MOSAIC Admin or subscription access
is not that consent. Follow [deployment identity guidance](deployment.md#deploy-with-azd) and
[optional group-management setup](deployment.md#optional-cost-center-group-management), not an
automatic permission escalation to fix an upgrade.

The template supplies **placeholder images** and application settings. Do not assume provisioning
preserves the currently deployed image or every operator-managed setting. After the reviewed
provisioning work, deploy the real API, console, and portal images using the preceding sequence,
reconcile configuration with the change record, and complete verification. Do not leave a healthy
placeholder site mistaken for MOSAIC.

Do not use `azd up` as an unexplained combined update, or `azd down`/environment recreation as
recovery. Reapplying old Bicep wholesale is not a safe infrastructure rollback.

## Verify the upgrade

Record pass, fail, **unverified**, or **not enabled**, with the expected and observed evidence for
each check. Do not equate missing evidence with success.

Start with bounded, unauthenticated liveness/readiness probes:

```powershell
Invoke-RestMethod -Uri "https://<api-host>/healthz" -TimeoutSec 20
Invoke-RestMethod -Uri "https://<api-host>/readyz" -TimeoutSec 20
Invoke-RestMethod -Uri "https://<console-host>/healthz" -TimeoutSec 20
Invoke-RestMethod -Uri "https://<portal-host>/healthz" -TimeoutSec 20
```

Expected results are `{"status":"ok"}` for liveness and `{"status":"ready"}` for API readiness;
API repository-readiness failure returns HTTP 503. These probes do not prove version, auth,
retention, hosting, delivery, or inference.

| Check | Expected evidence |
| --- | --- |
| Three applications | Each intended image/digest is deployed. Console and portal root/deep links load the current assets. Neither app is a placeholder or serving stale HTML. |
| Authentication/authorization | An existing authorized Admin reaches the console; a User-only session cannot administer. An existing User reaches the portal. API protected routes reject unauthorized access. Do not create a role assignment simply to make this check pass. |
| Browser/API configuration | Inspect each frontend's fresh `/config.js`: `authMode` is `entra`, and `apiBaseUrl`, `entraTenantId`, `entraClientId`, and `entraApiScope` match its host's `MOSAIC_API_BASE_URL` and `MOSAIC_ENTRA_*` settings. Verify API audience/tenant, console/portal redirects and CORS, API `MOSAIC_FRONTEND_URL`/`MOSAIC_PORTAL_URL` origins, separate model-runtime audience/client, vault references, and Cosmos mappings against the approved record. Do not substitute the control-plane audience for APIM runtime tokens. |
| Cache behavior | HTML/deep links revalidate with `Cache-Control: no-cache`, `/config.js` has `no-store`, and content-hashed `/assets/` files remain immutable. A loaded old tab may need a fresh navigation; a runtime setting alone does not update its already-loaded JavaScript. |
| Storage/TTL | Repository readiness succeeds; actual `desired-state` and `usage-rollups` metadata shows item-only expiry. Ordinary desired state and retained history remain readable. |
| Notifications | Read `GET /api/v1/notifications/health`: enabled worker heartbeats are current without reported processing errors; inspect delivery health/backlog, unknown sends, and dead letters. Read-only readiness does not send a test message or prove receipt. |
| Other enabled workers | Read `GET /api/v1/approval-evaluator` and `GET /api/v1/pricing/billing/scheduler`; check intended pause/enabled state, successful activity, errors and in-flight work. Check [rollup freshness/results](usage-analytics.md) and [budgets/blocks](budgets-and-alerts.md). Do not expect every loop to expose the same heartbeat. |
| Hosting | Verify actual App Service Always On/minimum running-instance configuration and successful worker evidence. `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON=true` is only a declaration, not proof the API stays awake. |
| Pricing/history | Check representative overrides and past/current/future effective dates in [History](pricing.md#adding-and-correcting-prices), approved billing publications, expected unpriced usage, and report/budget effects of a new seed. Approved billing rates must have complete committed version membership; drafts must remain drafts. Do not publish a price to mask a verification failure. |
| Existing APIM access configuration | Compare model/MCP/pool publication ownership, applied snapshots, grants, connection details, pending/failed/unknown operations, and read-only gateway configuration with the baseline or approved changes. A MOSAIC deployment is not an access Apply; do not republish every offering automatically. Metadata alone does not prove a successful runtime call. |

Seed releases can supersede earlier manual overrides; review them after upgrading as
[Pricing](pricing.md#adding-and-correcting-prices) describes. Billing acquisition creates drafts
only. Approved rates use immutable effective-dated versions and one committed publication marker;
partial preparation must never appear as an approved price list. Backdating or seed/calculation
changes can change reported spend and budget decisions. Missing/unpriced evidence is not zero cost.

### Apply pools and US-only models again

An upgrade doesn't change a policy that's already on a gateway. Two changes in December 2026 matter enough
to apply again, and MOSAIC doesn't flag what needs it.

**Requests are forwarded as they were written.** Until then, a policy that set `model` or `inference_geo`
could alter the rest of the request. For example, a message that was only `2026-12-22T10:00:00.000Z` reached
the model as `2026-12-22T10:00:00Z`.

Review and apply each of these once:

- a pool of Claude or Foundry models where a deployment's name differs from the name callers use. Open
  the pool and compare the two;
- a pool or a published model that uses an Anthropic API endpoint with **US processing** on.

Azure OpenAI pools take the model from the address, so they never changed the request.

After you apply one, it refuses a request that names a field twice, or whose JSON has comments or single
quotes. [What changes in a request](model-pools.md#runtime-request-handling) has the details.

**A repeated field is refused at any depth.** The gateway used to check one of two fields with the same name
and forward both. Review and apply each of these once to close that:

- every published model with governed access;
- every model from the Anthropic API;
- every pool of Foundry or Claude models.

> **This can break a client.** After an Apply, including one made only to change access, a request such as
> `{"model":"m","tools":[{"type":"web_search","type":"function"}]}` gets a `400` that says to "name each
> field only once in an object". SDKs and JSON libraries don't write that, but a hand-written client could.
> A request with more than 64 objects and lists inside each other also gets a `400`, which says that it's
> too deep. [The rules are here](model-publishing.md#requests-with-a-repeated-field). Apply one outside
> production first, and call it with your own client.

A governed Azure OpenAI model that gets a body which isn't JSON now answers `400` instead of `403`.

Checking a request takes the gateway time, and more for a larger one: 1 to 2 seconds for a 10 MB image on a
Developer-tier gateway, and usually under 0.05 seconds for 1 MB or less.
[The measurements](verification.md#how-large-a-request-the-check-can-read) have the details. If the gateway
can't finish checking a request, the caller gets a `500` and the gateway's log says where it stopped.

If you run MOSAIC from `development` and applied one of these since 22 December 2026, apply it again after
you update. Until then the gateway keeps an earlier check that took about 7 seconds for that image.

### Publish pools that have no second deployment

In v0.1.0, v0.2.0 and v0.3.0, API Management refuses the policy of a pool in which no model can be
retried. The error says `backend section allows only one policy to be specified`. That's a pool where
every model has one active deployment, or one with its retries set to 0. Draining a pool down to one
deployment for every model causes it too.

What you see depends on the pool:

- One without governed access goes back to `rolledBack`.
- **One with governed access ends as `failed`, and every call to it gets a `403`,** even if it worked
  before. Its keys are suspended.

After the upgrade, review and apply such a pool again. If you can't upgrade yet, keep two active
deployments on at least one of the pool's models, with retries at 1 or more, and apply that.

A pool that could already retry keeps the policy it has, so it doesn't need applying again for this.

### Review MCP servers that sign in with managed identity

Since December 2026, MOSAIC signs in to an MCP server only with
[that server's own audience](gateways.md#a-servers-own-audience). A server registered earlier with
another audience stays registered, but its next check or tool sync fails with the reason. Its recorded
tools stay.

If that server is published, the policy on the gateway keeps the old audience, and MOSAIC won't plan or
apply another change until you correct it. That includes removing someone's access. Correct the audience
and apply again, or unpublish the server.

Open each MCP server that uses managed identity and compare its **Token audience** with the server's
own app registration. To correct one, change its audience with
`PATCH /api/v1/mcp-endpoints/<id>` and `resourceAudience`, then check the connection again. If you
don't recognize an audience or a server's address, find out who registered it.

MOSAIC also doesn't register Azure's own service endpoints as MCP servers, and no longer connects to one
that was registered earlier. Unpublish and remove any you find.

### Set the audience for reading AWS and Google bills

This concerns you only if **Pricing > Billing data** has a connection to AWS or Google. Approved prices,
uploads and Azure connections aren't affected.

| Connection | After the upgrade |
| --- | --- |
| AWS, without a stored credential, and with **OIDC Audience** empty or set to `api://AzureADTokenExchange` | Stops fetching |
| AWS, without a stored credential, and with an **OIDC Audience** that doesn't start with `api://`, such as an application ID alone or an `https://` address | Stops fetching. It has to be an application ID URI now, like the setting |
| AWS, without a stored credential, with an app registration that gives version 2 tokens | Stops fetching. AWS doesn't compare their audience. If Google uses the same registration, [make a separate one for AWS](billing-access-setup.md#1-register-an-application-in-microsoft-entra-id) |
| AWS, with a role that may list the prefix alone, `<prefix>`, and not what's under it, `<prefix>/*` | Stops fetching. MOSAIC now lists `<prefix>/`, so that a folder whose name only starts the same is left out. Allow `<prefix>/*` in the role's `s3:prefix` condition |
| Google, without a stored credential, or with a stored `external_account` file that has no `subject_token` in it | Stops with a new message. This sign-in couldn't work before either |
| Google, with a stored file that names a sign-in address other than Google's standard one, or another service account than the connection | Refused |
| Any other | Works as before |

**What you see:** **Check access** fails, and a fetch ends with the same message. It names
`MOSAIC_BILLING_FEDERATION_AUDIENCE`, the connection's audience or the stored file. A scheduled fetch keeps the
message on its run. It isn't tried again for that month, so fetch the month yourself afterward.

**What to do** for AWS or Google without a stored key:

1. Register an application in Microsoft Entra ID and set `MOSAIC_BILLING_FEDERATION_AUDIENCE` to its
   application ID URI. [Let MOSAIC read your AWS or Google bill](billing-access-setup.md) has the steps. If you
   provision with azd for it, deploy the real API, console and portal images afterward, as
   [above](#when-provisioning-is-required).
2. In AWS, the role has to trust the new audience, from the issuer `https://sts.windows.net/<tenant ID>/`. If the
   account has an identity provider for that issuer, add the audience to it. If not, add one with both. A provider
   made for the old audience can be for another issuer. Then name the provider and the audience in the role's trust
   policy.
   In Google, add it to the provider's allowed audiences. You can do this before the upgrade and keep the
   old audience until it's done.
3. Open each AWS connection. If **OIDC Audience** has a value, clear it so that the setting is used, or put
   the new application ID URI in it. A value there wins over the setting, so an old one stays refused
   until you change it.
4. Choose **Check access** on each connection. When it passes, remove the old audience in AWS.

For a stored Google file, download it again from Google, or correct the address or the service account.

A connection with an old value still loads, and you can still rename it or turn its schedule off. MOSAIC
refuses the value only when it signs in, and when someone saves a new one of that kind.

MOSAIC stores nothing new for this, so going back to an earlier version needs no cleanup. An earlier version
asks for `api://AzureADTokenExchange` again wherever **OIDC Audience** is empty, and lists `<prefix>` without the slash.
So keep both in AWS for as long as you may go back.

### Name the audience for renewing Bedrock keys

This concerns you only if MOSAIC was **built from `development`** since 23 December 2026, and a Bedrock endpoint
has **Renew automatically** on. No release has had key renewal yet, so there's nothing to do when you upgrade
from one.

`MOSAIC_AWS_FEDERATION_AUDIENCE` has no default any more, and `api://AzureADTokenExchange` is refused.
**Set another one before you upgrade.** The version you have already uses the setting, so renewal goes on
without a gap:

1. Register an application in Microsoft Entra ID, or use the one you made for reading bills. Set
   `MOSAIC_AWS_FEDERATION_AUDIENCE` to its application ID URI. **It has to give version 1 tokens:** check under
   **Manifest** that `requestedAccessTokenVersion` is `null` or `1`. If it isn't, and Google or another provider uses
   that registration, make a separate one rather than change it. [Renew a Bedrock key
   automatically](model-endpoints.md#renew-a-bedrock-key-automatically) has the steps. The version you have may
   not pass the setting on from azd or Terraform, so set it on the API's web app as well. Then you don't have to
   provision for it. If you do, with azd, deploy the real API, console and portal images afterward, as
   [above](#when-provisioning-is-required).
2. Get the new trust policy for each endpoint that renews its key. **Leave renewal on.** The page shows the
   policies only while you turn it on, and turning it off also stops reading AWS's model list. As a MOSAIC
   administrator, ask the API instead. The first call lists each endpoint's `endpointId` and `roleArn`, and the
   second is the one the page itself uses. It changes nothing:

   ```text
   GET /api/v1/bedrock-keys
   GET /api/v1/bedrock-keys/{endpointId}/role-setup?roleArn={roleArn}
   ```

   The answer has the `issuer`, the `audience`, and the `trustPolicy` and `permissionsPolicy` as text. **Look at the
   issuer.** It should be `https://sts.windows.net/<tenant ID>/`. If it ends in `/v2.0`, the registration gives version
   2 tokens, which the version you're upgrading to refuses, so go back to step 1. In AWS IAM, add the audience to
   the identity provider for that issuer. If the account has none for it, add one: the provider you made for the old
   audience can be for another issuer. Then replace the role's trust policy with `trustPolicy`. The permissions
   policy stays the same. A renewal that falls between steps 1 and 2 fails, and MOSAIC tries it again.
3. When the next renewal is due, or if you choose **Make a new key** or **Try again now**, check that the
   endpoint gets one.

**If you upgrade without it,** calls go on with the key in use. MOSAIC can't make the next one, and the
endpoint's page says so from the time it's due, when 6 h 05 min are left. **When the key in use ends, calls to
that endpoint fail.** That's at most 12 hours after the upgrade. Reading AWS's model list fails from the next
read. Do the same three steps then, or paste a key with **Replace API key**.

Nothing stored changes. An earlier version uses the setting too, so you can go back and leave it as it is.

### Expect old notifications about runs

In v0.1.0, v0.2.0 and v0.3.0, recovering an interrupted run could stop every later notification about
applies, unpublishes and syncs. After the upgrade, a deployment where that happened sends what was
waiting.

Those notices can be months old. They don't only go to administrators: people are also told that their
access is applied, or that applying it failed. An email or a Teams message doesn't say how old it is. To
see whether this happened to a deployment before you upgrade it, and to warn its users if it did, read
[If notifications about runs stopped](approvals-and-notifications.md#if-notifications-about-runs-stopped).

### Apply governed models one at a time

An upgrade can change the policy MOSAIC writes, and a gateway could refuse it. Since December 2026, a governed
model or pool whose apply fails
[goes back to what its callers had](model-publishing.md#when-a-governed-apply-fails). MCP servers and models on a
self-hosted gateway don't: a failed apply can leave them refusing every call. After an upgrade, apply one of
those first, at a quiet time, and check it before the rest.

### After the checks

Resume only the intended controls once the corresponding checks pass. Verify renewed successful
worker activity, backlog, unresolved receipts, and budget blocks again. Configuration alone is
not proof that work resumed or an external provider delivered anything.

### Optional runtime smoke tests

Keep paid inference and external test messages **out of the default upgrade checks**. Continued
real runtime access remains unverified unless separately tested. Before any such test, approve a
specific non-production offering and existing identity, accepted auth method, finite number of
requests/retries, time limit, token/output limit, and spend allowance. Do not enable a grant,
issue/reveal/rotate a key, consent a client, or obtain credentials as an implicit upgrade step.

For an inference-only smoke, use the
[caller request shape](call-models-with-entra-tokens.md#call-the-model) with an existing approved
runtime token and one approved authentication method. Set an explicit supported output/token
limit and the approved request/time bounds before sending; do not include token acquisition or
optional key steps from the caller guide.

The [model verifier](verification.md#verifying-a-real-gateway) is **not inference-only**. For
selected key-enabled user/application grants, it can create missing keys and reveals primary
keys. It also sends denial probes and exercises every enabled authentication method. Running it
requires explicit approval for those credential operations, probes, and all methods exercised,
in addition to the overall request/time/token/spend bounds. Include the denial probes in that
budget; permission for bounded inference alone does not authorize these operations.

The verifier requires `--send-model-requests` and defaults to at most 8 output tokens **per call**,
not a total-cost or total-request limit. Establish its exact request count for the selected
grants/methods before running it; do not invent a request-limit flag or run it broadly. Exclude
quota/limit proofs, watch/revocation flows, and model-calling MCP tools from a routine smoke.
Even retrieval/diagnostic queries can incur cloud charges.

Use existing approved authorization and record the actual result without tokens, keys, or model
output. A model grant is independent of an MCP grant. If target, credentials, runtime support, or
bounds are unavailable, record **not run**, not passed.

## Roll back or recover

**A previous image does not restore previous Cosmos contents, prices, grants, APIM policies,
Entra relationships, app settings, or provider receipts.** Choose the recovery class first:

| Situation | Action |
| --- | --- |
| Application regression, retained artifacts, old readers/writers proven compatible | Quiesce relevant work, verify retained image references/digests, then redeploy the compatible application set. Recheck configuration, pricing and runtime state before resuming. |
| Infrastructure/configuration/identity regression | Review and revert only the identified compatible deltas through approved tooling. Do not remove consent indiscriminately or redeploy an old template wholesale. |
| Interrupted apply or retained/unknown ownership | Diagnose the exact owner; stop its worker and confirm all submitted ARM operations terminal before explicit recovery. Preserve denial and ownership evidence, then review a fresh plan. |
| New persisted semantics not understood by the old build | Do not downgrade. Keep compatible recovery code or use a forward fix; prepare explicit manual/state recovery if necessary. Starting successfully is not compatibility evidence. |
| Corrupted state or a necessary restore | Use a separately approved, account-specific recovery procedure and reconcile Cosmos with current external state before allowing writes. Restoring a backup is not an application rollback. |

### Reuse compatible retained images

First confirm old/new document, policy/compiler, frontend/API, and worker-ownership compatibility.
Preserve the current failure evidence and change record; do not delete newer records to force an
old reader to accept them. Resolve each retained tag's digest again and compare it with the
pre-upgrade artifact record.

With the same maintenance/compatibility gates as an upgrade, redeploy one service at a time and
check each outcome before continuing:

```powershell
azd deploy api --environment "<existing-environment>" --from-package "<retained-api-image-reference>"
```

```powershell
azd deploy web --environment "<existing-environment>" --from-package "<retained-web-image-reference>"
```

```powershell
azd deploy portal --environment "<existing-environment>" --from-package "<retained-portal-image-reference>"
```

Each placeholder is the **actual retained, fully qualified image tag**, verified against its
recorded digest, not a constructed version name or `latest`. The CLI help documents this image-tag
form; digest-reference deployment is not established by this guide. If a tag moved, the image was
deleted, pull access is missing, or compatibility is uncertain, stop rather than selecting a
different artifact silently. Rebuilding old source requires a new reviewed artifact decision.

Restore only compatible configuration deltas from protected records. An image rollback does not
restore runtime `config.js` values independently of host settings. Repeat the full applicable
[verification checklist](#verify-the-upgrade), including pricing/history and budget effects of
the older bundled seed, before declaring recovery complete.

### Preserve ownership and handle non-downgradable state

Follow [approval/notification rollback](approvals-and-notifications.md#upgrade-operations-and-rollback):
disable new approval policies, pause evaluation, and stop new notification processing first.
Preserve requests, grants, audit, attempts, provider IDs, and receipts. Before any downgrade to an
older inline budget sender, disable legacy budget email and keep it disabled until queued/unknown
notices and send ownership have been reconciled. Stopping only the new worker cannot prevent an
older sender from replaying notices.

An older price reader must understand committed billing publication markers and their **exact
immutable price-version membership**. Do not downgrade to a reader that exposes orphaned prepared
versions or hides committed history. Price versions are not edited/deleted to undo an approval:
corrections require reviewed effective-dated versions. Newer seed/manual/billing history and its
budget consequences need review even if no restore occurs. See
[billing recovery](pricing.md#schedules-late-data-and-recovery) and
[price history](pricing.md#adding-and-correcting-prices).

An API from before [model onboarding](model-onboarding.md) can't read some of what this version saves:

- **Model discovery** fails on endpoints read since the upgrade.
- **Notifications** about new models use types and links the older API rejects. One that's still queued
  stops the older worker from processing the queue. One already in an administrator's inbox makes the
  inbox page that contains it fail to load.

Before you downgrade, turn off **Check for new models** and **Automatic deployment**, set
`MOSAIC_MODEL_ONBOARDING_ENABLED=false`, and keep this version running for a few minutes, until
`GET /api/v1/notifications/deliveries` lists nothing `queued`, `retrying` or `sending`. Notices already in an inbox stay until they expire, 90 days after they were sent unless you
changed the retention, and turning onboarding off doesn't remove them. If administrators can't be
without their inbox for that long, use a forward fix instead of a downgrade. The records are kept, and
upgrading again restores them.

For a retained publication lock, begin with diagnostics in
[interrupted-operation recovery](access.md#recovering-an-interrupted-operation). Name the exact
returned owner, including a retained metadata-mutation owner where applicable. Diagnostic recovery
with `confirmQuiesced:false` does not release the lock. Only an operator who stopped the original
worker and confirmed every submitted ARM operation terminal may attest `confirmQuiesced:true`.
Confirmed recovery may deliberately deny access; failed safe-state establishment remains
unknown/locked. A lock
[whose run was never saved](access.md#a-lock-whose-run-was-never-saved) wrote nothing, so releasing
it leaves access as it was. Refetch the publication and review a fresh plan before restoring access.
The same ownership boundary applies to [pools](model-pools.md#publishing-and-ownership) and
[MCP publications](publish-mcp-servers.md); never infer ownership from a resource's name.

An image from before [ADR 0038](adr/0038-cost-center-attribution.md) refuses to load cost-center
settings or applied grants that carry an attribution policy. Before going back to one, set
**Cost centers > Attribution** to its defaults (header optional, no order, priorities or exceptions),
save, and apply every model, pool and MCP server it affected.

That isn't enough once usage has been rolled up. A gateway applied with this version records which calls
named no cost center, and the rollup stores that count in `usage-rollups` for every tenant, whether or not
a policy was ever saved. An older image refuses those records too, and clearing the policy doesn't remove
them. So after the first rollup, go back only to an image that includes ADR 0038, or follow the
[recovery procedure](#restore-state-only-through-a-separate-recovery-procedure).

The same goes for a gateway that serves a [standalone Bedrock model](model-publishing.md#standalone-bedrock) in
Azure Commercial. Once its access has been applied with this version, the rollup counts the calls that
[couldn't have used prompt caching](analytics-reference.md#whether-a-bedrock-call-could-have-cached), and an
image from before that refuses the usage records that hold a count.

The rule that
[keeps a day whose token counts are gone](adr/0019-usage-telemetry.md#amendment-2026-12-28-a-day-whose-token-counts-are-gone-keeps-them)
adds nothing that an older image refuses. The number it needs, of calls that have token counts, is in daily and
monthly records of its own, which an older image never asks for. But an older image compares only calls, so:

- **Don't run a Backfill on it for days whose token counts the workspace may have deleted.** If it still has the
  calls, the older image puts zeros in place of those days' tokens, for every model, and takes them out of the
  month too.
- **It drops the number from each day and month it writes.** After the next upgrade, the rollup records it again for
  today, yesterday and their month. A backfill does that for older days, while the workspace still holds their logs.
  Run one too if the older image failed partway through a rollup, because a month can otherwise stay as it was.

The source of v0.1.0, v0.2.0 and v0.3.0 each loaded a rollup of plain calls that this version wrote, and left out only
those records. That was a check of the source on 28 December 2026, not a rollback of a deployment.

An image from before [ADR 0048](adr/0048-tags-from-token-claims.md) refuses to load any record that holds a
tag from the sign-in token. One such model, pool or MCP server fails the whole list it's in. Before going
back to an older image:

1. Turn off **Record tags on calls** in **Cost centers > Tags**.
2. Apply, or unpublish, every model, pool and MCP server that page lists. Either one clears the tags from
   its record.
3. Wait for every Apply and unpublish to finish, and
   [recover any that was interrupted](access.md#recovering-an-interrupted-operation). An older image reads
   every unfinished run when it starts, and one that holds a tag stops it closing the others.

Your tag definitions can stay: an older image never reads them, and they work again after the next upgrade.
Usage already rolled up is unaffected.

**Those steps don't clear the history.** Each review saved and each run made while tags were on keeps the
tags it had, even a review nobody applied. MOSAIC has no step that removes them. On the older image:

- The run history of a model, pool or MCP server with such a run doesn't load at all, not even its other
  runs. Neither does that run or review on its own.
- A review saved while tags were on can't be applied. Review the item again on the older image first.

Calls, publications and usage don't depend on that history, and it loads again after the next upgrade. If
you need it in the meantime, go back only to an image that includes ADR 0048, or follow the
[recovery procedure](#restore-state-only-through-a-separate-recovery-procedure).

An image from before [ADR 0053](adr/0053-runtimes-that-are-gone.md) refuses to load a self-hosted gateway while it's
reported as gone. Before going back to one, withdraw every report, and recover any run that was cut off. An unpublish
or a recovery made while a report stood keeps what allowed it, so on the older image the run history of that model or
MCP server doesn't load. Gateways that were never reported, and their history, aren't affected.

An image from before [pull request 301](https://github.com/microsoft/mosaic-apim/pull/301) refuses to load two kinds of
record that this version saves, and one such record fails the whole list it's in:

- **Any gateway that has a managed identity, once this version has read it.** Its record then says which identity a
  policy signs in with, whether or not anyone uses Anthropic. No step in MOSAIC removes that, so the older image can't
  list your gateways at all. This applies even where usage was never rolled up.
- **An Anthropic endpoint that [signs in without a key](model-endpoints.md#sign-in-to-anthropic-without-a-key), and a
  publication saved for one.** Anthropic endpoints with a key aren't affected.

So once a gateway has been read, go back only to an image that includes that change, or follow the
[recovery procedure](#restore-state-only-through-a-separate-recovery-procedure). The older source refused each of these
records when it was given one this version wrote. That was a check of the source on 28 December 2026, not a rollback of
a deployment.

An API from before [model classes](model-adoption.md), or from before cost centers' rules for new models, never reads
them, so there's nothing to clear before you go back. What you saved is kept, and works again after the next upgrade.
Nobody can change it in between. If a model was removed and published again meanwhile, it has no class. An API that has
classes but not rules lets someone remove a class that a rule names. That rule then matches no model of that class.

If you [turned on noticing new models](model-adoption.md#turn-it-on), an API from before that runs nothing, but the
switch stays on in the store:

- **Models published while you're back on it count as new** after the next upgrade. To avoid that, turn the switch off
  before you go back.
- Held models wait unseen, and are there after the upgrade.
- A cost center keeps each model that was approved for it.
- An approved model with Automatic access may still have `accessSynced` as `false`. Then its group has no grant yet. Save
  that cost center's access by hand on the older API, or wait for the next upgrade.

The console says which version of a cost center's limits or access a save started from. An API from before that refuses
such a save with a `422`, and saves nothing. So after you go back, anyone who still has a cost center open from the newer
version has to reload the page. Scripts that send `expectedVersion` or `expectedResourceAccessVersion` have to leave it
out.

Earlier internal-managed-group cost centers have an explicit
[old-MVP reconfiguration boundary](development.md#cost-center-development-and-old-mvp-data), not a
production migration or silent member copy. An old image cannot undo real Entra membership edits
or copied keys. Recreating records, moving charges to General, or deleting data is not rollback.

An API from before [Bedrock key renewal](model-endpoints.md#renew-a-bedrock-key-automatically) ignores
its records and renews nothing. A key MOSAIC made works for 12 hours at most. After a downgrade, paste a
key on each endpoint that had **Renew automatically** on. That API takes keys of up to 512 characters, so
a short-term key made from an AWS role doesn't fit and a long-term key does.

An API from before [MOSAIC's own sign-in to Anthropic for billing](pricing.md#anthropic-let-mosaic-fetch-a-month) never
looks for those connections. So they don't stop its **Billing data** page from loading, and their schedules don't run.
Months they fetched load like an uploaded file. The connections work again after the next upgrade. **The rule at
Anthropic stays valid in the meantime**, so archive it if you don't plan to come back. That older API also doesn't check
whether a new endpoint uses the same rule. This was a check of the source on 29 December 2026, not a rollback of a
deployment.

An API from before [ADR 0056](adr/0056-openai-without-a-key.md) refuses to load an OpenAI API endpoint that
[signs in without a key](model-endpoints.md#sign-in-to-openai-without-a-key), and one such endpoint fails the
whole list it's in. Remove those endpoints before you go back to an older image. The models reviewed on them
are removed too. OpenAI API endpoints with a key aren't affected.

### Restore state only through a separate recovery procedure

If forward recovery cannot repair corrupted state, use the actual account's supported backup/
restore route with separate approval for its resource, data, permission, and availability effects.
Preserve current records/evidence before a restore, select a consistent recovery scope/point, and
record what writes or history would be lost. Some restore paths require another account plus
endpoint, network, and RBAC changes; do not assume a universal in-place rewind.

Before admitting writers or restoring runtime access, reconcile recovered intent, operation
owners/locks, grants and revocations, prices, audit/history, budget/usage state, and notification
receipts with **current** APIM policies/subscriptions, Entra relationships, Key Vault references,
and provider outcomes. A backup can predate a revocation while APIM or Entra has already changed;
blindly replaying it can broaden access or duplicate delivery. Expired operational records or
discarded raw billing uploads are not promised recovery material.

There is no generic MOSAIC restore command here. If the compatible reader/writer or reconciliation
procedure is unavailable, keep the affected state isolated and escalate for explicit manual
recovery rather than claiming that a successful container start made it safe.

## Evidence and unverified exercises

**No live upgrade, image rollback, identity change, runtime smoke, or Cosmos restore has been
executed to validate this runbook.** Source/CLI review is not production evidence. For a separately
authorized non-production exercise, keep this record in protected operational records:

| Exercise | Required evidence | Status for this guide |
| --- | --- | --- |
| Target/artifact/backup readiness | Existing-target match, source range, retained three-image set/digests, compatibility decision, actual backup/restore prerequisites. | Unverified live |
| Application-only update | Successful remote build/deploy for API, console, and portal, expected images/configuration, and the applicable verification results above. | Unverified live |
| Provisioning, if required | Reviewed hook/resource/permission effects match intent; real application images and intended configuration follow provisioning. | Unverified live |
| Worker and access continuity | Actual host/worker evidence, preserved pricing/history and ownership, existing APIM configuration; real runtime success only if explicitly exercised. | Unverified live |
| Compatible image rollback or interrupted-operation recovery | Retained-artifact deployment or exact-owner recovery after proven quiescence, reconciled state, and no unsafe grant/notification replay. | Unverified live |
| Cosmos restore, only if required | Actual account-specific restore, data-loss/recovery outcome, repaired endpoint/network/RBAC configuration, and external-state reconciliation. | Unverified live |
| Optional paid/external smoke | Separate approval, finite request/retry/token/time/spend bounds, actual result, and required cleanup. Otherwise record not run. | Not run |

Record target/revisions/artifacts, expected versus actual results, timestamps, redacted failure
evidence, recovery decisions, and the operator responsible. Mark unavailable checks unverified or
not enabled; do not promote a partly exercised journey to a tested production guarantee.
