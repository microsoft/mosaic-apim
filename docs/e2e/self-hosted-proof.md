# Self-hosted gateway proof record

[Runbook](runbook.md) | [Self-hosted gateways](../self-hosted-gateways.md)

**Status: proven once, on 23 December 2026.** S1 to S15 passed on a real AKS cluster, for one Azure
OpenAI model and one MCP server. S16 wasn't run. The run also found faults in MOSAIC, listed
[below](#what-the-run-found). Each fix was then run against the same gateway.

A temporary API Management service and a one-node cluster were created for this and deleted
afterwards. MOSAIC ran on a workstation with its data in memory. The existing demo deployment wasn't
used, except for its Development Azure OpenAI account, where the gateway's identity had a temporary role.

| Field | Value |
| --- | --- |
| Date | 23 December 2026 |
| MOSAIC commit | `93264ca` and `3b50200`, and `ab66bb0` for publishing again. `3b50200` has the usage fix, `ab66bb0` the attachment fix |
| Parent service | API Management, Developer tier, Azure Commercial |
| Gateway image and digest | `2.13.2`, `sha256:6479b0596056e5ea7c3ce0e13e7e227641db55ae6b43a331b5c609308f6c54f8` |
| Kubernetes and region | AKS 1.36.6, one node, East US 2. The gateway had no public address |
| Model deployment and MCP server | GPT-5.6 Luna on Azure OpenAI, and this repository's [fixture server](../../e2e/mcp-servers/README.md) on a public HTTPS address |
| People | An administrator, and a second person who had no grant until the last stage |
| Model calls made | 52 of the 80 allowed. 50 asked for at most 16 output tokens. The two cancelled ones asked for 300, more than planned |

| Step | What it shows | Result |
| --- | --- | --- |
| S1 | The local address answers over a valid TLS certificate | Passed, with a private test certificate authority. The calls came through a port forward to the gateway's in-cluster service |
| S2 | The Azure-managed gateway refuses the same API | Passed |
| S3 | The runtime refuses a MOSAIC token and a token with no grant | Passed |
| S4 | One replica runs the registered digest | Passed |
| S5 | An ordinary chat call is served, and another API version is refused | Passed |
| S6 | A streamed chat call arrives in pieces and finishes | Passed |
| S7 | The runtime's own identity reaches the backend | Passed for the model and the MCP server |
| S8 | A limit refuses a call. Record which kinds | Passed for all four on the model: calls per minute, call quota, tokens per minute and token quota. Calls per minute on the MCP server |
| S9 | Served and refused calls are traced to grants | Passed. Traces took about two minutes to appear |
| S10 | A budget block reaches the runtime. Record how long it took | Passed, within 12 seconds of MOSAIC setting it |
| S11 | OAuth discovery names the local address | Passed |
| S12 | MCP tools are listed and called | Passed, with streamed answers |
| S13 | The MCP server refuses callers without access | Passed |
| S14 | Former callers are refused, and unpublishing removes only what MOSAIC created | Passed. The service's sample API, products and logger were left alone. The shared budget lists stay, by design |
| S15 | With Azure unreachable, how long the runtime keeps its last configuration. Measured by hand | It served a revoked caller for all 10 minutes it was cut off, and refused them within 6 seconds of reconnecting |
| S16 | A [self-hosted model server](../self-hosted-models.md) refuses a direct call without its key or certificate, or can't be reached at all if only its network protects it | Not run |

After S10, every check was confirmed. MOSAIC then let the model open to the second person, whose call
was served.

**S15 sets no upper limit.** The gateway showed no sign of stopping, so expect it to keep serving its
last configuration until it reconnects. Restarting it while it was cut off wasn't tried. Taking access
away in MOSAIC isn't enough while a gateway is cut off: stop the runtime in your cluster.

## Usage

MOSAIC's figures matched Azure's exactly when compared: 51 served model calls and 1,095 tokens.

| Kind of call | What was counted |
| --- | --- |
| Ordinary and streamed calls | Every call, and the same tokens the model reported |
| Streamed without asking for usage | Tokens are still counted |
| Streamed and cancelled part way | One call each, with every token the gateway had received, which is more than the caller read |
| Refused by a limit | A call with no tokens, marked as throttled or over quota |
| Refused for no token, a wrong token or no grant | A refusal, never a served call |

A budget added up the same usage and blocked on it. The price was made up for the test.

## What the run found

| Found | Now |
| --- | --- |
| Publishing to a real service failed three ways: one gateway read isn't supported, policies come back re-indented, and an MCP server's transport is never reported | Fixed in [#283](https://github.com/microsoft/mosaic-apim/pull/283) |
| MOSAIC couldn't count any self-hosted usage, because its query named a column `kind`, which Azure Monitor refuses | Fixed |
| An API unpublished and then published again answered 404. The gateway ignores an attachment that follows straight after a removal, even after a restart | Fixed: MOSAIC attaches a new link twice, which the gateway follows |
| The verifier didn't recognise one of the gateway's two token quota messages | Fixed |
| The [runbook](runbook.md#prove-a-self-hosted-gateway) left out several things the fixture needs | Corrected |

## Not covered by this proof

On-premises clusters, other clouds, several replicas, Premium tier, a local load balancer or DNS name,
a runtime on a private network with no public management address, and any provider other than Azure
OpenAI. Record those separately when someone runs them. A run against vLLM or NVIDIA NIM also needs the
[checks for self-hosted model servers](../verification.md#self-hosted-model-servers).
