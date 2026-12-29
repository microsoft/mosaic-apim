# Classify models

[Documentation](README.md) | [MOSAIC](../README.md)

This guide is for administrators. A **class** is a label you give a model, such as Frontier or Small.

> [!IMPORTANT]
> **A class does nothing yet.** It changes nobody's access, no limit, no price, no report and no gateway. It's
> the first part of letting a cost center say what should happen when a new model is published, such as "add new
> small models with our usual limits". The rest isn't built, and there's no page for classes yet, only the API.
> [ADR 0058](adr/0058-model-classes-and-adoption-policies.md) says what's planned.

## How classes work

- You start with Frontier, Standard, Small, Reasoning, Embedding and Image. Rename them, remove them, or add your
  own, up to 20.
- A model has one class or none. No model has one until you give it one.
- A model in a [pool](model-pools.md) has a class of its own, even if another pool offers the same model.
- MCP servers and APIs don't have classes.
- You can't remove a class while a model still has it. Give those models another class, or none, and save. Then
  remove it.
- Unpublishing a model keeps its class. Removing the model from MOSAIC doesn't: if you publish it again, give it a
  class again. The exception is a model you take out of a pool and put back under the same name. It can get its old
  class back, so check it.

## API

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
| `422` | `unknownModel` | The model no longer exists. Read the models again |

Each save that changes something adds one audit entry, `modelClasses.updated`, under the resource type
`modelAdoption`. It lists class keys and models, not the names and descriptions you typed.
