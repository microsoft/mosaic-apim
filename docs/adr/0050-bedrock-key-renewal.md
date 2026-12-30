# ADR 0050: Renewing Bedrock API keys, and saying where a new key has got to

**Status:** Accepted. Built and tested offline. It hasn't been run against a live AWS account or API
Management gateway.

**Builds on:** [ADR 0021](0021-keys-mosaic-keeps.md) (keys MOSAIC keeps),
[ADR 0024](0024-model-pools.md) (Bedrock) and
[ADR 0041](0041-bedrock-from-azure-government.md) (keys in Azure Government).

## Context

AWS recommends short-term API keys for Bedrock in production. One lasts 12 hours at most. MOSAIC
could only take a key someone pasted, didn't know when it ended, and couldn't say whether a
replacement had reached the gateway ([#191](https://github.com/microsoft/mosaic-apim/issues/191)).

Facts that shaped the design, from public documentation read on 22 December 2026:

- **AWS has no call that issues a short-term key.** A key is a request to one fixed action, signed in
  advance with AWS credentials. It works in one region, ends with the AWS session that made it, and
  can't be revoked on its own. AWS doesn't say that a new key cancels an older one.
- **API Management reads a changed Key Vault secret within four hours.** There's no setting for that.
  It can be asked to read the secret now, and Microsoft gives no figure for how soon that lands.
- **API Management doesn't say which version of a secret it holds.** It says when it last read the
  secret, and whether that worked.

## Decision

### MOSAIC renews the key, when an administrator turns that on

It's off for every endpoint until someone names an AWS role for it. Then MOSAIC, about four times a
day:

1. swaps its own Azure identity for a 12-hour session of that role. No AWS secret is stored;
2. makes the key from the session, and drops the session;
3. asks AWS whether it accepts the key, where it can. **A key AWS refuses is never stored**, so a
   broken role can't replace a key that works;
4. writes the key as the next version of the endpoint's existing Key Vault secret, with its end date;
5. asks each gateway that uses the key to read Key Vault again.

Nothing published changes, so no plan needs a new review. The work runs in the API, on the same kind
of leased worker as model onboarding. **Replace API key** works as before, whether renewal is on or
off.

Which gateways use a key comes from what MOSAIC last applied. A model taken out of a pool is still
followed until the pool is applied or unpublished, because the gateway goes on serving it.

### MOSAIC reads only the keys it renews in the background

It reads each of those about every 15 minutes, asks any gateway that hasn't read the newest version to do
so, and warns. A key whose renewal is still being turned on is followed until that settles.

Any other key is read when someone opens its page, chooses to look again, or replaces it. So MOSAIC doesn't
read a customer's Key Vault on a schedule nobody asked for. That has three effects:

- After an upgrade, a key has no status until someone opens its page once.
- MOSAIC doesn't notice by itself that a key was replaced outside it, and asks no gateway to read it until
  someone chooses to. The gateway's own refresh still does, within four hours.
- What MOSAIC last saw can be out of date. So it shows **Needs a look** in place of a warning when the cause
  could have gone since. That's a gateway that was late or needed **Apply again**, and a key in a secret that
  others write to. A warning about a gateway lasts only while that gateway itself has answered recently.

Opening a page only reads. It asks nothing of a gateway.

### When it starts, and how it retries

| | Time left | Why |
| --- | --- | --- |
| Renewal starts | 6 h 05 min | The three below, added up |
| Gateway's own refresh | 4 h | Microsoft's documented figure |
| Clock allowance | 5 min | How far AWS usually lets a signed request's time be from its own |
| Retry window | 2 h | The one chosen number: how long an outage can last with no risk |

A failed attempt is retried after 1, 2, 4 and 8 minutes, then every 15. With 4 h 05 min left, the
gateway's own refresh could miss a new key, so the page says the key is at risk. MOSAIC keeps trying.
Nothing is unpublished and no access is removed, even after a key ends.

A key's length is read from AWS's answer, never assumed. MOSAIC won't turn renewal on for a role
whose session is 6 h 05 min or shorter.

### Five proofs, and none stands for the next

| Step | What proves it |
| --- | --- |
| Key made | AWS gave MOSAIC a session, with its end |
| Stored in Key Vault | Key Vault accepted the write, or shows a newer version |
| Gateway asked to read it | API Management accepted the request |
| Gateway read Key Vault | API Management's last successful read is later than the write |
| AWS accepted the key | AWS counted tokens for a request made with it |

The fourth is never worded as "the gateway is using the new key", because API Management doesn't say
so. A read counts only while the gateway's named value names this endpoint's secret, without a version or
with the current one. Any other answer clears what was proven before. No answer at all changes nothing.

Some gateways can't get a key by reading again, so the page asks for what's published to be applied again:

- the named value names another secret, which happens after an endpoint moves to a new one;
- it was deleted, or holds a plain value now;
- it still names an older version after a later read that worked. Someone fixed it by hand. Until such a
  read, the gateway is only waited for, because the version may just be the one it read last.

"Later" always means the next second or after, because these times are whole seconds. A gateway that never read an earlier key is late from that key on: making
another doesn't start its four hours over. The fifth shows that AWS takes the key, not that the gateway is sending it.

### Asking AWS about a key

AWS documents counting tokens with an API key on `bedrock-mantle` hosts. It runs no model. AWS says
counting isn't charged on `bedrock-runtime` and doesn't say for `bedrock-mantle`, so MOSAIC never
calls it free. MOSAIC sends a key only when an administrator chooses **Check key**, or when it made
the key itself with renewal on. It never sends one to a `bedrock-runtime` host for this.

### One role for one endpoint

**Amended by [ADR 0052](0052-bedrock-model-lists.md) on 23 December 2026.** The role was to do one thing, make
one endpoint's keys. It may now also read AWS's model list for that same endpoint, once an administrator turns
that on. The refusals below haven't changed.

AWS sees the same MOSAIC identity for every endpoint, so it can't keep them apart. MOSAIC refuses a
role that another endpoint or a billing connection already uses, and refuses a billing connection a role
that makes keys. Both sides ask under one lease, so neither can slip past the other.

The save that gives a billing connection a role has to end before the lease does. MOSAIC renews the
lease right before it, which fails if anyone else could have taken it, and gives up on the save after
30 seconds. It then says that it can't tell whether the connection was saved. A credential stored for the
connection is deleted only when the save never began or was refused, because after any other failure a
saved connection may need it. What's left is a save that the database carries out after MOSAIC gave up on it. If
renewal takes the role in between, both have it until someone changes one of them.

The console writes both policies to paste in AWS. The trust policy names this tenant's sign-in address,
the audience and MOSAIC's identity by ID. The permissions policy allows short-term keys, for the declared
models, in one region. While reading AWS's model list is on, it also has the two read-only actions for that.

### When two things happen at once

Making a key takes a few seconds at AWS, and someone can act meanwhile. Their choice wins.

- **One lease covers every write.** Storing a key, **Replace API key**, removing the endpoint and turning
  renewal off all take it. Nothing is held while MOSAIC waits on AWS.
- **The lease lasts a minute, and a write gets half of it.** Key Vault can't be told to write only while a
  lease holds. So MOSAIC renews the lease right before writing, which fails if anyone else could have
  taken it. Renewing gets 20 seconds in all, because an answer that comes late may be about a lease that's
  nearly over. Nothing slow lies between that and the write. It gives up on Key Vault after 30 seconds, and
  checks the lease again before it records anything. Reading a key is given up after 20 seconds. If the
  lease was lost, MOSAIC records what Key Vault holds then, and turns nothing on.
  What's left is a request that Key Vault carries out more than 30 seconds after MOSAIC gave up on it.
- **An attempt counts only while what it began from still holds.** Under the lease, MOSAIC checks that
  the renewal setting is the same one and that Key Vault still holds the version it saw. If not, it
  drops the new key and records no failure. It doesn't begin if it can't see which version is there.
- **What someone chose is checked once more as the result is saved.** So a slow answer can't turn renewal
  back on, even after a lease ran out.
- **A slow look can't bring an old key back.** MOSAIC reads its record before Key Vault, and saves what
  it saw only if the record hasn't changed. Otherwise it reads both again.
- **Each save of the record has a higher revision.** An answer can be put together long after its record
  was read, so its time doesn't say how new it is. The page keeps the answer with the higher revision.
  Removing an endpoint removes its record, so one registered again starts over. The answer also says when
  the endpoint was registered and when its record was made, and the page compares revisions only within
  one record. If removing an endpoint fails halfway, its record is gone and the endpoint isn't. An open
  page then shows the old status until it next looks at the key.
- **A key is one Key Vault version.** What MOSAIC gathered about a key, such as AWS's answer or a
  gateway's read, is saved only if that key is still the one on record, and is dropped when another takes
  its place. The time it was stored doesn't decide that, because two keys can share a second. MOSAIC's
  own name for a key, which is a tag, stands in only until its version is known. A rotation outside MOSAIC
  can copy tags, so they count only if they name the time the key itself says it was made.
- **"Nothing was changed" is said only when that's certain.** It is when the request never left, or Key
  Vault refused it. After a lost answer or a fault inside Key Vault the write may still arrive, so MOSAIC
  says it can't tell.
- **A read in the same second isn't proof.** Key Vault gives whole seconds, so a gateway's read counts
  only from the next one. MOSAIC asks that gateway again for a key it renews. After someone replaces a
  key, it asks only once that second is over, because nobody would ask again.
- **A message says only what's known.** Once a key is stored and renewal is on, a look at a gateway that
  fails doesn't turn that into an error. If an answer is lost, the page says it couldn't confirm the
  change, and loads the key's status again. When an attempt fails, MOSAIC says whether anything changed,
  and never that the key in use works. The key's status says how the key is.

### What survives a restart

The key's end date and MOSAIC's own name for it are on the Key Vault version. After a restart, or a
crash between storing a key and recording it, MOSAIC reads what's there instead of making another.

Turning renewal on is saved as a plan before the first key is written. If MOSAIC stops in between, it
looks for that key by name two minutes later. It finishes turning renewal on if the key is there, and
drops the plan if it isn't. The same settles a write whose answer was lost. A key that arrives after the
plan was dropped is treated like any other, and renewal stays off.

Every key MOSAIC stores leaves an audit event, including one it found only later and one that someone
else's key replaced at once.

### How the rules are tested

Single cases kept turning up one at a time in review, so `tests/test_bedrock_key_rules.py` checks the
rules themselves. It runs 150 seeded mixes of renewing, turning on and off, replacing, checking and
refreshing, with random delays, lost and late Key Vault answers, and leases that run out. It checks the
rules after every action. A failure prints its seed and the order of events.

## If something goes wrong

- **MOSAIC's identity is misused.** Someone can call the models the role allows, on the customer's
  AWS bill, until MOSAIC is removed from the role's trust policy. Keys already made work until they
  end, unless the role also gets
  [AWS's deny rule](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-revoke.html).
- **Key Vault is read.** Keys MOSAIC made stop working within 12 hours. A long-term key can last far
  longer.
- **MOSAIC's memory is read during a renewal.** It holds a session that can make keys for up to 12
  hours.

## Consequences

- The route now depends on MOSAIC. If MOSAIC is down for more than about two hours at the wrong
  moment, the gateway may miss a renewal. If it's down until the key ends, calls fail.
- The key format comes from AWS's open-source generators, because the user guide doesn't describe it.
  If AWS changes it, the check in step 3 stops a bad key from being stored on `bedrock-mantle` hosts.
  On `bedrock-runtime` hosts there's no such check.
- A key MOSAIC can't date, such as a long-term one, is never replaced on its own, even after someone
  asked for a new key and that failed.
- Keys in a secret the administrator manages, and every key in Azure Government, are shown but not
  renewed.
- The previous release ignores the new records. After a rollback nothing renews the key, so paste one.

## Amendment, 29 December 2026: the audience has to be named

MOSAIC asks Microsoft Entra for a token, and AWS checks which application it's for. That used to default to
Entra's own token-exchange audience. [ADR 0043](0043-token-exchange-for-other-clouds.md) refuses that one for
every other sign-in to another provider, and now this one follows the same rule.

- **`MOSAIC_AWS_FEDERATION_AUDIENCE` has no default.** It has to be the application ID URI of an app
  registration, such as `api://<application ID>`. Entra's token-exchange audience is refused, also when
  someone set it by hand.
- **It's checked when it's used, before Entra or AWS is asked.** That covers a renewal, turning renewal on, the
  policies to paste, and reading AWS's model list ([ADR 0052](0052-bedrock-model-lists.md)). A wrong value stops
  only those. It's a failed sign-in like any other: the key in use stays, the page says what to set, and MOSAIC
  tries again.
- **AWS gets only version 1 tokens.** For a token that has `azp`, which Entra's version 2 tokens do, AWS
  [compares `azp`](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html) for the
  `aud` condition of a trust policy, and matches only `azp` against the
  [identity provider's audiences](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_create_oidc.html)
  (both read on 29 December 2026). `azp` names MOSAIC's identity, so the audience wouldn't be compared. MOSAIC refuses
  such a token before AWS is asked, writes no policy from one, and says to set the app registration to version 1
  tokens. The [AWS billing reader](0031-billing-derived-pricing.md) does the same. AWS also has a key for the real
  audience, `oaud`. It isn't used, because one version is enough, and a policy someone pasted earlier wouldn't have it.
- **No policy is shown without a usable audience**, so nobody pastes one with an audience that MOSAIC won't use. While renewal is
  on, the page doesn't show the policies at all, so the upgrade guide gives the call that returns them.
- **It's a setting of its own, beside the one for [reading bills](0031-billing-derived-pricing.md).** Neither
  stands in for the other. Both can hold the same value, because what keeps two roles apart in AWS is the
  role, not the audience.
- `integrations/entra_audiences.py` holds the rules for both.

Renewal hasn't been in a release yet, so this concerns only installations built from `development`. The
[upgrade guide](../upgrades.md#name-the-audience-for-renewing-bedrock-keys) says what to do first.

## Not confirmed

These need an approved test with a non-production AWS account and gateway:

- that AWS accepts MOSAIC's Azure identity for the role, and a key MOSAIC makes;
- that the permissions policy for `bedrock-mantle` is right, because AWS publishes no example;
- that API Management takes a key of about 2,000 characters from Key Vault;
- how soon a requested refresh lands;
- what API Management reports as a named value's secret identifier. MOSAIC expects the one it wrote. It
  accepts other upper and lower case, and the version it knows. Any other name would make every gateway
  show **Apply again**;
- whether counting tokens on `bedrock-mantle` is charged.

## Alternatives considered

- **The gateway signs in to AWS itself.** It would swap its identity for an AWS session and make the
  key in policy, as [ADR 0043](0043-token-exchange-for-other-clouds.md) does for Google. No key would
  be stored and nothing would need renewing. This is the better end state. It isn't done now because
  the signing would be policy code that can't be tested offline, and every published Bedrock route
  would need a new review.
- **The operator renews with a script.** MOSAIC would hold no AWS permission. Every customer would
  have to build and watch a job.
- **A separate job renews.** It would keep the role out of the API, and add a second thing to deploy
  and monitor.
- **Ask API Management more often instead of starting early.** The four hours is the only documented
  figure, so it's the only one safe to plan around.
