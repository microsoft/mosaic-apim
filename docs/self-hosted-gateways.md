# Self-hosted gateways

[Documentation](README.md) | [Gateways](gateways.md) | [Architecture](architecture.md)

- [How it fits together](#how-it-fits-together)
- [What's supported](#whats-supported)
- [From closed to open](#from-closed-to-open)
- [The checks](#the-checks)
- [Run the verifier](#run-the-verifier)
- [Record a proof run](#record-a-proof-run)
- [Renew, revoke and unpublish](#renew-revoke-and-unpublish)
- [Count its usage](#count-its-usage)
- [What the figures can't tell you](#what-the-figures-cant-tell-you)

A self-hosted gateway is the API Management runtime running in your own Kubernetes cluster. You
publish to it when callers, or the servers they call, sit on a network that traffic shouldn't
leave. MOSAIC still manages one API Management service. The self-hosted gateway is one of the
places that service's APIs can run.

> **Proof status.** This path was proven on 23 December 2026, on a temporary AKS cluster with one
> Azure OpenAI model and one MCP server. On-premises clusters and other clouds haven't been proven.
> [The proof record](e2e/self-hosted-proof.md) has each result and what the run found.

## How it fits together

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/hybrid-self-hosted-gateways-dark.png">
  <img src="images/diagrams/hybrid-self-hosted-gateways.png" width="100%" alt="Hybrid architecture. In Azure, MOSAIC applies reviewed plans to one APIM service, and that service's Azure-managed gateway serves cloud callers, reaching Azure models and Amazon Bedrock and refusing APIs published to a self-hosted gateway. Below it are three sites: a private Azure network on AKS, proven in December 2026, and on-premises and another cloud, which follow the same pattern and aren't proven. At each site, local callers use a self-hosted gateway with a local HTTPS ingress, which reaches a local MCP server, pulls its configuration outbound from the APIM service, and calls Azure models with its own workload identity.">
</picture>

- **Callers stay local.** They call the local HTTPS address. The gateway checks their Entra token,
  grant and limits itself, without calling MOSAIC.
- **Configuration is pulled.** The gateway connects outbound to API Management for its
  configuration. Nothing in Azure connects in to it.
- **There's no fallback.** An API published to a self-hosted gateway is refused on the Azure-managed
  gateway, even when the self-hosted one is down.
- **The runtime has its own identity.** It calls Azure models with its Kubernetes workload identity,
  not with API Management's managed identity and not with a key.

## What's supported

| Part | First profile |
| --- | --- |
| Parent service | Azure Commercial, Developer tier, in **Manage** mode |
| Runtime | One replica of image `2.13.2`, identified by its digest |
| Where it runs | AKS. Other Kubernetes clusters with an OIDC issuer follow the same pattern, on-premises or in another cloud, but nobody has proven them |
| Models | Azure OpenAI chat completions, API version `2024-10-21`, JSON or streaming. [vLLM and NVIDIA NIM](self-hosted-models.md) on your own network can be registered and reviewed, but not applied yet |
| MCP servers | Streamable HTTP, with a workload identity audience |
| Callers | People, and for MCP also applications, with their own grant and an Entra token |

Caller keys, security-group grants, custom service-level policies, model pools and several replicas are
outside this profile. So are backend keys, except for a self-hosted model server. MOSAIC refuses them
rather than guessing.

## From closed to open

A runtime can only be measured once the API is attached to it. So MOSAIC attaches the API while it
refuses everyone, and opens it in steps as you prove each part.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-self-hosted-qualification-dark.png">
  <img src="images/diagrams/workflow-self-hosted-qualification.png" width="100%" alt="Qualifying a self-hosted gateway in six steps. Closed, while the runtime refuses every caller: 1 register the local address and image digest, 2 apply closed, which needs no evidence, 3 run the verifier's closed stage for the local ingress, the Azure refusal and one replica. Qualifying, with only the administrator's own grant: 4 grant yourself and apply, 5 run the traffic stage for chat or tools, refusals, limits and attribution. When every check is confirmed, open: 6 grant callers, who get the local address. If a check isn't confirmed, fix it and run again. Renew every 30 days.">
</picture>

| Stage | Who can call | What Apply needs |
| --- | --- | --- |
| **Attached closed** | Nobody | Nothing from the runtime |
| **Qualifying** | Only the administrator who applies | Local ingress and topology |
| **Open to callers** | Anyone the plan grants | Every check, and every kind of limit the policy uses |

The review of each plan shows its stage, each check with the day it was measured and the day it
expires, and what still blocks Apply. Apply reads the evidence again before it opens the API.

If the administrator who applies isn't the one in the grant, the plan counts as open. One
administrator can't use another's grant to skip the checks.

## The checks

| Check | What it means | Needed to |
| --- | --- | --- |
| Local ingress | The local address answers over TLS, and the Azure-managed gateway refuses this API | Qualify |
| Topology | Exactly one replica runs the image digest you registered | Qualify |
| Backend identity | The runtime reaches the model or server with its own identity. For a self-hosted model server it's called **Model server**: the runtime reaches it, and it refuses a direct call without its key or certificate | Open |
| Network boundary | A caller's machine can't reach the model server. Only for a [server protected by its network alone](self-hosted-models.md#the-network-boundary-check) | Open |
| Policy | Calls, streaming and refusals behave on this runtime | Open |
| Attribution | Served and refused calls are traced to grants, and a budget block arrives | Open |
| OAuth discovery | MCP clients are sent to the local address to sign in. MCP servers only | Open |

A self-hosted gateway skips a policy it doesn't support, without an error. So a limit counts only
after a proof run has seen it refuse a call. If a plan uses a kind of limit nobody has seen working
there, such as a token quota, the review names it and Apply stays blocked.

A proof run covers kinds of limit, not kinds of caller. The administrator proves the runtime with
their own user grant, and that also opens an MCP server to applications. If you want to see an
application's token accepted there, check it yourself with
[`verify_mcp_access.py`](verification.md#verifying-a-real-gateway).

## Run the verifier

`scripts/verify_self_hosted_runtime.py` makes the measurements. Run it from a machine that can reach
the local address. It changes nothing, and its report holds result codes only: no token, name,
address or model output.

Set the tokens as environment variables, as for the
[other verifiers](verification.md#verifying-a-real-gateway):

| Variable | Whose token |
| --- | --- |
| `MOSAIC_SMOKE_ADMIN_CONTROL_TOKEN` | Yours, for the MOSAIC API |
| `MOSAIC_SMOKE_USER_RUNTIME_TOKEN` | Yours, for models. For an MCP server, `MOSAIC_SMOKE_MCP_USER_RUNTIME_TOKEN` |
| `MOSAIC_SMOKE_UNGRANTED_USER_RUNTIME_TOKEN` | Someone with no grant. For an MCP server, `MOSAIC_SMOKE_MCP_UNGRANTED_USER_RUNTIME_TOKEN` |
| `MOSAIC_SMOKE_APPLICATION_INSIGHTS_TOKEN` | Yours, for `https://api.applicationinsights.io`, to look for traces |

**Closed stage.** Nothing it sends can be billed: every request that should be refused is one the
model would reject before doing any work.

```powershell
kubectl get pods -l app=<gateway-label> -o json > pods.json
python scripts\verify_self_hosted_runtime.py --stage closed `
  --api-base-url https://<mosaic-api-host> --gateway-id <gateway-id> `
  --runtime <self-hosted-gateway-name> --publication <api-name> `
  --ingress-origin https://<local-host> --pods-json pods.json --record
```

**Traffic stage.** It calls the model, so it needs `--send-model-requests`. Each call asks for at
most 16 output tokens, and `--max-model-calls` caps the run at 12 unless you change it.

```powershell
python scripts\verify_self_hosted_runtime.py --stage traffic `
  --api-base-url https://<mosaic-api-host> --gateway-id <gateway-id> `
  --runtime <self-hosted-gateway-name> --publication <api-name> `
  --ingress-origin https://<local-host> --entitlement <your-grant-id> `
  --send-model-requests --prove-limit `
  --application-insights-app-id <application-id> --await-budget-block 900 --record
```

- `--prove-limit` calls until the gateway's own limit refuses. Each run sees the first limit it
  reaches, so give your grant a small limit of the kind you want to prove, and run once per kind.
- `--await-budget-block` waits while you block the grant's cost center, and reports how long the
  block took to reach the runtime. Waiting isn't billed.
- `--application-insights-app-id` looks for this run's own calls. The verifier gives each request a
  trace ID, so set the API's Application Insights diagnostic to the **W3C** or **Legacy** correlation
  protocol. With correlation off, attribution can't be confirmed.
- `--tool` and `--tool-arguments` name a safe, read-only tool to call on your MCP server. Without
  them, the verifier calls the test fixture's `echo` and `add`, which a real server won't have.
- `--connect-to 127.0.0.1:8443` reaches a private address through a port-forward. The certificate is
  still checked against the real name. Only calls to the ingress go there, even if MOSAIC shares its
  name on another port.
- `--ca-bundle` adds the certificate authority that signed the local certificate.
- `--model-server vllm.models.plant.internal:8443` is needed when the API calls a
  [self-hosted model server](self-hosted-models.md#publish-and-prove-it). It must be the address
  approved in MOSAIC. The verifier then tries that server directly, so run it where your callers are,
  not in the gateway's cluster. `--model-server-connect-to` gives the server's IP address if its name
  isn't in DNS there.

The token must belong to the person who holds the grant you name. The verifier reads the grant from
what was last applied, not from its connection details, so it still works after evidence expires.

If the verifier can't connect, it reports the step as not run, not as failed. A wrong answer is a
failure, and recording it withdraws an earlier confirmation of the same check.

## Record a proof run

`--record` sends the report to MOSAIC. You can also select **Record proof run** in the publication's
review, or on the runtime under **Gateways**, **Self-hosted gateways**, and choose the file.

MOSAIC doesn't call the local gateway to repeat the measurements, because it usually can't reach it.
Recording a report is an administrator's statement that the verifier produced it, and it's audited
under their name. MOSAIC refuses a report that:

- is more than an hour old, or was made before the publication's last apply or unpublish ended, even one that failed
- measured a different runtime, image digest, address, backend or service-level policy
- claims proven traffic while no caller was enabled
- comes from a verifier with different rules

## Renew, revoke and unpublish

- **Renew.** Confirmations last 30 days. When they expire, traffic keeps flowing and nothing is
  written to API Management. New callers can't be added, and connection details are withheld, until
  you run the verifier again.
- **Remove some callers.** While the runtime's configuration is the one that was proven, this needs
  no evidence, even after every check has expired. If the configuration changed, for example the
  service-level policy, removing one person needs a new proof, because everyone else would keep
  access that nobody has measured.
- **Remove every caller.** This is the emergency path, and it never needs evidence. Disable every
  grant and apply, and the API is attached closed again. After a configuration change, it's also how
  you start proving again.
- **Unpublish.** A gateway that has lost contact with Azure keeps serving its last configuration. In
  the [proof run](e2e/self-hosted-proof.md) it served a revoked caller for as long as it was cut off.
  So disable the grants, apply, wait until that has finished, then run `--stage fence` with the token of
  someone whose grant you disabled. Only the grant lookup's own refusal counts: a spent quota or a
  blocked budget can lift by itself. Unpublish within an hour of that run. Any apply in between voids
  it, even one that fails. If the runtime no longer exists,
  [report it as gone](#if-the-runtime-is-gone) instead.
- **Recover a run that was cut off.** An operator needs a `--stage fence` proof for this too. Make it once
  the old process has stopped. It allows the recovery and nothing else, because MOSAIC can't tell when
  that run stopped. Before you unpublish, make another one after the recovery.

An apply still needs MOSAIC's write access to API Management and a service-level policy this profile
supports, even when it only closes the API. If you can't apply, stop the runtime in your cluster.

### Retire a gateway

To take a runtime out of MOSAIC, open it under **Gateways**, **Self-hosted gateways**, and select
**Retire this gateway**. The page shows five steps and which one you're on. You can leave and come back.

1. **Turn off everyone's access.** The page lists each publication that somebody can still call. Disable its
   grants, then review and apply it.
2. **Say whether it's still running.** If it is, record a proof run made with `--stage fence` for each
   publication. If it isn't, [report it as gone](#if-the-runtime-is-gone).
3. **Wait 24 hours,** if you reported it as gone. A proof run needs no wait.
4. **Unpublish** each publication, then remove its saved record. Remove an MCP server's grants before its record,
   disabled ones too. If MOSAIC made nothing in API Management for a publication, there's only its record to
   remove, after the same proof run or wait.
5. **Forget the gateway.** This removes its record from MOSAIC. It doesn't change API Management, and usage
   already counted stays in your reports. Remove any [model server](self-hosted-models.md) approved for this
   gateway first.

If nothing was ever published on it, the page goes straight to the last step. That step works even if the API
Management service was deleted, or MOSAIC lost its access to it.

If the page says that MOSAIC's sign-in API for MCP servers was left on the gateway, detach `mosaic-mcp-metadata`
from it in the Azure portal, then forget the gateway.

### If the runtime is gone

Unpublishing normally needs the runtime to answer. If it no longer exists, for example because its cluster was
deleted, answer **No, it no longer exists** in step 2 and report it as gone. **Do this only if no copy of it is
running.** A copy that's only cut off keeps serving the people it last knew, and MOSAIC can't see it or stop it.

Before you report it, look for the runtime in its cluster, and for connected instances under **Gateways** in the
Azure portal's API Management service. Then say what happened to it, confirm that no copy is running, and type its
name. If API Management still has the gateway, you also confirm that the portal shows no connected instance.

The 24 hours count from when the last of its publications was closed. If the gateway was deleted from API
Management without being closed first, access can't be turned off there any more, and they count from your report.

**If a publication's last run was cut off,** an operator has to recover it. MOSAIC can't tell when a restart cut a
run off, so that run keeps looking unfinished, even if the publication already shows its result. After ten minutes
the page offers the report beside it. Use it only if the gateway is gone. Then:

1. **Report the gateway as gone.** That allows the recovery straight away. MOSAIC refuses the report while somebody
   can still call a publication whose API is still attached to this gateway in API Management. If the run was an
   unpublish that your report already allowed, keep that report and go to step 2. If you withdraw it and make a new
   one, the 24 hours start again when the run is recovered.
2. **Recover the run** through the API, because the page can't do it. First make sure that the old process has
   stopped and that every change it sent to API Management has finished. Read the run's ID, `ownerId`, from
   `GET /api/v1/publications/{id}/lock`, then send it with your confirmation. For an MCP server, use
   `mcp-publications` instead of `publications`.

   ```text
   POST /api/v1/publications/{id}/recover
   {"runId":"<ownerId>","confirmQuiesced":true}
   ```

3. **Wait 24 hours** from the end of the recovery. Every publication on this gateway waits for it, with the two
   exceptions below.
4. **Unpublish** each publication.

The wait is different in two cases:

- **The run was an unpublish that the same report allowed.** Recovering it doesn't start the 24 hours again, so you
  can unpublish as soon as it's recovered.
- **The run's saved result still lets somebody in, and the API is no longer attached to this gateway in API
  Management.** Until you recover that run, the gateway's other publications wait 24 hours from the report. Once you
  recover it, they wait 24 hours from the recovery, like the publication itself.

[Recovering an interrupted operation](access.md#recovering-an-interrupted-operation) says what to check before you
confirm. If the recovery's answer says that no run was saved, nothing was changed: you don't need a report, and the 24
hours don't start again. The page can't tell you that. It shows such a change as unfinished too. See
[A lock whose run was never saved](access.md#a-lock-whose-run-was-never-saved).

**MOSAIC refuses the report** while a caller is still enabled, if a run starts or finishes or a proof run is recorded
while you're reporting, or if a proof run or a counted call shows that the runtime was running after you closed it. A
refused call counts too. If it's gone now, apply again with every grant disabled, and the wait starts again. The same
signs, or an apply, end a report you already made. The page then says why: withdraw the report, and report again.

**If a new gateway has the same name.** This applies when API Management no longer had the gateway as you reported it.
If somebody makes a new one with that name and attaches the API, MOSAIC won't unpublish, because it didn't make that
link. Detach the API from the new gateway in the Azure portal and try again. If you use the new gateway, withdraw the
report instead. You can withdraw it until you forget the gateway.

**What MOSAIC can't check.** Calls only count as a sign if you [count the runtime's usage](#count-its-usage). A
runtime that has lost contact with Azure can't send them. So if you're not sure:

- stop the runtime in its cluster
- remove its workload identity's access to the model or MCP server

While a report stands, nobody can be given access on that runtime and connection details are withheld. The report,
its withdrawal and what each unpublish relied on are recorded in the audit log.
[ADR 0053](adr/0053-runtimes-that-are-gone.md) explains the rule.

### If a published API answers 404

A running gateway can ignore an API that's attached to it straight after the same API was removed. It
then answers `404 Resource not found`, even after a restart. MOSAIC avoids this by attaching a new API
twice, so API Management's activity log shows it attached, detached and attached again. If you still see it,
for example after changing the gateway in Azure yourself, remove the API from the gateway in the Azure
portal and add it back.

## Count its usage

A self-hosted gateway doesn't send the Azure resource logs that MOSAIC reads for other gateways. It
can report to Application Insights, so MOSAIC counts its calls from there. Once you choose the
resource, its calls appear in the Dashboard, Analytics, budgets and the portal's usage report.

1. Open **Gateways**, **Self-hosted gateways**, and choose the gateway.
2. Under **Usage**, select **Set up usage reporting**.
3. Choose the Application Insights resource. MOSAIC suggests the one API Management already sends to.
4. Read the checks, and fix any that need attention. You can start before they all pass.
5. Select **Start counting this gateway**.

MOSAIC reads back as far as its other usage history, up to 90 days by default. It then reads again
every 15 minutes.

| Check | If it doesn't pass |
| --- | --- |
| MOSAIC can read it | Give MOSAIC's identity Monitoring Reader on the Application Insights resource. The check shows the command |
| Calls are arriving | Connect Application Insights in API Management, for **All APIs** or for each API, with verbosity at **Information**. An API applied before MOSAIC could count it has to be [proven again](#applied-before-mosaic-counted-usage) |
| Token counts are arriving | Add `"metrics": true` to API Management's [Application Insights diagnostic](https://learn.microsoft.com/azure/api-management/api-management-howto-app-insights#emit-custom-metrics), and turn on custom metrics with dimensions in Application Insights |
| Application Insights keeps every call it gets | Set the resource's data sampling to 100% |

To read another resource, or to stop, select **Change**. Calls already counted stay in every report.

### Applied before MOSAIC counted usage

The policies on these gateways now report each call, so the verifier's rules changed to version 2.
Proof runs recorded before that don't count. An API that was already open keeps serving calls, but
its connection details are withheld, new callers can't be added, and its calls aren't counted.

To bring it up to date, prove it again [from closed to open](#from-closed-to-open): disable every
grant and apply, run the closed stage, then qualify and open it. Nobody else can call it meanwhile.

## What the figures can't tell you

- **Every call.** Microsoft doesn't guarantee that everything a self-hosted gateway reports arrives.
  If it loses its connection to Azure, some calls are never reported. MOSAIC marks each figure this
  affects with [At least](usage-analytics.md#at-least).
- **When a budget is spent, exactly.** A budget acts on the calls that were reported, so it can let
  through more than its amount. A block does reach the gateway.
- **Tokens for more than 100 grants.** Application Insights keeps 100 values for each dimension of the
  token metric, and drops the rest without an error. Those calls count, but their tokens and cost
  don't.
- **Exact streaming tokens.** API Management estimates them, and a stream that breaks off can be
  counted wrong.
- **One limit across gateways.** Each gateway counts its own limits. Someone with access through two
  gateways has each gateway's limit.

[ADR 0035](adr/0035-self-hosted-evidence.md) records why the gate works this way, and
[ADR 0044](adr/0044-self-hosted-usage.md) records how usage is counted.
