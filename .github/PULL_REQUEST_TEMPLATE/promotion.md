<!--
For maintainers promoting `staging` to `main`. How to promote a batch:
https://github.com/microsoft/mosaic-apim/blob/development/docs/development.md#promote-a-batch
Merge with **Create a merge commit**.
-->

## Summary

## What's in it

## Staging verification

<!--
Complete both lines below, on the same line as each label. Record what happened, not what was
planned. If staging wasn't deployed, or a check wasn't run, say so and give the reason.

This repository is public. Name the estate by a nickname. Leave out tenant, subscription and object
IDs, host names and URLs, people's names and accounts, tokens and keys.

For example:
- **Staging deployment:** Deployed 1a2b3c4 to the test estate on 2027-01-08 with `azd deploy`.
- **Live checks:** Ran on 2027-01-08; results below.
- **Staging deployment:** Not deployed: this batch changes only documentation.
- **Live checks:** Not run: no test estate was available. Pool failover is unverified.

When checks ran, add a table under the two lines, with one row for each check:
| Check | Result | Notes |
| --- | --- | --- |
| `verify_model_access.py` | Passed | 2 user grants, 1 application grant |
| `verify_mcp_access.py` | Not run | No MCP changes in this batch |
-->

- **Staging deployment:**
- **Live checks:**

## Upgrade notes
