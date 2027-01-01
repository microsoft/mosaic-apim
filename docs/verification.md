# Verify a real deployment

[Documentation](README.md) | [MOSAIC](../README.md)

- [Verifying a real gateway](#verifying-a-real-gateway)
- [One proof run at a time](#one-proof-run-at-a-time)
- [Models outside Azure](#models-outside-azure)
- [Pools and US-only models that set a field](#pools-and-us-only-models-that-set-a-field)
- [The standalone Bedrock request check](#the-standalone-bedrock-request-check)
- [Putting a policy back](#putting-a-policy-back)
- [A self-hosted gateway that was deleted](#a-self-hosted-gateway-that-was-deleted)
- [Verifying a promotion](#verifying-a-promotion)
- [Verifying a self-hosted runtime](#verifying-a-self-hosted-runtime)
- [Saves that share one lease](#saves-that-share-one-lease)
- [Entra-backed center evidence](#entra-backed-center-evidence)
- [End-to-end UI testing](#end-to-end-ui-testing)

## Verifying a real gateway

Automated unit tests and policy snapshots do not prove that a real gateway accepts a caller's
token or can reach its model. `scripts\verify_model_access.py` is an opt-in verification client:
it calls the actual APIM endpoint and does not proxy through MOSAIC, provision resources, change
grants, or save credentials.

Deploy the feature and bootstrap its runtime registration. Then publish the models to check, in a
non-production environment, and apply grants for them: any number of user grants held by one
person, and application grants held by one workload. The script reads each grant's connection
details from MOSAIC and calls the operation its publication exposes:

- Azure OpenAI chat completions under `/openai/`, with `--api-version`.
- Foundry Models chat completions under `/models/`, with `--models-api-version`.
- Anthropic Messages at `/anthropic/v1/messages`, which takes no API version.

Credentials come from process environment variables, not source files:

- `MOSAIC_SMOKE_USER_CONTROL_TOKEN`: the granted user's token for the MOSAIC API, with `User`.
  Needed for user grants and for grants held by someone else. For application grants, it also
  lets the script check that the user can't reveal the application's key.
- `MOSAIC_SMOKE_ADMIN_CONTROL_TOKEN`: an administrator's MOSAIC API token for application-key
  handoff. Needed for application, agent identity, and security-group grants, and to confirm whose
  grants the user must not reach.
- `MOSAIC_SMOKE_USER_RUNTIME_TOKEN`: that user's delegated model-runtime token. The user can get
  one by signing in with the model client, as in
  [Call a published model with an Entra token](call-models-with-entra-tokens.md).
- `MOSAIC_SMOKE_APPLICATION_RUNTIME_TOKEN`: the granted application's model-runtime token.
- `MOSAIC_SMOKE_UNGRANTED_USER_RUNTIME_TOKEN`: for `--check-ungranted-user`, a model-runtime token
  for a different user who holds none of the grants.
- `MOSAIC_SMOKE_AGENT_RUNTIME_TOKEN`: for `--agent-entitlement`, an app-only model-runtime token
  for the granted agent identity.
- `MOSAIC_SMOKE_GROUP_MEMBER_RUNTIME_TOKEN`: for `--group-entitlement`, a model-runtime token for a
  user, application or agent that is a member of the granted Entra security group.

The script can sign in instead of reading runtime tokens. With `--user-token-source device-code`
it uses the model client that MOSAIC names in the connection details, and prints a code for the
user to enter at the sign-in page. With `--application-token-source client-credentials` it reads
the workload's `MOSAIC_SMOKE_APPLICATION_CLIENT_ID` and `MOSAIC_SMOKE_APPLICATION_CLIENT_SECRET`.
Use a short-lived secret and delete it afterward.

```powershell
python scripts\verify_model_access.py `
  --api-base-url https://<mosaic-api-host> `
  --gateway-origin https://<approved-apim-host> `
  --user-entitlement <user-grant-id> `
  --user-entitlement <another-user-grant-id> `
  --application-entitlement <application-grant-id> `
  --agent-entitlement <agent-grant-id> `
  --group-entitlement <security-group-grant-id> `
  --api-version <azure-openai-api-version> `
  --models-api-version <foundry-models-api-version> `
  --user-token-source device-code `
  --check-ungranted-user `
  --send-model-requests
```

The explicit flag acknowledges actual inference requests and their consumption; each asks for at
most 8 output tokens. Every sign-in happens before the first model call. For each grant, the
gateway must first reject an anonymous call and an invalid key. Token validation must refuse a
MOSAIC control-plane token, and an invalid token sent with a valid key, with 401. When the run has
a token for the other kind of subject, the gateway must refuse it with the grant's key with 403,
because the two name different grants. With `--check-ungranted-user`, the grant lookup must also
refuse the ungranted user's token with 403. When Entra tokens are off, every token must get 401. A
rejection with the other status came from a different rule, so the check fails. Then the grant
must reach its model with its own key and its own Entra token, whichever methods are applied.

The script refuses redirects or an unexpected gateway origin. Before using a token, it checks the
token's audience, permission and expiry, and that Entra issued it in the version 2.0 format the
gateway accepts. The run fails if the grant subject's own token or the ungranted user's token
doesn't pass, or expires within a minute. A check that only borrows a token, such as the other
subject's token with this grant's key, is skipped with the reason instead, because token
validation would refuse that token before the rule under test. The script prints neither keys,
tokens, nor model output. Sign-in failures show only their error and `AADSTS` codes, which the
[troubleshooting table](call-models-with-entra-tokens.md#troubleshooting) explains. Chat
requests cap output with `max_completion_tokens` on Azure OpenAI routes and `max_tokens` on
Foundry Models routes; `--chat-token-parameter` overrides that for API versions that differ. Set
`MOSAIC_SMOKE_PAYLOAD` to a bounded request JSON object to send instead of the default; the script
still sets its `model` to each grant's deployment.

`--agent-entitlement` and `--group-entitlement` each name a grant to check with the
administrator's token, after the user and application grants. Repeat either flag for each such
grant. An agent identity grant's connection details must name an agent identity, a `.default`
runtime scope, the `Models.Invoke.Application` app role, and Entra tokens applied with nothing
pending. A security-group grant must report that it has no keys, and MOSAIC must refuse to reveal
one with 409. The script warns when the group member's token has no `groups` claim or signals
group overage, because the gateway can't then match the caller to the group. Then each grant must
reach its model with `MOSAIC_SMOKE_AGENT_RUNTIME_TOKEN` or
`MOSAIC_SMOKE_GROUP_MEMBER_RUNTIME_TOKEN`, which the script reads rather than signing in. These
grants don't take part in the rejection checks, the proofs, or `--watch-revocation`.

Each run can add one proof, using fresh isolated grants with no other callers. Only the gateway's
own limit counts: a 429 from the model deployment, or from a different limit, fails the proof as
inconclusive.

- `--prove-shared-budget`: for grants limited to **2 requests per 300 seconds**, with keys and Entra
  tokens applied. Two successful calls using the primary key and Entra token must exhaust the
  budget for the secondary key too, which then gets the gateway's call-limit 429.
- `--prove-token-limit`: for grants limited to at most **100 tokens per minute**, without call
  limits. The model's own token limit for each grant must be higher than the grant's. Further
  calls must reach the gateway's token-limit 429 with `Retry-After`. Classic-tier gateways can't
  limit an Anthropic model's tokens, so this proof doesn't apply to Claude there, and the script
  refuses it before calling the model.

`--watch-revocation <grant-id>` ends the run by waiting while you revoke that grant in the console,
which disables it, and apply its model's access plan. Don't delete the grant: the script follows
its status in MOSAIC. Every apply briefly refuses all calls to the model, so rejections count only
after MOSAIC reports the grant revoked. Then the gateway must reject the grant's key, and its Entra
token with 403 from the grant lookup (401 if the plan also turned Entra tokens off), twice in a
row. The watch polls every `--revocation-interval` seconds (30 by default) and fails after
`--revocation-timeout` seconds (900 by default). The tokens it uses must stay valid for the whole
watch plus a minute; otherwise it stops before waiting.

`--foreign-user-entitlement <grant-id>` checks that the user can't reach a grant someone else
holds. Repeat it for each such grant. With the administrator's token, the script first confirms
that the grant exists and that a different user holds it, so a mistyped ID or one of the user's
own grants can't pass as a refusal. Then, with the user's token, MOSAIC must leave the grant out
of the user's lists, including the portal's **My access**, and out of the user's 90-day usage
report, both its rows and its timeline. It must also refuse the grant's connection details and
its key with 403 or 404. A MOSAIC from before the usage report (ADR 0015) answers its route with
404, and the script says it skipped that part. These checks call only MOSAIC's API, before any
model call, and each refused key request is recorded in MOSAIC's audit log. A run that names only
grants held by someone else sends no model requests, so it doesn't need `--send-model-requests`.

Separately exercise method toggles through reviewed plans, allowing APIM to propagate each change
before rerunning the script. Verify rotation by changing a test subscription key directly in APIM
and revealing it again: no MOSAIC synchronization should be needed. Do not report these live
scenarios as passed when deployment, consent, credentials, or a test gateway are unavailable.

For published MCP servers, `scripts\verify_mcp_access.py` is the same kind of opt-in client, and
needs only `httpx`. It reads each MCP grant's connection details from MOSAIC, then speaks
streamable HTTP to the gateway as a real MCP client: `initialize`, `notifications/initialized`,
`tools/list` and `tools/call`, with `MCP-Protocol-Version` and `Mcp-Session-Id`, JSON or
event-stream responses, and `DELETE` to end each session. Prepare a non-production published
server whose tools include `echo` and `add`, then apply grants on it:

```powershell
python scripts\verify_mcp_access.py `
  --api-base-url https://<mosaic-api-host> `
  --gateway-origin https://<approved-apim-host> `
  --user-entitlement <mcp-grant-id> `
  --application-entitlement <application-mcp-grant-id> `
  --user-token-source device-code `
  --application-token-source client-credentials `
  --check-ungranted-user `
  --check-missing-scope
```

For each grant, an anonymous call must get `401` naming the protected resource metadata, which
must name the server URL, the tenant's authorization server and
`api://<runtime-client-id>/Mcp.Invoke`. MOSAIC's control-plane token must get `401`, and an
`x-mosaic-cost-center` that isn't a code, or names a cost center the caller holds no grant under,
must get the cost-center rule's `403`. With the checks requested, an ungranted user's token and the
user's own token without `Mcp.Invoke` must get `403` with `insufficient_scope`. That token is
`MOSAIC_SMOKE_USER_RUNTIME_TOKEN`, unless `--missing-scope-client-id <client-id>` names a public
client consented only for `Models.Invoke`: then the verifier signs the user in again through it.
Then the grant's own token must list the tools, and `echo` and `add` must return the text and the
sum, with the grant's cost center named in either case.

People sign in through the model client that connection details name, which needs consent for
`Mcp.Invoke`, or supply `MOSAIC_SMOKE_MCP_USER_RUNTIME_TOKEN` and, for the ungranted user,
`MOSAIC_SMOKE_MCP_UNGRANTED_USER_RUNTIME_TOKEN`. An application signs in with
`MOSAIC_SMOKE_APPLICATION_CLIENT_ID` and `MOSAIC_SMOKE_APPLICATION_CLIENT_SECRET`, or supplies
`MOSAIC_SMOKE_MCP_APPLICATION_RUNTIME_TOKEN` (including a supplied managed-identity token). Before
any MCP probe, the verifier reads the selected application's applied publication grant and requires
its object ID to match the token's `oid`; another application's valid token cannot prove that grant.
Application checks require a direct application entitlement, not a security-group entitlement.
The control-plane tokens are the model verifier's.
Optional flags prove a grant's call limit (`--prove-call-limit`) or a cost center's pooled call
quota (`--prove-pooled-quota`, which spends the pool for the month), watch a revocation take effect
(`--watch-revocation`), and call a server whose `ask_model` tool calls a governed model on the
person's behalf (`--on-behalf-entitlement` with `--send-model-requests`, and `--await-attribution`
to wait for the person's usage report to attribute it). With `--model-caller-entitlement`,
`--await-model-grant` makes that call wait until the server's model grant is enabled and applied,
so a grant on a public server is open only for the call. The
[end-to-end runbook](e2e/runbook.md#verify-mcp-access) covers each one, what it proves, and
its prerequisites. Session cleanup is required before a tool or limit proof passes: DELETE uses
the same credentials and cost center, with at most one gateway rate-limit retry after a
`Retry-After` of 1–300 seconds. A denied or failed cleanup makes the run incomplete, not passed;
only successful DELETE or explicit unsupported deletion (405) releases the session identity.
On a stateful server, a pooled-quota proof spends the pool so that the session's DELETE is the last
call it allows, then checks the refusal with requests that open no session. So it needs a cost
center made for it, with a fresh pool: one that something else had spent part of refuses the
DELETE too, and the run is incomplete.
The script prints neither tokens nor any tool's output. Do not report live MCP
interoperability as passed when the APIM preview contract, consent, credentials or a test server
are unavailable.

### Check who pays without the header

Neither verifier leaves the header out, so check it by hand on a non-production gateway after changing
**Cost centers > Attribution**. Use a caller who holds one model under two cost centers, and apply the
change first. These are model calls and cost money.

1. Run **Who pays?** for the caller and the model, and note the answer.
2. Call without `x-mosaic-cost-center`. In Log Analytics, the call's trace has `s=inferred`, `w=` the
   reason shown, and `g=` the grant under that cost center. See
   [how a call's cost center was chosen](analytics-reference.md#how-a-calls-cost-center-was-chosen).
3. Call with the other cost center's code. The trace has `s=header`.
4. Set the model to **Header required**, apply, and call without the header. The answer is `403` with
   `x-mosaic-error: cost-center-required`, and lists both codes.
5. Set it to **Chosen automatically only**, apply, and call with the other code. The first cost center
   pays, with `s=ignored`.
6. Remove the exception and apply again.

Repeat for a pool and an MCP server if you use them, and with an application's token if applications
hold access through a group. No live result is recorded for this yet.

### Check what tags record

Tests run the compiled policy, not a gateway, so check [tags](tags.md) by hand on a non-production one.
Use a caller whose access token holds the claim. These are model calls and cost money.

1. Define a tag from `azp`, on every call, then review and apply one model. The review names the claim.
2. Call the model with a token. In Log Analytics, the call's trace has `t=`, your tag's key, a colon and
   the application's ID. `g=`, `m=`, `a=`, `s=` and `w=` read as they did before.
3. Call it with a key, if the model accepts them. The tag records its fallback, and the call succeeds.
4. Add a tag for a custom claim, apply, and call again. If it records the fallback although the token has
   the claim, the claim may hold several values or something other than text.
5. Give the tag an allowed-values list without the caller's value, apply, and call. It records `other`.
6. Turn tags off and apply. The trace has no `t=`.

Repeat for a pool and an MCP server if you use them. No live result is recorded for this yet.

## One proof run at a time

Seven scripts write temporary items to a real gateway: `verify_compatible_chat.py`, `verify_pool_body.py`,
`measure_body_size.py`, `verify_keyless_sign_in.py`, `verify_policy_round_trip.py`, `verify_bedrock_request.py` and
`verify_deleted_gateway.py`. Each one first takes the same marker, a named value called `mosaic-proof-running` that holds the run's ID. API
Management refuses to create it twice, so a second run of any of them stops before it writes anything, and says which
run is using the gateway. A run without `--run` only checks for the marker.

- **While a run holds the marker,** no other can start, from before its first look at what's on the gateway until it
  has compared that again at the end. `verify_pool_body.py` holds it a few minutes longer, until it has read the
  gateway's load, so that no other run's load is in the result. `verify_keyless_sign_in.py --provider openAi` holds
  it for [over an hour](#keyless-sign-in-to-openai).
- **Earlier versions of these scripts don't take the marker,** so don't run one next to a current one.
- **When a run ends,** it removes its items and then the marker. If something it wrote is still there, the marker
  stays, so nothing else starts until that's cleaned up.
- **If a run is cut off,** run the same script with the ID it printed, which the marker also holds:
  `--remove <ID>` for `verify_compatible_chat.py`, `verify_keyless_sign_in.py`, `verify_policy_round_trip.py` and
  `verify_deleted_gateway.py`, and `--cleanup <ID>` for `verify_pool_body.py`, which also cleans up after
  `measure_body_size.py`. That works too if only the marker or only the items are left. It refuses while
  another run holds the gateway, or if another script wrote the marker.
  Run one cleanup at a time: two for the same ID aren't kept apart.
- **If the marker is gone,** clean up only with the ID of the latest run that was cut off. With an older ID,
  `--remove` takes away whatever has its names, even if a later run left it.
- **If a run loses the marker,** for example because someone deleted it, another run may have used the gateway at the
  same time. The run then doesn't pass, and `verify_pool_body.py` doesn't count the gateway's load. If the marker
  goes in the moment between the run's last look at it and its own delete, the run may not notice, because API
  Management can answer 204 either way. The run prints what the delete was answered.
- **Names.** `verify_pool_body.py`, `measure_body_size.py` and `verify_keyless_sign_in.py` put the ID in the name of
  everything they write, so they remove their own items even if the marker is lost. The other three use the same names
  every time, so they remove nothing unless the marker holds their ID. They check that before they remove anything, not
  between items.
- **`verify_bedrock_request.py`** also puts the ID in every name, and is cleaned up with `--cleanup <ID>`. If it
  loses the marker, it doesn't count the gateway's times.

Don't delete the marker by hand while a run is going. If a script says that the marker doesn't say which run it is
from, look at its value in API Management, and delete it there once you're sure that none of these scripts is running.

This relies on two things API Management does. `verify_pool_body.py` checks them at the end of its run, once its
own items are gone. **[Confirmed on one gateway, 24 December 2026](#pool-body-proof-2026-12-24):**

- it returns the marker's version, its `ETag`, when the marker is read;
- it refuses a delete that names another version with a `412`, and keeps the marker.

The run also reports which status the marker's own delete got. Any success counts, so that isn't a check. In that
run it was `200`.

## Models outside Azure

Apply opens for the OpenAI API, an OpenAI-compatible endpoint, Vertex AI or an Anthropic API endpoint
without a key only when each check below has evidence from a real gateway ([ADR 0037](adr/0037-forwarding-to-openai-compatible-endpoints.md)). Offline
tests don't count. To confirm a check, add its dated result here with an anchor, and name that
anchor in `RUNTIME_PROOFS`.

`scripts\verify_compatible_chat.py` runs the OpenAI-compatible checks. It puts MOSAIC's own policy
in front of a pretend model, `scripts\compatible_chat_stub.py`, so no model runs and nothing is
billed for tokens. It writes one temporary publication, whose names start with `mosaic-proof-chat`,
and removes it at the end. It needs:

- a non-production gateway that MOSAIC already manages, with its token logs turned on;
- the pretend model running somewhere the gateway can reach over public HTTPS;
- a random key for the pretend model. The gateway holds it for the length of the run, or reads it
  from Key Vault if you give a secret URI;
- a host you own that answers HTTPS with a certificate for another name. The script reads its reply
  first, so it can tell that server's answer from the gateway's. If you leave it out, the script skips
  that step, calls no other server, and reports the check that contains it as not run.

Without `--run` it only reads, and says whether the gateway is ready. Remove the pretend model
afterward. Only [one proof run](#one-proof-run-at-a-time) can use a gateway at a time.

Add `--provider openAi` to run them for the OpenAI API, along with the check only it needs: **Streamed
calls report their tokens**. It still calls the pretend model, and nothing reaches OpenAI. It confirms
that the gateway asks for token counts on a streamed call and changes nothing else in it, keeps the
caller's other stream options, leaves other calls as they were sent, and refuses a call it can't add the
field to or that names a field twice.

| Format | Check | Result |
| --- | --- | --- |
| OpenAI-compatible | Calls reach only the approved host | [Confirmed, 22 December 2026](#compatible-chat-proof-2026-12-22). The request check changed later, and [ran on 23 December](#chat-request-check-proof-2026-12-23) |
| OpenAI-compatible | The key can't be sent anywhere else | [Confirmed, 22 December 2026](#compatible-chat-proof-2026-12-22) |
| OpenAI-compatible | Token limits and usage | [Confirmed, 22 December 2026](#compatible-chat-proof-2026-12-22) |
| OpenAI API | The three checks above, which it shares | [Confirmed, 22 December 2026](#compatible-chat-proof-2026-12-22), with the OpenAI-compatible policy |
| OpenAI API | Streamed calls report their tokens | [Confirmed, 23 December 2026](#openai-stream-usage-proof-2026-12-23) |
| Vertex AI | Calls reach only Google | Not run |
| Vertex AI | Keyless sign-in to Google | Not run |
| Vertex AI | Token limits and usage | Not run |
| Anthropic API without a key | Keyless sign-in to Anthropic | Not run |
| OpenAI API without a key | Keyless sign-in to OpenAI, on top of the OpenAI API's four checks | Not run |

**Anthropic's own figures beside MOSAIC's** ([ADR 0055](adr/0055-anthropic-billing-data.md)) haven't been compared for a
real month either. The first one has to show:

- that the report names a model as its endpoint does. If not, the review says that MOSAIC has no endpoint for it, and
  names the endpoint's own model under the list;
- which prompt count a v2 gateway gives for a call that used Claude's cache: with the cached tokens, or without them;
- whether 2% is the right margin for calling two figures the same.

**MOSAIC's own sign-in for those figures** ([guide](pricing.md#anthropic-let-mosaic-fetch-a-month)) hasn't been run
either. It needs an Anthropic organization and a rule with the `org:admin` scope. It calls no model. Only a real
organization can show:

- that Anthropic accepts the identity of MOSAIC's API, with the rule and the 24-hour issuer setting the guide describes;
- that both reports accept the token it gives, and that its answer names the scope as `org:admin`. MOSAIC refuses a
  token that names only other scopes;
- whether it takes the same Entra token twice. Azure can give MOSAIC the same one for up to a day, so if it doesn't, a
  second check or fetch that day fails;
- that a busy workspace's month can be read within 150 seconds, or 15 minutes on a schedule.

The Anthropic check needs an Anthropic organization with an issuer and a rule
[set up for the gateway](model-endpoints.md#sign-in-to-anthropic-without-a-key), and calls that are billed.
The gateway needs a system-assigned identity, and its access check has to be run again if that identity
changes. It has to show that:

- the gateway signs in with its system-assigned identity. Use a gateway that has a user-assigned one too,
  with only the system-assigned one in the rule;
- a call gets an answer, and only Anthropic's token reaches the model, with none of the caller's keys;
- the gateway signs in again with the same Entra token once Anthropic's has expired. Azure reuses an
  identity's token for up to 24 hours, so a refused second exchange would end the calls;
- a gateway that isn't in the rule gets the `502`, and nothing Anthropic said reaches the caller.

`scripts\verify_keyless_sign_in.py` measures all four. **It hasn't been run**, because it needs an Anthropic
organization. It writes up to three temporary models, calls them, and removes them:

- one in front of Anthropic. **It sends two short messages, which are billed.** Signing in is free;
- one with the same sign-in, in front of an API on the same gateway that answers with what arrived. It returns
  the names of the headers and of the address's parameters, and only the kind and the SHA-256 of the credential,
  so no token leaves the gateway;
- one with a rule that doesn't cover the gateway. It's in front of that API too, so nothing is billed if the rule
  covers the gateway after all.

Each has MOSAIC's own policy, plus one header on its answers. It says which identity signed in and which token was
used, as a SHA-256, or which step of the sign-in failed and the status Anthropic gave. What the gateway sends doesn't
change.

It needs a gateway:

- on any tier but Consumption, which has no cache to keep a token in;
- whose log settings for all APIs don't include the `Authorization` header. They would write Anthropic's token to
  the log;
- whose own policy for all APIs only forwards a call in its backend section, and doesn't follow redirects.
  MOSAIC's policy inherits that section. A retry there could send a billed message more than once. So could a
  redirect, and the gateway's token would go with it. The script takes `follow-redirects` left out or set to
  `false`, and refuses anything else, an expression included.

The script reads those settings and that policy before it writes anything, refuses a gateway that isn't like that, and
never changes them.

Pick a model that doesn't think unless it's asked to, such as Claude Haiku 4.5. The newer ones think by default, and
one may use up its 16 output tokens before it writes any text. The first message then counts as not run, not as
answered.

Before you run it, make two rules in the Claude Console with the same issuer and audience:

- one that matches only the gateway's system-assigned object ID, with a token lifetime of **two minutes**. The
  script waits for a token to expire, and doesn't wait longer than ten minutes. With one minute it can't tell when
  the token expires, because the gateway keeps a token just as long when Anthropic doesn't say how long it lasts;
- one that matches some other object ID. Without it, the last check counts as not run.

The script takes IDs only, and no key or token:

```powershell
python scripts\verify_keyless_sign_in.py `
  --gateway <API Management resource ID> `
  --organization-id <organization ID> --rule-id <fdrl_...> --other-rule-id <fdrl_...> `
  --audience <api://...> --model <Anthropic model ID> --report sign-in.json
```

Without `--run` it only reads, and says whether the gateway is ready. What it can't show counts as not run, not
as a pass:

- which identity signs in, on a gateway that has no user-assigned one;
- signing in again with the same Entra token, if Azure gave the gateway a new one meanwhile;
- the refusal, if the gateway got no token from Entra, or if Anthropic answered anything but `401`;
- the first and third checks, if the gateway already held a token for that rule. Wait until that token has
  expired, and run it again;
- the first and third checks, if the first message came back without text. The report says why it ended, and how many
  tokens went to thinking;
- signing in again, if the first message got no answer, or if the script can't tell when the last token expires. That
  happens when an answer is lost on the way. The script then doesn't wait or send the second message.

The script waits for the last token that the gateway got, not for the first. Anthropic gives a shorter one when the
Entra token has little time left, and the gateway may get a longer one a moment later.

It can't tell why Anthropic refused the second rule. After the run, check in the Claude Console, on the
**Workload identity** page's authentication history, that the reason was the object ID.

[Self-hosted vLLM and NVIDIA NIM servers](#self-hosted-model-servers) have checks of their own.

### Billing connections

Nobody has read a real AWS or Google bill with MOSAIC yet.

| Connection | Result |
| --- | --- |
| AWS cost and usage export | Not run |
| Google BigQuery billing export | Not run |

The first run needs a deployed MOSAIC, because the API's own identity signs in, and an account
[set up for it](billing-access-setup.md) that used some models in one complete month. It has to show that:

- AWS or Google accepts MOSAIC's identity with the setup files as they are: the issuer, the audience and the
  object ID;
- another identity, or the same one without the grant, is refused, and the message says which grant is missing;
- MOSAIC can't read another folder, bucket or table. Try one by changing the connection, then change it back;
- the bill's rows for models are found, with the model, the kind of token, the tier and the unit, and none is
  left out without a reason;
- the month's total in the review matches the provider's own page, once what the review leaves out is added.

`scripts\verify_billing_connection.py` runs the first and the last two through MOSAIC. **It hasn't been run.** Put an
administrator's token for MOSAIC's API in `MOSAIC_SMOKE_ADMIN_CONTROL_TOKEN`. It takes no AWS or Google key, and
refuses a connection that has a stored credential:

```powershell
python scripts\verify_billing_connection.py --api-base-url https://<api-host> `
  --connection-id <connection ID> --report billing.json
```

Without `--run` it only reads what MOSAIC saved. `--run check` signs in and looks for the export. `--run month`
fetches a month as a draft too, and publishes nothing. AWS charges a fraction of a cent for the requests. Google
charges for one query, up to the connection's limit, once the month's free amount is used.

**A new draft replaces one that's waiting for review** for the same connection and month. What someone mapped on the old
one can't be edited or published any more. So `--run month` stops first if there is one. Publish it, or add
`--replace-draft`. Without `--source-month`, a draft of any month stops it.

The report has figures, the names of public models, and codes from a fixed list. Anything else a failure says shows as
`notListed`, and a model named after a resource of yours shows as "a model of your own". So it has no name of an account,
bucket, table or role, and no message from the provider. The amounts are your own spend, so decide who sees it.

It says `"shown": true` for a month only if at least one model has a count or a price.

### Keyless sign-in to OpenAI

The OpenAI check has to show the same four things about OpenAI. `scripts\verify_keyless_sign_in.py --provider openAi`
measures them the same way. **It hasn't been run**, because it needs an OpenAI organization with a provider and a
mapping [set up for the gateway](model-endpoints.md#sign-in-to-openai-without-a-key), and calls that are billed.

**What a run does:**

| | |
| --- | --- |
| Writes | The marker, one API that answers with what arrived, and up to three temporary models. It removes them all |
| Calls | The temporary models, six to fifteen times once they're served. From the gateway: Entra and `auth.openai.com`, usually three or four times, and OpenAI's Chat Completions **twice** |
| Bills | Those two chat calls, with at most 16 output tokens each. OpenAI's guide and reference mention no charge for signing in |
| Holds the gateway | **65 to 75 minutes**, about 60 of them waiting. No other proof script can use the gateway meanwhile. Its own APIs keep working |

The wait is for the last of OpenAI's tokens to expire, because OpenAI documents no way to ask for one that lasts less
than an hour. The script skips the wait and the second chat call, and ends in about 15 minutes, if:

- the gateway can't sign in;
- the first chat call gets no answer, or one without text;
- it can't tell when the last token expires, because an answer was lost on the way or OpenAI didn't say.

These times and counts come from the script's code, not from a run.

**The gateway** has to meet the same three conditions as for Anthropic. MOSAIC's policy for OpenAI has a forward of its
own, so there the one about the policy for all APIs is a precaution.

**Before you run it**, set up at OpenAI:

- a mapping from the gateway's system-assigned object ID to a service account whose project can call the model;
- a second service account in the same project, which differs from the first only by having no mapping. Copy its ID
  from its own page at OpenAI, and write down that you did. Without a second account, the last check counts as not run;
- a small model that doesn't reason first. One that does may use up its 16 output tokens before it answers. An answer
  without text counts as not run. The report says how it ended, and how many tokens went to reasoning.

```powershell
python scripts\verify_keyless_sign_in.py --provider openAi `
  --gateway <API Management resource ID> `
  --identity-provider-id <provider ID> --service-account-id <account ID> `
  --other-service-account-id <second account ID> `
  --audience <api://...> --model <OpenAI model ID> --report sign-in.json
```

`--audience` is the application ID URI, as in MOSAIC. The provider at OpenAI has the client ID instead. Add
`--endpoint` with a regional address to try that one. The report names its region. A run shows nothing about any other
address.

Keep the computer awake and signed in to Azure until the run ends. If it's cut off, clean up with
`--gateway <resource ID> --remove <ID>`. Don't apply or change anything else on the gateway meanwhile: the run
compares its other items at the end, and doesn't pass if any changed.

**What's different from the Anthropic check:**

- OpenAI documents nothing that its tokens start with. So the API that says what arrived also returns the
  SHA-256 of the token alone, and the script checks that it isn't the gateway's Entra token.
- It doesn't document how it refuses a sign-in either. Any `4xx` answer counts as a refusal, except `408` and `429`,
  which say to try again. The report has the status, but **it can't say why OpenAI refused**. A mistyped account is
  refused too. So `secondAccountRefused` shows that OpenAI refused the second account and that the caller got only
  MOSAIC's `502`. It doesn't show that the missing mapping was the reason. What settles that is done by hand: see at
  OpenAI that the second account exists, that the ID you used is the one on its page, and that it differs from the
  first only by having no mapping. Write that down with the result.
- The report says how long the gateway's Entra token was made to last. OpenAI's pages don't say whether it accepts one
  that lasts a day.
- The streamed call doesn't ask for token counts. The gateway adds that, so the run also shows how OpenAI answers it.
- The caller's own `Authorization` header isn't tried. With keys on and tokens off, MOSAIC refuses a call that
  has both.
- The gateway holds OpenAI's token for up to 55 minutes after a run, even a failed one. A run with the same service
  account in that time measures nothing, and still bills one chat call.

The script can't see which permissions the mapping has. Write them down with the result, because a run is what shows
that they're enough to call a model.

<a id="compatible-chat-proof-2026-12-22"></a>

### OpenAI-compatible forwarding, 22 December 2026

`scripts\verify_compatible_chat.py`, at commit `54f61b9`, ran against one non-production API
Management gateway on the Developer tier, with the pretend model behind it. Every step passed:

| Check | What the gateway did |
| --- | --- |
| Calls reach only the approved host | One call arrived once, on the base path, with the gateway's key and none of the caller's keys, cookies, account headers or query parameters |
| Calls reach only the approved host | It refused six kinds of bad call, and none reached the model: no key, another model, an unknown field, a remote image, a tool the provider runs, and another operation |
| Calls reach only the approved host | A streamed answer arrived in seven events over 1.6 seconds, so it wasn't buffered |
| The key can't be sent anywhere else | A redirect became a 502, and its target was never called |
| The key can't be sent anywhere else | A server whose certificate has another name got through only with the name check off. With it on, the call failed, and the gateway's log names the certificate |
| Token limits and usage | Two calls each counted exactly the 100 tokens the model reported, and a later call got a 429 |
| Token limits and usage | Streamed calls reached the same limit, by API Management's estimate |
| Token limits and usage | The gateway's log held the exact token counts of ordinary and streamed calls |

Afterward, everything it added was gone, and nothing else on the gateway had changed.

**What this doesn't show.** No real provider or model was called. Other tiers, including v2, weren't
tried; Microsoft documents the token policies for them. The key was held by the gateway for the run
and not read from Key Vault, which is how other key-based publications already work. The gateway
didn't have MOSAIC's budget lists, so the policy ran with empty ones.

<a id="openai-stream-usage-proof-2026-12-23"></a>

### Streamed calls to the OpenAI API, 23 December 2026

`scripts\verify_compatible_chat.py --provider openAi`, at commit `1ca3c81`, ran against the same
Developer-tier gateway from 02:36 to 02:43 UTC. It used the policy MOSAIC writes for the OpenAI API at
`74edc20`, with the pretend model behind it. **Streamed calls report their tokens** passed every step:

| What was sent | What the gateway did |
| --- | --- |
| A streamed call that didn't ask for token counts | It added `stream_options.include_usage`. The rest arrived unchanged as text, including a message that is only a timestamp, an escaped letter, `1.0` and unusual spacing. The stream ended with the counts and an empty `choices` list |
| Streamed calls with other stream options, with counts turned off, or with `null` options | The other options arrived, and the counts were turned on. Nothing else changed |
| An ordinary call, one with streaming off, and one that already asked | Each arrived character for character |
| Streamed calls whose `stream_options` isn't an object, and calls that named `stream` twice, in either order | Each got a `400`, and none reached the model |

This run confirms that one check. Apply for the OpenAI API depends on four, and the other three keep
their record from 22 December, when the gateway had the policy for OpenAI-compatible endpoints:

| Check | Recorded by | What this run adds, with the policy for the OpenAI API |
| --- | --- | --- |
| Calls reach only the approved host | [22 December](#compatible-chat-proof-2026-12-22) | Its steps passed again |
| The key can't be sent anywhere else | [22 December](#compatible-chat-proof-2026-12-22) | **Not run as a whole.** The redirect step passed, and the certificate step was skipped |
| Token limits and usage | [22 December](#compatible-chat-proof-2026-12-22) | Its steps passed again, and streamed calls were logged with their exact token counts |
| Streamed calls report their tokens | This run | Every step passed |

So the certificate step has never been measured separately for the OpenAI API. MOSAIC writes the same
certificate settings on every backend, which is why the check is shared.

Afterward, everything it added was gone. The gateway and its resource group held the same 60 items as
before, and none had changed.

**What this doesn't show.** Nothing was sent to OpenAI, so how it answers the added field comes from its
documentation. Other tiers weren't tried, and the gateway held the key for the run instead of reading it
from Key Vault.

<a id="chat-request-check-proof-2026-12-23"></a>

### The OpenAI-compatible request check, 23 December 2026

After the two runs above, MOSAIC began to refuse
[field names written in another case](model-endpoints.md#openai-compatible-endpoints), such as a second
`Content`. `scripts\verify_compatible_chat.py --provider openAi`, at commit `9b05cf3`, then ran against the
same Developer-tier gateway from 15:19 to 15:24 UTC, with the pretend model behind it. API Management
accepted the policy with the new check:

| What was sent | What the gateway did |
| --- | --- |
| A message with a second `Content`, a text part with a second `Type`, an image with a second `URL`, and a tool with a second `Type` | Each got a `400`, and none reached the model |
| The six kinds of bad call from [22 December](#compatible-chat-proof-2026-12-22) | It refused each again, and none reached the model |
| An ordinary call with an image, a tool, and an earlier answer sent back with its unused fields | It arrived unchanged as text |

The streaming, redirect, token and streamed-usage steps passed again. The certificate step was skipped.
The run used the policy for the OpenAI API. OpenAI-compatible endpoints get the same request check.

Afterward, everything it added was gone. The gateway and its resource group held the same 60 items as
before, and none had changed.

**What this doesn't show.** No server that ignores case was called, so what one would do with a second
field comes from its code and documentation. The run sent four of the shapes the new check refuses, and
offline tests cover the rest. Other tiers weren't tried.

**Changed since.** After this run, MOSAIC also began to refuse a message whose `content` is a number or
`true`/`false`. No gateway has run that part yet. The script now sends one such call, so its next run
covers it.

## Pools and US-only models that set a field

A pool can set `model` in a request, and US-only processing sets `inference_geo`
([ADR 0024](adr/0024-model-pools.md#setting-a-field-in-a-request-body)). **All six checks below
[passed on a real gateway on 24 December 2026](#pool-body-proof-2026-12-24).** A day earlier the first five passed
and the last one failed: a valid 10 MB request was refused.

`scripts\verify_pool_body.py` runs them. It needs a non-production gateway, and puts a pool in front of
an API that returns the body it received. It also runs the checks of
[a repeated name](#policies-that-check-a-body-for-repeated-names), for which it adds two governed models in front
of the same API. No model runs, so nothing is billed for tokens. Without `--run`
it only reads. With it, it adds items, removes them, and compares the gateway's other items before and
after. The comparison covers the APIs, backends, policy fragments, named values, subscriptions and products as
Azure lists them. It doesn't look inside an API or a product, at its operations or policy for example.

Each run names its items `mosaic-proof-body-` and eight characters of its own, so two runs can't write over or
remove each other's. Only one [proof run](#one-proof-run-at-a-time) can hold the gateway at a time. A run also
stops if it finds another run's items, which one that was cut off can leave. If one was cut off, give its eight
characters to `--cleanup`, which removes only that run's items. Earlier versions wrote items without those
characters. If any of those are left, the script names them, and you delete them in the Azure portal:

```powershell
python scripts\verify_pool_body.py --gateway <api-management-resource-id>
python scripts\verify_pool_body.py --gateway <api-management-resource-id> --run --report result.json
python scripts\verify_pool_body.py --gateway <api-management-resource-id> --cleanup <eight-characters>
```

The script succeeds only if every check passed, all its items are gone, and the comparison found no change.
Some of its steps read the gateway's log. It turns logging on for its own temporary pool and models, which needs
the gateway's `azuremonitor` logger and a Log Analytics workspace. Without them, those steps are "not run".

**Comparing a run with a later version.** The report has the SHA-256 of each policy the gateway saved, with zeros
in place of the run's own characters. `--digests` prints the same for the policies your copy of MOSAIC writes, and
needs no gateway. If they match, the gateway has already accepted those exact policies:

```powershell
python scripts\verify_pool_body.py --digests
```

**Changed since the results of 23 December.** Those are from an earlier version, which used the same names for
every run. It counted the refused calls in the log. The script now finds each call's own record, by the order of
the calls. A body that names `model` twice is now refused by
[a check that runs first](#policies-that-check-a-body-for-repeated-names), and the script expects its answer.
[The run of 24 December](#pool-body-proof-2026-12-24) used this version.

| Check | What to look for |
| --- | --- |
| The old behavior | With a policy from before the change, a message that is only `2026-12-22T10:00:00.000Z` arrives as `2026-12-22T10:00:00Z` |
| The fix | With the new policy, the same message, a number such as `1.10` and unusual spacing arrive exactly as sent |
| The policy is accepted | API Management saves the policy, and its `for` and `while` loops run |
| A retry | When the first member answers `429`, the second gets its own model and the same text. After a member that requires US processing, the next one gets the caller's own `inference_geo`, or none |
| A refused body | A request that names `model` twice gets a `400` and never reaches the backend |
| A large body | A request of about 10 MB, such as one with an image in it, arrives as sent, with its time and the gateway's load |

### Results, 23 December 2026

The script, at commit `139346c2`, ran against a Developer-tier gateway from 14:44 to 14:46 UTC, with the
policy MOSAIC writes at `8dfdfd0`:

| Check | Result |
| --- | --- |
| The old behavior | **Confirmed.** The timestamp message arrived rewritten |
| The policy is accepted | **Confirmed.** API Management saved the fragment and the API policy, and the loops ran |
| The fix | **Confirmed.** The same message, `1.10`, `1.0`, escapes and unusual spacing arrived as sent, with `model` first and last in the body |
| A retry | **Confirmed.** After a `429`, the second member got its own model and the same text. A member that requires US processing got `us`, and the next one got the caller's own `inference_geo`, or none |
| A refused body | **Confirmed.** A body that named `model` twice got a `400`, in either order. The gateway's log has a record of each, and neither reached the backend |
| A large body | **Failed.** A valid 10 MB request got a `400` after 10.6 seconds and never reached the backend |

**The large body.** The gateway's log has no error for that call, and the answer was as long as the one
MOSAIC's own check gives. So the check refused a body it should have let through. Why isn't known yet, and
neither is the size at which it starts. The check went through the body a character at a time, which took a
quarter of a second on a workstation. Streamed calls to the OpenAI API go through the body the same way and
haven't been tried with a large one. The gateway's load wasn't measured. The script said 0% because it asked
for the capacity metric's maximum, which Azure [always shows as 0](https://learn.microsoft.com/azure/azure-monitor/reference/supported-metrics/microsoft-apimanagement-service-metrics)
below the Premium tier. It asks for the average since 24 December. The next section measures the check's time.
The check has been made faster since.

**The two refused bodies.** The script only counts refusals, and the large body was refused too, so its own
check couldn't show this. Each call's record was read from the log after the run. Three calls got a `400`, and
none has a backend status. Two of them took 0 ms and came just before the one that took 10.6 seconds, which is
the order the script sends them in. The log keeps no body or label, so the match is by order and time.

**A pool with one deployment for each model.** An earlier run, at 14:38 UTC, stopped before any call.
API Management refused to save a pool policy in which no model could be retried: `backend section allows
only one policy to be specified`. MOSAIC wrote that policy for a pool whose models have one active
deployment each, so such a pool couldn't be published. MOSAIC now always puts those steps inside one
`retry`. The gateway accepted that form for a pool that can retry. On 24 December it also
[saved a pool that can't](#names-check-cost-2026-12-24), and calls to it worked.

After both runs, everything the script added was gone. The gateway held the same 32 items as before, and
none had changed.

**What this doesn't show.** No provider or model was called, and other tiers weren't tried. US-only
processing on a published model outside a pool uses the same code, but wasn't run on its own.

### How large a request the check can read

`scripts\measure_body_size.py --compare sizes` sends bodies of several sizes through the policy from before the
check and today's, and keeps every answer. It uses the same temporary items, and removes them. The runs below were
made before the script had `--compare`.

Two runs on 23 December 2026 used the same Developer-tier gateway. The first, from 15:51 to 15:53 UTC, timed
the check as it was then, which read every character. The second, from 16:58 to 17:01 UTC, ran at commit
`e703eecb` and timed today's check, which searches for the next character that matters. These are the seconds
of the gateway's own work, without sending or receiving. The times without a check are from the second run.
In the first, the 10 MB image took 0.42:

| Body | No check, one call | Every character, one call | Today's check, middle of five calls | Today's check, lowest to highest |
| --- | --- | --- | --- | --- |
| Image, 256 KB | under 0.01 | 0.04 | 0.01 | 0.01 every time |
| Image, 1 MB | 0.03 | 0.28 | 0.03 | 0.02 to 0.61 |
| Image, 2 MB | 0.03 | 1.28 | 0.18 | 0.14 to 0.60 |
| Image, 4 MB | 0.06 | 2.45 | 0.44 | 0.35 to 0.47 |
| Image, 10 MB | 0.12 | 6.83 | 1.54 | 1.09 to 1.69 |
| Source code, 4 MB | 0.09 | 1.86 | 1.08 | 0.78 to 1.65 |

**Every request in both runs arrived.** In the second, a 10 MB image took 3.8 to 4.8 seconds from end to end
through today's check, and 2.8 without one. The first run also timed a variant that searched only inside
strings, which isn't what MOSAIC publishes. It took 1.03 seconds for the 10 MB image and 1.69 for the source
code, once each.

After both runs, everything the script added was gone, and the gateway's other 32 items hadn't changed.

**What this doesn't show.**

- **Why one 10 MB request was refused earlier that day.** It took 10.6 seconds, and it hasn't happened again. In
  the first run the same check read the same size in 9.4 seconds from end to end. A limit near 10 seconds would
  fit both, but that's a guess from two calls.
- **What a caller gets when a check stops partway.** It should be a `500`, with a trace that says where it
  stopped. No check stopped, so only offline tests show that.
- **Other tiers, or a gateway under load.** The columns are also from runs an hour apart.

## The standalone Bedrock request check

For a Claude model on Bedrock [published on its own](model-publishing.md#standalone-bedrock), the gateway
refuses a request outside the reviewed contract. It now also records
[whether the call could have used prompt caching](analytics-reference.md#whether-a-bedrock-call-could-have-cached).
To do both from one read of the body, the check was written another way, so a gateway has to show that it
still refuses and accepts the same requests. **[It did on 24 December 2026](#bedrock-request-proof-2026-12-24),**
though that run couldn't measure the gateway's time on large bodies. Of two earlier runs that day, one
[failed for two odd bodies](#bedrock-request-earlier-2026-12-24), and one
[was refused at its first save](#bedrock-request-run-2026-12-24).

`scripts\verify_bedrock_request.py` runs it. It puts the check from before and today's side by side, in front
of an API on the same gateway that returns the body it received. No model runs, AWS is never called, and
nothing is billed for tokens. It needs a non-production gateway in Azure Commercial, of any tier but
Consumption, whose logs go to a Log Analytics workspace. Without `--run` it only reads:

```powershell
python scripts\verify_bedrock_request.py --gateway <api-management-resource-id>
python scripts\verify_bedrock_request.py --gateway <api-management-resource-id> --run --report result.json
python scripts\verify_bedrock_request.py --gateway <api-management-resource-id> --cleanup <eight-characters>
```

A run writes three APIs with their policies, two policy fragments, one backend, one named value and two
subscriptions, all named `mosaic-proof-bedrock-` and eight characters of its own. It turns on logging for its
own two APIs, removes everything, and compares the gateway's other items before and after. Only one
[proof run](#one-proof-run-at-a-time) can hold the gateway at a time.

| Check | What to look for | Result |
| --- | --- | --- |
| The same answers | Every request the offline tests send gets the same answer from both checks, and no refused one reaches the backend | [Confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24) |
| Odd bodies | 12 bodies get the expected answer, the same one as before: among them an empty one, one with text after the request, and one with a byte-order mark. How API Management reads those isn't documented | [Confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24) |
| What is recorded | The gateway's log has the expected one of `p=0` and `p=1` for each accepted call, and nothing for a refused one | [Confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24), except which of the two for four odd bodies |
| Nothing else changes | Every accepted body arrives character for character | [Confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24) |
| A large body | Bodies of 256 KB, 1 MB and 10 MB arrive and are recorded correctly, with the gateway's own time for both checks | Arrival and recording: [confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24). **Time: not measured** for this version |
| The usage query | The workspace runs MOSAIC's query over these calls, and its rule gives the right answer on made-up ones | [Confirmed, 24 December 2026](#bedrock-request-proof-2026-12-24) |
| Claude's token counts | **Not in this script.** Whether the gateway's log has them for this route, and what its prompt count means when some input was cached. It needs a v2 gateway | No script yet |

**What it can't show.** The API it calls reports no tokens, and only a v2 gateway can count Claude's, which is
why the last row isn't covered. That a call without `cache_control` never uses the cache comes from the
documentation of
[Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) and
[AWS](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5.html). Only a
billed call to AWS could show it.

<a id="bedrock-request-proof-2026-12-24"></a>

### Results, 24 December 2026, Bedrock request check

The script, at commit `1c33ca2a`, ran as run `9172bf77` against a Developer tier gateway, from 14:11 to 14:14 UTC.
The policy was the whole one MOSAIC writes for Azure Commercial, with the
[check for repeated names](#policies-that-check-a-body-for-repeated-names) and this one together:

| Check | Result |
| --- | --- |
| The policy is accepted | API Management saved the fragment and the API policy |
| The same answers | 27 requests were accepted and 30 refused by both checks, each with the expected answer. None of the 30 reached the backend |
| Odd bodies | All 12 got the expected answer, the same from both checks. One that starts with a byte-order mark was accepted, so the check for repeated names doesn't refuse it |
| What is recorded | The log had all 156 calls, each with the status the caller got. Of the 27 accepted requests, 13 were recorded as `p=1` and 14 as `p=0`, each as expected, and so was every large body. For the four odd bodies that were accepted, the script checked only that the value was one of the two. A refused call recorded nothing |
| Nothing else changes | All 54 accepted bodies arrived character for character |
| A large body | Bodies of 256 KB, 1 MB and 10 MB arrived and were recorded correctly. **The gateway's own time wasn't measured:** the log had no time for some of these calls, so the script reports this check as `notRun` |
| The usage query | The workspace ran the rollup's whole query and counted all 41 calls that were let through. On eight made-up calls, the rule picked the right two and added up their tokens |

Everything the script added was gone afterward. The gateway held the same 32 other items as before, and none had
changed. The run held the gateway throughout, and its marker's delete was answered `200`.

**What this doesn't show.**

- **How long the gateway takes over a large body** with both checks in the policy. No run has measured that. The 0.09
  seconds of an [earlier run](#bedrock-request-earlier-2026-12-24) is for the policy without the check for repeated
  names. That check was [timed on its own](#names-check-cost-2026-12-24) the same day, in a pool's policy. This run's
  report doesn't say which calls had no time in the log, or why. The script has since been changed to say which.
- **Which value was recorded for an odd body,** such as the one with a byte-order mark. The script has compared those
  too since this run.
- **What a caller gets when the gateway itself fails to read a body,** for example because it's out of memory. This
  check refuses the call with `400`, as it did before and as several other checks do. The check for repeated names
  answers `500` and logs where it stopped. The others are to do the same in a later change.
- **A v2 gateway,** which MOSAIC asks for on this route in Azure Commercial, or an Azure Government one. No Government
  policy has been saved by a gateway.
- **A call to AWS.** Every call went to an API on the same gateway that returns what it's sent.
- **Whether a byte-order mark is forwarded.** The script doesn't compare the odd bodies when they arrive.
- **A 10 MB request with many small fields.** The large bodies here hold one long image. A JSON reader has more to do
  for many fields.

<a id="bedrock-request-earlier-2026-12-24"></a>

### Before the check for repeated names, 24 December 2026

Run `22180776`, at commit `dea653e5`, used the same gateway from 12:32 to 12:36 UTC. Its policy didn't have the check
for repeated names yet. Every check passed but one:

- **It failed for two of the 12 odd bodies.** A request with text after it, and two requests in one body, got `200`
  from the check from before and `400` from today's. Read as a JSON object, a body is its first object to API
  Management, which ignores whatever comes after, and the gateway forwarded the whole body. The new check parses the
  text, and that refuses anything after the object. The check for repeated names now runs first and answers `400` to
  both, as the later run showed.
- **API Management drops a byte-order mark,** which the offline tests had assumed it refuses. They now read a body as
  this gateway did.
- **The gateway's own work on 10 MB took 0.09 seconds** with either check, the middle of three calls.

It removed everything it wrote, and the gateway's 32 other items were as before.

<a id="bedrock-request-run-2026-12-24"></a>

### A refused Bedrock policy, 24 December 2026

`scripts\verify_bedrock_request.py`, at commit `dad6697`, ran against one non-production API Management gateway
on the Developer tier, as run `a0b83f7e`. The read-only check said the gateway was ready. The run then stopped
35 seconds after it started, and measured nothing:

- **API Management refused to save the first policy,** the one from before the request check changed: `Error in
  element 'set-header' on line 221, column 4: Header can't be removed.` That line deleted the `Host` header.
- **No test call was sent,** so this run has no result for any check.
- **Nothing was left behind.** Everything it wrote was removed, the gateway's 32 other items were as before, it
  held the gateway throughout, and its marker's delete was answered `200`.

**What it means.** MOSAIC's policy for a standalone Bedrock model had deleted `Host` since the route was added
(#194), so v0.1.0, v0.2.0 and v0.3.0 can't publish such a model on a gateway that answers as this one did. All
three standalone Bedrock policies had the line: the one for Azure Commercial, and both for Azure Government. No
other policy MOSAIC writes had it, pools with a Bedrock member included. The offline tests expected the line,
and [Microsoft's list](https://learn.microsoft.com/en-us/azure/api-management/set-header-policy) of headers a
policy can't delete doesn't have `Host`. MOSAIC no longer deletes it, and the tests' stand-in for API Management
now refuses a policy that does.

**Which host AWS is sent.** The policy leaves that to API Management. Microsoft
[documents](https://learn.microsoft.com/en-us/azure/architecture/best-practices/host-name-preservation) that by
default it replaces the caller's host with the one in the API's service URL. It doesn't say so for an API like
MOSAIC's, which has a backend and no service URL. The policy for an OpenAI-compatible endpoint also has a backend and
leaves `Host` alone, and [its calls reached the approved host](#compatible-chat-proof-2026-12-22). For Bedrock, only
a call to AWS can show it.

**The fix comes with the next release.** With that line gone, [the same gateway saved the
policy](#bedrock-request-proof-2026-12-24). No v2 gateway has been tried with either.

## Putting a policy back

**[Confirmed on one gateway, 23 December 2026](#policy-round-trip-proof-2026-12-23).** If an apply fails,
MOSAIC could put back the policy that was live by writing the text it read before it started. That works
only if API Management accepts the text it returned and then returns the same text again.
`scripts\verify_policy_round_trip.py` checks that on a real gateway:

| Check | What has to happen |
| --- | --- |
| `modelRoundTrip`, `poolRoundTrip` | A governed model's policy, and a governed pool's, are saved and read. A policy that refuses every call replaces each one, then the text that was read goes back. API Management accepts it, and a second read equals the first, character for character |
| `memberRoundTrip` | A pool member with a circuit breaker, and the backend pool that shares calls with it, are saved and read. Both are changed, then what was read goes back. API Management accepts it, and a second read equals the first. **Not run** |
| `refusal` | API Management refuses a fragment that can't compile. Under a new name it keeps nothing, and as an update it leaves the previous fragment as it was |

It calls no model and no API. It writes two APIs, five backends and two policy fragments, tries a third
fragment that should be refused, and deletes them all. Every name starts with `mosaic-proof-recovery`, and
it refuses to start if one exists, or while [another proof run](#one-proof-run-at-a-time) holds the gateway. The APIs have no operations and no subscription, so nobody can call
them, and the backends' address can't exist. If the gateway has MOSAIC's budget lists, the temporary
policies refer to them, and the script never changes them.

Use a non-production gateway. Sign in with `az login` as someone who can write to it. Without `--run`, the
script only reads:

```powershell
python scripts\verify_policy_round_trip.py --gateway <api-management-resource-id>
python scripts\verify_policy_round_trip.py --gateway <api-management-resource-id> --run --report result.json
```

Add `--members` to run only `memberRoundTrip`, which writes two backends and nothing else.

If it's killed before it finishes, run it with `--remove` and the ID it printed in place of `--run`. The report has no policy
text and no identifiers, but what it prints can contain them. Record each result here with its date.

<a id="policy-round-trip-proof-2026-12-23"></a>

### Putting a policy back, 23 December 2026

`scripts\verify_policy_round_trip.py`, at commit `097c0d3`, ran against one non-production API Management
gateway on the Developer tier, from 15:28 to 15:33 UTC. The three checks it had then all passed:

| Check | What the gateway did |
| --- | --- |
| `modelRoundTrip` | It returned the governed model's policy laid out differently, but otherwise the same. It accepted that text back, and a second read equalled the first, character for character. That took 10 seconds from the policy that refuses every call |
| `poolRoundTrip` | The same for a governed pool's policy, in 16 seconds |
| `refusal` | It refused a fragment that can't compile, with the code `ValidationError`. Under a new name that took 15 seconds, and nothing was kept. As an update to a live fragment, it left the previous one unchanged |

- **Removal took more than one try.** Some sign-in requests timed out, and API Management briefly refused to
  delete two backends because a deleted API's policy still used them. The script's later tries removed
  everything it had written.
- **The gateway had only some of MOSAIC's budget lists.** The policies referred to those, and held an empty
  list in place of each of the others.

**What this doesn't show.** It was one gateway on one tier. No call went through a policy that was put back,
so this shows that API Management saves and returns the text, not how soon or how well it serves it.

## A self-hosted gateway that was deleted

**Not run yet.** To [unpublish from a gateway that's gone](self-hosted-gateways.md#if-the-runtime-is-gone), MOSAIC
reads and removes the gateway's link to an API. If the gateway was also deleted from API Management, that works only
if API Management answers that the link isn't there, instead of with an error.
`scripts\verify_deleted_gateway.py` checks that on a real service:

| Check | What has to happen once the gateway is deleted |
| --- | --- |
| `linkGone` | Reading the gateway's links says there are none |
| `apiStays` | The API is still there, for MOSAIC to remove |
| `madeAgainIsEmpty` | A new gateway with the same name has no link to the API |
| `removalAccepted` | With that gateway deleted too, removing the link is accepted |

The removal comes last. Any earlier, it would clear a link that API Management had kept, and `madeAgainIsEmpty`
would pass when it shouldn't.

It adds one self-hosted gateway and one API, both named `mosaic-proof-deleted-gateway`, and deletes them. The
gateway is only an entry in API Management: nothing runs anywhere, and no model or API is called. It refuses to
start if either exists, if the service isn't on the Developer tier, or while
[another proof run](#one-proof-run-at-a-time) holds the service.

Sign in with `az login` as someone who can write to the service. Without `--run`, the script only reads:

```powershell
python scripts\verify_deleted_gateway.py --gateway <api-management-resource-id>
python scripts\verify_deleted_gateway.py --gateway <api-management-resource-id> --run --report result.json
```

If it's killed before it finishes, run it with `--remove` and the ID it printed in place of `--run`. Record the
result here with its date.

## Policies that check a body for repeated names

**The first three checks below [passed on one gateway on 24 December 2026](#pool-body-proof-2026-12-24),** and
the fourth was [measured there the same day](#names-check-cost-2026-12-24). A policy that decides from a
request's body first refuses one that names a field twice
([ADR 0024](adr/0024-model-pools.md#checking-a-body-before-deciding-from-it)). Offline tests run the policy's
own C# beside the real JSON library. It's the first MOSAIC expression to use
`Stack`, `HashSet`, `StringComparer` and an array of characters that it fills in. The first three are on
[Microsoft's list of allowed types](https://learn.microsoft.com/azure/api-management/api-management-policy-expressions#CLRTypes),
and so is `Char`.

[`scripts\verify_pool_body.py`](#pools-and-us-only-models-that-set-a-field) runs the first three checks. It publishes
two governed models: one from the OpenAI API, whose streamed calls are asked to count their tokens, and a US-only
one from the Anthropic API. Between them and the pool, they use every check MOSAIC makes of a body it changes.
Record each result here with its date.

| Check | What to look for | Needed before | Result |
| --- | --- | --- | --- |
| A governed model | API Management saves the policy. A request with tools arrives exactly as sent, except for the field MOSAIC sets. A tool that has `type` twice gets a `400` and never reaches the backend | Merging the change | [Confirmed, 24 December 2026](#pool-body-proof-2026-12-24) |
| A pool | The same three things. The check is the same text, but the policy around it differs | Merging the change | [Confirmed, 24 December 2026](#pool-body-proof-2026-12-24) |
| Nesting | In the pool and both models, a request exactly 64 levels deep arrives as it should. One 65 levels deep gets a `400` that says it's too deep, and never reaches the backend | Merging the change | [Confirmed, 24 December 2026](#pool-body-proof-2026-12-24) |
| A large body | The time for a request of about 10 MB, and the gateway's load, with and without the check. [How](#what-the-check-costs) | Promotion to `staging` | [Measured, 24 December 2026](#names-check-cost-2026-12-24). The check added about a quarter of a second on average, and at most about 0.6. What it does to the load isn't clear |
| A self-hosted gateway | The first three checks, on a gateway in a cluster | Promotion to `staging` | Not run |

If API Management refused the policy, an Apply to a governed model or pool that's already live would block its
callers until an Apply succeeds, because recovery writes the same check. That's why the first three ran before the
change merged.

### What the check costs

`scripts\measure_body_size.py` sends a 10 MB image through a pool five times without the check for
a repeated name, five times with it, and five times without it again. The last five show whether the gateway got
slower or faster meanwhile. Nothing else in the policy changes. The calls go one at a time, and the times are the
gateway's own, from its log.

```powershell
python scripts\measure_body_size.py --gateway <api-management-resource-id>
python scripts\measure_body_size.py --gateway <api-management-resource-id> --run --report result.json
```

It also records the gateway's load in the minutes of each five, and in one minute without calls. What that says
[depends on the tier](https://learn.microsoft.com/azure/azure-monitor/reference/supported-metrics/microsoft-apimanagement-service-metrics):

- **On the v2 tiers,** it's the gateway's memory use.
- **On Developer, Basic, Standard and Premium,** Azure has no figure for memory alone. It's the
  [capacity metric](https://learn.microsoft.com/azure/api-management/api-management-capacity), which mixes
  processor, memory and network queues, averaged over each minute.

Then it saves a pool whose models have one deployment each, exactly as MOSAIC writes it, and calls every model.
One of those deployments always answers `429`, and its caller should get that.

It uses the temporary items of `verify_pool_body.py`, holds the gateway [the same way](#one-proof-run-at-a-time),
and removes everything at the end. It lets the gateway go before it reads the log and the load. By then the minutes
it reads are over, so a later run can't change them. No model runs, so nothing is billed for tokens.

<a id="names-check-cost-2026-12-24"></a>

**The result, 24 December 2026.** The script ran once against a Developer-tier gateway, from 14:15 to 14:24 UTC, at
commit `f62e5e37`. All 15 requests arrived as sent, and the gateway's log had a time for each one. Each time below is
the middle one of five, with the shortest and longest after it:

| | The gateway's own work | The whole request | Load, in one minute |
| --- | --- | --- | --- |
| Before any call | | | 28% |
| Without the check | 1.4 s (1.2 to 1.8) | 4.0 s (3.5 to 4.2) | 28% |
| With the check | 1.5 s (1.2 to 1.8) | 4.3 s (4.1 to 4.7) | 64% |
| Without it again | 1.3 s (0.6 to 1.6) | 4.2 s (3.8 to 4.4) | 46% |

- **Time.** On average, a request with the check took 0.25 seconds more of the gateway's own work. Requests with the
  same policy differed by more than that, so five are too few for an exact figure. With 95% confidence, the check adds
  between nothing and 0.6 seconds to a 10 MB image.
- **Load.** It was highest in the minute with the check, but each figure is from a single minute. In the hour before,
  when another proof run also used the gateway, the average for a minute was anywhere from 45% to 100%. So this doesn't
  show whether the check adds load.
- **A pool whose models have one deployment each works.** API Management saved it. A call to each of two models
  arrived as sent, except for the model the pool sets. The caller of a model whose one deployment was busy got its `429`.

Everything the script added was gone afterward. The gateway held the same 32 other items as before, and none had
changed. The run doesn't show the cost of a body with many fields, which takes the check longer than one long image,
of several large requests at once, or on another tier.

<a id="pool-body-proof-2026-12-24"></a>

### Results, 24 December 2026

The script ran once against a Developer-tier gateway, from 11:46 to 11:53 UTC. It ran the policies of two pull
requests together: [#290](https://github.com/microsoft/mosaic-apim/pull/290) at `cb6f5dcf`, which adds this check,
and [#305](https://github.com/microsoft/mosaic-apim/pull/305) at `aaa4fda0`, which logs more when a check stops.
Every check passed:

| Check | Result |
| --- | --- |
| The policies are accepted | API Management saved the fragment and the API policy of the pool and of both governed models, and calls went through each |
| Tools | In the pool and both models, a request with a tool arrived as sent, except for the field MOSAIC sets. For the OpenAI API model, that's the request for token counts on a streamed call. For the US-only Claude model, it's `inference_geo` |
| A repeated name | In the pool and both models, a tool that named `type` twice got a `400`, in either order. So did a body that named `model` twice, which only the pool was sent. The gateway's log has a record of each, and none shows a backend |
| Nesting | In the pool and both models, a body 64 levels deep arrived as it should. One 65 levels deep got the `400` that says so, and its record shows no backend |
| The old behavior, the fix and a retry | As on [23 December](#results-23-december-2026) |
| A large body | 10 MB arrived as sent through the pool, in 4.5 seconds from end to end. The gateway spent 4.2 seconds on it, 2.2 of them on its own work. **The 0% load it reported wasn't a reading**, as explained below |
| The marker | API Management returned its version. It refused a delete that named another version with a `412`, and the marker stayed |

Everything the script added was gone afterward. The gateway held the same 32 other items as before, and none had
changed.

**The policies it accepted**, as `--digests` prints them. If your copy prints the same, this run covers its policies:

| | Fragment | API policy |
| --- | --- | --- |
| Pool | `ddab684275efc5d25738de09a5d33481450aa174a36eb3b342a5530164b76862` | `ab00c9015a22757e2508a2b1f8eee655367953acafb2e57edbed2b6795e9f77b` |
| OpenAI API model | `4a29afa885c7e43bbf9849099676c1315a581bb0dcd3c01b971ca12f212d2640` | `5adbe17ab49b179aab654f2146a3d89bdf052dc7f2c82413fb8fd6d7534ee196` |
| US-only Claude model | `59f38d95ae01dc7f1e236f3e2d938c10ee22b9bac327f500c6ca33f2127ffe52` | `b38725740999038691c41ee1d7036243e3f93a00c8c6b04c916ff81e00a40ae0` |

**What this doesn't show.**

- **What a caller gets, or what is logged, when a check stops partway.** The policies that handle it were saved,
  and calls passed through them, but no check stopped.
- **What the check costs.** The 10 MB time is from one call. The gateway's load wasn't measured. The script said 0%
  because it asked for the capacity metric's maximum, which Azure
  [always shows as 0](https://learn.microsoft.com/azure/azure-monitor/reference/supported-metrics/microsoft-apimanagement-service-metrics)
  below the Premium tier. [A later run](#names-check-cost-2026-12-24) measured both.
- **A token limit, or MOSAIC's shared budget lists.** The two governed models had no token limit, and an empty list
  in place of each shared one. So the gateway didn't compile those parts together with this check.
- **A real provider, another tier, a self-hosted gateway, or a gateway under load.** Every call went to an API on
  the same gateway that returns what it's sent.

## Verifying a promotion

Before promoting `staging` to `main`, a maintainer deploys `staging` to a test estate and runs the
live checks that cover what the batch changes:

| When the batch changes | Run |
| --- | --- |
| Model publishing, grants, sign-in or gateway policy | `scripts\verify_model_access.py`, as [above](#verifying-a-real-gateway) |
| MCP publishing, grants, sign-in or gateway policy | `scripts\verify_mcp_access.py`, as [above](#verifying-a-real-gateway) |
| Entra-backed cost centers or group management | The [center acceptance checks](#entra-backed-center-evidence) |
| A console or portal journey | That journey in the [end-to-end harness](#end-to-end-ui-testing) |
| Anything else that behaves differently once deployed | The steps in the pull request that made the change |

Record the results on the promotion pull request, under **Staging verification**. The
[promotion steps](development.md#promote-a-batch) say how to open it. For each check, give the
result (passed, failed or not run) and what it covered, such as how many grants of each kind. A
check that wasn't run, or didn't finish, isn't a pass: say why, and what that leaves unverified. A
batch that changes nothing deployed, such as documentation, needs no deployment; record that as
the reason.

These pull requests are public. Never paste tokens, keys, tenant, subscription or object IDs, host
names, account names, or raw script output, which can contain them.

## Verifying a self-hosted runtime

`scripts\verify_self_hosted_runtime.py` measures an API published to a self-hosted gateway, and
writes the report that MOSAIC records as evidence. It has three stages:

- `closed` checks the local address, the refusal on the Azure-managed gateway, and the replica. It
  makes no model call.
- `traffic` uses your own grant to check ordinary and streamed calls, refusals, limits and
  attribution. It calls the model, so it needs `--send-model-requests`.
- `fence` checks that former callers are refused, which unpublishing needs.

[Self-hosted gateways](self-hosted-gateways.md#run-the-verifier) covers its flags and tokens, and the
[runbook](e2e/runbook.md#prove-a-self-hosted-gateway) covers a disposable fixture. Record live results
in the [proof record](e2e/self-hosted-proof.md).

<a id="self-hosted-gateway-proof-2026-12-23"></a>

### Azure OpenAI and MCP, 23 December 2026

`scripts\verify_self_hosted_runtime.py` ran against one self-hosted gateway on a temporary AKS cluster,
from 12:51 to 14:01 UTC. Its parent was a Developer-tier service in Azure Commercial. MOSAIC, at commits
`93264ca` to `ab66bb0`, published one Azure OpenAI chat model and one MCP server to it. Every stage
passed for both:

| What was checked | What the real gateway did |
| --- | --- |
| Who gets in | It refused callers with no token, a MOSAIC token or no grant. It served a second person only after their grant was applied |
| The Azure-managed gateway | It refused both APIs |
| Calls | It served ordinary and streamed chat calls, and listed and called MCP tools, with its own identity |
| Limits | It refused calls over all four limits on the model, and over the call limit on the MCP server |
| Budgets | It refused calls within 12 seconds of MOSAIC blocking a budget, and served them again after the block was cleared |
| Usage | Azure Monitor and MOSAIC both counted 51 model calls and 1,095 tokens |
| Revoking while cut off from Azure | It kept serving the revoked caller for all 10 minutes, then refused them within 6 seconds of reconnecting |
| Unpublishing | Former callers were refused. Only what MOSAIC had created was removed, apart from its shared budget lists |
| Publishing again | It first answered `404` for the model. After the fix, it had the model and the MCP server again within seconds, and refused callers while they were closed |

**What this doesn't show.** These come from Microsoft's documentation, the code or offline tests, not from
this run:

- How the gateway behaves if it restarts while it's cut off from Azure.
- What Premium tier or several replicas do. Microsoft documents that each gateway counts its own limits.
- How MOSAIC recovers if it stops partway through attaching an API. Offline tests cover a lost answer from
  Azure, not every point in between.
- The rule that an MCP server is published only with its own audience, which was merged after the run.

The [proof record](e2e/self-hosted-proof.md) has each step, the versions, and what else wasn't covered.

### Self-hosted model servers

Apply stays off for [vLLM and NVIDIA NIM servers](self-hosted-models.md) until a real self-hosted gateway
has shown each of these. The run above doesn't count, because its model was Azure OpenAI. Neither do the
[checks for models outside Azure](#models-outside-azure), which ran on a gateway Azure runs, calling a
public address. **None has been run.**

| Check | What has to be shown | Needed for |
| --- | --- | --- |
| Calls reach only the approved private address | The gateway calls the approved host and port, refuses a wrong certificate or a redirect, and removes the caller's credentials | Every server |
| Token limits and usage on a self-hosted gateway | It counts this format's tokens, streamed and not | Every server |
| Streamed calls report their tokens | It asks for token counts on a stream, changes nothing else, and the server accepts it | Every server |
| The key reaches only the model server | It reads the key from Key Vault and sends it to that server alone | Servers with a key |
| The gateway presents its client certificate | The server accepts the gateway, and refuses a call without the certificate | NIM with mutual TLS |

The live run needs a non-production API Management service on the Developer tier, a cluster with one
self-hosted gateway, and a small model on each server. To confirm a check, add its dated result here with
an anchor, and name that anchor in `SELF_HOSTED_PROOFS`.

## Saves that share one lease

Saves of model classes, bounds and rules take turns, and each one writes its turn's lease together with its record
([ADR 0058](adr/0058-model-classes-and-adoption-policies.md)). The tests use a stand-in for Cosmos DB. **It hasn't been
run on a real account.** The first deployment has to show that Cosmos DB takes the record, its audit entry and the
conditional replace of the lease as one transaction:

1. In a non-production environment, open **Models > Classes**, give a model a class and save. The save works, and the
   class is there after a reload. If the store didn't accept the lease in the transaction, no save would work at all.
2. Save again right away. That works too, so the first save let go of its turn.
3. Open the page in two windows, save in one, and then change something and save in the other. The second one says that
   someone changed the classes, and the first one's change is still there.

These steps don't show a write that arrives late, because nothing in MOSAIC can hold one back on purpose.

[Approving a held model](model-adoption.md#approve-a-held-model) writes more in one transaction: the cost center, the held
model, two audit entries, a notice, and the lease. To show that Cosmos DB takes all six together:

1. Turn on noticing new models, with a rule that holds small models for a test cost center. Publish a test model, give
   it that class, and wait five minutes. It's listed as `held`.
2. Approve it. The cost center has the model and its limits, the held model says `added`, and administrators have a
   notice.
3. Approve it again. The answer is `409` with `notHeld`, and the cost center still has the model once.

No live result is recorded for either yet.

## Entra-backed center evidence

The [Entra-backed center workflow](cost-centers.md) has additional acceptance boundaries beyond
the original grant-verifier commands above. Fictional adapters, API/policy tests, and screenshots
do not establish live directory mutation, group claims, APIM propagation, or production performance.
The direct Members list uses the preview Graph beta workaround for service principals omitted
by v1.0; this is not a production-supported listing API, even though runtime group-grant matching
is a separate stable JWT-claim path.
An Azure CLI sign-in or an existing publication is not authorization to create a group, edit
membership, issue keys, or call a model. Obtain a separately authorized non-production target and
scoped test identities first.

Record which checks actually ran:

- Attach an eligible exclusive group and create an explicitly API-owned group through the
  separately consented API identity. Verify read-only attachment without write consent and
  truthful setup-required/error/unknown states after missing consent, denial, throttling,
  replication delay, or uncertain creation. Retry without duplicate centers/groups.
- Add/remove actual direct relationships, distinguish inherited membership, and verify removal
  uses `/$ref` only. Check workload-member permissions separately from user-member permissions.
- Apply one Automatic exact-resource group grant, then add a member with no per-member automatic
  entitlements or APIM management writes. Record the unchanged Automatic-only policy identity/hash;
  that local check alone is not a live gateway authorization test.
- Exercise Automatic, Request-only approval/apply, and Not available for model, exact pool-model,
  and MCP offerings. Confirm General's exemption, Government exclusion, token/key settings,
  defaults/header selection, group overage, and independent model/MCP permissions.
- After removal, test existing versus refreshed JWTs, including individual token grants that
  must still require the center group. Record actual expiry/propagation/cache conditions rather
  than assuming immediate revocation or a universal 90-minute bound.
- Test individual-key eligibility checks and explicit revoke/apply. Change membership outside
  MOSAIC and run the explicit eligibility recheck; failed/incomplete verification must not become
  a successful result. A directory write alone does not establish that a copied key stopped working.
- Submit a portal center request without added directory privileges, review its optional group
  suggestion, and distinguish approved-but-incomplete setup from active resource access.

Keep consent, directory operations, token observations, gateway apply, and runtime outcomes as
separate evidence. Do not mark unavailable live checks passed or use the historical APIM-local
feasibility probe as evidence for this design. See [ADR 0030](adr/0030-entra-backed-cost-centers.md)
and the [E2E runbook](e2e/runbook.md).

## End-to-end UI testing

[`e2e/`](../e2e) holds a live, human-in-the-loop Playwright harness. People sign in their own test
accounts, and the harness drives the web console and portal to:

- Import Azure OpenAI and Foundry endpoints, publish their models, and grant them.
- Check that each end user or workload can call its model, and that others are denied.

The [roadmap](e2e/roadmap.md) tracks the phases and the journey matrix. The
[runbook](e2e/runbook.md) covers setup, personas, flags and secret hygiene. Its `verify`
command runs `scripts\verify_model_access.py` with the personas' own MOSAIC API tokens, and
enters its device codes in their browsers. Its `verify-mcp` command runs
`scripts\verify_mcp_access.py` the same way.
