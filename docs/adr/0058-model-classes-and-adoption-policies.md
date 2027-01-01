# ADR 0058: Model classes, and cost centers that adopt new models by rule

**Status:** Accepted. **MOSAIC can hold a new model for each cost center whose rules match, and an administrator
approves it. It adds none without asking yet.** See [what's built](#whats-built).

**Builds on:** [ADR 0022](0022-cost-centers.md) and [ADR 0030](0030-entra-backed-cost-centers.md), whose
access modes and limits a rule fills in; [ADR 0040](0040-cost-center-contacts.md), whose contacts may write
rules; and [ADR 0042](0042-model-catalog-watcher-and-onboarding-policies.md), which ends where this starts.

## Context

Publishing a model in MOSAIC gives nobody access. Someone opens each cost center, adds the model and sets its
limits. [#210](https://github.com/microsoft/mosaic-apim/issues/210) asks for cost centers to say ahead of time
what should happen: "add a new small model with our usual limits, and hold a new frontier model for approval".

Adding a model lets people spend money. So a rule has to do only what someone agreed to, once, and stop when it
isn't sure. A rule also needs a way to say "small" or "frontier", which MOSAIC doesn't have.

## Decision

### A class is one label on one model

An administrator keeps a list of classes and gives a model at most one of them. A model is an exact model API or
one pool's model, named as grants and limits name it. **A model without a class matches no rule.**

**Classes are a record of their own, not [tags](0048-tags-from-token-claims.md).** ADR 0048 promises that a tag
describes a call and decides nothing. A class will decide something.

- One record per tenant holds up to 20 classes and the class of up to 2,000 models. A save replaces it over the
  revision that was read, so the second of two saves is refused.
- A tenant starts from frontier, standard, small, reasoning, embedding and image. No model has a class until
  someone gives it one.
- **A class that a model still has can't be removed**, not even in the save that takes it off the model. Someone
  moves the models first, so none loses its class unnoticed. Nor can one that a cost center's rules, or the bounds,
  still name.
- **A model that no longer exists** is treated as tags treat one. It's refused in a save, left out when the
  classes are read, and dropped from the record by the next save. Unpublishing isn't removal: MOSAIC keeps the
  model, so it keeps its class.
- **A new model doesn't inherit a class with an ID.** A model API's ID comes from its gateway and name, so
  publishing again after a removal brings the same ID back. So each class is kept with the creation time of the
  model it was given to, and counts only while the model there now has exactly that time.
- **A caller says which model they mean.** Every model API in a save carries that model's `createdAt`, as the caller
  read it. If the model there now has another, the save is refused and nothing changes. The revision can't catch
  this, because replacing a model doesn't change the classes. The time is on the model and on each class that's
  read, so a refused caller only has to read again.
- **An import can't bring a removed model back.** Importing an API again keeps its record's creation time. If the
  record was removed after the import read it, the import is refused, because writing it back would restore its class.
- **Neither can linking it to its publication.** An Apply does that last, when the gateway has already changed, so it
  can't be refused. It reads the record once more instead. A removed one is made new and has no class, an edited one
  keeps the edit, and one that an import just added keeps its creation time and its class. If the record changes
  again, the Apply still succeeds, and the model can be linked by hand.
- **Pool models aren't covered.** A pool keeps no creation time for its models, so one that's taken out of a pool and
  put back under the same name gets its class back, unless classes were saved in between. Pools have to settle this
  before a rule can act on their models.
- Every save has one audit entry, with class keys, models and who saved. It leaves out the names and descriptions
  people typed.
- **The classes a tenant starts from count before anyone saves them.** Bounds can already name one, so a first save
  that drops it is refused like any other, and the first audit entry says what changed from those.

Only administrators can read or change classes. Opening the read to anyone else, such as a cost center's
contacts, is for the slice that needs it.

### A rule starts where onboarding ends

An onboarding plan ends when the model is published. That publication then raises one event of its own, and each
cost center makes at most one decision about it: add the model, hold it, or leave it. Neither side writes the
other's records, so no event has two plans.

- A cost center has one list of rules, in order, and the first that matches counts.
- A rule only ever adds a model: an access mode and limits, through the same checks as an administrator adding it
  by hand. It never overwrites what someone set, and never changes a model the cost center already has.
- Two switches start off, as in ADR 0042: one to look for new models at all, one to add without asking.
- An administrator sets **bounds**, which are checked when a rule is saved, when it runs, when a held model is
  approved, and again before each write.

### Bounds

The tenant has one set of bounds, and a cost center can have its own. **A cost center's own bounds can only be
stricter.** A looser one is refused when it's saved. If the tenant's bounds are tightened later, the save goes
through whatever the cost centers' say, and the stricter of the two is always the one that counts.

- **The defaults let a rule do nothing.** No class is listed, and a class that isn't listed can't be adopted.
  Automatic access and production are off. A pooled quota and a budget are required.
- **A ceiling needs a limit.** If the bounds cap tokens a minute, a rule that sets none is refused, because no limit
  is more than any.
- **Quotas are compared by the month.** An hourly, daily or weekly quota counts as the most it could let through in
  one calendar month, so choosing another period can't get past a ceiling.

### Add, hold or block

One function decides, from facts read at that moment. The preview, the worker, the check of a held model and its
approval all use it.

| Outcome | When |
| --- | --- |
| Nothing | Rules are off, the model has no class, no rule matches, or the cost center already has settings for the model, including Not available |
| Blocked | It would pass a bound, there's no budget where one is required, the group isn't ready, there are no limits to copy, or an administrator couldn't make the same change by hand. A person can't approve it either until that's fixed |
| Held | The rule or the class asks first, adding without asking is off, either price isn't known, the gateway is in production or has no environment, or enough models were added in 30 days |
| Added | None of these |

**Both prices have to be known.** The price list leaves out the output price of embedding models, which have no
output, and that looks the same as one that's missing. So they're held. An administrator who gives such a model an
output price of 0 has said it's known, and a rule can then add it.

**The checks by hand get the cost center as it would be**, with all it has now. If a setting it already has no longer
works, adding a model by hand is refused until that's fixed, and so is a rule. That goes for its limits too: they're
saved by hand as one list, and one that names something gone refuses the list. The two share the check.

**A class is matched to the exact model.** Classes and models are read apart, so they're joined by the model's ID and
creation time together, as [a class is](#a-class-is-one-label-on-one-model). A model replaced between the two reads
has no class.

### What counts as new

**A model is new if its record was made after noticing new models was last turned on.** Two stored times decide it, so
nothing is written about older models. A model record keeps its creation time: publishing again after an unpublish,
importing again and linking don't change it. Removing the model and publishing it again makes a new record, so it's new
again, as it is for its class.

- **Turning it off and on again starts again.** A model published in between isn't new, and no rule ever looks at it.
- **The two times come from the clocks of API instances.** If those differ by a second, a model published within a
  second of turning it on can be taken for the wrong side. Then someone adds it by hand, or dismisses it.
- **A new model waits 30 days for a class.** One that got none in that time is never looked at, even if it gets one
  later. A class given in time counts even if the worker comes by later.
- **Each new model is looked at once**, against the rules that are on at that moment. A rule saved later doesn't reach
  back to it.

### Noticing and holding

A worker looks at the oldest new models first, five in a run. For each it makes one *model availability event*, and one
*adoption* for each cost center whose rules match. An adoption keeps the rule, the limits, the prices and every check as
they were, and says who wrote the rule.

- **The event and its adoptions are saved together**, 40 adoptions in one save, and the notice with the last. Their IDs
  come from the model and the cost center, so a second worker can't make them again. If more cost centers match, the
  event names those still to come, and each save replaces the version the one before left. So a worker that decided
  earlier can't add to it later. A later run goes on with exactly those cost centers, by the rules they have then. A
  rule turned on in the meantime doesn't reach back.
- **It writes no cost center, rule, bound, class or gateway.** So it needs no turn at the lease that saves of
  rules share, and never makes one wait. A held model is a proposal. If a rule or bound changes while it's being made,
  the check before approval finds that.
- **One model that fails doesn't stop the others.** The run goes on, and then reports that it failed. The next run looks
  at it after those that haven't failed.
- **Administrators get one notice for each model**, however many cost centers hold it.
- **Someone can check a held model again, or dismiss it.** A check uses the rule and limits as they were, with today's
  prices, bounds and class. If the model or the cost center is gone, or someone has set the model there by hand, the
  adoption is closed as superseded. Neither changes a cost center.
- **A run with nothing to do reads little:** the settings, the list of model records, and once a model was published
  since, the events of those models. It also looks for approved models whose grant is still to be made, even with the
  switch off, because a person approved those. If it was never turned on, it reads only the settings.

The worker runs every five minutes. Holding a model isn't urgent, and a person gives it a class first.

### Approving

An approval holds the lease that saves of rules share, so no bound, rule or class changes between its checks and its
write. It decides again from today's facts, then writes one transaction: the cost center, the adoption, an audit entry
for each, a notice to administrators, and the lease.

- **A person approves exactly what they saw.** They send a digest of the access, limits, prices and checks. If any of
  those changed, nothing is added and the adoption is saved as it is now, for another look. A blocked one can't be
  approved.
- **The rule counts as it was**, because that's what was proposed, and today's bounds still cap it. If the rule was
  changed or turned off since, that's a check like the others, so the person has to see it before they approve. It never
  blocks them.
- **Someone else's edit is never lost.** The cost center and the adoption are each written over the version that was
  read. If either changed, the approval reads and decides again, three times at most. So an unrelated edit is kept, and
  one that gave the cost center this model closes the adoption instead.
- **Only Automatic access makes a grant**, the group's own, through the same code as a save by hand. That happens after
  the transaction. If it fails the model is still added, and the worker makes the grant later. An administrator still
  applies it to the gateway.
- **A grant is noted as made only when it's there**: for this model and the cost center's verified group, enabled, and not
  being revoked. A model that can't be used at the moment may come back in months. So its grant waits without end, and
  a run asks first, from records it has read, before it tries. It ends when nobody will need it: the cost center or the
  model is gone, or the access isn't Automatic any more.
- **Grants can't use up a run.** One try makes all of a cost center's. A run makes 20 tries at most, failures included,
  starts none after 100 of its 300 seconds, and takes those that failed, or used up a run, last.

### Records

Settings are one record for the tenant, and rules are one for each cost center. Each has a type of its own and is
saved over the version that was read. **They already hold what later slices need**: who saved the rules and whether
as an administrator or a contact, all three switches, and when noticing new models was turned on. An earlier version
refuses a stored record with a field it doesn't know, so adding one later would make going back harder. Events and
adoptions are two more types, and they have every field and state the later slices need for the same reason.

**Rules are saved and removed by version, not by revision.** The revision counts saves, for the audit trail and for
what later slices record. It starts again when a cost center's rules are removed and written anew, so it can't say
which rules a caller means. The version is the store's own and never comes back.

**One save at a time checks what the others hold.** Bounds and rules name classes, and rules are checked against
bounds. So every save of classes, bounds or rules, every removal of rules, and every approval holds one lease for the tenant. It
stops before it writes if the lease ran out, and a write gives up before the lease can. A save with nothing to write
checks the lease too, before it says what's saved. Each record's version still guards that record. A save answers with
what it wrote, not with a second read that could show someone else's.

**A write that arrives after its lease is gone changes nothing.** Giving up on a write doesn't take back what was
already sent. It could still arrive once the next save had checked the records, and none of their versions would show
it. So the write replaces the lease too, in the same transaction, and only if the lease is still the version this save
renewed. Letting go of a lease, or taking over one that ran out, changes that. Then the store refuses all of it. A
record that changed is checked first, because that needs a reload, and a lost lease only needs another try. This
hasn't been run on a real Cosmos DB account. See [what a first deployment has to
show](../verification.md#saves-that-share-one-lease).

**One transaction takes 2 MB**, for the record and its audit entry. So the entry holds only the bounds that changed,
and at most 200 cost centers can have bounds of their own. Those limits are on what can be saved, not on the stored
record: a record that couldn't be read couldn't be corrected either.

**The other two switches can't be turned on yet**, for adding without asking and for rules that contacts write.

### What the maintainer chose

Each choice was shown as two options side by side, with a recommendation. The question was "Go with the outlined
option on all four (A1, B2, C1, D1)?" The answer, on 29 December 2026, was **"Yes, all four"**.

| | Chosen | Not chosen |
| --- | --- | --- |
| A1 | A person gives each new model its class, with a suggestion shown | A rule gives it. This comes later, and starts off |
| B2 | Administrators and the cost center's own contacts write its rules, inside the bounds, behind a switch that starts off | Only administrators write rules |
| C1 | Only models published after the feature is turned on count as new | Rules also run on models that were already published |
| D1 | A rule prepares the access, and an administrator still applies it to the gateway | MOSAIC applies it by itself |

### Defaults the maintainer can still overrule

These were described to the maintainer as what would be settled without an objection. There was none, but they
weren't approved one by one.

1. Classes are their own record, not tags.
2. The bounds cover which classes may be held or added, whether a rule may choose Automatic access, the highest
   limits, a required monthly quota, price and monthly cost, a required budget, how many adds in 30 days, and
   production.
3. A held model waits where approvals already are, for the cost center's contacts and for administrators.
4. In General, a rule sets the new model's default limits, because General already lets anyone ask for any model.
5. Contacts and administrators are told, with the kinds of notification that exist. MOSAIC keeps no list of a
   cost center's members, so they aren't told one by one.
6. Page designs are chosen once for each page, showing the finished feature.

## What's built

| Slice | | Built |
| --- | --- | --- |
| 1 | Model classes, API only | **Yes** |
| 2 | Model classes in the console: one list of every model, saved once | **Yes** |
| 3 | Rules and bounds, with a preview, API only. The switches can't be turned on | **Yes** |
| 4a | New models are noticed and held, and can be listed, checked again and dismissed | **Yes** |
| 4b | Administrators approve, and noticing new models can be turned on, API only | **Yes** |
| 5 | Rules and held models in the console. A cost center's own bounds stay API only | **Yes** |
| 6 | Adding without asking | No |
| 7 | Contacts write rules and approve, API only | No |
| 8 | The same in the portal | No |
| 9 | Rules that give a class | No |

## Consequences

- Classes, rules and bounds change nothing by themselves. An approved model changes one cost center's access and limits.
- An older version never reads these records, so going back loses nothing. The switch stays on in the store, though. See
  [upgrades](../upgrades.md#preserve-ownership-and-handle-non-downgradable-state).
- That holds only while every query of `desired-state` names the type of record it reads. A test checks each one.
- A later slice that needs a new kind of notification would make going back harder, as onboarding's did. A test
  lists the kinds there are, so adding one is a decision.

## Alternatives considered

- **A tag that's set aside for classes.** It would give reports by class for free. Rejected for the promise above,
  and because a tag can be used in 500 places at most.
- **A field on each model.** Rejected: an older version refuses a stored model with a field it doesn't know, and
  one refused model fails the whole list.
- **Several classes for one model.** Rejected for now: a model that's both small and reasoning would match two
  rules, and which one counts would be hard to see.
- **Take a class off its models when it's removed.** Rejected: many models could lose their class in one save that
  looks like tidying up.
- **An extra step in the onboarding plan.** Rejected: models published by hand would be left out, and an older
  version refuses a stored plan with a step it doesn't know.
