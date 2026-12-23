# ADR 0048: Tags on cost centers, models and MCP servers

**Status:** Accepted

**Builds on:** [ADR 0019](0019-usage-telemetry.md), whose attribution trace gains `t=`,
[ADR 0022](0022-cost-centers.md) and [ADR 0038](0038-cost-center-attribution.md), whose rule that
nothing after a grant is matched can widen access also holds here.

## Context

A customer wants to split AI spend by attributes their tokens already carry, such as department,
project or application, without a cost center for each
([#204](https://github.com/microsoft/mosaic-apim/issues/204)). MOSAIC reports by person,
application, grant, model and cost center, and nothing else.

Three things shape how:

- The gateway sees the token and MOSAIC doesn't, so only the compiled policy can read a claim.
- A claim's value comes from the caller's directory, and for a custom claim sometimes from the caller.
  It can be any text, of any length, and different on every call.
- The policy already writes one trace per call, read by key from space-separated `key=value` text.

## Decision

**A tag is static or read from a claim.** A static tag gives a place one value, such as
`program=apollo`. MOSAIC adds it when it reports, and the gateway never sees it. A claim tag names one
claim of the caller's validated token.

**A place is a cost center, or an exact model API, pool model or MCP server.** Cost centers matter most,
because spend is charged there. A model's tag groups models that reports otherwise list one by one, and
an MCP server's groups servers by owner or by the data they reach. MCP calls carry no tokens and so no
cost of their own, so their tags split calls only. A pool serves several models through one policy, so
that policy checks which model was called.

**The definitions are the only claims MOSAIC reads.** An administrator lists them for the tenant and
chooses where each is used: every governed call, or chosen places. Nothing records a claim nobody
listed. All of it is on one page, **Cost centers > Tags**, so anyone can see everything the gateways
record about callers. Each place shows its own tags and links there.

- Claims that decide access (`groups`, `roles`, `scp`, `wids`), that MOSAIC records another way (`oid`,
  `sub`), or that differ in every token (`nonce`, `uti`, `exp` and others) are refused.
- Claims known to identify a person, such as `upn`, `email` and `name`, are refused until an
  administrator allows them for the tenant. That switch is audited, and each review of a gateway change
  says when a tag identifies a person.
- MOSAIC can't tell what a custom claim holds, and the console says so.
- The API enforces both lists, whatever the console sends.

**A tag describes a call and decides nothing.** The policy reads the claims after the call's grant,
cost center, budget and operation are settled, into one variable, `mosaic-tags`. In this release no
lookup, counter key, limit or refusal reads that variable: only the attribution trace and its
Application Insights property do. A test fails if any other element of a policy, or any other module,
names it.

**A tag isn't part of a grant.** Tags are compiled onto the publication's snapshot, beside its grants
and outside their intent. A grant's intent also decides whether its key can be shown, whether an
automatic key is made, and whether a failed apply keeps it on. So saving a tag never makes a grant
pending, hides a connection, or turns access off. MOSAIC lists the publications that don't record a tag
yet instead.

**Every value is bounded before it's written.**

| The token has | With allowed values | Without |
| --- | --- | --- |
| No value, a blank one or several, or the call has only a key | The tag's fallback, `unknown` by default | The same |
| A listed value, whatever its case | The value the administrator wrote for it | |
| Anything else | `other` | Cleaned: each run of characters outside `A-Z a-z 0-9 . _` becomes one dash, then it's cut to the tag's length and lowercased. `other` if no letter or digit is left |

**Reading a tag never fails a call.** API Management ends a call with a 500, before it reaches the
model, when an expression throws. So the expression checks each access first, and catches anything that
still throws. The call then goes on and records no tag, which reports count as not recorded. It doesn't
record the fallback, because that would say something about the caller's token.

**The trace gains one field.** `t=` holds `key:value` pairs joined by commas, such as
`t=department:finance,app:billing`. Keys are `[a-z][a-z0-9_-]{0,23}` and values `[a-z0-9._-]{1,64}`, so a
value can't hold a space, `=`, `:`, `,`, a quote or a backslash. It can't end the field, start another,
or end the message. The trace stays `v=1`, because readers ignore keys they don't know. Every key of
every trace is now listed once in code, and rendering a key twice is an error: a reader takes the first,
so a second would be lost silently.

**A publication no tag reaches keeps its exact policy.** So does one that accepts only keys, because it
has no claims to read.

**Reports split and filter by tag.** The rollup keeps a new summary dimension, a grant's calls by tag
value. It names no caller, so MOSAIC's store never ties a value to a person. It keeps the 200 most used
values of a tag for each gateway and day, or month, and counts the rest as `other`. Everything a grant
carried beyond its recorded values is shown as **not recorded**, so the rows always add up to the linked
total. A static tag is worked out when a report is read. If a cost center and a resource both give a tag a
value, the cost center's counts, because it pays.

A self-hosted gateway reports tokens for a grant, not for each call
([ADR 0044](0044-self-hosted-usage.md)). A claim tag splits its calls, while its
tokens and cost are not recorded. Its rows keep the **At least** mark.

**No tag is a metric dimension.** API Management allows 1,000 active time series in a metric namespace
and discards the rest without saying so. MOSAIC's token metric shares that namespace, so a tag's values
could make it lose tokens. Tags stay in the trace.

## What it costs

| | Policy size |
| --- | --- |
| The first tag that accepts any value | About 1.3 KB |
| Each further one | About 0.7 KB |
| Each allowed value | About 0.1 KB |
| Limiting a tag to chosen places | About 0.1 KB, then 33 bytes for each cost center and 67 for each pool model |

A fragment may be 512 KB. Tags may take 32 KB of it, checked when they're saved and when a policy is
compiled. A tenant can define 20 tags, 8 of them from claims, each with up to 50 allowed values.

Each call evaluates one more expression, with no network call. Its log row grows by up to 90 characters
for each tag, which the workspace bills as ingestion.

## Threat model

| Threat | What stops it |
| --- | --- |
| A caller sets a claim to gain access, or to be charged elsewhere | Nothing that decides either reads a tag. Tests run every caller with forged claims, with and without tags, and compare every decision |
| A value forges another trace field or a second trace | The character set, checked by running hostile values through the compiled policy and reading them back as the queries do |
| A value fills the logs, or slows the gateway | Values are cut to at most 64 characters. Both patterns are linear in the claim's length |
| A caller sends a new value on every call | Reports keep a bounded number of values per tag and day. An allowed-values list stops it at the gateway |
| A claim name or allowed value breaks the policy | Both are written only as escaped literals. Tests compile names with quotes, backslashes and line breaks, which the API also refuses |
| Reading a claim throws while a call runs | The expression catches it, and the call goes on without a tag. Tests make it throw, in the policy double and as C# run by .NET |
| A gateway refuses a policy that reads tags | See the consequence below. Turning tags off and applying gives back the policy the gateway already accepted |
| A tag records who someone is | The two claim lists, the audited switch, and the review. A custom claim can still hold personal data, so the guide tells administrators to check |
| Someone chooses their own custom claim's value | A tag is only as trustworthy as its claim. Don't tag from a claim people can edit if the figures decide who pays |

## Consequences

- A static tag is current, not historical: changing one moves past figures with it.
- A claim tag starts when its publication is applied. Calls before that are reported as not recorded,
  apart from `unknown`.
- No gateway has run the expression yet. If one refuses it, Apply fails. As with any governed Apply,
  calls are refused while it runs. A model or pool on a gateway Azure runs then goes back to the policy
  it had, without the tag. An MCP server, or anything on a self-hosted gateway, refuses calls until the
  next Apply that succeeds, whatever made the last one fail.
- Two tags can't share a name, whatever its case. Filters and reports show only the name, and a chargeback
  has a column named for each static tag, which a reader that goes by header would lose if two matched.
- Cleaning can merge values: "R&D" and "R D" are both `r-d`. A value written only in letters outside
  A-Z is `other`. An allowed-values list avoids both.
- An older release never reads the tenant's tags or the new summaries, which are documents of their own. It can't read a
  publication, saved review or run that holds a claim tag. Turning tags off and applying clears a
  publication, and so does unpublishing it. Nothing clears the reviews and runs, so an older release can't
  show the run history of a publication that has one. See
  [upgrades](../upgrades.md#preserve-ownership-and-handle-non-downgradable-state).

## Alternatives considered

- **Put tags on each cost center, model and server record.** Rejected: an older release couldn't read
  them, and nobody could see in one place what the gateway records.
- **Manage tags from Analytics, beside the report.** Rejected: settings that change gateways don't belong
  on a page people open to read figures.
- **Make tags part of each grant's intent, as attribution is.** Rejected: a change to a report could
  have switched off access after a failed apply.
- **A trace field for each tag.** Rejected: a tag's key could collide with a field MOSAIC adds later.
- **Encode values, in Base64 for example, rather than clean them.** Rejected: it keeps text nobody
  bounded, and nobody could read a trace.
- **Hash personal claims.** Rejected: a hash of a known address is still that person.
- **Limits for each tag value.** Left for later. A caller who can vary a claim would get a new counter
  each time, so a limit needs a tag with allowed values, and a threat model of its own.

## Live verification still required

The policies are run in tests by a double that executes the compiled document. It isn't a gateway. On a
non-production one, confirm:

- that API Management accepts the expression, on a model, a pool and an MCP server;
- how `Jwt.Claims` presents a custom claim that isn't text;
- that `t=` reaches Log Analytics and Application Insights.
