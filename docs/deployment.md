# Deploy MOSAIC to Azure

[Documentation](README.md) | [MOSAIC](../README.md)

Check the [prerequisites](development.md#prerequisites) first. These commands provision the
reference hosting deployment; they are separate from publishing a model through a managed gateway.
For identities and network paths, see [architecture](architecture.md).

**APIM provisioning is opt-in.** By default, both paths deploy MOSAIC and its backing services
without creating or requiring an APIM instance. Register existing gateways afterward; they can
remain in their own networks. APIM is still required for runtime model/MCP calls, not for standing
up MOSAIC. See [gateway deployment choices](#gateway-deployment-choices).

For an existing environment, use [Upgrades and recovery](upgrades.md) instead of repeating
initial provisioning.

Deploy released code: `main` or a [release](https://github.com/microsoft/mosaic-apim/releases).
A plain `git clone` checks out the default branch, `development`, which holds changes that haven't
been through `staging` yet:

```powershell
git clone --branch main https://github.com/microsoft/mosaic-apim.git
```

- [Deploy with `azd`](#deploy-with-azd)
- [Before you deploy](#before-you-deploy)
- [What gets deployed](#what-gets-deployed)
- [Deploy with Terraform](#deploy-with-terraform)
- [Optional cost-center group management](#optional-cost-center-group-management)
- [Billing-derived pricing](#billing-derived-pricing)

## Before you deploy

Both supported deployment paths create a **public reference deployment**. Private endpoints,
VNets and private DNS are an [administrator-owned extension](private-networking.md), not an
`azd up` or Terraform option. Azure Policy that requires private-only access can block this
reference deployment; do not bypass organizational policy to deploy it.

| Prerequisite | What the administrator must arrange |
| --- | --- |
| Subscription and region | An active Azure subscription, approved resource group/location and sufficient regional App Service, Cosmos and ACR capacity/quota; APIM capacity is needed only if opting into a new gateway; review costs before provisioning |
| Azure permissions | Resource creation and role-assignment permissions at the deployment scope, including Cosmos SQL role assignments; Contributor alone does not grant Azure RBAC role-assignment writes |
| Entra permissions | A deploying user who can manage registrations/service principals and assign the initial Admin role; separately arrange privileged consent for the API managed identity's baseline Graph application permissions and the model client's delegated consent |
| Resource providers | Ensure `Microsoft.Web`, `Microsoft.ContainerRegistry`, `Microsoft.DocumentDB`, `Microsoft.KeyVault`, `Microsoft.OperationalInsights`, and `Microsoft.Insights` are registered; `Microsoft.ApiManagement` is additionally needed in the subscription hosting a new gateway. If the deployer cannot register them, have the subscription administrator do it first |
| Operator tools | Azure CLI and Python 3.12 for either path; Azure Developer CLI for Bicep/azd, or Terraform 1.7+ for standalone Terraform |
| Build access | ACR Tasks access to source/build context, base images, npm/Python package sources and the selected Python index; default remote builds do not require local Docker |
| Connectivity | Operator access to Azure management, Microsoft Graph and Entra; browser access to the public console, portal and API; required runtime service/identity/telemetry egress |
| Inputs | Subscription, environment name, region and a Python package index; identity IDs are produced by bootstrap. Publisher name/email apply only when creating APIM; bootstrap derives defaults from the deploying user |
| State for Terraform | Secure local state or administrator-provisioned remote backend storage/container and its RBAC; use a fresh environment, not an existing azd deployment |

For example, an authorized administrator can register a missing provider with
`az provider register --namespace Microsoft.Web`, then inspect its registration state.
Registration does not prove regional SKU availability or grant deployment permissions.
See [development prerequisites](development.md#prerequisites) for permission details and
optional capabilities. No existing model or gateway is needed to stand up the normal hosting
deployment; actual model use needs an independently provisioned backend and permissions.

## What gets deployed

| Service/capability | Bicep / `azd up` | Standalone Terraform | Must exist beforehand? |
| --- | --- | --- | --- |
| Deployment resource group, Linux App Service plan and three Web Apps | Created | Created | No |
| ACR and API/console/portal images | Created; remote build/deploy | Created; explicit build and plan/apply | No |
| Cosmos DB, database and five containers | Created | Created | No |
| Backend vault and isolated management vault | Created | Created | No |
| Log Analytics, Application Insights, diagnostics | Created | Created | No |
| Co-located APIM gateway, its loggers and scoped permissions | Optional; `MOSAIC_DEPLOY_APIM=true` | Optional; `deploy_apim=true` | No; omitted by default, with no existing gateway required |
| Entra registrations, initial Admin assignment, redirect setup | azd hooks | Explicit Python bootstrap/configure | Tenant and required administrator permissions must exist; inspect consent warnings |
| AI account/model deployment, other model providers or MCP servers | Not created | Not created | Only before using those optional backends; separately configure quota and inference access |
| Email mailbox, Teams channels/bot, billing exports/connections | Not created | Not created | Only when enabling each capability; follow its setup guide |
| Terraform remote-state storage | Not used | Administrator-owned, optional backend | Before initializing that backend |
| VNets, VPN/ExpressRoute, DNS resolvers/zones, private endpoints, private build runners | Not created | Not created | Administrator-owned design and implementation; see [private networking](private-networking.md) |

`azd up` **will deploy the public hosting services and application images**, not the private
reference diagram. No APIM subnet, APIM private endpoint or APIM private DNS zone is required for
MOSAIC-only hosting. Infrastructure provisioning alone does not publish an AI model, assign
every portal user, or prove runtime authorization.

## Gateway deployment choices

| Choice | Bicep / azd input | Terraform input | Result |
| --- | --- | --- | --- |
| MOSAIC only (default) | `MOSAIC_DEPLOY_APIM=false`; leave external ID empty | `deploy_apim=false`; leave external ID empty | No gateway is created or bootstrapped; register existing gateways later |
| Create a gateway alongside MOSAIC | `MOSAIC_DEPLOY_APIM=true` | `deploy_apim=true` | Creates a public APIM, its scoped permissions and telemetry; publisher name/email and APIM capacity are needed |
| Reference an existing bootstrap gateway | `MOSAIC_DEPLOY_APIM=false` and `MOSAIC_EXTERNAL_BOOTSTRAP_APIM_RESOURCE_ID` | `deploy_apim=false` and `external_bootstrap_apim_resource_id` | Configures a bootstrap reference only; does not adopt or grant permissions/configure diagnostics on the existing gateway |

For native Bicep, the corresponding parameters are `deployApim` and
`externalBootstrapApimResourceId`. A reference is optional, not a prerequisite for deployment.
When using existing gateways, an administrator must separately arrange the API identity's
gateway permissions and telemetry access before checks/management can succeed.

To opt into a new gateway with azd, run `azd env set MOSAIC_DEPLOY_APIM true` **before** `azd up`.
The Entra bootstrap derives publisher metadata from the deploying user; inspect the saved
publisher name/email. Native Bicep callers must supply `apimPublisherName` and `apimPublisherEmail`.
For Terraform examples, see the [gateway choices](../infra/terraform/README.md#gateway-choices).

**Existing deployments:** before provisioning with these new defaults, explicitly retain
`MOSAIC_DEPLOY_APIM=true` / `deploy_apim=true` if the environment already owns an APIM.
In Terraform, changing an existing owned gateway to `false` **plans its destruction**, including
gateway-specific permissions and telemetry. It does not convert it to an external reference.
Bicep's incremental deployment normally leaves the omitted resource in Azure, but clearing its
bootstrap settings changes MOSAIC's configuration. Review the intended lifecycle and every
resource/configuration change; see [upgrades](upgrades.md#when-provisioning-is-required).

Private gateway networking remains an administrator-owned choice. The
[primary private-network example](private-networking.md#address-plan-and-boundaries) reserves
no APIM subnet or APIM endpoint capacity; a separate optional co-located example shows those
additions. Existing gateways do not have to move into MOSAIC's VNet.

## Deploy with Terraform

Use the [standalone Terraform guide](../infra/terraform/README.md) for native infrastructure,
Entra bootstrap, reviewed plan/apply, container builds, readiness, updates and removal.
It needs no azd installation. Bicep and Terraform are alternative owners of a fresh deployment;
do not apply both to the same resources.

## Deploy with `azd`

Sign in and create the normal development environment:

```powershell
az login
azd auth login
az account set --subscription <your-subscription-id>
azd env new mosaic-dev
azd env set AZURE_SUBSCRIPTION_ID <your-subscription-id>
azd env set AZURE_LOCATION eastus2
azd env set MOSAIC_PYTHON_INDEX_URL "https://pypi.org/simple"
azd up
```

`azd up` shouldn't ask you for any infrastructure parameter. If it prompts for `apiAppClientId` or
another identity value, or a deployment stops because one is empty, see
[If `azd up` asks for an identity value](#if-azd-up-asks-for-an-identity-value).

The preprovision hook idempotently creates separate single-tenant Entra registrations:

- `mosaic-dev-api`: `access_as_user` delegated scope, plus an `Admin` and a `User` app role
- `mosaic-dev-spa`: administrator console SPA redirects and delegated permission to the API
- `mosaic-dev-portal`: end-user portal SPA redirects and delegated permission to the API
- `mosaic-dev-model-runtime`: the separate audience for APIM model calls, with the
  `Models.Invoke` delegated scope, `Models.Invoke.Application` application permission,
  `Mcp.Invoke` delegated scope and `Mcp.Invoke.Application` application permission. Bootstrap
  configures `groupMembershipClaims: SecurityGroup` so user, application and agent runtime tokens
  can carry Entra security-group object IDs.
- `mosaic-dev-model-client`: a public client people sign in with to get model-runtime tokens. It
  has no secrets, certificates or app roles, and its only permissions are delegated
  `Models.Invoke` and `Mcp.Invoke`, with tenant-wide admin consent. Interactive
  (`http://localhost`) and device code sign-in both work.

It assigns the deploying user the initial `Admin` role. The postprovision hook adds the deployed
web redirect and the deployed portal redirect, the latter from the `PORTAL_APP_URL` output of
the portal App Service. A directory authorization failure stops deployment and identifies the
failed operation; identity setup is never skipped. Graph directory lookup needs admin consent for
`User.ReadBasic.All`, `GroupMember.Read.All` and `AgentIdentity.Read.All` on the API managed
identity. Application and managed-identity search additionally needs `Application.Read.All`;
optional people and administrator photos need `ProfilePhoto.Read.All`. Neither additional
permission is granted automatically; see [identity photos and permissions](identity-photos.md).
The model client's delegated consent also needs Cloud Application Administrator,
Application Administrator or Privileged Role Administrator. Without one of those roles the hook
prints warnings with exact commands for an administrator, and deployment continues. People can't
get tokens with the model client until its consent exists, and directory lookup stays degraded
until the Graph consent exists.

### If `azd up` asks for an identity value

`azd up` reads the infrastructure parameters before it runs the preprovision hook, which is what
creates the Entra registrations and saves their IDs. Older copies of `infra/main.bicep` gave those
parameters no default, so on a new environment azd prompted for `apiAppClientId`. They now default
to empty, and the template stops the deployment if one is still empty when it is used.

Don't type a value. Cancel the prompt, run the hook yourself, then provision and deploy:

```powershell
azd hooks run preprovision
azd provision
azd deploy
```

`azd provision` on its own runs the hook before it reads the parameters. If you deploy
`infra/main.bicep` without azd, pass all seven identity parameters yourself: `tenantId`,
`apiAppClientId`, `apiServicePrincipalObjectId`, `spaAppClientId`, `portalAppClientId`,
`apiApplicationIdUri` and `apiScope`. That needs Bicep 0.33.13 or later, the first release with the
`fail()` function the template uses. azd installs a recent enough Bicep itself; for the Azure CLI,
run `az bicep upgrade`.

### Model client and portal access

To skip the model client, run `azd env set MOSAIC_ENTRA_MODEL_CLIENT false` before provisioning.
The hook then leaves any existing model client registration and consent alone, and keeps
`MOSAIC_MODEL_CLIENT_ID` as set. So you can point it at a client you manage yourself, as long as
that client is consented for `Models.Invoke` and `Mcp.Invoke` when it is used for both models and
MCP. Also set `MOSAIC_ENTRA_MODEL_CLIENT` to `false` before you revoke the model client's consent,
or the next `azd provision` grants it again.

Assign the `User` app role — normally to an Entra group — to everyone who should reach the portal.
Tenant membership alone does not grant it.

People with a user grant sign in with the model client to request
`api://<model-runtime-client-id>/Models.Invoke`. Bootstrap writes its client ID as
`MOSAIC_MODEL_CLIENT_ID`, and connection details show it as `entraClientId`. See
[Call a published model with an Entra token](call-models-with-entra-tokens.md). Any other
delegated client needs its own consent for that scope. Applications use the
`Models.Invoke.Application` permission and request `api://<model-runtime-client-id>/.default`.
Agent identities use the same `.default` runtime scope through the Agent ID token flow, and agent
users use the delegated scope through their parent agent identity. See
[Call a published model with Microsoft Entra Agent ID](call-models-with-agent-identities.md).
For published MCP servers, people and agent users request
`api://<model-runtime-client-id>/Mcp.Invoke`; applications and agent identities request
`api://<model-runtime-client-id>/.default` and need `Mcp.Invoke.Application`. See
[Connect to MCP servers published through MOSAIC](connect-to-mcp-servers.md).
Assign these permissions through normal Entra administration. A MOSAIC resource grant does not silently
consent a client, create an identity, assign app roles, or grant Microsoft Graph permissions. The
only delegated runtime consent bootstrap creates is for the model client's `Models.Invoke` and
`Mcp.Invoke` grant. Bootstrap exposes
`MOSAIC_MODEL_RUNTIME_CLIENT_ID`; this must not be the MOSAIC control-plane API's client ID.

## Billing-derived pricing

The **Pricing > Billing data** workflow accepts supported USD extracts or read-only Azure, AWS,
and GCP billing connections. Provision the provider export/dataset, narrowly scoped IAM and
federation first; MOSAIC does not create billing infrastructure or grant itself access.

- Set `MOSAIC_MANAGEMENT_KEY_VAULT_URI` to the isolated API-only management credentials vault
  before saving production billing secrets. APIM identities must not access it. External secret
  references remain externally owned; connection rotation/deletion never deletes those secrets.
- `MOSAIC_BILLING_REFRESH_ENABLED=true` and
  `MOSAIC_BILLING_REFRESH_INTERVAL_SECONDS=300` run polling and per-connection opted-in monthly
  schedules. Keep at least one API replica awake, use durable Cosmos state, and set
  `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON=true` only when actual hosting guarantees it.
- To read AWS or Google bills without a stored key, set `MOSAIC_BILLING_FEDERATION_AUDIENCE`
  (`billing_federation_audience` in Terraform) to the application ID URI of an app registration you
  make for it. Provisioning doesn't make one. Empty by default, and then the API has no such setting.
  `MOSAIC_AWS_FEDERATION_AUDIENCE` (`aws_federation_audience`) works the same way for
  [renewing Bedrock keys](model-endpoints.md#renew-a-bedrock-key-automatically). On an installation that's
  already running, provisioning with azd for either one
  [puts placeholder images back](upgrades.md#when-provisioning-is-required).
- The worker prepares **drafts only**. Review normalized evidence, exclusions, deployment
  bindings and effective date before **Publish rates**. The UTC approval date is the default;
  backdating can change reported spend and budget blocking at the next budget check.
- Retrieval/checks can incur cloud read/query charges. A complete month can still acquire late
  adjustments; failed/empty retrievals never replace approved rates.

See [Pricing](pricing.md#connections-and-least-privilege) for exact schema/auth forms,
provider-specific least privilege, query/file bounds, scheduler readiness and recovery.
Publication is not invoice reconciliation, FX, automatic approval, or a markup feature.

## Optional cost-center group management

The directory-read baseline above remains read-only. Group management is an **optional,
separately consented API-identity capability**, not an APIM requirement or a side effect of normal
deployment. A MOSAIC Admin role and Azure subscription access do not grant directory consent.

1. Identify the API host's actual service principal in the configured tenant. Review existing
   permissions before granting more; do not grant these permissions to the console, portal,
   model client, runtime audience, or gateway identity instead.
2. Choose only the capabilities needed:

   | Capability | Explicit Graph application consent | Bootstrap opt-in, `postprovision` only |
   | --- | --- | --- |
   | Attach/verify an eligible existing group and read membership | Existing directory-read baseline; no new write consent | No group-write switch |
   | Create a center group | Optional `Group.Create` | `--grant-group-create` |
   | Add/remove user members from a bound group | Optional `GroupMember.ReadWrite.All` | `--grant-group-member-write` |
   | Add service principals, including managed identities and app-only agents | Additional separately consented `Application.ReadWrite.All` | `--grant-service-principal-member-write`, together with `--grant-group-member-write` |

3. Have a suitably privileged tenant administrator explicitly grant the selected application
   permissions to that API service principal. Use normal Entra/Graph permission administration
   or the bootstrap helper's explicit switches above; inspect
   `python scripts\mosaic_entra.py --help` before using them. Do not infer consent from
   saved deployment configuration. These permissions can be tenant-wide even though MOSAIC
   accepts mutations only for a center's verified bound group.
4. Inspect the reported creation, user-member, and workload-member capabilities independently.
   Capability checks are read-only, not test group creation/deletion. Permission denial and
   propagation delays must remain visible.
5. In center setup, attach an ordinary cloud-managed, assigned-membership, security-enabled,
   mail-disabled, non-role-assignable group, or explicitly create one. Review the warning that
   membership edits may affect other applications using an attached group. A group can bind to
   only one center.

After the API managed identity exists, an authorized administrator can preview the selected
creation/user-membership consent changes without applying them:

```powershell
python scripts\mosaic_entra.py postprovision --dry-run `
  --grant-group-create --grant-group-member-write
```

Only remove `--dry-run` after reviewing and authorizing the tenant consent changes. Workload-member
consent is a further, broad opt-in: add `--grant-service-principal-member-write` only when needed
and explicitly approved, together with `--grant-group-member-write`. These switches do not
create a cost-center group or add its initial members. Omitted switches leave optional consent
unrequested; they do not revoke permissions previously granted.

MOSAIC-created groups explicitly name the API service principal as owner; `Group.Create` must
not result in an ownerless group. Adding human owners is a separate choice with appropriate
lookup permissions, not something inferred from cost-center contact emails. Microsoft's
[creation contract](https://learn.microsoft.com/en-us/graph/api/group-post-groups?view=graph-rest-1.0)
documents additional lookup permissions for assigning other owners/members at creation.
`Application.Read.All` for optional lookup is **not** a substitute for the separately consented
`Application.ReadWrite.All` required by the
[service-principal add-member contract](https://learn.microsoft.com/en-us/graph/api/group-post-members?view=graph-rest-1.0).

Save a center before group creation. Missing consent or failed/uncertain creation leaves it
setup-required and recoverable; never retry an uncertain create as a new group blindly. A verified
attachment without membership-write consent supports a read-only Members view. No workflow
automatically consents app registrations, assigns runtime/Azure roles, or deletes an Entra group.
Membership removal deletes only the `/$ref` relationship, never the directory object.

APIM needs **no Graph permissions** for this feature. It matches validated JWT group IDs against
applied grants and does no per-inference directory lookup. Resource token/key enablement and
individual key paths remain explicit. Government is excluded from the new workflow.

**Preview limitation:** the direct Members list uses Graph **beta**, Microsoft's
[workaround for v1.0 omitting service principals](https://learn.microsoft.com/en-us/graph/api/group-list-members?view=graph-rest-1.0).
That listing API is subject to change and
[not supported for production use](https://learn.microsoft.com/en-us/graph/api/group-list-members?view=graph-rest-beta).
Do not treat the member editor as a production-supported directory integration. This limitation
is separate from APIM's stable JWT group-claim authorization; no live Entra/APIM interoperability
has been proved for this redesign.

Old MVP custom centers require explicit reconfiguration/recreation; there is no production
migration or silent member copy/data reset. Use fictional adapters for local tests and screenshots,
and obtain separate authorization for any live non-production group mutation or gateway check.
See [cost centers](cost-centers.md), [development fixtures](development.md#cost-center-development-and-old-mvp-data),
and [ADR 0030](adr/0030-entra-backed-cost-centers.md).

## Hosting and cost notes

`infra/main.bicep` configures the same `MOSAIC_PORTAL_URL` origin on the API and the administrator
console. The console container writes it into public `config.js` as `portalUrl` at startup so a
User-only caller can deliberately continue to the end-user portal. It is not an authorization
change or an automatic redirect. The value must be an HTTPS origin without credentials, a
non-root path, query, or fragment, and cannot be the console's own origin.

Roll out this setting with the infrastructure/app-setting update and a console container restart,
as well as the updated web image. An image-only deployment leaves an unconfigured console showing
**Portal link unavailable** with Sign out; it never guesses the portal address. No role or
app-registration changes are required.

The console and portal containers serve `index.html` and every SPA route with
`Cache-Control: no-cache`, `/config.js` with `no-store`, and the content-hashed files under
`/assets/` with `public, max-age=31536000, immutable`. After a redeploy, the next page load
revalidates `index.html` and picks up the new bundle and runtime configuration. The policy is in
`apps/web/nginx.conf` and `apps/portal/nginx.conf`, which are kept identical.

The default deployment has **no newly provisioned APIM cost**. The shared B1 Linux plan is
illustratively roughly USD 13–15/month and Basic ACR roughly USD 5/month, before consumption-based
Cosmos serverless, Key Vault and monitoring. If explicitly enabled, APIM Developer adds roughly
USD 51/month at continuous use and can take 30–60 minutes or longer to provision. Existing
gateways retain their own costs. These figures are not a current quote: verify regional SKU
prices and expected usage before provisioning.

Remove the environment when not in use:

```powershell
azd down --purge
```
