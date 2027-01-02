# ADR 0011: Governed model access and explicit credential disclosure

**Status:** Accepted

**Custom-center amendment:** [ADR 0030](0030-entra-backed-cost-centers.md) adds a mandatory
center-group claim to every custom-center token path, including individual grants. General is
exempt. Earlier advice below to use a direct grant for group overage is not a custom-center
membership bypass.

**Update:** The portal's My access page now uses the current-user APIs. Each model grant's
**Connection details** panel loads the connection only when opened. For an applied direct grant,
it reveals one key on explicit request, holds it only in transient component state (never a
query cache, browser storage, the URL, or logs), and hides it after 60 seconds, on unmount, and
on navigation. Code samples use placeholders, never a revealed key. When the connection includes
the model client ID, the panel shows it with a device code token sample. Group grants still receive
no credentials.

**Update:** The current-user and portal routes (`/api/v1/me/...` and `/api/v1/portal/...`) return
a grant's `runtime.status` but always return `runtime.error` as null, whoever calls them. That
field is the publication's last apply error, verbatim from API Management. It names MOSAIC's
internal resources, and because it is stored once per publication it can describe other people's
grants. The administrator routes still return it. The portal explains a failed apply from its
status and no longer shows the error text.

## Context

ADR 0009 made an entitlement durable governance intent, but did not enforce it. ADR 0010
published models with a separate subscription and token policy. Those two domains were not
joined, so saving or revoking a grant did not change a caller's ability to invoke a model.

Users need one working path from an administrator's grant to a real model request. That path
must support both subscription-key clients and clients using Entra identities, without
duplicating credentials or putting MOSAIC in the inference path.

## Decision

**Governed access is an explicit opt-in on a MOSAIC-owned publication.** Existing publications
keep their behavior until a reviewed plan changes them. A published API has a canonical
`ModelApi` record linked to its publication, not a fabricated inventory snapshot. Import refreshes
preserve that link and administrator-authored catalog metadata.

**This slice originally orchestrated direct users and applications only.** A user's Entra object ID, or an
application/managed identity's service-principal object ID, identifies the runtime subject.
Application client IDs are not interchangeable with service-principal object IDs. Group
expansion and MCP enforcement are handled by later ADRs for MOSAIC-owned publications. Customer-owned
imported APIs and MCP servers, and application-owner delegation, remain desired-state-only or future
work.

**Either authentication method works independently.** A governed model can enable subscription
keys, Entra tokens, both, or neither. Neither means deny all, not anonymous access. A key is a
bearer credential: labeling it with a person's name does not prove that person is its caller.

A dedicated API-scoped subscription identifies each grant's key path. Native APIM acceptance
of a key alone is insufficient: the owned API policy must also recognize that subscription as
an enabled grant. Generic bootstrap, all-access, and unrelated subscription keys are not
grant authorization.

Entra model tokens use a dedicated single-tenant runtime audience, separate from the MOSAIC
control-plane API. APIM validates the token, its invocation scope/role, and the direct grant.
The delegated scope is `Models.Invoke`; the app-only role is `Models.Invoke.Application`.
Entra rejects duplicate permission values across the scope and app-role collections, so these
values must remain distinct even though both paths authorize model invocation.
MOSAIC login, portal access, and model invocation are separate authorizations. APIM's managed
identity still authenticates the backend model connection.

**People get runtime tokens through a MOSAIC model client.** `Models.Invoke` requires admin
consent, so a person holding a user grant had no client that could request it without a
consent prompt, and nothing named a client ID to use. Bootstrap therefore creates
`mosaic-<env>-model-client`. It is a single-tenant public client with public client flows
enabled and an `http://localhost` loopback redirect, so both interactive and device code
sign-in work. Its only required permission is `Models.Invoke`, and it has no secrets,
certificates or app roles. Bootstrap grants it tenant-wide delegated consent for that scope
with an `AllPrincipals` `oauth2PermissionGrant`. Connection details show its client ID as
`entraClientId`.

We chose that grant over pre-authorizing the client on the runtime registration, for three
reasons:

- An `AllPrincipals` grant is tenant-wide admin consent by definition. The console and portal
  are pre-authorized on the control-plane API (ADR 0008), but that scope is user-consentable.
  Microsoft Entra documentation doesn't establish that pre-authorization satisfies an
  admin-restricted scope such as `Models.Invoke`.
- The grant appears in the client's enterprise application permissions, where administrators
  review and revoke consent, and the audit log records it. Pre-authorization creates no grant to
  review there; it is a setting on the runtime registration.
