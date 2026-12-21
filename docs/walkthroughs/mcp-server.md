# Publish an MCP server and connect to it from VS Code

[Walkthroughs](README.md) | [Publish MCP servers](../publish-mcp-servers.md) | [Connect to MCP servers](../connect-to-mcp-servers.md) | [Grants and gateway access](../access.md#published-mcp-server-access)

In this walkthrough you put one Model Context Protocol (MCP) server behind an API Management
gateway and give one person access to it. An MCP server offers tools that an AI client, such as
VS Code, can call. When you finish, the gateway accepts only callers who hold a grant, and the
person uses the server's tools from VS Code after signing in with Microsoft Entra.

It takes about 30 minutes, not counting the time API Management needs to act on each apply.

## Before you start

- You're a MOSAIC administrator and can open the console.
- A gateway is registered in MOSAIC and switched to **Manage**, on an API Management tier that
  supports MCP passthrough APIs. See [Publish your first model and make a first call](first-model.md)
  for registering a gateway, and [Prerequisites](../publish-mcp-servers.md#prerequisites) for the
  full list, which includes `MOSAIC_MODEL_RUNTIME_CLIENT_ID` and the gateway's diagnostics.
- The MCP server speaks streamable HTTP, and its URL ends in `/mcp` with no query string. This
  walkthrough uses `https://tools.example.test/mcp`, a fictional Contoso server.
- The server needs no credentials, or it uses managed identity and you know the audience its
  tokens must name. A managed-identity server must accept two identities: the gateway's, which
  calls it at runtime, and the MOSAIC API's, which connects to it when you register it and when
  you sync its tools. MOSAIC doesn't publish servers that need an API key, or servers that speak
  only SSE.
- The person is recorded on the console's **Identity** page, under **People**. To charge a custom
  cost center such as Research, they must also be a member of it. See
  [Set up a cost center for a team](cost-center-for-a-team.md). General works too.

## 1. Register the server

Registering tells MOSAIC where the server is. MOSAIC connects to it once to confirm that it
answers. Nothing is created in Azure, and MOSAIC never calls a tool.

1. In the console, open **MCPs** and choose **Registered MCP servers**.
2. Select **Register server**.
3. In **Server URL**, enter `https://tools.example.test/mcp`.
4. Under the server authentication tabs, keep **No auth**, or choose **Managed identity** and enter
   the **Token audience**.
5. Enter a **Display name**, choose an **Environment**, and select **Register**.

The server appears in the list with the status **Connected**. To record its tools, open the
server's actions and choose **Sync tools**.

## 2. Create the publication

A publication is MOSAIC's record of what to create in API Management. Creating it changes nothing
on the gateway.

1. On the registered server, open its actions and choose **Publish through a gateway**. You can
   also choose **Published MCP servers** and select **Publish an MCP server**.
2. In **Gateway**, choose the managed gateway.
3. Choose the server in the table. It shows **Ready to plan**. A server MOSAIC can't publish shows
   **Not publishable**, with the reason.
4. Select **Configure**. Check the generated **Display name**, **API name** and **API path**. The
   path becomes part of the URL people call: `https://<gateway-host>/<api-path>/mcp`.
5. Select **Review plan**.

## 3. Review the plan and apply it

The plan lists what MOSAIC will create: a backend, a policy fragment that checks tokens and
grants, the MCP API and its policy, and the discovery document that tells clients where to sign in.

1. Read the changes. Expand **Technical execution** to see every grant, policy facet and resource
   step in order.
2. Read each **Plan warning**. Common ones are the diagnostics requirement and the consent that
   VS Code needs for `api://<runtime-client-id>/Mcp.Invoke`.
3. Select **Apply all pending changes**. MOSAIC runs the plan and records each step.

When the run finishes, the server's details show **Access applied** under **Gateway access**, and
**Server URL** shows the published address. The portal's catalog now lists the server. No one can
call it yet, because no grant exists.

## 4. Grant the person access, and apply it

A new server is **Not available** under a custom cost center such as Research until you offer it
there, and a grant can't be saved before that. General needs no setup, so skip step 1 for it.

1. Open **Cost centers**, choose Research, and select **Edit resource access**. Find the server,
   set its access mode to **Request only**, and select **Save changes**.
2. Open **Entitlements**, choose **Grants**, and select **New grant**.
3. In **Subject**, choose the person. In **Resource**, choose the MCP server.
4. In **Cost center**, choose Research, or leave the subject's default.
5. Leave the call amounts empty to add no limit of the grant's own, or enter a call rate or a
   call quota. MCP servers are limited by calls, not tokens.
6. Select **Grant access**.

A message confirms that the grant is saved and that API Management is unchanged. To send the grant
to the gateway:

7. Open **MCPs**, choose **Published MCP servers**, and select the server.
8. Select **Review changes**. The review lists the grant under **MCP access changes**.
9. Select **Apply all pending changes**.

## 5. Verify sign-in discovery

A finished apply confirms that the resources were written. It doesn't confirm that clients can
discover how to sign in. Check that with any HTTP client, using the published **Server URL**:

1. Send a request with no credentials to `https://<gateway-host>/<api-path>/mcp`. It must return
   `401` with a `WWW-Authenticate` header whose `resource_metadata` value is
   `https://<gateway-host>/.well-known/oauth-protected-resource/<api-path>/mcp`.
2. Fetch that `resource_metadata` URL with no credentials. It must return `200`, and the
   `resource` in its JSON must match the server URL.
3. Send a request with a deliberately invalid bearer token. It must return `401` with
   `error="invalid_token"` and the same metadata URL.

If any of these fails, don't hand the server to people. Review a fresh plan and apply it again.
See [Verify OAuth discovery after applying](../publish-mcp-servers.md#verify-oauth-discovery-after-applying).
For a non-production server whose tools include `echo` and `add`, `scripts\verify_mcp_access.py`
runs these checks and a real tool call. See [Verification](../verification.md).

## 6. Connect from VS Code

The person does this part.

1. In the portal, open **My access**, select the server and its grant, and select
   **Connection details**. The **VS Code** section holds the entry to copy.
2. Add the entry to `.vscode/mcp.json`:

   ```json
   {
     "servers": {
       "mosaic-example": {
         "type": "http",
         "url": "https://<gateway-host>/<api-path>/mcp"
       }
     }
   }
   ```

3. Let VS Code connect. It receives the gateway's `401`, reads the discovery document, and asks
   the person to sign in to the tenant the document names.
4. Sign in. VS Code then connects with the person's token, and the server's tools are available.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| The publish dialog shows **Not publishable** | The server's URL doesn't end in `/mcp` or has a query string, or its transport or protocol version isn't one MOSAIC publishes. Register it by its streamable HTTP URL. See [The backend URL](../publish-mcp-servers.md#the-backend-url). |
| **Environment rules block this publication** | The gateway's environment and the server's aren't allowed together. See [Environment rules](../publish-mcp-servers.md#environment-rules). |
| Sign-in shows **Need admin approval** | VS Code's sign-in client has no consent for `api://<model-runtime-client-id>/Mcp.Invoke`. An administrator consents that scope for the client. MOSAIC doesn't grant consent when it saves a grant. |
| `403` with `insufficient_scope` | The token is valid but matches no applied grant. Check that the grant was applied (step 4), that the token carries `Mcp.Invoke`, and, for a custom cost center, that the token carries the center's group. |
| `403` **Access unavailable** | The last apply failed, the publication isn't applied, or the server was unpublished. Review the publication and apply again. |
| Tools stop partway through a response | API Management diagnostics are buffering response bodies. Set response-body logging to 0 bytes for MCP APIs. See [Diagnostics warning](../publish-mcp-servers.md#diagnostics-warning). |

## Variations

- **Azure Government:** a Government server takes subscription keys only, and a commercial Entra
  token can't authorize a call. Give the person a direct grant under a cost center that allows
  keys, and apply it. MOSAIC then issues the grant's key. The person reveals it under **My access**
  and sends it in the `Ocp-Apim-Subscription-Key` header, with no `Authorization` header. In
  `.vscode/mcp.json`, set the header from a password input, so the key isn't saved in the file:
  `"headers": { "Ocp-Apim-Subscription-Key": "${input:mosaic-government-key}" }`. Skip step 5,
  because a key-only server advertises no OAuth metadata. The full entry is in
  [Azure Government: subscription keys only](../connect-to-mcp-servers.md#azure-government-subscription-keys-only).
- **A whole team:** under a custom cost center such as Research, set the server's access mode to
  **Automatic** instead of **Request only**, then review and apply. Every member of the cost
  center's Entra group then gets the server through one group grant that MOSAIC manages. A grant
  you create yourself for a security group is accepted only under General. See
  [Security groups](../connect-to-mcp-servers.md#security-groups) and
  [Set up a cost center for a team](cost-center-for-a-team.md).
- **An application or an agent:** it requests `api://<model-runtime-client-id>/.default` and needs
  the `Mcp.Invoke.Application` app role. See [Agent identities](../connect-to-mcp-servers.md#agent-identities)
  and [Give an application or an agent access to a model](app-or-agent-access.md).
- **A server whose tools call models:** name the application it calls models as, under
  **Calls models as**. See [MCP servers that call models](../mcp-servers-that-call-models.md).

## Good to know

- Saving a grant never changes the gateway. Each new, changed or revoked grant takes effect only
  after you review and apply the server's plan again.
- The gateway removes the caller's credentials before it forwards a call. The server never
  receives the person's token.
- A person who holds the server under several cost centers names the one to charge with the
  `x-mosaic-cost-center` header. See [Cost centers](../connect-to-mcp-servers.md#cost-centers).

The full reference is [Publish MCP servers through API Management](../publish-mcp-servers.md) and
[Connect to MCP servers published through MOSAIC](../connect-to-mcp-servers.md).
