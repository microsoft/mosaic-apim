# Publish and unpublish models

[Documentation](README.md) | [MOSAIC](../README.md)

- [Publishing models](#publishing-models)
- [Publication targets](#publication-targets)
- [Standalone Bedrock](#standalone-bedrock)
- [Claude from the Anthropic API](#claude-from-the-anthropic-api)
- [Models from the OpenAI API](#models-from-the-openai-api)
- [Catalog summaries](#catalog-summaries)
- [Unpublishing](#unpublishing)

## Publishing models

Publishing takes a deployment MOSAIC observed on a registered model endpoint, or one an
administrator declared on an endpoint reached with an API key, and exposes it through a registered
gateway. It is the first thing MOSAIC writes to API Management, and it completes the loop
[ADR 0001](adr/0001-apim-runtime-boundary.md) described and deliberately stopped one step
short of: desired state, observed state, deterministic plan, explicit apply, audited result.

A `Publication` in `desired-state` records the intent. Saving it changes nothing in Azure. Planning
it produces a persisted, deterministic `PublishPlan`; applying runs against that specific plan and
rejects one whose digest no longer matches, so an administrator cannot approve one set of changes
and have another applied. A `PublishRun` records the outcome of every step.

The admin console applies a plan only from its review. Its default view compares the reviewed target
with MOSAIC's recorded applied configuration, hiding unchanged intent. **Your changes** uses the
current editing interaction; **Previously saved changes included** lists the other pending changes.
Without reliable edit context, the review simply says **Pending changes**. Returning a field to its
applied value cancels that pending change, so it is not listed as another gateway change.
Compiled or inherited grant values that cannot be attributed to the current edit also remain under
**Pending changes**, rather than being mislabeled as earlier saves.

**Apply all pending changes** still applies the complete selected publication or pool, never just
the highlighted edit. Operational impact stays visible: governed model and pool batches can
temporarily deny unchanged callers and suspend keys, generated policies replace rather than merge
manual edits, and removing pool members can delete their APIM backends. Intended-equal configuration
can still be written again. **Technical execution**, collapsed for new plans, retains the complete
target, ordered resource steps and policy facets; older plans without a comparison show it expanded.
Counter expressions are represented only by fingerprints, never their contents.

The applied baseline is a timestamped MOSAIC record, not a fresh live-Azure verification. Older
records can compare recorded access but lack historical routing settings; failed or interrupted runs
also limit what is known. Those previous values are explicitly unavailable, not silently unchanged.
The ephemeral editing context expires and does not survive a reload; the server's complete pending
comparison remains available. A grant's effective per-person limits say whether they come from a
grant override or cost-center defaults; shared quotas and publication safeguards are additional.

In the Published models detail, **Review changes** makes a fresh plan and opens that review; it is
also how a failed or rolled-back publication is retried.
If MOSAIC refuses the reviewed plan, for example because the publication changed after it was
planned, the review says why. Guided provider releases return to explicit **Review publication**;
they never silently regenerate and apply a different plan.

Google Vertex AI and OpenAI-compatible endpoints use the same guided steps as Bedrock. Their review
also lists the checks a real gateway has to pass for that format. While one is **Not proven**, the
review shows the saved settings and changes nothing, and the server refuses Apply. See
[Google Vertex AI and OpenAI-compatible endpoints](model-endpoints.md#native-google-vertex-ai-and-custom-chat).

For a custom [cost center](cost-centers.md), access modes belong to the exact published offering:
Automatic creates one stable group JWT grant, Request-only approvals create individual grants,
and Not available blocks new grants/requests. Both individual and group token grants require the
center's verified Entra group claim. Automatic requires **caller-side** token support; a backend
using an API key does not prevent it. Explicit individual keys remain available where publication
and center permit them. General is exempt from the mandatory group, and Government is excluded
from this new workflow.

Resource-mode, grant, quota, and key-policy changes enter the reviewed plan/apply boundary.
Membership edits instead change the real Entra group through the optionally consented API identity;
they do not generate per-user automatic grants or APIM management writes. A successful member
removal is not immediate JWT invalidation or key revocation. See
[membership and credential follow-up](cost-centers.md#removing-a-member).

Applying creates, in dependency order:

| Order | Resource | Purpose |
| --- | --- | --- |
| 1 | Named value | Only for an endpoint reached with an API key: a Key Vault reference API Management reads the key through with its own identity |
| 2 | Backend | The model endpoint origin, with query and fragment stripped. An OpenAI-compatible endpoint keeps its base path, and its backend is written with certificate checks turned on and read back |
| 3 | `mosaic-*` policy fragment | Backend authentication (the gateway's managed identity, or the endpoint's key from the named value), routing to the backend, and, where the gateway's tier supports them, token limit and token metric |
| 4 | API | The route, created with no `serviceUrl` so removing the fragment fails closed |
| 5 | Operations | A curated, versioned set per API shape |
| 6 | API policy | A thin `<include-fragment>` of the MOSAIC fragment. For Vertex AI, the sign-in to Google follows it |
| 7 | Product | Carries the API |
| 8 | Product/API link | |
| 9 | Subscription | Only when the publication requires one |

Each resource is created after the resources it names. API Management accepts a policy fragment and
only then checks the backend its `set-backend-service` names, failing the write if that backend does
not exist yet, so the backend comes first. A fragment that sets a key from a named value names that
too, so the named value comes before both. Likewise, the API policy includes the fragment; the
operations and the API policy belong to the API; the product link joins the product and the API;
and the subscription is scoped to the product. A plan saved by an earlier MOSAIC release that put
the fragment first is refused at apply; plan the publication again.

A publication from an endpoint reached with an API key owns its named value, `<backend>-key`. MOSAIC
gives API Management the secret's versionless identifier and never the key, and never calls
`listValue`. After writing it, MOSAIC reads it back and removes it again if API Management reports
that it couldn't read the secret, saying what to grant. Its fragment first removes every credential
a caller could send (`api-key`, `x-api-key`, `Authorization`, `Ocp-Apim-Subscription-Key`, and the
`api-key` and `subscription-key` query parameters), then sets the backend's key header from the
named value: `api-key` for the Azure OpenAI and Foundry Models APIs, `x-api-key` for the Anthropic
Messages API, and `Authorization: Bearer` for the OpenAI API and an OpenAI-compatible endpoint. Vertex AI,
and an Anthropic API or OpenAI API endpoint registered without a key, have none:
the gateway signs in with [a token exchange](adr/0043-token-exchange-for-other-clouds.md). A caller can neither supply nor override the key, and none of their credentials reach
the backend. The plan's digest covers the secret, so pointing the endpoint at another secret needs a
new review.

Operation sets are shipped and versioned by MOSAIC rather than fetched from the provider, so a plan
is deterministic and does not couple an APIM write to a third-party document being reachable. Each
publication records the API shape it was created with, chosen from the deployment's model format
and capability ([ADR 0012](adr/0012-format-aware-model-publishing.md)):

| Shape | Deployments | Operations |
| --- | --- | --- |
| Azure OpenAI | Azure OpenAI chat, responses, completion, embeddings, image and transcription models | Chat completions, completions, embeddings, image generations, audio transcriptions and translations, and responses |
| Foundry Models | Foundry (AI Services) chat and embeddings models | The Foundry Models inference routes under `/models` |
| Anthropic Messages | Claude models on Foundry or the Anthropic API; the bounded standalone Bedrock routes below | `/anthropic/v1/messages` and `/anthropic/v1/messages/count_tokens`; governed access exposes Messages only |
| OpenAI-compatible chat | Declared models on the OpenAI API or an OpenAI-compatible endpoint, and models on a [self-hosted server](self-hosted-models.md) | `/v1/chat/completions`, with governed access only |
| Vertex Gemini | Gemini 3.8 Flash on Google Vertex AI | `generateContent` and `streamGenerateContent`, with governed access only |

Deployments no shape can serve, such as realtime, video and text-to-speech models, are listed as not
publishable with a reason, and creating a publication for one is refused. A publication also records
the shape version that produced it. An OpenAI-compatible endpoint registered before chat could be
declared has no shape, and is refused until you opt it in.

API Management meters the Anthropic Messages API with `llm-token-limit` and `llm-emit-token-metric`
only on v2 tiers. On a classic tier such as Developer, the publish wizard explains this, and a Claude
publication applies no token limits or token metrics. Governed grants on it can use call limits
instead.

Every step records whether it created the resource or found one already there. A step succeeds only
once Azure has finished its write: API Management finishes a policy fragment or an API write
asynchronously, on an update as well as a create, so MOSAIC waits for any write Azure answers with
`Azure-AsyncOperation` or `Location`, whatever its status code. A failed step says why: when Azure
explains a failed operation, or refuses a request outright, the step's error carries Azure's error
code, message and most specific detail, such as a validation error naming the policy element, line
and column. It is bounded in length and never includes policy markup. An update API Management
rejects after accepting it leaves the previous content in place and fails its step, so it is never
reported as applied: a re-applied publication rolls back, and a failed governed apply puts back
[what callers had](#when-a-governed-apply-fails). If a step fails, MOSAIC reverses the completed steps and
deletes **only** resources that run created — ownership is recorded at the moment of the write,
never inferred from a name, so a product that merely matches a MOSAIC name is never destroyed. A
resource MOSAIC replaced rather than created is not reverted, because the previous content was never
stored; those are named in the run instead. If the rollback itself fails, the run reports
`rollbackFailed` and lists exactly what was left behind.

### When a governed apply fails

A governed apply to a published model refuses every call while it changes the policy. Before its first write,
MOSAIC reads what is live: the policy, the settings it relies on, and which keys are active. If the apply then
fails, the people the plan doesn't remove get back the access they had, even when API Management refuses
everything MOSAIC's new version writes. The run's last line says which of these happened:

| What failed | What callers are left with |
| --- | --- |
| Something before MOSAIC changed the model | What they had, which the run describes. Nothing was written |
| Any later step, when the plan removes nobody | What they had. MOSAIC puts back the policy that was live, and nothing the plan adds or changes is in force. A model that wasn't governed yet goes back to being open |
| Any later step, when the plan removes someone | Everyone else has what they had. MOSAIC first tries a policy without the people being removed. If API Management refuses that too, or the plan also turns off a way to sign in, the old policy goes back |
| The same, when the plan leaves nobody able to call | The old policy never goes back. Every call is refused |
| The old policy can't go back either | MOSAIC tries to write the same access again as a new policy, with only the ways to sign in that both plans allow. If that's refused too, every call is refused until an apply succeeds |

**If the old policy goes back, someone the plan removes can keep access for a while.** MOSAIC suspends their key first,
and says so if it can't. A Microsoft Entra token still works until an apply succeeds. The run names them, the model
shows how many there are until an apply succeeds, administrators get it in the failed-apply notification, and the
audit log keeps it as `publication.earlierAccessPutBack`. Fix the cause and apply again soon.

**If someone has to lose access now and the apply keeps failing,** block their sign-in in Microsoft Entra, or take them
out of the group if a security group gives them access. A token they already have works until it expires. If they have
a key, an administrator can delete it with `DELETE /api/v1/entitlements/{id}/keys`. To stop
every call to the model, [unpublish it](#unpublishing).

**If a plan only tightens something and its apply fails, the earlier, looser setting stays in force** until an apply
succeeds. For example, if the plan lowers a limit, the old, higher limit still applies. If it moves someone to another
cost center, the earlier one is still charged.

Until an apply succeeds, the console shows the model as **Rolled back**, and nobody can create, show or replace a
key for it. People who already have a key or a token aren't affected.

MOSAIC holds the old policy only in memory, for that one run. If MOSAIC itself stops part-way, the model stays as
the gateway has it until you [recover it](access.md#recovering-an-interrupted-operation), which refuses every call.
In Azure Government, a model that fails MOSAIC's check that nothing gets past its access policy doesn't go back
either. Models on a self-hosted gateway and MCP servers don't put the old policy back. [Pools](model-pools.md#applying-access-safely)
do.

Unpublishing runs the same machinery over the tracked resources in reverse, so a fragment is removed
before the backend it routes to. A publication that still owns API Management resources cannot be
deleted, and a gateway with published models cannot be removed, so intent is never dropped while
the resources it created keep running.

### Requests with a repeated field

JSON lets an object name a field twice, and readers disagree about which one counts. The gateway could check
one while the provider uses the other. So where the gateway decides something from a request's body, it
answers `400` to a body that names a field twice in one object, at any depth:

```json
{"model": "gpt-5.4", "tools": [{"type": "web_search", "type": "function"}]}
```

It also refuses JSON that readers treat differently: comments, single quotes, names without quotes, text
after the body, two top-level names that differ only in case, and half of an emoji's escape in a name. Bodies
written by an SDK or a JSON library aren't affected.

A body with more than 64 objects and lists inside each other gets a `400` that says it's too deep. That's as far
as the gateway's JSON library reads by default. An ordinary chat or tool request is only a few levels deep, but a
tool that takes deeply nested data could reach the limit.

| Checked | Not checked, because the address names the model |
| --- | --- |
| Every model with governed access, except Azure OpenAI calls whose address names the deployment | Azure models without governed access |
| Models from the Anthropic API, with or without governed access | Azure OpenAI pools |
| Pools of Foundry or Claude models | |

If the gateway can't finish the check, the caller gets a `500` that says it isn't a problem with their JSON,
and the gateway's log says where it stopped. Models and pools applied before this check
[don't have it yet](upgrades.md#apply-pools-and-us-only-models-again).

## Publication targets

Choose the **APIM service** that owns the API, then its **Gateway runtime**. Azure-managed is the
default for a new publication and for a legacy publication that never selected a target.
Registered self-hosted runtimes are an explicit same-parent choice. An unavailable or stale
self-hosted selection blocks the plan; it never becomes an Azure-managed selection.

The **Association map** distinguishes the parent, owned API, and selected runtime. A reviewed
self-hosted plan includes an exact gateway–API attachment and an owned non-secret APIM binding
that records the endpoint and deployment. The marker is not a route or an authorization decision.
A preexisting attachment is not newly owned. Uncertain writes retain their journal and require
reconciliation; cleanup never detaches a link without exact recorded ownership. Azure-managed
ingress is not a fallback. Only a verified applied local target supplies caller guidance.

The first profile is offline-verified only: one existing single-replica Linux x64 APIM 2.13.2 on
private AKS, a Commercial Developer parent, and governed Azure OpenAI Chat Completions
(`2024-10-21`) with JSON or streaming, direct delegated Entra access, and workload identity to
the backend. Custom inherited APIM policies, caller or backend keys, other operations, and
multi-runtime delivery are outside this profile. A [self-hosted vLLM or NVIDIA NIM
server](self-hosted-models.md) has its own rules on keys and API format, and can be reviewed but not
applied yet. Required policy, ingress, identity, topology,
and grant/budget attribution evidence is not inferred from ARM writes or parent logs. Streaming
token counts are estimates, and limits are not shared across gateways. Outside the fictional
fixtures, no runtime has been proven yet.

A plan that enables nobody attaches the API closed and needs no runtime evidence. A plan that enables
only your own grant needs the local ingress and topology confirmed. Any other plan needs every check.
[Self-hosted gateways](self-hosted-gateways.md#from-closed-to-open) explains the stages, how to
measure and record evidence, and what happens when it expires.

## Standalone Bedrock

Two exact routes can be published on their own. Every other Bedrock model needs a
[pool](model-pools.md#claude-on-aws-bedrock).

> **MOSAIC v0.1.0, v0.2.0 and v0.3.0 write a policy for this route that a real gateway refused.** It
> [deleted the `Host` header](verification.md#bedrock-request-run-2026-12-24), so Apply fails on a gateway that answers
> the same way. The fix comes with the next release. After that upgrade, review the publication and apply it again.
> Bedrock models in a pool aren't affected.
>
> A Developer tier gateway [accepted the policy without that line](verification.md#bedrock-request-proof-2026-12-24). No
> v2 gateway has been tried, and no recorded test of this route has called AWS.

| Gateway | Model | Host | Limits |
| --- | --- | --- | --- |
| Azure Commercial, v2 tier | `anthropic.claude-sonnet-5` | `https://bedrock-mantle.us-east-1.api.aws` | Calls and tokens |
| Azure Government, any tier but Consumption | `anthropic.claude-sonnet-5-5` | `https://bedrock-mantle.us-gov-west-1.api.aws` | Calls |

An Azure Government gateway can publish the first route too. The review then warns that prompts go
to a commercial AWS region. See
[For Azure Government gateways](model-endpoints.md#for-azure-government-gateways) for its key and
connection, and [In Azure Government](#in-azure-government) for what else differs. The rest of this
section describes the Commercial route.

The first standalone AWS route is deliberately bounded: explicitly declare
`anthropic.claude-sonnet-5` at `https://bedrock-mantle.us-east-1.api.aws` with the Anthropic
Messages shape and an API key, which MOSAIC can
[renew](model-endpoints.md#renew-a-bedrock-key-automatically). It requires a v2 APIM gateway and governed
access. It does not add discovery, SigV4, inference-profile routing, another grant system or a
generic-provider adapter. The existing Claude pool path is unchanged.

**Guided release** separates four actions in the full workspace:

1. **Register** saves endpoint declarations and the Key Vault reference, not a model call.
2. **Save publication draft**, then explicitly **Review publication**, saves publication intent
   and reads APIM evidence. Neither writes gateway resources or creates usable access.
3. **Apply reviewed plan** uses the existing ordered, locked writer and recovery. Drift refuses
   the plan and requires explicit re-review; a failure never silently reviews or applies again.
4. **Grant and connect** uses the existing entitlements, approval and reviewed access apply.
   Publication alone creates no caller grant. Connection details use the gateway URL and
   MOSAIC caller authentication, never an AWS URL, key, signature or workspace.

The owned route accepts only `POST /anthropic/v1/messages`, pins the exact model and
`anthropic-version: 2023-06-01`, removes caller credentials/signing and provider override headers,
and discards unmatched query parameters before setting its Key Vault-backed `x-api-key`.
CountTokens, Converse, InvokeModel, discovery, beta headers, server-executed tools and other
models/regions are not offered. Omit `service_tier` for this contract; AWS documents omitted
or `default` as Standard, but this narrow route deliberately accepts omission only.

Native JSON and SSE are not translated. Client tools and results, image blocks, adaptive or
disabled thinking (including signatures), and explicit prompt-cache controls stay in the native
body and order. The application executes tools, including the model's documented GA client
toolsets; MOSAIC does not execute them. The request guard requires a positive integer `max_tokens`
no greater than the model's documented 128K output bound and a nonempty `messages` array.
It supplies no generation default and does not disable adaptive thinking when omitted.
AWS remains authoritative for full native schema, context/tokenization, image size/dimensions,
cache-checkpoint eligibility and semantic validation; provider errors/refusals remain native.
The documented context window is 1M tokens; image inputs have AWS's documented size and
dimension constraints, not a new MOSAIC limit.

Existing aggregate call/token limits, cost-center counters, quotas, budget denial and attribution
still apply. APIM's streamed/image token accounting can be estimated; thinking consumes output
tokens. Those safeguards are not a per-request generation cap, exact token counter or hard
spending ceiling. Administrator and caller cost projections mark this standalone lineage
incomplete because aggregate logs lack cache read/write counts; unknown cost is not zero.
The gateway now records which calls [could have used the
cache](analytics-reference.md#whether-a-bedrock-call-could-have-cached), as a first step toward pricing the
rest. No cost or budget uses that yet.
An eligible pool using the same deployment retains its own price. A budget's known priced
subtotal is a lower bound: it can cross a threshold or block at/above the cap, but cannot lift a
block, re-arm thresholds on a raised amount or produce a comprehensive forecast.

The selected API owns exactly one backend `forward-request` with
`buffer-response="false"` and `follow-redirects="false"`, rather than inheriting the default
buffered forward. Review and Apply strictly re-read service, API, product and operation policies,
including complete referenced collections; 404 absence is allowed for not-yet-created resources,
but malformed successful reads are inconclusive and refuse before writes. The digest covers this
evidence. Only recognized compatible parent policies are accepted; custom buffering, retries,
fragments, response inspection and operation overrides require separate reconciliation.
Other providers, legacy APIs and pools retain their existing policy inheritance. Redirects are
returned as a sanitized native-shaped 502, with no `Location` or second credentialed forward.

**Proof boundary.** Offline tests cover compiled policy/evidence, existing fake-backed reviewed
apply and caller/cost contracts. A loopback HTTP fixture demonstrates ordinary native JSON and
first SSE data received before the server may complete; it is not an APIM expression emulator
or live APIM streaming proof. The screenshot script renders only the fictional demo estate.
The feature is deployable for usable access, not restricted to demo estates. BR3 verification
requires separate approval of a bounded non-production AWS account, region/model access,
least-privilege key custody and rotation, an APIM v2 gateway and Key Vault permissions, a
dedicated bounded MOSAIC grant, permitted inference spend, rollback and cleanup. BR3 must prove
real ordinary/streamed calls, first-event timing, credential isolation/no redirects, denial and
limits, and measured caller/grant/cost-center attribution. No live proof is implied by Apply.
The check of each request has [a proof of its own](verification.md#the-standalone-bedrock-request-check),
which calls no model. [It has run on a real gateway](verification.md#bedrock-request-proof-2026-12-24).

For a connection whose grant is applied, this caller-side streaming example uses only MOSAIC
connection details. Use the complete gateway Messages URL in `MOSAIC_MESSAGES_URL`; remove
`"stream": true` and `-N` for ordinary JSON. The example's 1024 is an explicit caller choice,
not a product default:

```sh
curl -N "$MOSAIC_MESSAGES_URL" \
  -H "Ocp-Apim-Subscription-Key: $MOSAIC_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"anthropic.claude-sonnet-5","max_tokens":1024,"stream":true,"messages":[{"role":"user","content":"Hello"}]}'
```

### In Azure Government

The Government route has the same steps, policy and request rules as the Commercial one, except:

- **Callers use keys only.** Azure Government gateways don't take Entra sign-in.
- **Only calls can be limited.** The gateway can't count Claude tokens, so a token limit is refused.
  Token use may be unknown, which isn't zero, and a budget can't see it.
- **The review says prompts leave Azure Government**, and which AWS region processes them.
- **Sonnet 5.5 takes `adaptive` or `between_tools` thinking.** AWS documents that it doesn't accept
  `disabled`, so the gateway refuses that before calling AWS.
- **The gateway reads the key from an Azure Government Key Vault.** MOSAIC never does.
- **The trace doesn't say whether a call could have cached.** The rules for a request are the same.

This route is tested offline only. Before you rely on it, get approval for a bounded test on a
non-production gateway and AWS account.

Sources: [AWS native Messages](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-messages-api.html),
[Sonnet 5 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5.html),
[Sonnet 5.5 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-5.html),
[native request/response](https://docs.aws.amazon.com/bedrock/latest/userguide/model-parameters-anthropic-claude-messages-request-response.html),
[AWS API keys](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html),
[APIM forward-request](https://learn.microsoft.com/azure/api-management/forward-request-policy)
and [APIM LLM token limits](https://learn.microsoft.com/azure/api-management/llm-token-limit-policy).

## Claude from the Anthropic API

Any model declared on an [Anthropic API endpoint](model-endpoints.md#anthropic-api-endpoints) can be
published on its own, with governed access or without. Callers use the same base URL and paths as for
Claude on Foundry.

- **The path is mapped.** Callers send `/anthropic/v1/messages`, and the gateway sends
  `https://api.anthropic.com/v1/messages`. Token counting is mapped the same way.
- **Only the published model can be called.** One key reaches every model in its Anthropic workspace,
  so the gateway answers `400` to a request that names another model, whose body it can't read, or that
  [names a field twice](#requests-with-a-repeated-field).
- **Callers can't choose the workspace.** The gateway removes their `anthropic-workspace-id` header, and
  any key they send.
- **US processing follows the endpoint.** When the endpoint
  [requires it](model-endpoints.md#require-us-processing), the plan says so, and the gateway sets it on
  every message.
- **Token limits need a v2 gateway**, as for every Claude model. On a classic tier, use call limits.
- **The review says where requests go**: outside Azure, to Anthropic, and possibly outside the United
  States. Until [**Check key**](model-endpoints.md#check-key) shows that Anthropic accepts the key, it
  says that too. These are notices and never block the plan.

A gateway in Azure Government can use an Anthropic API endpoint registered for it. The review says that
requests leave Azure Government. See
[Models outside Azure](azure-government.md#models-outside-azure).

An endpoint that [signs in without a key](model-endpoints.md#sign-in-to-anthropic-without-a-key) can be
reviewed in either cloud, on a gateway its sign-in rule covers. **Apply stays off** until that sign-in has
been [proven on a real gateway](verification.md#models-outside-azure).

## Models from the OpenAI API

A model declared on an [OpenAI API endpoint](model-endpoints.md#openai-api-endpoints) is published on its
own, with governed access. Callers send Chat Completions requests to `/v1/chat/completions` on your
gateway, with the same [limits on what they can send](model-endpoints.md#openai-compatible-endpoints) as
for any OpenAI-compatible provider.

**The gateway's part is proven with a pretend model.** All four of its
[gateway checks](verification.md#models-outside-azure) are confirmed, so you can apply a reviewed
publication. No check has called OpenAI itself, so try the first one outside production. Three of the four
were recorded with the policy for OpenAI-compatible endpoints. Of those, only the step where a wrong
certificate stops the call hasn't been repeated with the policy for the OpenAI API.

An endpoint that [signs in without a key](model-endpoints.md#sign-in-to-openai-without-a-key) needs one more
check. Its models can be reviewed, on a gateway the endpoint lists. **Apply stays off** until that sign-in has
been proven on a real gateway.

**Streamed calls are counted.** OpenAI leaves token counts out of a stream unless the caller asks. When
a caller streams and hasn't asked, the gateway sets `stream_options.include_usage` for them. Everything
else in the call, including the prompt and any other stream options, is sent on exactly as they wrote it.

> **Tell callers who stream.** The stream ends with one more chunk, which has `usage` and an empty
> `choices` list. Code that reads `choices[0]` from every chunk fails on it, so it has to check that the
> list isn't empty first.

A streamed call whose body the gateway can't add the field to, such as one whose `stream_options` isn't
an object, is refused with a `400`. It's never sent on uncounted. So is any call that
[names a field twice](#requests-with-a-repeated-field), writes `stream` or `stream_options` in another case,
or whose JSON has comments, single quotes or names without quotes, because OpenAI could read it differently
from the gateway. Bodies written by an SDK or a JSON library aren't affected. If the gateway can't finish
checking a call, it answers `500` and logs where it stopped.

The review also says where requests go: outside Azure, to OpenAI, and what the chosen
[region](model-endpoints.md#regions) promises. Until **Check key** shows that OpenAI accepts the key, it
says that too. These are notices and never block the plan.

## Catalog summaries

In **Models > Published models** or **Imported model APIs**, select the exact offering and choose
**Edit catalog summary**. Write optional plain text, choose **Review summary** to compare the
saved and draft copy with a portal preview, then explicitly **Save summary**. **Back to edit**
retains the draft; leaving or canceling asks before discarding unsaved changes. A failed save keeps
the draft and reports the error.

Summaries may contain at most 2,000 Unicode code points after trimming surrounding whitespace.
An empty or whitespace-only summary removes the copy; missing legacy summaries stay empty rather
than receiving a generated description. Existing longer summaries remain readable, but an
intentional rewrite must fit the limit. Line breaks are preserved and markup is shown as plain text.

Saving changes MOSAIC catalog metadata only: it does not change visibility, publish or apply an
APIM plan, or grant access. A model that is not published remains unavailable in the portal.
Older published records without a linked model API expose an explicit **Link catalog entry**
recovery action rather than linking or publishing automatically. Reload the portal's **Catalog**
to fetch the saved copy; open portal tabs do not receive a cross-app push update.

The portal shows the summary after choosing an exact offering, not as shared copy for a visual
model group. Models served by a pool use the same flow from
**Pools > Models and deployments**; see [public pool-model summaries](model-pools.md#portal-and-console).
MCP summary editing is not part of this workflow.

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| PATCH | `/model-apis/{id}/catalog` | Updates explicitly supplied model catalog fields; omitting summary preserves it, while null/empty/whitespace clears it. Visibility-only updates do not revalidate existing summary text. |
| PATCH | `/model-pools/{poolId}/models/{modelId}/catalog` | Updates only the exact pool model's public summary. Both IDs are required; routing, reviewed plans, access state, and private pool descriptions are unchanged. |

## Unpublishing

Unpublishing is reviewed like publishing, because it cuts people off. **Unpublish** in the Published
models table asks MOSAIC for an unpublish plan, which deletes nothing, and opens it in a review:

- **Who loses access**: every enabled grant in the access the gateway applied last, with what stops
  working for each. Subscription keys stop working, and the gateway refuses Entra tokens. A model
  without governed access has no such list, so the review says that anyone calling it with a key
  for its product loses access.
- **What MOSAIC deletes**: every resource MOSAIC created, in the order it deletes them. Anything
  MOSAIC found already in API Management stays, and the review names it. Deleting the product
  also deletes every subscription to it, including ones API Management added. A publication from
  an endpoint reached with an API key deletes its named value last, after the fragment that names
  it; the key itself stays in Key Vault.

Only the review's **Unpublish model** runs the plan. MOSAIC runs exactly the reviewed steps and
refuses a plan that no longer matches the publication, for example because access was applied or a
resource recorded since the review. The review then says why and shows a fresh plan in its place.
With governed access, MOSAIC denies every call and suspends each grant's subscription before it
deletes anything, and deletes the API first.

| Method | Route under `/api/v1` | Result |
| --- | --- | --- |
| POST | `/publications/{id}/unpublish-plan` | The unpublish plan to review. Removes nothing and changes nothing on the publication |
| POST | `/publications/{id}/unpublish?plan={planId}` | Runs that plan, `202` with the run. Without a plan, `409` with reason `planRequired`; with a plan the publication has outgrown, `409` with reason `stalePlan`. A `409` with reason `modelApiChanged` means someone changed the model's catalog entry at that moment: nothing was unpublished, so try again |

Apply runs only publish plans, and unpublish only unpublish plans. Grants stay in MOSAIC, and a
governed grant shows its runtime access as revoked. The Published models table shows the publication
as **Unpublished**, with when, and **Re-plan** publishes it again; applying that plan restores its
grants' access. While a model is
unpublished, the portal leaves it out of the catalog, refuses a new access request for it with a
`409` and reason `notPublished`, marks grants and requests for it as no longer available, and
gives no connection details for it. A model API imported from a gateway MOSAIC didn't publish is
unaffected.