- A dedicated client gives administrators one target for Conditional Access and sign-in logs,
  instead of pre-authorizing first-party tools (ADR 0004).

Consent lets Entra issue a token; it doesn't authorize a model call. APIM still requires an
applied direct grant for the token's object ID. Bootstrap doesn't fail deployment when it can't
grant consent. It warns and prints the exact command for an administrator, and re-runs neither
duplicate nor narrow an existing grant. Because a re-run grants consent again,
`MOSAIC_ENTRA_MODEL_CLIENT=false` is how an operator opts out or withdraws it. That setting
leaves existing registrations, grants and a bring-your-own `MOSAIC_MODEL_CLIENT_ID` untouched.
`entraClientId` is set only for user grants whose applied audience is the current runtime
registration, because that is the only one the model client is consented for. Application
grants sign in as themselves and request `/.default`.

If a caller supplies both credentials, both must be valid, enabled, and name the same grant.
Invalid credentials must not silently fall back to the other method. Authentication and
authorization precede routing and limit enforcement; caller credentials are not forwarded
to the model provider.

**Limits identify the entitlement, not its authentication method.** Primary/secondary keys and
Entra tokens share a stable counter identity. Publication safeguards use separate counters.
No additional grant limits does not remove publication limits. Native policies retain their
documented distributed-counter behavior; they are not an exact global billing ledger.
Unsupported operation/policy combinations are refused or explicitly denied rather than
silently left unmetered. In particular, opting into token-governed access is not a promise
that image, audio, or embedding calls are covered by the chat/response token policy.
[ADR 0012](0012-format-aware-model-publishing.md) applies this to Anthropic publications.
Governed access permits only the Messages operation. On classic-tier gateways, which can't
token-meter the Anthropic Messages API, token-limited grants are excluded, and grants use
call limits instead.

**Desired state and applied access are different facts.** A publication-scoped plan includes
all changes it will deploy, the relevant identity/permission inputs, and an applied-state
version. Saving intent never writes APIM. Apply is serialized with persisted conditional
ownership, and stale plans are rejected. A process restart must not steal another instance's
in-flight write.

Subscriptions are prepared without granting access, the authorization policy is installed
before relaxing native subscription requirements, and successful activation is recorded.
Revocation removes both paths and suspends the subscription. Temporary disablement does not
unnecessarily rotate its keys.

Typed applied snapshots support safe failure recovery without persisting policy XML. Cleanup
must not restore a revoked grant or leave a failed new grant secretly usable through Entra.
Ambiguous results remain failed/unknown until reconciled. Intent or ownership cannot be
deleted while that would forget live managed access.

**APIM owns the keys; MOSAIC is an authorized retrieval service.** MOSAIC stores identifiers
and ownership evidence, never a Key Vault or Cosmos copy of APIM subscription keys. An explicit
reveal uses ARM's `2024-05-01` subscription `listSecrets` operation and returns only the requested
primary or secondary key.

The caller must have a MOSAIC portal role and own the applied direct grant, or use an explicitly
administrator-only handoff route. Tenant membership, a known application ID, a client-supplied
binding, and membership in a MOSAIC group do not authorize disclosure. The service checks the
subscription's current active API scope and rechecks the grant after the ARM round trip.

**Direct ownership must be unambiguous even in legacy directory data.** Current-user listing
and direct connection/key operations resolve every matching principal in the caller's tenant,
comparing GUIDs canonically rather than accepting the first exact object-ID match. Multiple
registrations fail closed. A direct grant must name that unique principal and match its
`subject_kind_for` identity mapping. This check is repeated after credential retrieval, so
ambiguity introduced during the ARM round trip prevents disclosure. Security-group membership
and explicit administrator handoff retain their separate authorization paths.

