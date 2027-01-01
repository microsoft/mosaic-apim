# Classify models and write rules for new ones

[Documentation](README.md) | [MOSAIC](../README.md)

This guide is for administrators. A **class** is a label you give a model, such as Frontier or Small. A **rule** says
what a cost center wants done with a new model of a class, such as "add new small models with our usual limits".

> [!IMPORTANT]
> **No rule adds a model by itself yet.** Once you [turn on holding new models](#turn-it-on), MOSAIC holds each new
> model a rule matches, and an administrator approves it. Until then, nothing acts on classes or rules.
> [ADR 0058](adr/0058-model-classes-and-adoption-policies.md) says what's planned.

| To | Open |
| --- | --- |
| Give models a class | **Models > Classes** |
| Decide what rules may do, and hold new models | **Settings > New models** |
| Write and preview a cost center's rules | **Cost centers**, a cost center, then **New models** |
| Approve or dismiss what waits | **Entitlements > New models**, or the cost center's own **New models** |

- [How classes work](#how-classes-work)
- [Give models a class](#give-models-a-class)
- [Decide what rules may do](#decide-what-rules-may-do)
- [Write a cost center's rules](#write-a-cost-centers-rules)
- [Preview them](#preview-them)
- [Turn it on](#turn-it-on)
- [Approve a held model](#approve-a-held-model)
- [API for classes](#api-for-classes)
- [API for rules](#api-for-rules)

## How classes work

- You start with Frontier, Standard, Small, Reasoning, Embedding and Image. Rename them, remove them, or add your
  own, up to 20.
- A model has one class or none. No model has one until you give it one.
- A model in a [pool](model-pools.md) has a class of its own, even if another pool offers the same model.
- MCP servers and APIs don't have classes.
- You can't remove a class while a model still has it. Give those models another class, or none, and save. Then
  remove it. You can't remove one that a cost center's rules or the bounds name either.
- Unpublishing a model keeps its class. Removing the model from MOSAIC doesn't: if you publish it again, give it a
  class again. The exception is a model you take out of a pool and put back under the same name. It can get its old
  class back, so check it.

## Give models a class

In the console, open **Models**, then **Classes**. Every model is in one list, with those that have no class first.
It includes models you published, model APIs you imported, and the models in your pools.

1. Choose a class for each model. Where MOSAIC has a suggestion it says why, and **Use it** takes it. **Use all
   suggestions** takes every one at once.
2. Choose **Save classes**. Nothing is saved before that, and **Discard** puts everything back.

A suggestion is only that: no model gets a class until you save it. MOSAIC suggests the class the same model has
somewhere else, or one its name plainly says, such as Small for a "mini". If the same model has different classes in
different places, it suggests nothing. A deployment's name is only an alias, so two published models count as the same
one only when they use the same deployment on the same endpoint. Once you rename a class MOSAIC started with, it's no
longer suggested by name.

To rename, add or remove classes, or say what one means, choose **Edit** beside the list of classes. That saves on
its own, and leaves the choices you haven't saved as they are.

If someone else saves first, or a model is removed and published again while you're choosing, nothing is saved. The
page loads the latest, keeps your other choices, and tells you what to check.

## Decide what rules may do

**Bounds** are the most any rule may do. They're under **What rules may do** in **Settings > New models**. Until you
allow a class there, no rule can be saved.

| Bound | Starts as |
| --- | --- |
| **Classes:** for each, whether a rule may add its models or only hold them for approval | None listed, so none can be adopted |
| **Automatic access:** whether a rule may give a model to every member at once | Not allowed |
| **Production gateways:** whether a rule may add a model there without asking | Not allowed |
| **Highest limits** for each person, and for everyone together | No ceiling |
| **Price** per million tokens, and the most the pooled quota could cost in a month | No ceiling. A limit on the monthly cost needs a pooled quota of tokens, because a quota of calls doesn't limit the cost |
| **A pooled monthly quota** and **a budget for the cost center** | Both required |
| **How many models** a rule may add without asking, in any 30 days | 3 |

- If you set a ceiling, each rule has to set that limit. No limit counts as too high.
- Quotas are compared by the month. 1,000 tokens a day counts as 31,000, and 1,000 an hour as 744,000.
- You can give one cost center bounds of its own, with [the API](#api-for-rules) only. They can only be stricter than
  yours, never looser. If you tighten yours later, the stricter of the two always counts. Up to 200 cost centers can
  have their own. The Settings page says how many do, and keeps them when you save.

## Write a cost center's rules

A rule has a name, the classes it covers, and optionally the providers. It then says:

- **Add or hold:** add the model without asking, or hold it for someone to approve.
- **Access:** members ask for the model, or all of them get it. In General there's no choice, because anyone can
  already ask for any model there, so a rule only sets the limits.
- **Limits:** the ones you write, or a copy of the cost center's limits on another model, as they are when the rule
  runs.

Rules are read in order and the first that matches is the only one used. A model without a class matches none. A rule
never changes a model the cost center already has settings for, and that includes Not available.

1. Open the cost center, then **New models**, and choose **Add a rule**.
2. Give the rule a name and its classes. Providers, quotas and calls, and copying limits from another model are there
   too. **Edit** opens them again later.
3. In the rule's row, choose what it does, who gets the model, and the two limits most rules set.
4. Choose **Save rules**. Nothing is saved before that, and **Discard** puts everything back.
5. Turn on **Use these rules for new models**, and confirm.

A rule that goes past the bounds isn't saved, and the page says which one and why. While the rules are on, a saved
change counts at once.

## Preview them

The preview goes through the models you publish now and says what your rules would do with each if it were new. It
reads prices, budgets and gateways, and changes nothing. It leaves out models in pools, and counts those without a
class.

The page shows it under the saved rules. To see it for changes you haven't saved, choose **Preview**.

A model is held when either of its prices isn't on the [price list](pricing.md). That includes embedding models,
which have no output and so no output price. To let a rule add one without asking, give it an output price of 0.

If a setting the cost center already has no longer works, such as access to a model that's gone or a limit on one,
every model is `blocked` until you fix it. Adding one by hand would be refused too. MOSAIC names each limit whose model
or server is gone, up to 10 of them, so you can remove them.

With the API, it covers 50 models at a time. If there are more, `nextSkip` is what to send as `skip` to get the next
ones. To ask about one model, send it as `resource`.

| Each model has | Meaning |
| --- | --- |
| `decision` | What would happen as things are set now. While this is off, that's always nothing |
| `whenOn` | What would happen with everything turned on, and why |

| Outcome | Meaning |
| --- | --- |
| `add` | It would be added without asking |
| `hold` | It would wait for someone to approve it. The reasons say why |
| `blocked` | It couldn't be added, even by approving it, until the reason is fixed |
| `nothing` | No rule covers it, or the cost center already has it |

## Turn it on

Holding new models starts off. To turn it on, open **Settings > New models** and turn on **Hold new models for cost
centers**. MOSAIC then looks every five minutes, and holds each new model for the cost centers whose rules match.
Administrators get one notice for each model, however many cost centers hold it. It names the model and opens the list.

Adding without asking, and rules that contacts write, can't be turned on yet. Their switches are there, but don't move.

- A model is new if it was published after you last turned it on. If you turn it off and on again, the models published
  in between don't count.
- A new model waits 30 days for a class. If it has none by then, no rule ever looks at it. Giving it another class
  counts as giving it one that day. You can still add it to a
  cost center by hand.
- Each new model is looked at once, with the rules that are on at that moment. One you write later doesn't reach back.
- If a model is published within about a second of turning it on, it can be taken for old, or for new. Add it by hand,
  or dismiss it.

If you turn it off, held models stay where they are. They can be dismissed, but not approved.

## Approve a held model

Approving gives the cost center the model, with the access and limits you were shown. In General it only sets the
limits.

1. Open **Entitlements > New models**. Each row is one model for one cost center, with who would get it and the limits.
   **Details** says why it waits, and what it costs.
2. If a row says **Can't be added yet**, fix what it says, then choose **Check again** in **Details**. If its rule
   copies another model's limits, and those limits are what blocks it, this takes the ones that model has now. Otherwise
   its limits stay as they were shown.
3. Choose **Approve**. To decide against it, choose **Dismiss**.
4. If everyone gets the model at once, [review and apply the plan](access.md) for the group's grant. The page links to
   it. Nobody can call the model until you do. If members ask for it instead, there's nothing to apply until someone
   asks.

MOSAIC checks everything again before it writes. If a price, the model's class or the result of a check changed since you
looked, it adds nothing and shows you the latest. Approve that if you still want it.

**That includes the cost center's rule.** If it was changed, turned off or removed since, the row says so. You can still
approve the model. It's added with the rule as it was when the model was new.

**Added** lists the models that were approved.

With the API, read the held model with `GET /adoptions/{id}` and send its `digest` as `expectedDigest` to
`POST /adoptions/{id}/approve`. If something changed, the answer is `409` with `adoptionChanged`: read it again for its new
`digest`. A changed rule is `ruleChanged` or `ruleOff` in `checks`.

To take a model back, remove it from the cost center as you would any other.

With Automatic access, `accessSynced` is `false` until the group's grant is made. If that fails, or the model can't be used
at that moment, the model is still added. MOSAIC looks again every five minutes, for as long as it takes. If no grant is
needed any more, for example because the cost center no longer gives the model to every member, `accessSynced` is empty.

## API for classes

Both routes need the administrator role.

| Route under `/api/v1` | Use |
| --- | --- |
| `GET /model-classes` | Your classes, each model that has one, who gave it and when |
| `PUT /model-classes` | Replace all of it |

Send the `revision` you read. If someone else saved in between, you get a `409` and nothing changes: read again
and redo your change. Before the first save, `revision` is `null`.

```json
{
  "revision": null,
  "classes": [
    { "key": "frontier", "label": "Frontier" },
    { "key": "small", "label": "Small", "description": "Cheap and quick" }
  ],
  "assignments": [
    {
      "resource": { "kind": "modelApi", "id": "modelApi_example" },
      "classKey": "small",
      "modelCreatedAt": "2026-12-01T09:30:00.123456Z"
    }
  ]
}
```

- A `key` is up to 32 lowercase letters, digits and dashes, and starts with a letter. It can't be changed later,
  but the `label` can.
- `modelCreatedAt` is the model's own `createdAt`, from `GET /model-apis` or from the class you read. A model that's
  removed and published again has the same ID as before, and this says which one you mean. Copy the text exactly:
  JavaScript's `Date` drops the last digits.
- For a pool's model, use `"kind": "poolModel"` with the pool's ID as `scopeId`, and leave out `modelCreatedAt`.
- Leave out `setBy` and `setAt`. MOSAIC fills them in.

| Answer | `reason` | What to do |
| --- | --- | --- |
| `409` | `modelClassesChanged` | Read again, then redo your change |
| `409` | `classInUse` | Take the class off its models first. `models` says how many have it |
| `409` | `modelReplaced` | The model was removed and published again since you read it. Read the models again, then choose its class |
| `409` | `classInRules` | Change the rules or bounds that name the class first |
| `422` | `unknownModel` | The model no longer exists. Read the models again |

Each save that changes something adds one audit entry, `modelClasses.updated`, under the resource type
`modelAdoption`. It lists class keys and models, not the names and descriptions you typed.

## API for rules

Routes are under `/api/v1/model-adoption` and need the administrator role.

| Route | Use |
| --- | --- |
| `GET`, `PUT /settings` | The bounds, each cost center's own, and the switches |
| `GET /policies` | Every cost center's rules |
| `GET`, `PUT`, `DELETE /policies/{costCenterId}` | One cost center's rules |
| `POST /policies/{costCenterId}/preview` | What the rules you send would do now. Saves nothing |
| `GET /adoptions` | New models that rules matched, the newest first and 500 at most. Without `status`, those that are `held` or `blocked`. `costCenterId` narrows it to one cost center. For the next 500, send `skip=500` |
| `GET /adoptions/{id}` | One of them |
| `POST /adoptions/{id}/check` | Decide again with today's prices, bounds and class, and save the result |
| `POST /adoptions/{id}/approve` | Add the model to the cost center, if it's still what `expectedDigest` stands for |
| `POST /adoptions/{id}/dismiss` | Decide against it, with an optional `note` |

Checking or dismissing one never changes a cost center.

- **For settings**, send the `revision` you read as `expectedRevision`. It starts at `0`.
- **For rules**, send the `version` you read as `expectedVersion`, and leave it out if the cost center has no rules yet.
  To remove rules, send it as `?expected_version=`. A version is never used twice, even if rules are removed and
  written again.

Each save answers with what it saved and the version to send next.

```json
{
  "expectedVersion": "the version you read",
  "enabled": true,
  "enableConfirmed": true,
  "rules": [
    {
      "name": "Small models",
      "classes": ["small"],
      "mode": "add",
      "access": "requestOnly",
      "limits": { "kind": "copy", "resource": { "kind": "modelApi", "id": "modelApi_example" } }
    },
    {
      "name": "Everything else",
      "classes": ["frontier", "standard"],
      "mode": "hold",
      "access": "requestOnly",
      "limits": {
        "kind": "explicit",
        "person": { "tokensPerMinute": 20000 },
        "pool": { "monthlyTokens": 50000000 }
      }
    }
  ]
}
```

| Answer | `reason` | Meaning |
| --- | --- | --- |
| `409` | `notBuilt` | `automationEnabled` and `contactsMayWrite` in the settings can't be turned on yet |
| `409` | `adoptionSettingsChanged`, `adoptionPolicyChanged` | Someone saved since you read it. Read again, then redo your change |
| `422` | `outsideBounds` | `problems` lists each rule and what it goes past |
| `422` | `looserThanTenant` | A cost center's own bounds ask for more than yours allow. `fields` says which |
| `422` | `confirmationRequired` | Send `enableConfirmed` to save rules that are on |
| `422` | `ruleAccess` | A rule in General has an `access`, or one elsewhere has none |
| `422` | `unknownClass`, `unknownCostCenter` | It names something that no longer exists |
| `409` | `notHeld` | The adoption was already decided. `status` says how |
| `409` | `off` | Noticing new models is off, so an adoption can't be checked or approved. It can be dismissed |
| `409` | `notPublished` | MOSAIC doesn't publish the model at the moment. The adoption stays as it was |
| `409` | `adoptionChanged` | Someone else checked or dismissed it first, or what you'd approve has changed. Read it again |
| `409` | `blocked` | It can't be approved until what `checks` says is fixed |
| `409` | `superseded` | The model or the cost center is gone, or someone set the model there by hand. The adoption is closed |
| `409` | `costCenterChanged` | Someone kept saving the cost center meanwhile. Nothing was added. Try again |

If someone else is saving classes, bounds or rules, removing rules, or approving a model, yours waits a moment. If it can't get its turn,
or loses it before the change is written, you get a `409` that says to try again, and nothing changes. A `409` that says
to reload to see what was saved is different: the change may have been written.

Every save and removal adds an audit entry under the resource type `modelAdoption`, with the rules, or the bounds that
changed, but not the names you gave your rules. An approval adds two: `modelAdoption.approved`, and
`costCenter.modelAdded` on the cost center.
