# ADR 0038: Who pays when a call names no cost center

**Status:** Accepted, 2026-12-22

**Amends:** [ADR 0022](0022-cost-centers.md), where the order of a caller's grants was fixed, and
[ADR 0016](0016-agent-identities-and-security-group-grants.md), where precedence across cost
centers was the most generous group grant. Membership, exact-resource grants and overage stay as
[ADR 0030](0030-entra-backed-cost-centers.md) defines them.

## Context

A customer reported calls that failed, or were charged to the wrong cost center, when they left out
`x-mosaic-cost-center` ([#206](https://github.com/microsoft/mosaic-apim/issues/206)). The report
doesn't say which path, token or groups were involved, and we have no access to the customer's tenant,
so **their own configuration isn't confirmed**. We built our own version instead: two teams with
Automatic access, one person with an old grant under General and one without, each calling with only a
token. `apps/api/tests/test_attribution_scenario.py` runs it through the services and the compiled
policy, on a model, a pool and an MCP server. It produces both reported symptoms.

The policy did what ADR 0022 says. The documented order had stopped fitting how people hold access
since ADR 0030 made a cost center's Automatic group grant the usual one:

| What happens without the header | Why |
| --- | --- |
| Someone in a team's cost center is charged to General | They have an old individual grant under General. Every direct grant came before every group grant, whatever the cost center |
| A member of two cost centers is charged to either one | Both grants are Automatic. The more generous paid, and on a tie the lower entitlement ID, which is a hash. A person's default never applied, because it orders direct grants only |
| A call fails although another grant would work | The gateway uses the first grant in the order even when its quota is spent or its budget is blocked, and the refusal didn't mention the header |
| A center owner sees use they don't recognize | An MCP server's model calls are charged to the server's application, not the person ([ADR 0025](0025-mcp-model-calls-on-a-persons-behalf.md)). This is by design |

The portal added to it by saying "your default cost center first" about grants where that wasn't so.

## Decision

**One policy, kept with the tenant's cost-center settings.** It holds a mode, an order of cost
centers, priorities for people and groups, and exceptions. An administrator edits it on
**Cost centers > Attribution** and saves it over the revision they read. Each save is audited with
the values before and after.

**A mode says what the header does.**

| Mode | A token call without the header | A token call with it |
| --- | --- | --- |
| `header-optional`, the default | The gateway chooses | The named cost center |
| `header-required` | Never charged here. Refused if the caller holds nothing else | The named cost center |
| `infer-only` | The gateway chooses | The header is ignored, and the gateway chooses |

- A mode can be set for the organization, a model or MCP server, a cost center, or one grant. The
  most specific wins, in that order. A cost center beats a resource because the cost center pays.
- `infer-only` covers the caller, not only the grant: if any grant they hold on the resource is
  `infer-only`, their header is ignored. Otherwise a member could leave the cost center by naming
  another.
- A key is explicit. It charges its own cost center in every mode. A header naming another is
  refused, or ignored when the key's grant is `infer-only`.

**The gateway chooses in this order.** The first match wins.

1. A priority for the caller, then for their groups in the administrator's order.
2. The caller's own default cost center, for an individual grant. A default that is also the
   organization's isn't the caller's own: onboarding records the organization's default on everyone.
3. The organization's order of cost centers, for individual and group grants alike.
4. The organization's default, for an individual grant.
5. The oldest individual grant, then the most generous group grant.

With no policy, steps 2 and 4 are one step and 1 and 3 are empty, which is the order before this.
Step 5 decides by history or by limits, not by intent. An administrator can have the gateway refuse
instead when it would decide between two cost centers.

**It compiles onto each grant.**
- A snapshot's grant carries its mode, its place in the order, and the priorities that can reach it.
  They're part of the grant's intent, so a change marks the grants it affects pending until their
  gateways are applied. A grant the policy says nothing about keeps its digest.
- One person's priority is recorded on that person's grants and on group grants, not on other
  people's.
- The policy first lists every grant the token matches, then chooses from that list. The header, a
  priority and the order read only the list, so none of them can add a grant.
- A publication with no policy keeps its previous lookup.

**Refusals name the fix.** Each is a `403` whose body says what to send, and lists only the cost
centers whose grants the caller's own token matched. The `x-mosaic-error` response header carries
the code.

| Code | When |
| --- | --- |
| `cost-center-required` | The caller sent no header and holds only grants that require it |
| `cost-center-ambiguous` | Nothing decides, and the organization refuses rather than guesses |
| `cost-center` | The header isn't a code, or names a cost center the caller holds no grant under |
| `cost-center-mismatch` | A key with another cost center's header |

No other refusal sets the header. A pool answers alike for a model it doesn't serve and one the
caller doesn't hold, and a code would tell them apart. A budget refusal now adds how to name another
cost center, only when the gateway chose the blocked one.

**The trace says how the cost center was chosen.** It stays `v=1` and gains two fixed values:
`s=` is `header`, `key`, `inferred` or `ignored`, and `w=` is `priority`, `default`, `order`,
`oldest` or `generous` when the gateway chose. Analytics counts a grant's inferred calls.

**MOSAIC explains it from what was applied.** Connection details and **Who pays?** evaluate the
last applied grants with the same ordering code the compiler renders. The portal uses the groups in
the person's own token. The console reads the directory, and says so when it can't.

## Threat model

| Threat | What stops it |
| --- | --- |
| A caller names a cost center to gain access | The header only picks from grants the validated token matched. Tests run every policy against every caller and check that no charge is one plain matching wouldn't allow |
| A caller moves spending to another cost center they belong to | Allowed by default: they hold that grant. `infer-only` prevents it, and the trace shows each named cost center |
| A client library or proxy adds the header | It can't widen access. The trace records the header and the client application. `infer-only` ignores it |
| The header reaches the model or MCP server | It's removed before the call is forwarded, as before |
| A token still lists a group the person has left | It matches until it expires, like any group claim (ADR 0030). Priorities don't extend that: they only order grants the token still matches |
| Too many groups, so the token lists none | Group grants, custom cost centers and group priorities don't match. There's no directory call. If the organization refuses undecided calls, such a token must name its cost center, because a group it can't show might have come first. That's decided before any priority: a caller's own priority can put first a custom cost center the token can't show they belong to |
| An application's token reaches a person's grant | An app-only token matches only grants to applications and its own groups. An agent user's token, or one exchanged on a person's behalf, is that person's |
| An on-behalf reference changes who pays | It's read for usage only. It never chooses a grant |
| A key is used to charge someone else | A key names one grant, or one pool and cost center, whatever the mode or header |
| A refusal reveals cost centers | The body lists only those the caller's token matched. Someone who holds nothing gets the message they got before |
| A cost center's code changes the policy's meaning | Codes are held to letters, digits, dots, hyphens and underscores, and the list marks each mode with a character no code can hold |

## Consequences

- A tenant that sets nothing sees one change once its gateways are applied: the trace, analytics
  and budget refusals say more. Calls are charged as before.
- Changing the order, or refusing undecided calls, makes many grants pending. Each gateway keeps
  the old rules until it's applied, so for a while two gateways can choose differently.
- If some grants require the header and others ignore it, someone who holds both can't be charged
  to the first. The Attribution tab warns about it.
- A call isn't retried against another grant when its first is out of quota or blocked. It says how
  to name another.
- An older API image can't read a saved policy, or usage rolled up from gateways applied with this
  version. Clearing the policy fixes only the first, so a rollback needs an image that includes this. See [upgrades](../upgrades.md#preserve-ownership-and-handle-non-downgradable-state).
- A default still doesn't order group grants. Use a priority, or the order.
- The policy grows by a few characters per grant, and by a line per priority.

## Alternatives considered

- **Fall through to the next grant when one is spent or blocked.** Rejected: it would spill a cost
  center's overrun into another's budget without anyone choosing that.
- **Apply everyone's default to group grants.** Rejected: it needs a line per person in every
  policy, where Automatic access exists to avoid that.
- **Put each mode on its cost center, model or grant.** Rejected: nobody could see every exception,
  and which one wins, in one place.
- **Look the caller up in Microsoft Graph when groups are missing.** Rejected, as in ADR 0030.
- **Infer-only for the grant alone.** Rejected: naming any other cost center would avoid it.
- **A code on every refusal.** Rejected: it would undo the pools' uniform answers.

## Live verification still required

The policies are run in tests by a double that executes the compiled document, and its expressions
were compared with the .NET compiler's results. Neither is a gateway. On a non-production one,
confirm:

- that API Management accepts the new expressions, on a model, a pool and an MCP server;
- each mode, with and without the header, and that `x-mosaic-error` reaches the caller, including
  through a native MCP API;
- that an application's token carries the groups its cost center needs;
- that `s=` and `w=` reach Log Analytics and Application Insights.
