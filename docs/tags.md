# Tags

This guide is for administrators who want to split AI usage and cost by something MOSAIC doesn't already
know, such as department, project or program. [ADR 0099](adr/0099-tags-from-token-claims.md) records the
design.

A tag is a label on a call. It never decides who gets in, who pays or what limit applies.

## Two kinds of tag

| | Static | From the sign-in token |
| --- | --- | --- |
| Where its value comes from | You set it, on each cost center or model | One claim of the caller's Microsoft Entra token |
| Example | `program` is `apollo` for Customer Insights | `department` is whatever the caller's `department` claim says |
| When it starts | At once, for past calls too | When you next apply each model, pool and MCP server it reaches |
| When you change it | Past figures move with it | Past calls keep the value they recorded |

Calls made with a key carry no token, so a tag from the token records its fallback for them. A model or
MCP server that accepts only keys, such as one on an Azure Government gateway, records none.

## Choose a claim

MOSAIC reads only the claims you name. Each must be in the **access token** the caller sends to the
gateway, not just in their ID token or profile.

- `azp`, the calling application's ID, is in every token.
- Department, project and cost code aren't. Add them to MOSAIC's runtime app registration as a
  directory extension or a custom claim, then sign in again and look at a new token for the claim's exact
  name.
- One tag reads one claim, and the claim must hold one value. A list counts as no value.

**Some claims can't be used.** MOSAIC refuses those that decide access (`groups`, `roles`, `scp`,
`wids`), those it records another way (`oid`, `sub`), and those that differ in every token, such as
`nonce` and `exp`.

**Claims that identify a person are off by default.** That covers `upn`, `email`, `name`,
`preferred_username` and similar. Allowing them applies to your whole tenant and is audited, and every
review of a gateway change says which tag identifies a person. MOSAIC already reports use by person, so
you rarely need one.

> [!IMPORTANT]
> MOSAIC can't tell what a custom claim holds. Check that it isn't personal data, and that people can't
> edit it themselves if you'll use the figures to charge anyone.

## What gets recorded

By default a tag accepts any value and cleans it. Each run of spaces, symbols and letters outside A to Z
becomes one dash, then the value is lowercased and cut to the length you set:

| The claim says | MOSAIC records |
| --- | --- |
| `Human Resources (EMEA)` | `human-resources-emea` |
| `R&D`, or `R D` | `r-d` |
| `営業部` | `other` |
| Nothing, or several values | `unknown`, or the fallback you set |

**List the allowed values** when that isn't good enough. You write each value the claim can hold and what
to record for it, so `営業部` can be `sales`. Anything you didn't list is recorded as `other`, and nothing
from the token itself is ever written down. Capital letters don't matter. Use a list when:

- the values aren't in the Latin alphabet;
- two values would clean to the same text;
- callers could send many different values;
- the claim might hold something you don't want in your logs.

## Limits and cost

- A tenant can define 20 tags, 8 of them from the token. Each can list 50 allowed values.
- Tags may add at most 32 KB to one gateway policy. A tag adds about 1 KB, and each allowed value about
  0.1 KB.
- Each tag adds up to 90 characters to a call's log row, which your Log Analytics workspace bills as
  ingestion.
- Tags aren't sent as custom metric dimensions. API Management drops metrics silently once a namespace
  has too many combinations, and MOSAIC's own token metric is in that namespace.

## Privacy

A tag's values are stored where usage already is: in the trace in your Log Analytics workspace, in
Application Insights if the gateway sends traces there, and in MOSAIC's usage rollups. Your retention and
access rules for each apply to them. MOSAIC keeps daily figures for `MOSAIC_USAGE_ROLLUP_RETENTION_DAYS`
and monthly ones until you delete them.

Turning a tag off stops new values once you apply the gateways it reached. It doesn't remove values
already recorded.
