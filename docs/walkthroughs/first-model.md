# Publish your first model and make a first call

[Walkthroughs](README.md) | [Gateways](../gateways.md) | [Model endpoints](../model-endpoints.md) | [Publishing](../model-publishing.md) | [Grants](../access.md) | [Entra tokens](../call-models-with-entra-tokens.md)

In this walkthrough you start from a fresh MOSAIC deployment and finish with one model published
through your gateway, one person granted access to it, and a successful call made with that
person's Microsoft Entra token.

Allow about an hour. Azure can take several minutes to apply each role assignment you need.

## Before you start

- MOSAIC is deployed and you can open the console as an administrator. See
  [Deployment](../deployment.md).
- You have an Azure API Management service, and an Azure OpenAI or Azure AI Foundry resource with
  at least one chat model deployed on it. This walkthrough uses a deployment named `gpt-4o`.
- Someone who can assign Azure roles is available. MOSAIC tells you which role is missing and
  gives the command, but it never assigns a role itself.
- The person who will make the first call can sign in to the MOSAIC portal, and has Python and
  `curl`.

## 1. Register the gateway

A gateway is an existing API Management service that MOSAIC observes and, once you allow it,
publishes models into.

1. In the console, open **Gateways**. The API Management service that `azd` deploys is registered
   automatically on first startup, so it may already be under **Registered gateways**.
2. If it isn't, open **Detected gateways**, choose the service, and select **Onboard**. To register
   a service that isn't listed, select **Onboard gateway** under **Registered gateways** and paste
   its **API Management resource ID**.
3. Choose an **Environment**, then select **Check access and onboard**. MOSAIC checks whether it can
   read the service. If it can't, the page names the role to grant and shows the command.
4. Select the gateway. On its **Overview** tab, under **Management mode**, choose **Manage** and
   confirm with **Switch to manage**.

A new gateway is in observe mode: MOSAIC reads it and never changes it. **Manage** stays disabled
until MOSAIC has confirmed it can write to the service, which needs the API Management Service
Contributor role. The page shows the role, scope and identity to grant. After someone grants it,
select **Check access**. Switching modes changes nothing in API Management.

## 2. Register the model endpoint

A model endpoint is the Azure OpenAI or Azure AI Foundry resource that holds your deployments.

1. Open **Models**, then **Model endpoints**.
2. If your resource is listed under **Endpoints MOSAIC found**, select **Register** beside it.
   Otherwise select **Register endpoint**, keep the **Azure AI** tab, paste the
   **Azure resource ID**, choose the same **Environment** as the gateway, and select **Register**.
3. Select the endpoint and check that the table of deployments lists `gpt-4o`. If the endpoint shows
   **Not synced**, open its actions menu and choose **Sync models**.

Registration records the endpoint and reads its deployments, which needs the Reader role for
MOSAIC. It publishes nothing, and MOSAIC never calls a model.

## 3. Check that the gateway can call the endpoint

MOSAIC reading an endpoint and the gateway calling it are separate permissions. At runtime the
gateway signs in to the endpoint as itself, with its own managed identity.

1. With the endpoint selected, find its **Access** card.
2. Under **Gateways calling this endpoint**, read your gateway's verdict: *can invoke*,
   *cannot invoke*, or *not confirmed*.
3. If a role is missing, the card names the recommended role and gives the
   `az role assignment create` command. Have someone run it, wait a few minutes, then select
   **Check access**.

