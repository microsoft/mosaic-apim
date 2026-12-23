# ADR 0051: Reading a provider's model list with the endpoint's API key

**Status:** Accepted. Tested offline against test doubles written from the providers' documentation. No
list has been read from Anthropic or OpenAI.

**Changes:** [ADR 0039](0039-anthropic-api.md) and [ADR 0045](0045-openai-api.md), which said MOSAIC
never keeps the list. **Builds on:** [ADR 0049](0049-discovery-sources.md), which separates reading a
catalog from acting on it.

## Context

An administrator declares the models an Anthropic API or OpenAI API endpoint serves, by their exact ID.
Nothing told them that a new model was out, that one they serve is being retired, or that an ID was
mistyped. Both providers list their models to an API key, at `GET /v1/models`. **Check key** already sends
that request, and reads only whether the key was accepted.

Keeping part of the answer is a different thing to agree to. The key leaves Azure for a second reason,
and MOSAIC stores something a provider said about a customer's account.

## Decision

**It's off for each endpoint until an administrator turns it on.** Turning it on says what is sent and
kept, and is confirmed. Turning it off isn't. Both are audited with who and when. An endpoint from before
this change reads as off.

**The key is sent only when a person asks.** **Discover changes** sends it. Nothing else does. Two locks
keep automation out:

- The source isn't in `WATCHED_PATHS`, so no schedule, new-model event, notification or policy uses it.
- The source refuses MOSAIC's own workers, so adding it to that list wouldn't be enough.

**Everything is checked again immediately before each request.** That's the switch, who is asking, and that
the endpoint still has the same address, secret and key. The key is read from Key Vault again each time,
because replacing it leaves no other mark on the endpoint. A long list takes several requests, and a change
between two of them stops the read.

**The same checks run while the list is saved.** They hold a lease that turning the switch on or off, choosing
another secret and replacing a key MOSAIC stores also take. So none of those can land between the check and
the save, and each waits a moment, or says to try again, while a list is being saved. If anything changed, the
read is recorded as failed and the last complete list stays in place. MOSAIC can't hold back a key replaced
directly in a customer's own Key Vault. If that happens in the instant after the check, the list the old key
returned is saved, and the next read replaces it.

**A read that has started waits for the lease longer than one can last.** A change to the switch, secret or key,
or a draft, gives up after about a second and says to try again. Holders can renew, so no wait is always enough.
If a read still can't get the lease, its run is ended as interrupted, with the reason. That only replaces the
record the read saved when it started, and is refused if the record changed or is gone, so it needs no lease.
Whether a read is complete or too late is decided once it can be saved.

**A stalled step gives up before its lease can end.** The lease lasts 60 seconds. Under it, a check has 20 and
a write has 30, and the lease is renewed just before each write and before the endpoint is deleted. That goes
for a read, a removal, and a change to the switch, secret or key. If it ran
out, nothing is written: a read is recorded as failed, and a removal keeps the endpoint and can be tried again.
One case is left. If MOSAIC gives up on a write and the database still applies it more than 30 seconds later,
that write could land after someone else took the lease.

**The key goes only where Check key sends it.** The hosts, headers and checks on the key are the same
objects. An endpoint whose stored address isn't one of the provider's is refused before the key is read
from Key Vault. Redirects aren't followed. No message, log entry or audit entry contains the key, or
anything the provider sent with a refusal.

**Only these fields are kept.**

| Provider | Kept |
| --- | --- |
| Anthropic | `id`, `display_name`, `lifecycle`, `created_at`, `deprecated_at`, `retires_at` |
| OpenAI | `id`, `created`, `shutdown_date` |

Capabilities, token limits, `owned_by` and every response header are dropped. OpenAI's `owned_by` and one of
Anthropic's headers can name the customer's organization. A fine-tuned OpenAI model's ID can too, and the
console says so, because the ID is the one thing that can't be dropped.

**A listed model isn't a usable one.** Anthropic says its list shows which models are available in the API,
and OpenAI says available to your organization. Neither says it's limited to one key. So MOSAIC says
**Listed**, never available, and repeats that it isn't proof.

**Listed and declared models stay apart.** Each has its own label, and they match only by exact ID. A
declared ID that isn't listed is **Not on the list as written**, not an error, because it may be an alias. A
read never adds, removes or publishes a declaration, whatever leaves the list.

**A list that can't be read in full is partial.** That covers a page over 4 MB, more than 20 pages, a model
without an ID, a date that can't be read, or a page that doesn't say where the next one starts. Anthropic
always says whether there is more, so an answer that doesn't is partial too. OpenAI may leave that out. The
last complete list stays. An ID that couldn't be declared on that endpoint, by the rules that declaring
applies, is counted and left out.

**Turning it off keeps the last list, with its time. Removing the endpoint deletes it.**

- Reads, versions and drafts are deleted first, and the endpoint last. If that fails, the endpoint stays and
  an administrator can remove it again.
- Saving a read or a draft and removing the endpoint take the same short lease, and each save first checks
  that the endpoint is still there. So a save comes before the delete, which removes it, or finds the
  endpoint gone and saves nothing. A list never outlives its endpoint.
- Another API instance may have saved records that this one's queries can't see yet. So before it looks for
  them, a removal writes a marker beside them, which brings its view up to date.
- An endpoint registered again gets the same ID. So a removal deletes only the stored key the endpoint had when
  the removal began, and checks that the registration is still the same before it deletes that key, and again
  once it has found the lists and before it deletes any. If it isn't, the removal stops. Its other steps, such
  as forgetting pool members and drafts nobody published, still go by the endpoint's ID. They follow the check
  before the key. So harm there takes a stall of more than a minute between the two, and the endpoint removed
  and registered again meanwhile.
- The removal's audit entry says how many reads and drafts were deleted, and never what was in them.
- **Azure endpoints differ.** Removing one still only hides its discovery records, which stay in the
  database. That is unchanged here, and changing it is a separate decision.

## Alternatives considered

- **Show the list on the endpoint's own page.** Fewer clicks, but no record of what changed and no drafts.
- **Offer the list only while declaring a model.** The smallest change, and it prevents typing mistakes.
  Nobody would learn that a model is new or being retired.
- **Always on.** The request is one MOSAIC already sends. But an administrator who agreed to **Check key**
  hadn't agreed to MOSAIC keeping the answer.
- **Read it on a schedule.** It would find a retirement sooner. It would also send a credential out of Azure
  when nobody asked, which ADR 0039 decided against.

## Consequences

- An administrator has to ask to learn that a model is being retired.
- Replacing the key keeps the switch as it was. If the new key belongs to another workspace or project, the
  next read shows the difference as changes.
- MOSAIC sends the API version **Check key** sends. If Anthropic leaves out a field in answers to that
  version, the page shows it as unknown.

## Not included

Azure endpoints reached with an API key, AWS Bedrock and Google Vertex AI
([#188](https://github.com/microsoft/mosaic-apim/issues/188)).

An Anthropic or OpenAI endpoint registered for Azure Government gateways. Reading the list takes the key,
and MOSAIC never reads a key kept in Azure Government
([ADR 0041](0041-bedrock-from-azure-government.md#amendment-2026-12-23-anthropic-and-openai-endpoints)).

## Sources

Read on 23 December 2026: Anthropic's [list models](https://platform.claude.com/docs/en/api/models/list) and
OpenAI's [list models](https://developers.openai.com/api/reference/resources/models/methods/list).
