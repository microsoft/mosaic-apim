# Give an application or an agent access to a model

[Walkthroughs](README.md) | [Grants and gateway access](../access.md#governed-model-access) | [Entra tokens](../call-models-with-entra-tokens.md) | [Agent identities](../call-models-with-agent-identities.md)

In this walkthrough you let one application call a published model as itself. The application is
a Microsoft Entra service principal or an Azure managed identity. You add it to MOSAIC, grant it
the model under the Research cost center, apply the grant to the gateway, and make a call with the
application's own token. Variations cover an agent identity and an agent user.

It takes about 20 minutes, plus the time API Management needs to act on the apply.

## Before you start

- You're a MOSAIC administrator and can open the console.
- The model is published and a person can already call it. See
  [Publish your first model and make a first call](first-model.md).
- The Research cost center exists. See [Set up a cost center for a team](cost-center-for-a-team.md).
  General works too. Research is a custom cost center, so the application must be a member of its
  Entra group: the gateway requires that group in the application's token, even for a direct grant.
- You know the application's **service principal object ID** in Entra. The application (client) ID
  is a different value and doesn't work here. For a managed identity, use its object ID.
- Someone can assign an app role in Entra. The model-runtime registration, the Entra application
  that model tokens are issued for, defines the role this walkthrough uses.

## 1. Let the model accept Entra tokens

An application signs in as itself and sends a token. The model has to accept tokens.

1. In the console, open **Entitlements** and choose **Model access settings**.
2. In **Published model**, choose the model.
3. Under **Desired authentication methods**, select **Microsoft Entra bearer tokens** if it isn't
   selected, and select **Save access settings**.

Saving records what you want. The gateway changes when you apply, in step 4.

## 2. Add the application to MOSAIC

1. Open **Identity** and choose **Applications & managed identities**.
2. Select **Add application or managed identity**.
3. Search for the application, select it in the results, and select the button that adds it.
   If directory lookup is off, select **Use manual entry**, enter the **Entra object ID**, set
   **Principal type** to **Application** or **Managed identity**, and select **Save**.

The application appears in the list. MOSAIC stores a reference to it. Nothing is created or changed
in Entra. Manual entry isn't checked against the directory, so check the object ID yourself.

## 3. Give the application the app role in Entra

In Entra, assign the `Models.Invoke.Application` app role on the model-runtime registration to the
application's service principal. Assign it to the application directly. An app role assigned to a
group doesn't appear in a service principal's token.

MOSAIC doesn't make this assignment. A MOSAIC grant says which model the application may call. The
app role lets the application get a model-runtime token at all. It needs both.

## 4. Grant the model, and apply

1. Open **Entitlements**, choose **Grants**, and select **New grant**.
2. In **Subject**, choose the application, listed under Applications.
3. In **Resource**, choose the model. In **Cost center**, choose Research.
4. Leave the limits empty to add none of the grant's own, or enter them. The model's own limits
   still apply. See [Limit how fast and how much someone can call](grant-limits.md).
5. Select **Grant access**. A message confirms that the grant is saved and that API Management is
   unchanged.
6. Follow the link in that message to review and apply. You can also go back to **Model access
   settings**, choose the model, and select **Review model changes**.
7. Read the review. It covers the whole model: every grant and settings change that isn't applied
   yet, not only yours.
8. Select **Apply all pending changes**.

## 5. Collect the connection values

1. On **Grants**, select the application's grant and select **Connection info**.
2. Note the **Endpoint**, **Deployment**, **Tenant**, **Application scope** and
   **Required app role**. **Runtime state** reads `applied` once the gateway has the grant.

The application scope is `api://<model-runtime-client-id>/.default`. The dialog never shows a
token or a secret.

## 6. Call the model as the application

1. In the application, get a token with the client credentials flow, or with its managed identity,
   for the tenant and the application scope from step 5. Use the application's own credentials.
   The MOSAIC model client is for people and isn't used here.
2. Send the token as a bearer token to the endpoint and an operation path:

   ```python
   import requests

   ENDPOINT = "<endpoint>"
   PATH = "/openai/deployments/<deploymentName>/chat/completions"
   API_VERSION = "<api-version>"
   TOKEN = "<runtime-access-token>"

   response = requests.post(
       f"{ENDPOINT.rstrip('/')}/{PATH.lstrip('/')}",
       params={"api-version": API_VERSION},
       headers={"Authorization": f"Bearer {TOKEN}"},
       json={"messages": [{"role": "user", "content": "Hello"}]},
       timeout=60,
   )
   response.raise_for_status()
   print(response.json()["choices"][0]["message"]["content"])
   ```

For the Responses, Foundry Models and Anthropic Messages routes, set the request body's `model` to
the deployment name. Claude models use `/anthropic/v1/messages` and take no `api-version`.

## Check that it works

- The call returns the model's answer.
- When the grant has limits, the response carries what's left of them, for example
  `x-mosaic-remaining-tokens` and `x-mosaic-remaining-calls`.
- A token for another audience, such as a Microsoft Graph token, is refused with `401`.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| `401` from the gateway | The gateway couldn't validate the token. It might be expired or for another audience, or the model doesn't accept Entra tokens yet (step 1, then apply). |
| `403` from the gateway | The token is valid but doesn't satisfy applied access. Check that the grant is enabled and applied, that the token is the granted application's, that it carries `Models.Invoke.Application`, and that it carries the Research group. |
| `403` that names the cost center | The call's `x-mosaic-cost-center` header names a cost center the application holds no applied grant under. Use the code shown in the connection values, or leave the header out. |
| The application isn't offered under **Subject** | It isn't recorded on the **Identity** page yet (step 2). |
| The application was added to the Research group, and calls are still refused | A managed identity's tokens can be cached for around 24 hours, and a membership change can take several hours to count. |
| The grant shows as saved, and nothing changed | Saving a grant is intent only. Review and apply the model's plan (step 4). |

## Variations

- **An agent identity:** an Entra Agent ID agent identity is a service principal whose app ID and
  object ID are the same value. In step 2, choose **Agents** and select **Add agent**. Grant it as
  in step 4. It calls app-only: it requests `api://<model-runtime-client-id>/.default` and needs
  `Models.Invoke.Application`, assigned directly or inherited from its blueprint. It has no
  credentials of its own, so its blueprint gets an exchange token first. See
  [Agent identity, app-only](../call-models-with-agent-identities.md#agent-identity-app-only).
- **An agent user:** an agent's user account calls with delegated context. Add it with
  **Add agent** and grant the agent user, not the agent identity. Its token is requested through
  its parent agent identity for `api://<model-runtime-client-id>/Models.Invoke`, and the agent
  identity or its blueprint needs consent for that scope. See
  [Agent user, delegated](../call-models-with-agent-identities.md#agent-user-delegated).
- **A key instead of a token:** when the model accepts keys and the cost center allows them, an
  administrator creates the application's key with **Create key** in **Connection info**. A key is
  a bearer credential that anyone holding it can use.
- **Several applications at once:** under a custom cost center such as Research, add them to the
  cost center's Entra group and set the model's access mode to **Automatic**, then review and
  apply. A grant you create yourself for a security group is accepted only under General. Either
  way, each application still needs the app role from step 3, and group grants use tokens only and
  have no key.
- **An MCP server that calls models:** the server calls as its own application, on a grant made
  this way. See [MCP servers that call models](../mcp-servers-that-call-models.md).

## Good to know

- MOSAIC allows one registration per object ID in a tenant, whatever its kind.
- An application that holds the model under several cost centers names the one to charge with the
  `x-mosaic-cost-center` header, set to the cost center's code.
- Removing the application from the Research group doesn't cancel tokens it already holds. See
  [Removing a member](../cost-centers.md#removing-a-member).
- Budgets by role are for people. An application is limited by its grant and by the cost center's
  shared budget. See [Cap a team's monthly spend](shared-budget.md).

The full reference is [Grants and gateway access](../access.md#governed-model-access) and
[Call a published model with Microsoft Entra Agent ID](../call-models-with-agent-identities.md).
