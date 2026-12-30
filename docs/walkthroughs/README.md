# Walkthroughs

[Documentation](../README.md) | [Workflows](../workflows.md) | [FAQ](../faq.md)

Each walkthrough takes one job from start to finish, step by step, with what to select on each
page and how to check that it worked. The [guides](../README.md) remain the reference: they explain
every option and limit, and each walkthrough links to the ones it draws on.

The examples use a fictional organization, Contoso, and a cost center named Research.

## Get a model working

| Walkthrough | What you end up with |
| --- | --- |
| [Publish your first model and make a first call](first-model.md) | A registered gateway and endpoint, one published model, one grant, and a successful call |
| [Spread a model across regions with a pool](model-pool.md) | One model name that routes across several deployments, or falls back to another model |
| [Publish a model to a self-hosted gateway](self-hosted-gateway.md) | A model served inside your own network, proven with your own grant before anyone else can call it |
| [Find a new model version and plan its rollout](new-model-version.md) | New versions spotted in an Azure account, and a saved draft of where one should go |
| [Onboard new models as they appear](onboard-new-models.md) | MOSAIC watching an Azure account, and a policy that prepares each new model for one-click approval |
| [Publish an MCP server and connect to it from VS Code](mcp-server.md) | A governed MCP server that a person can use from their editor |

## Give people and applications access

| Walkthrough | What you end up with |
| --- | --- |
| [Set up a cost center for a team](cost-center-for-a-team.md) | A cost center backed by an Entra group, whose members can call the models you chose |
| [Request access in the portal and approve it](request-and-approve.md) | A person's request, approved, applied to the gateway, and used |
| [Give an application or an agent access to a model](app-or-agent-access.md) | An application or agent that calls a model with its own identity |
| [Remove someone from a cost center and revoke their access](offboard-a-member.md) | A former member who can no longer call, with their credentials revoked |

## Control spending

| Walkthrough | What you end up with |
| --- | --- |
| [Give each person a monthly budget by role](role-budgets.md) | $50, $80 and $100 a month for daily users, power users and engineers, each person blocked only when their own budget runs out |
| [Cap a team's monthly spend](shared-budget.md) | A cost center budget with email warnings and blocking at 100%, and an organization-wide budget |
| [Look after a cost center as its contact](contact-reviews-a-cost-center.md) | A contact who knows what their cost center spends, and a budget change asked for, approved and applied |
| [Limit how fast and how much someone can call](grant-limits.md) | Call-rate limits and token quotas on a grant, and a quota a team shares |
| [Charge the right cost center when a call names none](charge-calls-without-the-header.md) | Calls without the header charged where you decided, and a check that proves it |
| [Bring Anthropic's billing figures into MOSAIC](anthropic-billing.md) | Last month's usage and cost from one Anthropic workspace, ready to review as rates |
| [See who spent what and charge it back](chargeback.md) | Spend by cost center and by person, every deployment priced, and an export for finance |

## Maintain MOSAIC

| Walkthrough | What you end up with |
| --- | --- |
| [Review the weekly price refresh](review-price-refresh.md) | Azure's latest public prices checked, merged, and ready to import |

## Which one do I need?

| If you want to | Use |
| --- | --- |
| Stop one person from spending more than their share | [A budget by role](role-budgets.md) |
| Stop a whole team from spending more than its allocation | [A shared budget](shared-budget.md) |
| Stop a burst of calls, whatever they cost | [Grant limits](grant-limits.md) |
| Know what to bill each team | [Chargeback](chargeback.md) |

These can be combined. A cost center can have a shared budget, role budgets and grant limits at
once, and whichever is reached first applies.

## Before any walkthrough

- MOSAIC is deployed and you can sign in to the console as an administrator. See
  [Deployment](../deployment.md).
- For anything that changes a gateway, the gateway is registered in manage mode. The
  [first walkthrough](first-model.md) covers that.
- For anything about spend, usage is measured from the gateways' logs. See
  [Usage analytics](../usage-analytics.md#set-up-a-gateway).

The walkthroughs describe the product as documented. They aren't evidence that a particular
deployment works: use [Verification](../verification.md) for that.
