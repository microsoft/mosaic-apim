# ADR 0053: Unpublish from a self-hosted gateway that no longer exists

**Status:** Accepted. Tested offline against a test double of API Management, not on a live gateway.

**Amends:** [ADR 0035](0035-self-hosted-evidence.md), which lets MOSAIC unpublish only after a proof run
shows that former callers are refused.
**Builds on:** [ADR 0044](0044-self-hosted-usage.md), which counts a self-hosted gateway's calls.

## Context

A self-hosted gateway that has lost contact with Azure keeps serving the configuration it last had. So before
MOSAIC removes anything, ADR 0035 asks for a proof run from the last hour in which a former caller was refused.
That needs a running gateway. If the cluster was deleted, nobody can make the proof run, and the publication, its
API and the gateway's record could never be removed
([#266](https://github.com/microsoft/mosaic-apim/issues/266)).

The danger is the opposite mistake: a gateway that's only cut off is taken for one that's gone. Everything that
could close it is removed while it still serves the people it last knew.

**Nothing in Azure shows that a gateway stopped.** Read in Microsoft's documentation on 24 December 2026, unless
it says otherwise:

| Question | Answer |
| --- | --- |
| Does a cut-off gateway keep serving? | [Yes, from the configuration in its memory](https://learn.microsoft.com/azure/api-management/self-hosted-gateway-overview#connectivity-to-azure). Ours served a revoked caller for all ten minutes it was cut off, and refused within six seconds of reconnecting ([proof record](../e2e/self-hosted-proof.md)) |
| Is there a limit on how long? | Not documented |
| Does it stop when its token expires, after 30 days at most? | Not documented. It loses its connection and can't fetch configuration |
| Does it stop when its key is regenerated, or its gateway is deleted from API Management? | Not documented |
| Can MOSAIC read whether it's connected? | Not through a documented API. The Azure portal shows connected instances and their last heartbeat |

So cutting a gateway off from Azure doesn't make it safer, and MOSAIC doesn't ask for that. A gateway that
reconnects after its API was removed stops serving it. One that never reconnects keeps what it had.

## Decision

**An administrator reports the gateway as gone.** This is its own action on the gateway. Nothing else sets it, and
a failed or refused unpublish never leads to it. The administrator types the gateway's name, says what happened to
it, and states that no copy of it is running. While API Management still has the gateway, they also state that the
portal shows no connected instance. The choices are fixed, so nothing private can be typed into the audit record.

**The report stands in for the proof run after 24 hours without a sign of life.** The wait is counted for every
publication on the gateway, also one that uses only resources MOSAIC didn't create, and the latest one decides.
Such a publication has nothing to unpublish, so its saved record can be removed only when an unpublish would be
allowed. Its closing time goes with the record, and the others could otherwise be unpublished too soon. For the same
reason, removing a model endpoint, one of its models or an MCP server doesn't take such a record along. Checking a
record and removing it aren't one step, but a report saved in between can't shorten a wait: the publication can't
change until it's removed, and the proof run that allowed the removal stays on record. The times:

| The publication | Its 24 hours start |
| --- | --- |
| Closed: applied with no caller enabled | When it was closed |
| Its last apply or unpublish failed | When that run ended, because it may have let someone in for a moment |
| Its last run was cut off, for example by a restart, and left no saved result, or one that lets nobody in | When it was recovered, also if API Management lost the link |
| API Management lost its API's link to this gateway | When the gateway was reported as gone, unless it was closed first and nothing was heard since |
| Still allows a caller, and still linked | Never. Close it first |

An unpublish that this report allowed doesn't start a new wait if it stops partway, or is cut off and recovered,
because it only takes access away. The publication keeps the time it was closed, so a call to it that's counted late
still shows. A link that MOSAIC removed itself isn't lost while the gateway is there: another apply makes it again.

A day turns "cut off when it was closed" into "reconnected and closed" for any outage shorter than that.

**A sign of life is a proof run or a counted call,** and it's looked for from the time the publication was closed,
not from the report. A refused call counts too, because the gateway was there to refuse it. A sign refuses the
report, and ends one already made. Then the publication has to be closed again, which starts a new wait. If another
publication answers and is closed after that, the report is accepted: the wait counts from the latest close, and an
earlier answer says nothing about the time after it. A proof run recorded while the report is being made refuses it
too. One that lands after MOSAIC's last look is later than the report, so it ends it.

**A report can only close access.** It allows two things: recovering a run that was cut off, at once, because
recovery refuses every call and enables nobody; and unpublishing, after the wait. An apply needs the same proof as
before. While a report stands, no plan can enable a caller on that gateway, a plan reviewed earlier can't either,
and connection details are withheld. An apply that's already running can't succeed with a caller enabled: it looks for
a report as it records its result, and closes the publication again if there is one. If it records its result
first, while the report is being made, the report is refused. A run whose process died doesn't hold up a report,
because recovering it can need one. Nothing marks such a run: it keeps its lock and looks unfinished until an
operator recovers it. So the page says when a run started, and after ten minutes it offers the report beside it.

**A run is over when its end is recorded, not when its result is.** MOSAIC saves the result on the publication
first, so a process that dies in between leaves a publication that looks finished. MOSAIC treats that run as
unfinished too. If the result lets nobody in, the report is accepted, but it allows no unpublish on the gateway
until the run is recovered, and the 24 hours start then. An unpublish that the report itself allowed is the
exception described above. MOSAIC can't tell such a run from one that's still going. That's safe because what a run
does after it saved that result gives nobody access. If the result does let someone in, the report is refused, as
for any publication that still allows a caller and is still linked. If the link is lost, that publication counts
from the report until its run is recovered, and from the recovery after that.

**Reporting again can't shorten the wait.** A second report is refused while one stands. A withdrawn report is
over, and a new one counts from its own time. Closing and recovering keep their own times either way. An apply
after the report ends it.

**A valid proof run still comes first.** If there's one from the last hour, the unpublish goes by that, and the
wait doesn't matter.

**MOSAIC removes only what it created,** in the order it always did, starting with a policy that refuses every
call. If the gateway was deleted from API Management, its link to the API went with it, and that step counts as
done. MOSAIC never deletes the gateway from API Management, its keys, or anything in the cluster.

If API Management didn't have the gateway when it was reported, MOSAIC's link was already gone. So when a gateway
with the same name turns up later with the API attached, MOSAIC can't take that link for its own. It refuses to
unpublish until the API is detached there or the report is withdrawn, even with a valid proof run. A new gateway
without the API is no obstacle. If API Management still had the gateway when it was reported, MOSAIC can't tell
whether it was replaced later.

**The console has one page for the whole job.** **Retire this gateway** replaces **Forget runtime**. It goes from
turning access off to forgetting the gateway, whether it still runs or not, and keeps its place through the wait.
MOSAIC works out what each publication allows with the checks that decide an unpublish and a removal, including
whether it may change the API Management service and whether an MCP server still has grants. So the page doesn't
offer what would be refused at that moment. While anything holds a publication's lock, the publication is shown as
having an unfinished change, and nothing is offered, because the lock refuses every change. That's so for a run,
whatever result or end is on record, until it's recovered. It's also so for a save or a plan that holds the lock for a
moment, and for an apply or an unpublish that stopped before its run was saved. Letting go of a lock without a run
starts no new wait, so the times stay as they are. Three things are shown instead, because they matter more: that a
run is known to have been cut off, that the publication was never closed to somebody, and that the gateway answered
since it was closed, if letting go of the lock wouldn't start a new wait. MOSAIC knows that a run was cut off once it
has saved that on the run, even if it couldn't update the publication. Nothing is offered then either.

**Once nothing is published on a gateway, forgetting it needs only MOSAIC's own records.** The API Management service
may be deleted too, or MOSAIC may have lost its access to it. There's one exception: if MOSAIC's sign-in API for MCP
servers is still on record as attached, with no MCP server left to take it along, MOSAIC first checks that somebody
detached it.

**It's audited.** `gateway.runtimeMarkedGone` holds what was stated, each publication and when its wait started,
the last proof run, the last counted call, whether calls were really being counted then, and the hours required.
Calls are being counted if the job is on, isn't failing, and has finished a reading that started after the resource
was chosen.
`gateway.runtimeGoneWithdrawn` records a withdrawal. While a report stands, an unpublish records whether that or a
proof run allowed it, and recovering it doesn't change that. Without a report it can only have been a proof run, so
the run is stored as it was before this decision.

## Consequences

- **The statement carries the risk that's left.** If it's wrong, and a copy was cut off for the whole day and still
  runs, that copy serves the callers it last knew until someone stops it. MOSAIC can't see it or stop it. If the
  gateway was deleted from API Management before it was closed, the wait helps less: no copy ever received a close.
- **Without usage reporting, a proof run is the only sign of life MOSAIC can see.** The audit event says whether
  calls were counted.
- **Changing where usage is counted from can hide a call.** If the newly chosen Application Insights resource has
  at least as many calls and tokens for a day, its figures replace that day's, even when its last call was
  earlier. Daily figures are kept for at least 62 days, so expiry can only hide a call that was followed by far
  more than a quiet day.
- A gateway deleted from API Management and made again with the same name has no link to the API. Until now nothing
  could recover or remove that publication. The same report covers it.
- A publication whose last run was cut off on a gateway that's gone could never be recovered either, because
  recovery needs the same proof. Now a report allows it.
- API Management's answers about a deleted gateway's links are assumed from how it treats other missing resources.
  `scripts/verify_deleted_gateway.py` checks them on a real service.
  [It hasn't been run](../verification.md#a-self-hosted-gateway-that-was-deleted).

## Alternatives considered

- **The statement alone, with no wait.** A gateway that was cut off for a few minutes while it was closed could be
  forgotten while it still serves everyone.
- **Thirty days,** the longest a gateway token lasts. It costs a month and covers only outages longer than a day.
  Nothing documents that a gateway stops serving when its token expires.
- **No wait once the gateway is deleted from API Management.** Nothing documents that a running gateway stops then.
- **Regenerate the gateway's keys first.** It cuts the gateway off from the very update that would close it.
- **Forget the link once MOSAIC learns that the gateway was deleted,** so a replacement's link is never taken for
  MOSAIC's. That link is refused already while a report stands. Without the record, MOSAIC would take a gateway
  that was made again with no APIs for one it can still close, and refuse the unpublish for good.
- **Let unpublish go ahead with a warning.** One wrong click would be enough. A gateway that can't be reached from
  the administrator's computer looks the same as one that's gone.
