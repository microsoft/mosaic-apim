# ADR 0040: What a cost center's contacts can see, ask for and be told

**Status:** Accepted

**Builds on:** [ADR 0022](0022-cost-centers.md), [ADR 0023](0023-budgets-and-notifications.md),
[ADR 0027](0027-approvals-and-personal-notifications.md) and
[ADR 0030](0030-entra-backed-cost-centers.md). It amends [ADR 0033](0033-role-budgets.md).

## Context

An administrator can give a cost center technical and billing contacts, and those contacts decide its
membership and resource-access requests in the portal. They decided without seeing what the cost
center spends, had no way to ask for a different budget, and weren't told when a request arrived.

A contact isn't an administrator. They hold the ordinary User role, and every administrator service
that has these figures trusts its caller and leaves the role check to the route.

## Decision

**An approved assignment is the only authority.** There's no new app role. One gate,
`CostCenterDelegationService.require_contact`, reads the cost center again and checks that the caller
is its contact now. General has no contacts, and a cost center made from a request has none until that
request is approved. Anything else gets the same 404, so a changed ID in a URL reveals nothing.

- Every contact route passes the gate with the cost center the server resolved, fixes the filter to
  that cost center, and passes the gate again before it answers. An assignment removed meanwhile wins.
- Both roles see and ask for the same things. The roles held are recorded on each request.
- Being a contact grants no model or MCP access. Nothing here touches grants, group claims or keys.

**A contact sees their whole cost center, by name.** They get the figures administrators see: this
month and its forecast, spend by day, by caller and by resource, the shared budget, each person's
budget by role, and limits with pooled use. ADR 0033 said people see only their own budget. That still
holds for everyone who isn't a contact.

The read models are separate from the administrator's. They carry display names and figures, and never
an object ID, email address, role member, gateway ID, grant ID or figure about another cost center. A
caller MOSAIC can't name shows as "Name unavailable", not as an object ID or a sign-in address.

**A contact asks, and an administrator decides.** `costCenterChange` is a fourth request kind. It never
becomes an entitlement and gives contacts no write to a budget.

- A request proposes a shared budget, one role's amounts, or describes another setting. It records the
  value it would replace. A cost center has one open request about each budget.
- The administrator's review carries a revision of the request and of today's value. If either changes,
  the decision is refused until they reload.
- Approval is recorded first, then applied through the services administrators use, as the
  administrator who approved it. Only the amount, and the action at 100% if it was asked for, change.
- A failed apply leaves the request approved and not applied. The administrator applies it again or
  closes it. MOSAIC compares the budget with the approved value before each try, so a repeat never
  writes twice.
- An apply claims the request before it writes the budget, and the first claim commits with the
  decision. While the claim holds, five minutes at most, nobody can close the request or apply it
  again, so a closed request never has its budget changed underneath it.
- Other settings have nothing to apply. Approval records the decision, and the administrator makes the
  change by hand.

**Notices carry a link, never authority.** Contacts get a `request.pendingReview` notice when a request
for their cost center arrives. Its subject names the review page, so a contact is never mistaken for
the requester.

- Who may see a notice is checked again when it's queued, sent and read. A removed contact's queued
  messages are dropped, and their old inbox items are blanked.
- Email, Teams and the portal inbox build the same link. It opens the exact request, survives sign-in,
  and the page checks the person again.
- Cards hold only links. No message decides anything.
- Email and Teams stay off until each person turns them on, as every personal notification does.

## Consequences

- A contact can see how much each named person in their cost center uses. Choose contacts with that in
  mind.
- Budgets move without an administrator typing an amount, but never without one approving it.
- A contact added after a request arrives sees it in the queue but gets no notice about it.
- Approving and applying are two writes. The gap between them is visible as "not applied yet".

## Alternatives considered

- **A contact app role.** It would say someone is a contact, not of which cost center, so the
  assignment check would still be needed, and it would have to be kept in step with Entra.
- **Reusing the administrator routes with a filter.** One missing check would open every cost center,
  and those responses hold addresses, members and object IDs.
- **Letting contacts change budgets within a limit.** That's approval by policy, which is a later step
  and needs its own bounds and audit.
- **Deciding from a Teams card or an email link.** The message can be forwarded, and the person who
  presses the button isn't necessarily the contact.
