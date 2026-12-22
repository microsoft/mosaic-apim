# Spread a model across regions with a pool

[Walkthroughs](README.md) | [Model pools](../model-pools.md) | [Pool routing diagram](../workflows.md#route-a-model-through-a-pool)

In this walkthrough you put two deployments of the same model, in two regions, behind one model
name. Callers send `gpt-4o` to one base URL, and the gateway sends each request to a deployment
that can take it. When one deployment is throttled, the request is retried on the other.

It takes about 30 minutes, plus a few minutes before the first calls show on the pool's health
card.

## Before you start

- You're a MOSAIC administrator, and your gateway is registered and in manage mode. See
  [Publish your first model and make a first call](first-model.md).
- Two model endpoints are registered, for example one in East US and one in Sweden Central. Each
  has a deployment of the same model in the same version, and the gateway's verdict for each
  endpoint is *can invoke*.
- Neither deployment is a batch deployment. Batch deployments can't join a pool.
- The person who will test the pool is listed under **Identity**, and can sign in to the portal.

## 1. Create the pool

A model pool serves one vendor's models from several deployments through one API. Each deployment
in it is a member.

1. In the console, open **Pools** and select **Create pool**. If **Suggested pools** already lists
   your model, select **Create pool** there instead: the editor opens with the model and its
   deployments chosen.
2. On the first step, choose the **Gateway**, and enter a **Name**, for example `Contoso GPT`.
3. Check the **API name** and **API path**. The path is the last part of the base URL that callers
   use. Select **Next**.

## 2. Choose how requests are spread

1. Under **How each model chooses a deployment**, choose **Breaker**. It spreads requests across
   every member by weight. A member that throttles is skipped until it recovers, and the request
   is retried on another member.
2. Under **When a deployment fails**, keep **Throttling**. A request then moves on after a `429` or
   a `503`. **Throttling and errors** also moves it on after a `500`, `502` or `504`.
3. Keep **Retries** as it is, and select **Next**.

## 3. Add the model and its deployments

1. Under **Add a model**, choose `gpt-4o` and select **Add model**. The list says how many of its
   deployments can join.
2. In **Name callers send**, keep or enter `gpt-4o`. This is the name callers use. It doesn't have
   to match either deployment's name.
3. Tick both deployments in the model's table. A deployment that can't be used says why.
4. Set each deployment's **Weight**, or select **Suggest weights from capacity**.
5. Select **Next**. Leave **Safeguard** empty for now, and select **Save and review plan**.

Saving records your intent. Nothing has changed in API Management yet.

## 4. Review and apply the plan

1. Read the plan. **What MOSAIC writes** lists the backends, the backend pool, the API and the
   other resources, in the order MOSAIC creates them. The plan also carries warnings, for example
   when the members process data in different scopes, such as regional and global.
2. Select **Apply all pending changes**.

When the run finishes, the pool is published and open: it has one subscription of its own, which
admits anyone who has its key. The next step replaces that with grants.

## 5. Turn on governed access and grant one person

1. On the pool's page, open **Access and connection** and find the **Who can call it** card.
2. Under **How callers sign in**, turn on **Microsoft Entra bearer tokens**, then select
   **Turn on governed access**.
3. Open **Entitlements**, then **Grants**, and select **New grant**. Choose the person under
   **Subject**, the pool's `gpt-4o` under **Resource**, and General under **Cost center**. Select
   **Grant access**.
4. Go back to the pool and select **Review changes**. Under **Who can call the pool**, check that
   the grant is listed as **Allowed**. The plan also says that the shared subscription stops
   working.
5. Select **Apply all pending changes**.

Once governed access is applied, the pool can't go back to open access.

## 6. Call the pool

The person you granted does this part.

1. In the portal, open **My access**, choose the model, and open **Connection details**. Note the
   **Base URL** and the **Model** under **Endpoint**. The portal doesn't name the pool, its
   deployments or their regions.
2. Get a token as in [the first walkthrough](first-model.md#6-make-the-first-call).
3. Call the pool. Set `ENDPOINT` to the base URL, and `DEPLOYMENT` to the model name, `gpt-4o`:

   ```bash
   curl "$ENDPOINT/openai/deployments/$DEPLOYMENT/chat/completions?api-version=<api-version>" \
     -H "Authorization: Bearer $MOSAIC_ACCESS_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"messages":[{"role":"user","content":"Hello"}]}'
   ```

4. Send the request a few more times, so that both deployments get some.

## 7. See which deployment answered

The response doesn't say. The gateway removes the headers that describe one member, such as its
region and deployment, so callers can't depend on them. You see it in the console instead.

1. On the pool's page, open **Health** and set **Range** to **Last hour**.
2. For `gpt-4o`, read **Calls** and **Succeeded**, then the table below. Each deployment has its
   **Attempts**, **Succeeded**, **Throttled**, **Failed** and **Last attempt**.

Both deployments should show attempts. The newest calls take a few minutes to show.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| A deployment can't be chosen in the editor | It isn't in the endpoint's latest inventory, isn't provisioned, is a batch deployment, or the gateway can't use its endpoint. The row gives the reason. |
| The editor refuses members on different versions | A model's members must serve the same version. Turn on the option to allow mixed versions for that model, or choose matching deployments. |
| **Breaker** can't be selected | A Consumption-tier gateway has no backend pools or circuit breakers. It runs only **Linear** and **Fallback chain** pools. |
| The plan warns that a deployment also serves another pool, or is published on its own | The pools share its capacity, or portal users see the model twice. Decide whether you want that before you apply. |
| The call gets `401` | No credential, a malformed one, or one the pool doesn't accept. Check that the token is for the **Scope** in the connection details. |
| The call gets `403` | The caller holds no grant for that model, or the pool doesn't serve the model named. Check the name against **Model**, and that step 5 was applied. |
| The **Health** card says MOSAIC can't read the gateway's logs | MOSAIC lacks Monitoring Reader. The card shows the command that grants it. |

## Variations

- **Fall back to another model.** In step 2, choose **Fallback chain**. In step 3, add the first
  model, for example `gpt-4o`, then choose a second model under **Fall back to** and select
  **Add fallback model**. The second model must be from the same vendor and use the same API.
  Requests try the first model's deployments, and reach the second only when those are throttled
  or unavailable. Callers still send `gpt-4o`. Each response carries `x-mosaic-served-model`, the
  model that answered, and `x-mosaic-model-tier`, its tier's number. Add `-i` to the `curl` command
  to see them. One grant covers every tier. The plan warns when a later tier has a smaller context
  window or a higher token price.
- **Provisioned capacity first.** Choose **Preferential**. Provisioned deployments take every
  request while any of them is available, and pay-as-you-go deployments take the overflow.
- **A fixed order.** Choose **Linear**. Every request starts at the first deployment and moves down
  the list.
- **Take a deployment out for maintenance.** Turn on its drain switch under
  **Models and deployments**, then review and apply. It stays in the pool and gets no requests.

## Good to know

- A governed pool permits only chat completions, or Anthropic's messages. The Responses API isn't
  offered through a pool.
- Limits and budgets are checked before the pool routes a call, and they count the pool model, not
  each deployment. Each call is priced at the deployment that served it.
- A request that's still throttled or failing after its last attempt gets a generic error that
  names no member, and keeps its `Retry-After`.
- A model with applied grants can't be removed from its pool until the grants are revoked and that
  revocation is applied.

The full reference is [Model pools](../model-pools.md#routing-and-failure-handling).