Every new principal registration requires a GUID object ID, normalized to lowercase hyphenated
form, and the tenant-plus-object-ID deterministic record ID is independent of principal kind.
Create-only writes prevent concurrent enrollment from creating another canonical registration.
Persisted legacy records remain readable for repair; they are not automatically merged or
assigned new IDs. Manual enrollment still does not establish directory existence or type.
Registry-based ownership is not independent proof of a token's user/application class.
See [registration repair guidance](../access.md#governed-model-access); suspected prior
disclosure requires key rotation, not just metadata correction.

Reveals require durable, secret-free audit records and non-cacheable responses. Normal listing,
planning, publishing, and synchronization never call `listSecrets`. Administrator UI reveals
use transient state, not query caches or browser storage. Upstream errors never substitute a
cached credential.

This supersedes ADR 0010's product policy that MOSAIC never calls `listSecrets`; it does not
expand the existing Contributor role or pretend that application-level authorization is an
Azure RBAC inability to read secrets.

## Consequences

- Administrators can deploy and revoke actual model access without writing policy XML.
- People can sign in with the bootstrap-consented model client. Other delegated clients and
  applications still need ordinary resource-API consent or application permission setup in
  addition to their MOSAIC grant. Bootstrap's only consent is the model client's
  `Models.Invoke` grant, and MOSAIC does not acquire Graph permissions to do this silently.
- MSAL always requests the OpenID Connect sign-in scopes as well. Microsoft Entra treats
  `offline_access` as implied by any delegated grant. A tenant that blocks user consent might
  still need an administrator to consent `openid` and `profile` for the model client. Live
  verification must establish whether it does. The fix is documented rather than automated, so
  bootstrap still grants no Microsoft Graph permissions.
- Switching authentication methods cannot create another grant budget.
- Changing an existing publication to governed access can intentionally stop clients using
  its former generic key; that impact belongs in the reviewed plan.
- APIM remains authoritative for rotation: the next reveal sees the current key without a
  synchronization job. Already-revealed bearer keys cannot be recalled from a user's memory.
- Turning off a method or revoking a grant takes effect as APIM propagates the configuration,
  not when desired state is saved.
- The current-user APIs back the portal's My access connection details and key reveal, alongside
  its catalog and access-request screens. Group/application-owner delegation, live analytics, and
  automatic background drift repair remain deferred.
- Approving an access request creates the requester's direct grant intent (ADR 0009) but never
  applies it. The grant joins the model's next reviewed plan like any other saved change.
- Mocked policy and API checks cannot establish live Entra/APIM interoperability. The opt-in
  live verifier and actual gateway checks must report unavailable prerequisites honestly.

## Amendment 2026-09-29: Security-group branch and agent token handling

[ADR 0016](0016-agent-identities-and-security-group-grants.md) extends governed model access to
Entra security groups. The APIM policy first honors an enabled direct grant, then checks enabled
security-group grants against the validated token's `groups` claim and chooses the most generous
matching group grant. Group grants have no subscription and no key path; subscription keys never
match them. Their rate and quota counters are keyed by the member's `oid`, while direct-grant
counter keys remain unchanged.

The policy treats missing, empty and `/` `scp` values on agent app-only tokens as not delegated,
and authorizes application/agent callers through `roles`. If Entra signals group overage instead of
emitting `groups`, the policy denies group-grant access. A direct token grant can avoid an optional
resource-group check under General, but cannot prove a custom center's required group membership.

## Amendment 2026-09-30: The governed policy tags each call with its grant

After the operation guard and before any limit, the governed fragment emits a `trace` with source
`mosaic`. Its message, `mosaic-attribution v=1 g=<grant> m=<member>`, names the matched grant's
stable counter identity, and for a security-group grant, the caller's validated object ID. Keys and
Entra tokens produce the same grant identity. A usage source can therefore attribute calls to
grants that have no subscription. The tag doesn't change authorization, routing, or limits.
[ADR 0015](0015-end-user-usage-report.md) records the contract and the diagnostic settings it
needs.

## Amendment 2026-09-30: Unpublishing shows whose access ends

Unpublishing a governed model cuts off every grantee at once, so its review names them. The review
lists every enabled grant in the publication's applied snapshot, because those are exactly the
grants the gateway honours. For each it says what stops working: the grant's subscription key, when
keys are on and the grant has one, and its Entra tokens, when Entra is on. For a security-group
grant, every member's Entra tokens stop working. See the ADR 0010 amendment for the plan itself.

Grants stay in MOSAIC after an unpublish. Their runtime state is revoked and their orchestrated
bindings are cleared, as before, and publishing the model again and applying its plan restores
them. While the model is unpublished, the connection routes, current-user and administrator alike,
refuse with `409` and reason `notPublished` rather than describe an endpoint that no longer exists,
so key reveal is refused too. [ADR 0009](0009-entitlement-subjects-resources-and-apim-binding.md)
records how the catalog and access requests treat an unpublished model.

## Amendment 2026-10-01: Keys are created on request, and grants carry a cost center

[ADR 0022](0022-cost-centers.md) changes two things here:
- An apply no longer creates a grant's API-scoped subscription. A person creates, rotates, or
  deletes the key for their own applied direct grant in the portal, and an administrator does so
  for any direct grant. The subscription keeps its deterministic name, so the applied policy
  recognizes it as soon as it exists, without another apply. An apply still suspends and
  reactivates the keys that exist, and deletes the key of a grant revoked because its subject left
  its cost center. Keys work only when the publication accepts keys and the grant's cost center
  allows them.
- Every grant is charged to a cost center, which is part of its identity, so one subject can hold
  the same model under several. A call names the grant it uses with the `x-mosaic-cost-center`
  header. A key always charges its own grant's cost center, and a header naming another is refused
  with 403.

## Amendment 2026-11-03: Exact-resource modes and mandatory center membership

[ADR 0030](0030-entra-backed-cost-centers.md) replaces the local cost-center roster with a
verified exclusive Entra group for each custom center. Automatic creates a stable group grant on
an exact resource; Request-only approvals create individual grants; Not available blocks new
grants/requests. Adding members changes Entra, not the Automatic policy hash or a per-user grant
collection.

Individual token grants and quota exceptions also require the center group claim. Direct-grant
precedence, a personal default, the tenant default, and the center header never bypass membership.
Invocation scope/app-role requirements remain separate. General's built-in identity is exempt
from the new group requirement.

Automatic requires caller-side Entra support. Resource key enablement and the center's key switch
still allow explicit eligible individual keys where supported; no shared or inherited group key
is introduced. New key creation/reveal checks eligibility. Removing a member does not invalidate
issued tokens or copied keys: token expiry/propagation and explicit individual-key recheck and
revoke/apply are separate. No directory watcher, immediate JWT revocation, or CAE is promised.
Government is outside this new workflow.

## Amendment 2026-12-23: A failed apply puts back what was live

A governed apply refuses every call while it runs. When it failed, MOSAIC rendered the last safe access again,
with the same code whose policy the gateway might just have refused. The gateway then refused that too, and the
model refused every call until some apply succeeded. A new version of MOSAIC that writes a policy one gateway
doesn't accept would have cut off every caller of every governed model it was applied to.

**One person's removal never takes a model from everyone else.** The maintainer decided this on 23 December
2026, because one person's removal shouldn't disrupt everyone. It replaces "Cleanup must not restore a revoked grant"
above, for the one case where the gateway accepts no policy that leaves the person out.

- **MOSAIC reads what is live before its first write:** the policy and fragment, the API's settings and operations,
  the backend's address, the key reference, and each key's state. An apply that fails before it changes the model
  leaves it alone, and says what callers had: access, a refusal, or no published model.
- **Every call is refused by the API's own policy until everything else is back.** The policy that lets calls in goes
  last. If that refusal can't be put in place, the old policy doesn't go back.
- **A plan that removes nobody** puts that back. A grant the plan only changes, such as its limits, counts as kept.
- **A plan that removes someone** first serves everyone else with a policy rendered without them. Only if that fails
  does the old policy go back. A kept person's key that won't come back never undoes a removal the gateway accepted.
  The removed person's key is suspended before the old policy lets calls in, because keys don't depend on the policy.
  If it can't be suspended, nobody else is kept out over it, and the run, the model and the notification say that it
  may still work. Their Entra token works until an apply succeeds.
- **Ways to sign in.** The policy without the removed people allows only the ways that both plans allow. A plan that
  adds one still tries that policy first, with only the old ways. If the plan turns one off for everyone, the old
  policy goes back first. If nobody the plan keeps could sign in with what both allow, the policy without the removed
  people isn't tried at all.
- **Nobody can take that removal as done.** The run names the people, and the model says how many there are until
  an apply succeeds. The failed-apply notification says the same, and the audit log keeps who they were.
- **If the plan leaves nobody able to call,** the old policy never goes back, whether the plan ends every grant or
  turns off every way to sign in. Nor does it if the plan keeps none of the grants that were applied. Refusing every
  call then costs nobody access they were meant to keep. A person who can still create a key counts as able to call,
  because that needs no other apply.
- **If nothing was serving callers before the apply,** recovery writes no policy. MOSAIC's record alone never reopens
  a model whose gateway refused every call, in whatever words and wherever in the policy they are, or whose policy
  MOSAIC couldn't read. A refusal that depends on a condition doesn't count: MOSAIC can't tell whom it stops.
- **What the apply added goes away before the old policy returns:** operations, and a link between a product and the
  API. An open policy doesn't guard them, so someone who was cut off by removing that link by hand stays cut off.
- **Every key goes back to the state it had,** except those of removed people. One that won't is counted wherever the
  outcome is shown, and named in the run.
- **A key issued just before the failure is turned off.** In Azure Government, MOSAIC issues keys after it records an
  apply's success. If saving the run then fails, those keys are suspended and stay MOSAIC's, so the next apply can
  use them. Until then they don't show as ready. A key that someone deleted in API Management before the run isn't
  one of these: the next successful apply records it as deleted and doesn't make it again. A key counts as new if it
  wasn't on the gateway when the run started, even if MOSAIC had already recorded its name. One that MOSAIC can't confirm as suspended is counted and named as not
  there before the apply. If storage also fails while MOSAIC looks for them, the old policy still goes back, and the
  run, the model and the notification say that one may still be active. The run says so even if recovery is then cut
  off. MOSAIC then has no record of that key, even if storage is back before recovery ends, so a later plan can refuse
  its name until someone deletes the key in API Management.
- **If MOSAIC's Azure Government check fails,** the old policy doesn't go back. That check looks for an operation
  policy that lets calls past the access policy, and it would let them past the old one too.
- **If the old policy can't go back,** MOSAIC writes the applied access again as a new policy, less any grant the plan
  ends, and with only the ways to sign in that both plans allow. That is never wider than what callers had, and keeps
  most people working. Only if it's refused too does the model refuse every call, and the run says that plainly.
- **The old text is held in memory for one run** and never stored, logged or returned, so ADR 0004's rule stands.
  Typed snapshots are still the only record of applied access.
- **Text that was read can be written back.** API Management accepts it and returns it unchanged
  ([the check](../verification.md#putting-a-policy-back)).

**What is not put back:**

- **When the policy without the removed people is used,** it routes to the backend address and key reference the plan
  wrote. If those were part of the problem, the people who were kept can lose service until an apply succeeds. If the
  old policy was tried first and failed part-way, some of the earlier backend, key reference and operations may be
  back already, under a policy written for the new ones.
- **A backend or key reference that was missing before the apply,** and that the failed apply created, stays. A model
  whose backend had been deleted can start working again.
- **What MOSAIC's record says about a model or pool shut by hand.** If an apply fails before its first write, the
  record goes back to what it was, so access can still read as applied while the gateway refuses every call. The run
  says that every call is still refused.
- **Usage links after a late storage failure.** An apply that has already recorded its success, and then can't save
  something else, puts the old policy back. The links from grants to keys and counters can stay as the new plan had
  them, so usage can be charged to the wrong grant, or to none, until an apply succeeds. For a pool they go back.

**What we didn't choose.** Staying refused whenever a plan removes someone is stricter, but one removal could stop
everyone. Putting the old policy back first, even for a removal, is simpler, but gives the person access back when
the gateway would have accepted leaving them out. Versioned fragments would survive MOSAIC stopping part-way, but
change what every publication owns.

**Pools follow the same rules,** with two differences. The old policy relies on every member's address, circuit
breaker, key reference and share of the calls, so those go back before it does. And one key can serve several
models. When the plan ends a grant that a key served, the key comes back only if its holder keeps another model it
served, and that model still takes keys. Otherwise they would lose a model they were meant to keep. Until an apply
succeeds, that key also works for the model they're losing, and the run says so. If the plan also turns keys off for
what they keep, their key stays suspended, and they can lose those models too until an apply succeeds. The run counts
and names those as well.

This covers models and pools on a gateway that Azure runs. A model on a self-hosted gateway stays refused, because
its old policy would need its proof again. MCP servers keep their own recovery for now. If MOSAIC stops part-way,
the copy in memory is lost. The gateway keeps whatever it had at that moment, which can be the refusal, the new
policy or the old one. Access to the model or pool reads as unknown, and stays locked until an administrator runs
recovery, which refuses every call.

## Amendment 2027-01-01: A stop no longer leaves a lock behind

A publication's lock never expires, because a write to API Management can outlive the process that sent it. Taking the
lock and letting go of it are one call to the database each. A job that was stopped inside one of those calls could
leave the lock behind, and every later change was refused, even one that turns access off. A restart of the API stops
jobs, and so does a scheduled job's time limit.

- **Those two calls now run to their end, and the job stops right after.** A lock that was taken just before the stop
  is let go of again. The same holds if the database saved the lock and its answer was lost.
- **A process that's killed can still leave a lock,** and so can a database that can't be reached at that moment. The
  recovery stays as it is, and so does the rule that an administrator confirms it. See
  [Recovering an interrupted operation](../access.md#recovering-an-interrupted-operation).
- **A run that has started keeps its lock when it's stopped,** as before, because its writes may still be going on.

**What we didn't choose.** A lock that expires would let a second change start while the first one's writes are still
going on. A time limit on the two calls would bring back the lock that nobody lets go of.
