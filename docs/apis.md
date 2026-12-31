# Govern ordinary APIs

[Documentation](README.md) | [MOSAIC](../README.md)

MOSAIC can keep a record of the ordinary APIs in your gateways, next to the models and MCP servers it governs.
[ADR 0054](adr/0054-governed-apis.md) explains the design.

An administrator can put an API on record, describe it, and see which keys already reach it. MOSAIC doesn't yet
grant access to an API, count its calls, or show it in the portal.

## The APIs page

**APIs** in the console lists the APIs on record. Select one to see, in this order:

1. What it's for, who owns it, and which gateway it's on.
2. Whether callers need a key.
3. The keys that already reach it.
4. Its operations and API Management details, which stay collapsed until you open them.

To put an API on record, choose **Import from gateway**, or open the gateway and choose **Import > APIs**. MOSAIC
doesn't pick any for you. An API that looks like a model is marked, because it usually belongs in **Models**. One
that's already managed as a model or an MCP server can't be picked.

**Describe** records a summary, the owning team and a link to reach them. **Remove record** forgets the API in
MOSAIC only.

### Keys that already reach an API

These were issued in API Management, outside MOSAIC. MOSAIC shows who each was issued to and what it opens, and
never changes, deletes or reads the value of one. A key counts when its scope is:

- the API itself;
- a product that includes the API, and the page says how many other APIs that key opens;
- every API on the gateway, which includes API Management's built-in all-access key.

A key that's suspended, expired, cancelled, rejected or waiting for approval opens nothing now. The page still lists it,
last, and says which it is. It does the same for a key whose holder is blocked in API Management, because
[a blocked user can't call any API](https://learn.microsoft.com/azure/api-management/api-management-howto-create-or-invite-developers).

### When no key is needed

The page says **No key required** when the API's own setting asks for none. It says the same when a product that
includes the API asks for none, because
[API Management then accepts calls without a key](https://learn.microsoft.com/azure/api-management/api-management-subscriptions),
whether or not the product is published.
The API's policy can still check callers another way, such as with a token. MOSAIC doesn't look for that here.
The import list doesn't look at products. It says **No key required** only when the API's own setting asks for none.

Everything on the page comes from the gateway's last sync, so sync the gateway to see a recent change. The page warns
you when that sync couldn't read everything, or no longer found the API.

If MOSAIC can't load everything that decides which keys work, the page says so and lists none. If it can't load what the
sync saved about the API or its products, the page says it can't tell whether callers need a key. It doesn't fall back
to the setting it saw when the API was imported, which may have changed.

## What adopting an API does

Adopting records that MOSAIC governs an API that already exists. It changes nothing in API Management, whether the
gateway is in `observe` or `manage`: no policy, product, key or logging setting. Whoever could call the API before
still can.

- Synchronize the gateway first. MOSAIC adopts what the last sync saw.
- If MOSAIC hasn't observed one of the names in a request, nothing is adopted.
- Adopting an API again refreshes its details. Your summary, visibility, owning team and contact stay.
- Removing an API removes MOSAIC's record only. Removing a gateway removes the records of its APIs.

## One kind for each API

An API is governed as a model, an MCP server or an ordinary API, and only one of them. The model import still lists every
API on the gateway. If you pick one that's already adopted as an ordinary API, the import is refused, names the
API, and imports nothing. The same holds the other way round.

To change an API's kind, remove its record and adopt it as the other kind. Grants on the old record don't move.

MCP servers, and the APIs MOSAIC created when it published something, aren't offered as ordinary APIs. That includes an
API whose publication is still being applied, or was interrupted.

A new draft MCP publication can't take the name of an API that's governed as another kind. A draft that was never
applied doesn't stop you adopting an API.

If a request takes too long, MOSAIC stops and says so. APIs it had already recorded stay on record, so check the list
before you try again.

## Routes

The page also reads the gateway's `/apis`, `/products`, `/subscriptions` and `/users` routes under `/gateways/{id}`,
which answer from the last sync. All need the MOSAIC administrator role. Paths are under `/api/v1`.

| Method | Route | Result |
| --- | --- | --- |
| GET | `/gateways/{id}/api-candidates` | The gateway's APIs. `governedAs` is `api`, `modelApi`, `mcpServer` or null. `aiKind` names the model provider MOSAIC recognizes, if any; such an API usually belongs in Models. `inLatestSync` is null when the latest sync couldn't confirm the API. |
| POST | `/gateways/{id}/adopt-apis` | Adopts the APIs in `apiNames`. `409` with `governedAsAnotherKind` or `createdByMosaic` when one can't be. |
| GET | `/apis` | Every governed API. `?gateway=` limits it to one gateway. |
| GET | `/apis/{id}` | One API with its operations. `inLatestSync` is false once a complete sync no longer finds it, and null when the latest sync failed or couldn't read everything. |
| PATCH | `/apis/{id}` | Changes `summary`, `visibility`, `owningTeam` or `contactUrl`. Omitted fields stay; empty text clears one. |
| DELETE | `/apis/{id}` | Removes MOSAIC's record. |

`contactUrl` has to be an `https`, `http` or `mailto` link. `visibility` is recorded now, and takes effect when
the portal lists APIs.