Continue when the verdict is *can invoke*.
[Endpoint and gateway access](../model-endpoints.md#endpoint-and-gateway-access) explains each one.

## 4. Publish the model through a reviewed plan

1. Open **Models**, then **Published models**, and select **Publish a model**.
2. Choose your **Gateway**, choose the `gpt-4o` deployment in the table, and select **Configure**.
3. Check the **Display name**, **API name** and **API path**, then select **Review plan**.
4. Read the plan. It lists each resource MOSAIC would create in API Management, in order. Nothing
   has changed yet.
5. Select **Apply all pending changes**.

The run lists each step with its result. When every step shows **Succeeded**, the model is in
API Management and appears under **Published models**. Nobody holds a grant for it yet.

## 5. Give one person a grant

A grant records that one person, group, application or agent may call one model, charged to one
cost center. Saving a grant doesn't change the gateway. You apply it with a second reviewed plan.

1. Open **Identity**, then **People**, and select **Add person**. Find the person, or enter their
   **Entra object ID**.
2. Open **Entitlements**, then **Model access settings**, and choose the model under
   **Published model**.
3. Turn on **Microsoft Entra bearer tokens** and select **Save access settings**. This opts the
   model into governed access, where only grants admit a caller.
4. Select **Add direct grant**. Choose the person under **Subject**, choose General under
   **Cost center**, and select **Grant access**. General is the built-in cost center, and it needs
   no Entra group.
5. Return to **Model access settings**, choose the model again, and select
   **Review model changes**. The review lists every grant and setting it will deploy.
6. Select **Apply all pending changes**.

Applying governed access for the first time retires the model's generic key. Each caller then
needs their own grant.

## 6. Make the first call

The person you granted does this part.

1. Sign in to the portal and open **My access**. Choose the model, then open
   **Connection details**. The gateway state should say the configuration is applied.
2. Note the **Base URL** and **Deployment** under **Endpoint**, and the **API version** if one is
   shown. Under **Authentication**, the **Tenant ID**, **Client ID** and **Scope** say where the
   token comes from.
3. Copy the **Get a token (Python)** sample, which has those three values filled in, and save it
   as `get_token.py`. Install its library with `python -m pip install msal`.
4. Run it and keep the token in an environment variable. It prints a URL and a code, which you
   enter in a browser on any device to sign in:

   ```bash
   export MOSAIC_ACCESS_TOKEN="$(python get_token.py)"
   ```

5. Call the model with the token as a bearer token. Set `ENDPOINT` to the base URL and
   `DEPLOYMENT` to the deployment name first:

   ```bash
   curl "$ENDPOINT/openai/deployments/$DEPLOYMENT/chat/completions?api-version=<api-version>" \
     -H "Authorization: Bearer $MOSAIC_ACCESS_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"messages":[{"role":"user","content":"Hello"}]}'
   ```

[Get a token](../call-models-with-entra-tokens.md#get-a-token) and
[Call the model](../call-models-with-entra-tokens.md#call-the-model) show both steps in Python.

## Check that it works

The response is the model's reply as JSON. To see the grant doing its job, have a person who holds
no grant repeat step 6 with their own token: the gateway refuses it with `403`.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| **Manage** can't be selected | MOSAIC hasn't confirmed write access. Grant the role the page names, wait a few minutes, and select **Check access**. |
| The model is marked **Not publishable** in **Publish a model** | MOSAIC can't publish that deployment, as with realtime, video and text-to-speech models. The row gives the reason. |
| The gateway's verdict is *not confirmed* | MOSAIC couldn't prove the gateway's access, for example because of a role condition or a firewall it can't evaluate. Read the reason on the **Access** card. |
| **Client ID** is empty in the connection details | The deployment doesn't use the MOSAIC model client, or the model's access was applied for an earlier runtime registration. Apply the model's access plan again. |
| `AADSTS65001`, or a **Need admin approval** page | The model client has no tenant-wide consent. See [Troubleshooting](../call-models-with-entra-tokens.md#troubleshooting). |
| `401` from the gateway | The token is expired or is for another audience, or the model doesn't accept Entra tokens. Copy the **Scope** exactly. |
| `403` from the gateway | The grant isn't applied, is disabled, or belongs to someone else. Check that step 5 ended with an applied plan. |

## Variations

- **A Claude model:** the call uses the Anthropic Messages API and takes no `api-version`. See
  [Claude models](../call-models-with-entra-tokens.md#claude-models).
- **Several deployments of one model:** see
  [Spread a model across regions with a pool](model-pool.md).
- **A team, or people who ask for access themselves:** see
  [Set up a cost center for a team](cost-center-for-a-team.md) and
  [Request access in the portal and approve it](request-and-approve.md).

## Good to know

- Saving and applying are separate everywhere. A saved publication, setting or grant is intent, and
  API Management changes only when you apply a reviewed plan.
- An applied plan isn't a test call. Only a real call shows that the gateway reaches the model.
  [Verification](../verification.md#verifying-a-real-gateway) describes a script that checks more.
- A token is a bearer credential. Keep it out of files, chats and tickets. Tokens for people
  normally expire 60 to 90 minutes after they're issued.

The full references are [Publishing models](../model-publishing.md#publishing-models) and
[Governed model access](../access.md#governed-model-access).
