# ADR 0035: Recorded evidence opens a self-hosted gateway in stages

**Status:** Accepted. [Proven on a live runtime](../e2e/self-hosted-proof.md) on 23 December 2026.

## Context

An administrator can publish a model or MCP server to a self-hosted API Management gateway. Its
ingress, identity, replica count and telemetry are facts about the customer's cluster, and MOSAIC
can't read any of them from Azure. It usually can't reach the local address either. A self-hosted
gateway also skips a policy it doesn't support without an error, so a successful write proves nothing
about enforcement.

The first version refused Apply until current runtime evidence existed for the exact compiled policy.
Nothing supplied that evidence, and nothing could:

- The API has to be attached to the runtime before anything can be measured, and attaching it needed
  the evidence.
- The compiled policy changes with every grant, so each new person would have needed a new proof.

## Decision

**Evidence is a recorded proof run.** `scripts/verify_self_hosted_runtime.py` measures the runtime
from a machine that can reach it. An administrator records its report, which is stored in
`desired-state` with an audit event. Reports hold fixed result codes. A record is never edited, and
the newest result for a check wins, including a failure.

**A publication opens in stages, by who the plan lets in.**

| Stage | The plan enables | Needs |
| --- | --- | --- |
| Closed | Nobody | No runtime evidence |
| Qualifying | Only the administrator applying it, with their own user grant | `ingress` and `topology` |
| Open | Anyone else | Every check, and every kind of limit in the policy |

The closed stage is safe without evidence because the policy that's written refuses every call. The
qualifying stage exposes the runtime to one person, who is already trusted to apply changes to it.

**Evidence is bound to the configuration, not to the grants.** Its scope covers the runtime record
(address, image version and digest), rules revision, backend and how the runtime signs in to it, API
path, inherited policy and binding.
The plan digest still pins the exact policy, so what was reviewed is what's applied. Limits are bound
by kind: call limit, call quota, tokens per minute and token quota. MOSAIC reads the kinds from the
policy and accepts only ones a run saw refuse a call.

**Evidence expires after 30 days.** Expiry stops new access and withholds connection details. It
doesn't write to API Management or stop traffic.

**Closing never needs evidence. Removing some callers doesn't either, while the configuration is
unchanged.** Disabling every grant is the emergency path, so no missing or stale proof can block it.
A plan that only removes callers, and leaves the rest exactly as applied, is allowed on the evidence
scope that was proven, even after it expires. Once the scope changes, that plan needs a new proof,
because the remaining callers would keep access nobody has measured.

**Unpublishing needs a fence.** A gateway that can't reach Azure can keep serving a cached
configuration, so a policy written in Azure doesn't show that callers are refused. Cleanup needs a
proof run from the last hour in which the runtime's grant lookup refused a former caller. The fence is
bound to the latest run, because any later apply may have sent the runtime an allow it still holds.
MOSAIC checks this before it claims the run, so a refusal leaves nothing to recover.

What counts is when the proof was measured, not when its report is recorded. MOSAIC refuses a report
measured before the publication's last run ended, whether that run succeeded or not.

A fence is also bound to the end that was on record for that run when the report was recorded. A run
saves its result before its end, and nothing marks one whose process died. Ending a run, or
recovering it, records a new end. So a proof recorded before that can't allow an unpublish after it.
Until the run is over, its report is compared with the last progress MOSAIC saved, which includes
what a failed recovery saved.

Such a proof does allow recovering the run, which refuses every call and enables nobody. Refusing
every report until the run is over would leave no way to end one that was cut off, because recovery
needs a proof too. After recovery, unpublishing needs another one.

## Consequences

- The administrator is trusted to record what the verifier produced. The hash and the audit event say
  who recorded what, but MOSAIC can't tell whether a report is genuine. That matches the trust an
  administrator already has: they can grant and apply access.
- Changing the image digest, address or inherited policy needs a new proof, and proving again starts
  by closing the publication, because a report must match what's applied.
- A proof run covers kinds of limit, not kinds of caller. A run made with the administrator's user
  grant also opens an MCP server to applications. Security-group grants stay outside this profile.
- Nothing is left to show that former callers are refused by a runtime that no longer exists. For that
  case [ADR 0053](0053-runtimes-that-are-gone.md) lets an administrator's report stand in for the proof
  run after a quiet day.
- This decision left usage and spending on self-hosted gateways unmeasured, because
  [ADR 0019](0019-usage-telemetry.md) reads resource logs that these gateways don't send.
  [ADR 0044](0044-self-hosted-usage.md) counts them from Application Insights.

## Alternatives considered

- **Qualify the image once, for everyone.** Address, identity, replicas and telemetry differ in every
  cluster, so this would claim something nobody checked.
- **Let an administrator tick each check.** It asks for a statement about something nobody measured.
- **Have MOSAIC probe the runtime.** It would need a route into private networks, and
  [ADR 0001](0001-apim-runtime-boundary.md) keeps MOSAIC out of the traffic path.
- **Keep the policy hash in the scope.** Every new grant would need a proof before it could be applied.
