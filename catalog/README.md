# Public price catalog

[Pricing](../docs/pricing.md#the-published-package) | [Weekly refresh](../docs/pricing.md#weekly-refresh)

| File | What it is |
| --- | --- |
| [`public-catalog.json`](public-catalog.json) | MOSAIC's reviewed model definitions and today's Azure Commercial prices. **Pricing > Public catalog > Import pricing package** accepts it. |
| [`azure-unread-meters.json`](azure-unread-meters.json) | Meters Azure lists that no MOSAIC definition reads, so MOSAIC has no price for them. |

Don't edit either file by hand. The weekly refresh writes both, and
`python -m scripts.public_catalog` rebuilds the package from the reviewed files in
`apps/api/src/mosaic_api/data/`.

A price here is a public list price. It isn't your bill, and it doesn't mean that MOSAIC can deploy,
publish or meter the model.
