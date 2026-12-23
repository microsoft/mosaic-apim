# Self-hosted gateway proof record

[Runbook](runbook.md) | [Self-hosted gateways](../self-hosted-gateways.md)

**Status: not run.** No live self-hosted runtime has been tested. Offline tests and fictional
screenshots aren't proof. Fill this in from the verifier's reports when an approved, non-production
fixture has been used, and leave anything that wasn't run as "Not run".

| Field | Value |
| --- | --- |
| Date | |
| MOSAIC commit | |
| Gateway image and digest | |
| Kubernetes and region | |
| Model deployment and MCP server | |
| Model calls made | |

| Step | What it shows | Result |
| --- | --- | --- |
| S1 | The local address answers over a valid TLS certificate | Not run |
| S2 | The Azure-managed gateway refuses the same API | Not run |
| S3 | The runtime refuses a MOSAIC token and a token with no grant | Not run |
| S4 | One replica runs the registered digest | Not run |
| S5 | An ordinary chat call is served, and another API version is refused | Not run |
| S6 | A streamed chat call arrives in pieces and finishes | Not run |
| S7 | The runtime's own identity reaches the backend | Not run |
| S8 | A limit refuses a call. Record which kinds | Not run |
| S9 | Served and refused calls are traced to grants | Not run |
| S10 | A budget block reaches the runtime. Record how long it took | Not run |
| S11 | OAuth discovery names the local address | Not run |
| S12 | MCP tools are listed and called | Not run |
| S13 | The MCP server refuses callers without access | Not run |
| S14 | Former callers are refused, and unpublishing removes only what MOSAIC created | Not run |
| S15 | With Azure unreachable, how long the runtime keeps its last configuration. Measured by hand | Not run |
| S16 | A [self-hosted model server](../self-hosted-models.md) refuses a direct call without its key or certificate, or can't be reached at all if only its network protects it | Not run |

## Not covered by this proof

On-premises clusters, other clouds, several replicas, Premium tier, and any provider other than Azure
OpenAI. Record those separately when someone runs them. A run against vLLM or NVIDIA NIM also needs the
[checks for self-hosted model servers](../verification.md#self-hosted-model-servers).
