# Govern ordinary APIs

[Documentation](README.md) | [MOSAIC](../README.md)

MOSAIC can keep a record of the ordinary APIs in your gateways, next to the models and MCP servers it governs.
[ADR 0054](adr/0054-governed-apis.md) explains the design.

**This is the first step.** An administrator can put an API on record and describe it. MOSAIC doesn't yet grant
access to an API, count its calls, or show it in the console or portal.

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

All need the MOSAIC administrator role. Paths are under `/api/v1`.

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
