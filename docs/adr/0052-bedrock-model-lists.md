# ADR 0052: Reading AWS's model list with the role that renews a Bedrock key

**Status:** Accepted. Built from AWS's documentation and tested offline against test doubles. It hasn't run
against a live AWS account, and neither has the sign-in it uses.

**Amends:** [ADR 0050](0050-bedrock-key-renewal.md), on what an endpoint's AWS role may do. **Builds on:**
[ADR 0051](0051-provider-model-lists.md) for the switch, the rechecks, the lease and the deletion, and
[ADR 0049](0049-discovery-sources.md), which separates reading a catalog from acting on it.

## Context

An administrator declares the Bedrock model IDs or inference profile IDs an endpoint serves. Nothing told them
that a model was new, that one they serve would stop working on a set day, or which model a profile reached. AWS
says requests to a model fail after its end date.

AWS's documentation, read on 23 December 2026, shows three ways to read a list:

| | With what | What is documented |
| --- | --- | --- |
| `GET /v1/models` on a `bedrock-mantle` host | The API key, where it already goes | The route. Not the answer's fields, nor whether Claude is listed. `bedrock-runtime` doesn't have it |
| `ListFoundationModels` and `ListInferenceProfiles` | The API key, to a host it has never been sent to | A general sentence on what keys may do. No page names these calls |
| The same two calls | A session of an AWS role | All of it, field by field |

## Decision

**MOSAIC reads AWS's catalog with the AWS role that renews the endpoint's key.** No API key is sent, and no
model runs. With no AWS account to test against, the documented answer is also the only one a test can stand
for.

**One role still serves one endpoint, and may now do two things for it.** ADR 0050 let the role only make keys.
The maintainer agreed to let it read this list too, knowing that:

- the customer adds `bedrock:ListFoundationModels` and `bedrock:ListInferenceProfiles` to the role, both
  read-only. For a `bedrock-mantle` endpoint, they're the role's first permissions on AWS's main Bedrock service;
- every key made from the role could then read the list, because a short-term key gets its role's permissions.

A role is still refused for a second endpoint or for billing. The permissions policy MOSAIC writes has the two
actions only for the role reading is turned on for, while the renewal it was agreed to for is still on. A role that
would replace it doesn't get them.

**It's off until an administrator turns it on, for the role they were shown.** The page shows the role's whole
ARN, because roles in two accounts can share a name, and sends it. MOSAIC refuses if another role renews the key by
then. The endpoint records who, when, which role, and which turning-on of renewal used it. Any later change to
renewal stops reading until someone turns it on again, even if the same role comes back. Turning reading off and
on again is a new decision too, so a read that began before it is never saved.

**The last list stays until another replaces it.** If another role is agreed to, the earlier role's list is shown
until the new one's has been read in full. No draft can be saved from it, because it may be another AWS account's.
For the same reason, the new role's first list is a new baseline.

**Everything is checked again immediately before the sign-in and before each request:** the switch, the role that
renews the key now, who is asking, and that the endpoint is the same registration at the same address. The check
before the sign-in comes after Microsoft Entra has given MOSAIC its token, because that can take a while. The same
checks run while the list is saved, under the lease from ADR 0051. The switch itself is decided under that lease, so
turning it off can't be undone by someone who began turning it on earlier.

**The requests can only go to AWS.** MOSAIC builds the address from the region in the endpoint's own Bedrock
host, and refuses an endpoint whose stored address isn't one. Redirects aren't followed. The AWS session is held in
memory for one read. No message, log or audit entry has it, or anything AWS said with a refusal. The HTTP client's
own log lines are turned off, because an address can hold AWS's token for the next page, and at the debug level they
have every response header. A refusal names
the permission by the request MOSAIC made.

**Only these are kept,** and only for Anthropic's models, because MOSAIC serves only Claude from Bedrock: `modelId`,
`modelName`, the lifecycle `status` and `endOfLifeTime`, and the `inferenceProfileId` of each of AWS's own profiles
that routes to the model. A customer's application profiles aren't asked for. Their names can say what they're for,
and MOSAIC can't declare one.

**A declared ID is joined to its model by AWS's own profile list,** never by comparing names. If a profile names a
model that the region's list leaves out, the model is shown with no name or status.

**MOSAIC's own automation is locked out twice,** as in ADR 0051. The source isn't in `WATCHED_PATHS`, and it refuses
MOSAIC's own workers. That doesn't mean a person is signed in. MOSAIC authorizes by app role, so an application that
someone gave the **Admin** role can turn reading on and ask for a read, as it can for the lists in ADR 0051. The
maintainer decided to keep that for all three lists: such an application can already do everything else an
administrator can, and the audit record names it.

## Alternatives considered

- **Read it with the API key.** It would work without a role. It sends an inference key somewhere new, on a
  sentence that doesn't name the calls.
- **The Mantle host's own list.** The key already goes there, but nobody here can see what it answers, and it has
  no end dates.
- **A second, read-only role for each endpoint.** It would keep ADR 0050's rule as it was, and cover endpoints that
  can't renew. It's another role, trust policy and setting for each endpoint.
- **No switch: let the AWS permission decide.** Fewer controls, but MOSAIC would have no record of who agreed.

## Consequences

- Only an endpoint whose key MOSAIC renews has discovery. One with a key in the customer's own vault, or in Azure
  Government, says why it doesn't.
- The session comes from the same sign-in renewal uses, so it can last 12 hours and has all of the role's
  permissions, though MOSAIC drops it after one read.
- A role changed in the instant between the last check and the save isn't seen. The list saved is what the earlier
  role read. The next read is refused until reading is turned on for the new role.

## Not confirmed

- that AWS answers as its reference says, or that the two actions are enough;
- whether the model IDs a `bedrock-mantle` host takes are the ones in AWS's list. If not, a model declared there
  shows as **Not on the list as written**;
- whether requests already fail on a model's end date. AWS's API reference gives the moment it's no longer
  available, and its guide says requests fail after the date. The page says they can fail on or after that day;
- whether an account may call a listed model. AWS has a separate call for availability, and its page doesn't say
  that it answers this.

## Sources

Read on 23 December 2026:
[ListFoundationModels](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListFoundationModels.html),
[FoundationModelLifecycle](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_FoundationModelLifecycle.html),
[ListInferenceProfiles](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListInferenceProfiles.html),
[API key reference](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-reference.html),
[bedrock-mantle](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-mantle.html) and
[model lifecycle](https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle.html).
