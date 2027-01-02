# Screenshot gallery

[Documentation](README.md) | [MOSAIC](../README.md)

The [README](../README.md#screenshots) keeps a short selection; this is the complete gallery.

- [Light and dark](#light-and-dark)
- [Administrator console](#administrator-console)
- [End-user portal](#end-user-portal)


These show the administrator console (`apps/web`) and the end-user portal (`apps/portal`) running
against a fictional Contoso estate that [`scripts/screenshots`](../scripts/screenshots) seeds
locally, not a real tenant; most console views therefore report **Local mode**. The User-only
handoff uses the real access component with an isolated fictional sign-in/role fixture, not a live
Entra session. Directory data,
Graph permission claims, and verification results are simulated to illustrate Entra-backed
workflows; they are not live connectivity evidence. Normal local-authentication deployments
cannot perform Graph lookups. Endpoint URLs, host
and resource names, tenant and object IDs, MOSAIC record IDs, and keys are blurred. When the UI
changes, regenerate them and update their descriptions as described in
[screenshot maintenance](screenshots.md).

## Light and dark

The mosaic-tile mark tops a compact navigation rail in both apps, which expands to show labels.
Section menus separate administrative workflows; the portal opens on Usage & cost, with
model-first lists and accessible detail drawers that leave the page layout in place.

Both apps follow the operating system's light or dark setting. The rail's appearance menu pins
**Light**, **Dark**, or **System**, or switches to a person's own **Custom** colors. An
administrator can replace the light and dark colors for everyone in **Settings > Appearance**.

<table>
  <tr>
    <th width="50%">Light</th>
    <th width="50%">Dark</th>
  </tr>
  <tr>
    <td><img src="images/screenshots/console-dashboard-light.png" alt="The console overview in the light theme"></td>
    <td><img src="images/screenshots/console-dashboard-dark.png" alt="The console overview in the dark theme"></td>
  </tr>
  <tr>
    <td colspan="2"><b>Console overview.</b> Pending requests and registered identity counts open
    their sections. One request figure leads the week's usage beside its daily graph; cost and
    forecast, telemetry freshness, rankings, budgets, pools needing attention, and environment
    inventory summarize the fictional estate.</td>
  </tr>
  <tr>
    <td><img src="images/screenshots/portal-catalog-light.png" alt="The portal catalog in the light theme"></td>
    <td><img src="images/screenshots/portal-catalog-dark.png" alt="The portal catalog in the dark theme"></td>
  </tr>
  <tr>
    <td colspan="2"><b>Portal catalog.</b> Model-first rows group known offerings and show their
    clouds, environments, and existing access. Search and cloud/environment/cost-center/type filters narrow the list;
    access options open in an overlay drawer without rearranging the catalog.</td>
  </tr>
  <tr>
    <td><img src="images/screenshots/console-appearance.png" alt="Settings Appearance in a person's custom coral palette, with six color fields, a live preview, and contrast results"></td>
    <td><img src="images/screenshots/portal-custom-colors.png" alt="The portal's custom colors dialog with a draft teal palette, its preview, and contrast results"></td>
  </tr>
  <tr>
    <td><b>Custom colors, console.</b> Choose six colors and see a preview and each text pair's
    contrast before saving; here a person's saved palette recolors the whole console. The same page
    sets the organization's light and dark colors.</td>
    <td><b>Custom colors, portal.</b> Portal users reach the same editor from the account menu.
    This draft is never saved, so the catalog behind it keeps the built-in colors.</td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-government-connection.png" alt="A Government model grant with its AzGov cloud, Production environment, shared cost center, and subscription-key connection details">
      <p><b>Government key access.</b> The exact Government offering shows its cloud, environment,
      cost center, and applied key-only access. Connection details keep key reveal explicit and
      show how to call that offering without commercial Entra authentication.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-azure-connections.png" alt="Settings Azure connections with separate Commercial host identity and Government service-principal connection, authentication status and management actions">
      <p><b>Azure connections.</b> Manage the separate identities used for Commercial and
      Government resources, test authentication, and replace a write-only secret. Cloud is
      independent of environment classification.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-government-gateway.png" alt="A Government gateway overview with a separate AzGov cloud badge, Production environment, management connection, and inventory">
      <p><b>Government gateway.</b> Inspect a Government APIM service through its selected
      management connection while keeping its cloud and environment distinct. The same reviewed
      management controls govern its model and tool publications.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-government-mcp-connection.png" alt="A Government MCP grant's key-only connection details and custom-header client configuration">
      <p><b>Government MCP connection.</b> An applied Government tool grant uses its own
      subscription key rather than commercial OAuth discovery. Connection details show
      compatible custom-header client configuration without revealing the key automatically.</p>
    </td>
  </tr>
</table>

## Administrator console

### Gateway policy capability feedback

<img src="images/screenshots/console-gateway-limit-refusal.png" width="720" alt="A retained new-grant draft with separate grant-limit and shared-publication-safeguard refusals for historical unverified embeddings">

**Gateway policy capability refusal.** The summary identifies the limit and shared safeguard
that cannot be enforced, with field, gateway, and policy recovery and a retained draft. Historical
embeddings remain disabled read-only intent, not current save or enforcement proof.

### Portal handoff for end users

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-portal-handoff-light.png" alt="A User-only console access explanation beside a primary link to the end-user portal in the light theme">
      <p><b>User-only handoff, light.</b> An account without the Admin role sees one explanation
      and a separate portal destination instead of administrator navigation. Open the portal
      deliberately, or sign out; the link does not grant access.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-portal-handoff-dark.png" alt="The same User-only portal destination and sign-out controls in the dark theme">
      <p><b>User-only handoff, dark.</b> The same role boundary, portal action, and sign-out recovery
      follow the dark theme. The portal checks access separately and may ask the person to sign in.</p>
    </td>
  </tr>
</table>

### Estate administration

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-gateways.png" alt="A self-hosted gateway under its parent APIM service, with the calls and tokens it reported in the last 30 days, and a published model open to callers with all five checks confirmed">
      <p><b>Self-hosted gateways.</b> See what each runtime reported, its local address and image, and
      how far every publication on it has been proven. The
      <a href="images/screenshots/console-self-hosted-usage-setup.png">guided setup</a> picks where to
      count its calls from, and checks that they arrive.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-publication-review.png" alt="The first review of a model published to a self-hosted gateway: stage one, attached closed, with five checks not proven">
      <p><b>Self-hosted publication review.</b> Attach an API while the runtime refuses everyone, and
      see what has to be proven before anyone can call it. At
      <a href="images/screenshots/console-self-hosted-publication-review-narrow.png">narrow widths</a>,
      the stages and association steps stack. The
      <a href="images/screenshots/console-self-hosted-mcp-review.png">MCP server review</a>
      adds OAuth discovery.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-qualifying.png" alt="A review in the qualifying stage: local ingress and topology confirmed, and Apply allowed for the administrator's own grant only">
      <p><b>Proving a runtime.</b> With its address and replica confirmed, the administrator can
      apply their own grant and measure real calls. Nobody else can be let in yet.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-verified.png" alt="A review in the open stage, dark theme: all five checks confirmed with the day each was measured and expires">
      <p><b>Opening a proven runtime.</b> Every check is confirmed, with the day it was measured and
      the day it expires, so a colleague's grant can be applied. The proof runs shown are fictional.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-retire.png" alt="Retiring a self-hosted gateway in five steps: everyone's access is off, and the second step reports that the gateway no longer exists, with what MOSAIC knows and can't see">
      <p><b>Retire a gateway.</b> Take everything off a self-hosted gateway and remove it from MOSAIC, even
      if it no longer exists. One page has every step in order.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-retire-wait.png" alt="The same page after the report: a wait with the time it ends, and Unpublish not available until then">
      <p><b>Waiting before you unpublish.</b> Once a gateway is reported as gone, see when you can
      unpublish what's on it. You can leave and come back, and the page keeps its place.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-self-hosted.png" alt="The Self-hosted tab of the Register model endpoint editor, with a fictional vLLM server, its gateway, and its exact address approved">
      <p><b>Register a self-hosted model.</b> Give the address of a vLLM or NVIDIA NIM
      server on your own network, and approve that one address for one self-hosted gateway.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-self-hosted-model-review.png" alt="A review of a model on a self-hosted server, with the approved address, how the gateway signs in, and checks that are not proven yet">
      <p><b>Self-hosted model review.</b> See which address the gateway may call, how it
      signs in to the server, and what has to be proven before Apply opens.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-gateways.png" alt="A compact registered-gateway list beside the selected gateway's overview and inventory counts">
      <p><b>Gateways.</b> A compact list selects an existing API Management service and opens its
      overview in the same workspace. The selected gateway shows its cloud, environment, read/manage mode,
      inventory counts, and service details.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-gateway-overview.png" alt="A gateway overview with inventory counts and service details">
      <p><b>Gateway overview.</b> One gateway at a glance: its AI APIs, operations, MCP servers,
      access paths, and policy rules, with its environment, mode, and service details. The section
      menu opens its read-only APIM inventory, separately from MOSAIC-managed actions.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-gateway-apis.png" alt="A gateway's APIs described in plain language with their operations">
      <p><b>APIs and endpoints.</b> Each API on a gateway described in plain language: the
      backend it points at, what it exposes, the policies that govern it, and its operations.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-models.png" alt="A compact published-model list beside selected publication details, saved catalog summary, and edit action">
      <p><b>Models.</b> A compact publication list opens the selected model's gateway state,
      API path, access state, and catalog summary with an explicit summary editor. Publishing changes APIM only when a reviewed plan is
      applied, and only on a gateway in manage mode.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-catalog-summary-review.png" alt="The catalog summary Review step with saved and draft text, unchanged access settings, and an exact-offering portal preview">
      <p><b>Review catalog copy.</b> Compare saved and draft summary text and read its portal
      preview before explicitly saving. This changes only the exact offering's catalog copy,
      not its visibility, grants, or gateway publishing.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-key-endpoint.png" alt="The full-workspace Register model endpoint editor on its API key tab, with a masked key and two declared deployments">
      <p><b>Register with an API key.</b> When MOSAIC can't reach a resource with its managed
      identity, such as a Foundry project in another tenant, an administrator gives its URL and its
      API key, which MOSAIC keeps in its own Key Vault, and declares the deployments to publish with
      the API each one takes.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-key-endpoint.png" alt="A key-authenticated endpoint's dated access evidence, with Replace API key, and its declared deployments">
      <p><b>Endpoint reached with an API key.</b> MOSAIC shows that the endpoint accepts the key it
      keeps, whether each gateway can read the key itself, and the deployments declared for
      publishing. An administrator can replace the key without ever seeing it again.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-bedrock.png" alt="Bedrock registration that asks which gateways will call the endpoint, with four Guided release stages and guidance on short-term keys">
      <p><b>Register Bedrock.</b> Choose which gateways will call the endpoint, then save it and its
      declared models without calling AWS. Registration is separate from reviewed publication,
      access grants and usable connections.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-bedrock-government.png" alt="Bedrock registration for Azure Government gateways, with a notice that requests leave Azure Government for AWS GovCloud, a connection, and a Key Vault secret instead of a pasted key">
      <p><b>Register Bedrock for Azure Government.</b> The form names the AWS region
      prompts go to. The key stays in an Azure Government Key Vault, which the gateway reads and
      MOSAIC doesn't.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-anthropic.png" alt="The Anthropic API tab of the Register model endpoint editor, asking which gateways will call the endpoint, with a masked key, two Claude model IDs and a switch to require US processing">
      <p><b>Register the Anthropic API.</b> To serve Claude directly from Anthropic, an administrator
      pastes a key, lists the model IDs, and decides whether requests must be processed in the United
      States. Saving calls nobody and publishes nothing.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-anthropic-endpoint.png" alt="A Claude endpoint's page with a Check key button, US processing required, and a key that has not been checked yet">
      <p><b>Anthropic API endpoint.</b> MOSAIC sends the key to Anthropic only when an administrator
      asks, and says until <b>Check key</b> is chosen that it hasn't been checked. US processing is
      changed here too.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-register-anthropic-keyless.png" alt="The Anthropic API tab with signing in without a key chosen, the IDs of a sign-in rule, and a list of gateways with one ticked">
      <p><b>Sign in to Anthropic without a key.</b> The gateway uses its own Azure identity. An
      administrator gives the ID of their sign-in rule at Anthropic, and ticks the gateways it covers.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-anthropic-government.png" alt="Anthropic API registration for Azure Government gateways, with a notice that requests leave Azure Government, a connection, and a Key Vault secret instead of a pasted key">
      <p><b>Register the Anthropic API for Azure Government.</b> The form warns that requests leave Azure
      Government and leaves the decision to you. The key stays in an Azure Government Key Vault, which
      the gateway reads and MOSAIC doesn't.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-openai.png" alt="The OpenAI API tab of the Register model endpoint editor, asking which gateways will call the endpoint and how they sign in, with the Europe region, a masked project key and two model IDs">
      <p><b>Register the OpenAI API.</b> Choose the region the key's project is set up for, paste its
      key, and list the model IDs. The form says what OpenAI does with requests in that region.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-register-openai-mobile.png" alt="The OpenAI API registration form at 390 pixels in dark mode">
      <p><b>Register the OpenAI API on a phone.</b> The same region, key and model fields in one column.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-register-openai-keyless.png" alt="The OpenAI API tab with signing in without a key chosen, the ID of an identity provider, and a list of gateways with one ticked and its service account ID beside it">
      <p><b>Sign in to OpenAI without a key.</b> The gateway uses its own Azure identity. An administrator
      ticks each gateway that has a mapping at OpenAI, and gives the service account it signs in as.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-model-list-turn-on.png" alt="A dialog asking whether to let MOSAIC read Anthropic's model list, saying what is sent, what is kept, and that it is never sent on a schedule">
      <p><b>Read a provider's model list.</b> It's off for each endpoint until an administrator reads what
      is sent and kept, and turns it on.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-model-list.png" alt="Table of Claude models labelled as listed by Anthropic, some of them declared by you as well, with one new model and one with a retirement date">
      <p><b>Listed and declared models.</b> See which models the provider lists and which you declared,
      what is new, and what is being retired.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bedrock-key.png" alt="A Bedrock endpoint's API key section with Renew automatically on, the time the key ends, and five proofs of where it has got to">
      <p><b>Bedrock API key.</b> See when a key ends, have MOSAIC renew it from an AWS role, and follow a
      new key from AWS to the gateway.</p>
    </td>
    <td width="50%" valign="top"></td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bedrock-model-list-turn-on.png" alt="A dialog asking whether to let MOSAIC read AWS's model list, naming the AWS role, what is kept, and the two read-only permissions to add in AWS">
      <p><b>Read AWS's model list.</b> For Bedrock, MOSAIC signs in to the AWS role that renews the
      endpoint's key, and sends no API key. The page has the permissions to add.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bedrock-model-list.png" alt="Table of Anthropic models that AWS lists, one open to show its inference profiles, with one new model and one that stops working on a set day">
      <p><b>Models AWS lists.</b> See which models AWS offers in the endpoint's region, when each stops
      working, and which inference profiles reach it.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-vertex.png" alt="The Google Vertex AI registration form, with a warning that data leaves Azure">
      <p><b>Register Google Vertex AI.</b> Enter the Google project and sign-in
      settings for Gemini. Registering saves them without contacting Google or giving anyone access.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-register-custom-chat.png" alt="The OpenAI-compatible registration form, asking which gateways will call the endpoint, with an address, a Key Vault secret and an exact model ID">
      <p><b>Register an OpenAI-compatible endpoint.</b> Give a provider's address, the Key
      Vault secret that holds its key, and the exact model IDs. The page warns that data leaves Azure.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-register-vertex-mobile.png" alt="The Google Vertex AI registration form at 390 pixels in dark mode">
      <p><b>Register on a phone.</b> The same four steps, warning and fields in one column.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-vertex-review.png" alt="A Vertex AI publish review listing three gateway checks that are not proven, with Apply turned off">
      <p><b>See what Apply is waiting for.</b> The review lists each gateway check and
      its state, where calls would go, and the saved settings. Apply stays off until every check is
      proven.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-vertex-review-mobile.png" alt="The same Vertex AI review at 390 pixels in dark mode">
      <p><b>Review on a phone.</b> The same checks, warnings and settings in one column.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-compatible-release.png" alt="A publish review for an OpenAI-compatible model, starting with a warning that data leaves Azure">
      <p><b>Review an OpenAI-compatible model.</b> The review starts with where the data goes and how
      the key is protected, then lists what Apply would change.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bedrock-release.png" alt="A fictional Bedrock publication in the full-workspace Guided release review before explicit Apply">
      <p><b>Review Bedrock publication.</b> Inspect pending gateway changes beside the release
      boundaries and native Messages guidance. Only Apply reviewed plan changes the gateway.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bedrock-release-mobile.png" alt="The same fictional Bedrock Guided release review stacked at a mobile width in dark mode">
      <p><b>Review on mobile.</b> The same release stages and explicit Apply action remain available
      in a stacked workspace; this fictional review does not grant caller access.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <a id="endpoint-evidence"></a>
      <img src="images/screenshots/console-endpoint-evidence.png" alt="Inline unconfirmed endpoint URL and provider labels beside a dated, out-of-date access check">
      <p><b>Endpoint facts and saved access evidence.</b> See which details MOSAIC has not
      confirmed and when an access result was recorded under older readiness rules. Rechecking
      is explicit; historical role advice is not presented as a current recommendation.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <a id="deployment-readiness"></a>
      <img src="images/screenshots/console-deployment-readiness.png" alt="Endpoint deployment readiness showing verified inventory read, missing account deployment write, and unverified subscription quota access">
      <p><b>Deployment readiness.</b> See which identity needs permission and whether it belongs on
      the Azure account or subscription. An unverified quota read does not mean quota is exhausted.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <a id="model-discovery"></a>
      <img src="images/screenshots/console-model-discovery.png" alt="Table of exact model versions with columns for change, provider catalog, Azure deployment, publication, caller access and draft">
      <p><b>Discover model changes.</b> See which exact versions are new, changed or gone from an
      Azure account, and how far each has got: listed, deployed, published, or callable.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-model-discovery-government.png" alt="Model versions from an Azure Government account, with a new version open and its evidence naming the region and Azure Government">
      <p><b>Discover changes in Azure Government.</b> Read an Azure Government account's catalog
      through its own connection, and see which cloud each version was read from.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-model-discovery-draft.png" alt="An expanded model version with its onboarding draft: environment, gateway, ticked cost centers including General, and a bar saying the draft is saved">
      <p><b>Draft a rollout.</b> Record the environment, gateway and any number of cost centers
      meant for a version. Saving a draft doesn't deploy, publish, or grant access.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-model-classes.png" alt="The Classes section: a list of every model with its gateway or pool, provider and class, suggestions for two that have none, and a list of classes with how many models each has">
      <p><b>Model classes.</b> Give every model a class, such as Frontier or Small, from one list. Models
      without one come first, and you can take every suggestion at once and save once.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <a id="new-models"></a>
      <img src="images/screenshots/console-new-models.png" alt="The New models section with a list of models and their status, and one model's plan: what will happen, Approve and deploy, the checks behind it, an AI summary and its history">
      <p><b>New models.</b> See what your Azure accounts newly list and what happened to each one. Read
      a plan in sentences and approve it: MOSAIC checks it again, deploys the model and publishes it.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-new-model-stopped.png" alt="A new model whose automatic policy stopped because the price list has no price for it, with its plan waiting for approval">
      <p><b>Automation that stops when unsure.</b> A policy deploys without asking only inside its
      limits. This model has no price, so its plan waits for a person and says why.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-onboarding-policies.png" alt="An onboarding policy in plain sentences: when it applies, the endpoint, how it deploys and publishes, whether it asks first, and its safety limits">
      <p><b>Onboarding policies.</b> Read what MOSAIC does about new models, in plain sentences, and see
      which policies ask first.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-onboarding-policy-limits.png" alt="The Safety limits pop-up of an onboarding policy: production, hours, waiting time, deployments in 30 days, and cost ceilings">
      <p><b>Safety limits.</b> Set when a policy may deploy without asking: environment, hours, how long
      to wait, how many, and the most a model may cost.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-deploy-model.png" alt="The Azure model deployment workspace showing deployment readiness, management opt-in, model version, and verified quota">
      <p><b>Deploy an Azure model.</b> Query an existing account's live model catalogue and configure
      a new deployment, with explicit management opt-in, native Azure capacity, and verified quota.
      Registration and deployment are connected without automatically publishing a model.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-deploy-model-review.png" alt="Azure model deployment review showing the target account, exact model version, configuration, quota, billing warnings, and explicit Deploy to Azure action">
      <p><b>Review before Azure creation.</b> Inspect the exact account, model version, deployment
      type, capacity, and billing implications before deploying. Successful provisioning refreshes
      inventory; uncertain operations and failed refreshes have separate recovery actions.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pools.png" alt="A compact model-pool list beside the selected published pool's overview, readiness, and routing settings">
      <p><b>Model pools.</b> A compact list opens a pool's overview, showing its gateway, routing,
      publication state, and readiness. Suggestions are a separate destination for models deployed
      on multiple reachable endpoints without a pool.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pool-detail.png" alt="A breaker pool's public model summaries and private deployments, regions, weights, readiness, and drain switches">
      <p><b>A model pool.</b> Each model's public catalog summary and edit action stay separate
      from its private deployments, regions, capacity, readiness, weights, and drain controls.
      Compact navigation rails leave room for both models in the selected section.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pool-access.png" alt="A governed pool's Access and connection section, with key and Entra sign-in switches, saved and applied authentication, grants and pooled quotas, and a redacted connection example">
      <p><b>Who can call a pool.</b> A governed pool admits only callers granted one of its models,
      each charging a cost center and signing in with their own key or a Microsoft Entra token. The
      card lists the grants in force, their limits, and each cost center's pooled quota.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pool-health.png" alt="A breaker pool's Health card for the last 24 hours, with each Claude model's calls, successes, unavailable calls, and retries, and how each regional deployment answered, including throttled attempts and breaker trips">
      <p><b>Pool health.</b> How the gateway's calls to each model ended, and how each deployment
      answered them, read from the traces the pool's policy writes to the gateway's logs. An
      administrator sees which region throttles or trips its breaker, and how often the pool retried
      elsewhere.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pool-editor.png" alt="The full-workspace Create a model pool editor on its Models step, with declared models and deployment controls">
      <p><b>Create a pool.</b> A suggestion opens the pool editor with the model and every
      deployment the gateway can use already chosen. An administrator names the model for callers
      and for the portal, weights or drains each deployment, and reviews the pool's routing and
      limits before saving it.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pool-fallback.png" alt="The pool editor's Models step for a fallback chain, with Claude Haiku 4.5's deployments in tier 1, Claude Sonnet 4.5's in tier 2, and a Fall back to control below them">
      <p><b>Fallback chain.</b> A fallback pool tries one model's deployments first, then each later
      tier's model when every tier before it is throttled or failing. An administrator adds, orders,
      and removes the models in the chain, and each response names the model that answered.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-endpoint-pools.png" alt="A selected endpoint's Used by pools card listing two Claude pools, their gateways, deployment dependencies, and publication state">
      <p><b>Pools on an endpoint.</b> The selected endpoint lists every pool that uses it and the
      deployments each pool depends on. Before removing an endpoint or a
      deployment, an administrator can see which pools would lose it.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-mcps.png" alt="A published MCP server selected beside a compact list, with its gateway state, tools, tags, and model-calling identity">
      <p><b>MCP servers.</b> Selected server details show gateway state, tools, and the
      model-calling identity, with separate sections for imported and registered
      servers. MOSAIC reads what a server offers and never calls a tool.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-apis.png" alt="An ordinary API selected beside a compact list, with its description, owning team, key requirement, and the keys that already reach it">
      <p><b>APIs.</b> The ordinary APIs an administrator put on record, next to models and MCP servers.
      Each shows what it's for, who owns it, whether callers need a key, and the keys issued in API
      Management that already reach it.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-api-detail.png" alt="An API marked No key required, with a sentence about who can call it and its operations and technical details opened">
      <p><b>An API without a key.</b> When an API asks for no key, its page says so and what that
      means. Its operations and API Management details open when they're needed.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-api-adopt.png" alt="The import workspace with one ordinary API ticked, three already imported, and two marked Managed under Models">
      <p><b>Import ordinary APIs.</b> An administrator picks the APIs to put on record. One that's already
      managed as a model or an MCP server can't be picked, and importing changes nothing in Azure.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-identity.png" alt="An Agents workbench with a compact selectable identity list and selected identity details">
      <p><b>Identity.</b> The people, agents, applications, and security groups MOSAIC references
      by Entra object ID, each in its own section, separately from MOSAIC-local groups. A compact
      list opens the selected identity's defaults, verification state, and actions.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-directory-picker.png" alt="The full-workspace Add agent editor with directory results, a selected identity, and a separate Add action">
      <p><b>Directory picker.</b> <b>Add agent</b> in the Agents section searches Microsoft Entra for
      agents; the same picker finds people, security groups, applications, and managed identities.
      Select a result and review its default cost center before explicitly adding a MOSAIC reference.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-security-group-members.png" alt="A selected security group's detail workspace with members loaded from Microsoft Graph">
      <p><b>Security group members.</b> A recorded Entra security group shows its read-only
      Microsoft Graph member list. MOSAIC can show which members are also recorded locally for
      direct grants.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-directory-verification.png" alt="An explicit complete-group read with group-scoped status, timestamps, and diagnostic freshness, separate from the member preview">
      <p><b>Complete group-read verification.</b> An explicit check shows a selected Entra group's
      complete-read result, scope, and freshness, illustrated here with a simulated Graph response. This process-local
      diagnostic does not grant access or replace owner eligibility.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-people-search.png" alt="The full-workspace Add person editor with a selected Entra search result and explicit Add action">
      <p><b>Find a person.</b> Search Microsoft Entra instead of copying object IDs into a form.
      Select an identity, review the local default, and add it without creating or changing an Entra account.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-identity-detail.png" alt="A selected agent's overview and local defaults beside the compact identity list">
      <p><b>Identity details.</b> A generous detail workspace shows the selected identity's overview
      and local defaults. Editing takes over the workspace, and leaving protects unsaved drafts.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-entitlements.png" alt="A compact grant list beside selected grant limits, desired and applied state, and binding details">
      <p><b>Entitlements.</b> A compact grant list opens the selected caller's resource, cost center,
      limits, desired and applied state, and APIM binding. Filters narrow the list; gateway
      enforcement changes only through a reviewed apply.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-overlapping-grants.png" alt="Overlapping grants showing which grant applies, each grant's limits, and links to the grants">
      <p><b>Overlapping grants.</b> MOSAIC explains when multiple grants under one cost center
      can reach the same caller on the same resource, with each grant's limits and a link to it.
      Direct grants win over group grants, and the most generous security-group grant wins among
      groups.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <a id="grant-call-quota"></a>
      <img src="images/screenshots/console-grant-call-quota.png" alt="Full-workspace grant editing with separate call-rate and Weekly call-quota fields beside a saved-versus-proposed decision summary">
      <p><b>Call-quota authoring.</b> Set or remove an absolute call allowance and calendar period
      beside the independent call rate in the grant editor. The decision summary compares saved
      or inherited limits with the draft; saving intent still needs a separate reviewed gateway apply.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-centers.png" alt="A selectable cost-center list and selected center detail, with a separate New cost center action">
      <p><b>Cost centers.</b> A compact list selects a charge scope and shows its setup state,
      responsible contacts, and key setting, with members, access, and budget in their own sections. General is the explicit
      exception to custom centers' group requirement.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-center-detail.png" alt="A cost center's direct Entra members, with a form that adds one to its Entra group">
      <p><b>Cost center members.</b> Add or remove real direct Entra relationships rather than
      editing a MOSAIC-local roster.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-cost-center-attribution.png" alt="The Attribution tab: what the cost center header does, the order of cost centers, priorities for a person and a group, exceptions, and a check of who pays for one caller">
      <p><b>Who pays without the header.</b> One tab decides where a call that names no cost center is
      charged: whether the header is optional, the order of cost centers, priorities for people and
      groups, and exceptions. <b>Who pays?</b> says what the gateway does for one caller, and why.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-tags.png" alt="The Tags tab with fictional tags read from the token and set by hand, and the form for a new Region tag filled in">
      <p><b>Tags.</b> Label calls with what your organization already knows, such as
      department or project, read from the caller's token or set by hand. A tag never changes who gets in or who pays.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-tags.png" alt="Analytics split by the Department tag, with calls, tokens and cost for each value">
      <p><b>Usage by tag.</b> Compare calls, tokens and cost for each value of one tag, and
      see which calls have no value.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-center-access.png" alt="A cost center's exact-resource access definitions with Automatic GPT-4o mini chat access, allowance, and saved caller settings">
      <p><b>Cost-center resource access.</b> Inspect Automatic, Request-only, or Not available
      access for each exact model, pool model, or MCP offering. Automatic uses one stable group
      grant per offering; saving configuration still requires a reviewed gateway apply.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-center-setup.png" alt="An approved Knowledge Engineering cost center awaiting dedicated Entra security-group setup">
      <p><b>Finish group setup.</b> An approved center stays unusable until an eligible,
      exclusive Entra group is verified. Attach an existing group, create one with optional
      consent, or retain the explicit Setup required state.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-cost-center-new-models.png" alt="A cost center's New models section: a switch, one model waiting for approval, two rules edited in a table, and a preview of what they would do with today's models">
      <p><b>A cost center's rules for new models.</b> Say once what happens when a model of a class is new:
      who gets it, with which limits, and whether someone is asked. The preview runs them on today's models.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-new-models-waiting.png" alt="New models waiting for approval, one row for each model and cost center, with one open to show why it waits and what it costs">
      <p><b>New models waiting for approval.</b> See who would get each new model and its limits, and
      approve or dismiss it. Details say why it waits.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-new-model-settings.png" alt="The New models settings: a switch that holds new models, two switches that aren't available yet, and what a rule may do with each class">
      <p><b>What rules may do.</b> Turn on holding new models, and set the most any cost center's rule may do
      with each class.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-cost-center-request-review.png" alt="Cost-center request review with the submitted proposal, optional group suggestion, explicit group-setup choices, and deferred setup">
      <p><b>Review a cost-center request.</b> Review the submitted purpose and optional group
      suggestion, then choose the center's setup and whether to add its requester. Approval,
      group readiness, real membership, and gateway apply remain separate outcomes.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-mcp-publish.png" alt="An MCP review that says no configuration changes are intended, lists the impact of applying anyway, and keeps technical execution collapsed">
      <p><b>MCP publish review.</b> See whether anything would change, and what applying would still
      do on the gateway, before you choose it. Expand Technical execution for the full target and ordered gateway writes.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics.png" alt="Analytics with request, token, cost, caller, error, and latency figures, a daily trend, and the top models, callers, and cost centers">
      <p><b>Analytics.</b> Real gateway usage rolled up from Log Analytics, filtered by time range,
      cloud, gateway, environment, resource, cost center, and kind of subject. The overview compares
      requests and tokens with the previous period, estimates cost, and ranks the top models,
      callers, and cost centers. Each report has a CSV export.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-cost.png" alt="The Cost section with this month's spend, the month-end forecast, the range's cost, a cost and token trend, and cost by model, consumer, and cost center">
      <p><b>Cost.</b> Estimated spend from MOSAIC's applicable approved/manual/public rates: this month's spend and its month-end
      forecast, the range's cost and trend, and cost by model, consumer, cost center, API, and
      deployment, with a chargeback export that names each row's cost center. Usage MOSAIC can't
      price shows <b>No price</b>, never $0.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pricing.png" alt="The Pricing page listing one GPT-4o version's input, cached-input, and output prices by deployment type and region">
      <p><b>Pricing.</b> Public, manual, and approved billing-derived rates with dated history
      and source evidence. Administrators inspect model and deployment prices, scheduled changes,
      and coverage without changing earlier days unless they explicitly backdate a correction.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-consumers.png" alt="The Consumers section listing people, agents, applications, and security groups with their requests, tokens, grants, resources, last call, and cost">
      <p><b>Consumers.</b> Each person, agent, application, and security group that called a
      governed API, with requests, tokens, grants, resources, when they were last seen, and what
      their calls cost. Below it, model use through MCP servers by person, and the same usage by
      grant, by cost center, and by client application.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-limits.png" alt="The Limits section showing each grant's cost center and its quota and rate-limit use with reached and OK badges">
      <p><b>Grant limits.</b> How close each grant is to its quotas and rate limits, busiest first,
      with its cost center and the calls the gateway throttled or refused for quota. A grant is
      near its limit at 80% and has reached it once the gateway refuses its calls.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-gateway-telemetry.png" alt="A gateway's Telemetry section with readiness checks and the diagnostic state of each governed API">
      <p><b>Gateway telemetry.</b> Whether MOSAIC can measure a gateway's usage: its Azure Monitor
      logger, logs sent to Log Analytics, MOSAIC's read access, API diagnostics, and rollups, with
      the command that fixes a failing check. Administrators can enable API diagnostics on what
      MOSAIC published, refresh now, or backfill from the workspace's retention.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-reliability.png" alt="The Reliability section with successful, throttled, backend 429, and denied counts, a latency histogram, and denials by reason">
      <p><b>Reliability.</b> Successful calls, calls the gateway throttled, 429s from the model
      deployments, and denied calls, with an estimated latency histogram. Denials are broken down by
      reason, such as a caller who isn't signed in or a key the gateway doesn't know.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-environments.png" alt="The environment catalog in Settings with usage counts and one unclassified resource">
      <p><b>Environments.</b> The catalog administrators define in Settings: the built-in
      environments plus custom ones such as Partner, each with a color and a production-class
      flag. Gateways, model endpoints, and MCP servers are each classified into one, and any not
      yet classified wait below with suggestions to review.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-environment-findings.png" alt="Findings where a development gateway routes to production endpoints">
      <p><b>Environment findings.</b> Pairings already in API Management that break the
      environment rules, such as a development gateway routing to production endpoints, with the
      evidence and how confident the match is. Findings are advisory and never block anything.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-unpublish-review.png" alt="An unpublish review explaining gateway removal and operational impact, with a table of grants that lose access">
      <p><b>Unpublish review.</b> Before MOSAIC removes a model from API Management, the
      administrator sees which grants lose access, the cost center each charges, what stops working
      for each, with resource deletions available in Technical execution. Only confirming this review unpublishes it.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-budgets.png" alt="A cost center's budget past its limit and blocked, with the gateway refusing its calls and the emails sent at 80%, at 100%, and when it was blocked, beside the budget's amount, thresholds, recipients, and action">
      <p><b>Budgets.</b> Each cost center can have a monthly budget in dollars across every
      gateway, which emails anyone at 80% and 100% and either lets calls continue or blocks them at
      the gateway. A blocked budget shows each gateway refusing its calls and every email sent this
      month.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-role-budgets.png" alt="A cost center's roles with each person's amounts in dollars and tokens, above a table of people, their role, what they've used, and which one is blocked">
      <p><b>Budgets by role.</b> Beneath its shared budget, a cost center can give each person an
      amount of their own from their role, in dollars or tokens, per day, week or month. The table
      shows who is near, over, or blocked, and a block stops only that person.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-email-settings.png" alt="Notifications Email setup with a Graph sending mailbox, read-only access checks, and the last explicit test result">
      <p><b>Email setup.</b> Configure one Microsoft Graph sending mailbox, check the API's managed
      identity, and send an explicit test. Separate checks explain missing access and how to fix it;
      provider acceptance is not a delivery receipt.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-mcp-model-use.png" alt="The Consumers section's Model use through MCP servers table, listing each person, the MCP server, and the application that called models for them, with requests, tokens, share, and cost, below a count of the references MOSAIC couldn't attribute, by reason">
      <p><b>Model use through MCP servers.</b> The model calls an MCP server's application made for
      each person who called the server, with the application, requests, tokens, and cost, and the
      references MOSAIC couldn't use, by reason. The calls stay the application's own in every
      other figure, so the table adds to no total.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-teams-shared.png" alt="Shared Teams setup with a selected Workflow, a failed secret-access check, corrective instructions, and saved test evidence">
      <p><b>Shared Teams access.</b> Check a Workflow's secret, approved endpoint and notification
      routing without sending a message. Failed checks identify what to correct and who can fix it;
      Workflow execution and channel receipt remain separate checks.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-teams-private.png" alt="Private Teams setup with the saved bot registration, runtime OAuth check, personal installation and opt-in checks, and last synthetic test">
      <p><b>Private Teams access.</b> Check the bot identity, your authenticated installation and
      your channel preferences, then explicitly test your own private chat. Saved results belong
      to your signed-in persona and never redirect private notifications to a shared channel.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-access-requests.png" alt="A request queue beside one request that says who asked for what and that it is waiting for a decision, with its environment, cost center, reason, answers, and Approve and Deny buttons">
      <p><b>Access requests.</b> See who asked for what, why, and what they answered, then approve or
      deny it. IDs and sign-in details are under Technical details, and approved access still has to
      be applied to the gateway.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-model-access-settings.png" alt="A selected published model's authentication settings, desired and applied access state, and model-wide review controls">
      <p><b>Model access settings.</b> A dedicated section configures authentication for a
      selected published model, distinct from filtering individual grants. Review includes all
      saved grants and settings for that model and does not apply them automatically.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-access-request-approval.png" alt="Full-workspace approval of an unknown requester with the initial registration label separated from captured sign-in identity and grant limits">
      <p><b>Unknown requester approval.</b> Review the proposed initial label, captured sign-in
      identity and distinct rate/calendar quota limits before registering an unknown requester. Approval saves a grant
      without activating gateway access or changing an existing principal's label.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-analytics-filters.png" alt="A grouped Analytics Filters popover with draft controls, Apply filters, Reset, and Close filters">
      <p><b>Analytics filters.</b> Change the entire report scope in one grouped filter panel and
      apply it once. Dismissing the draft leaves the report and CSV export scope unchanged.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-new-cost-center.png" alt="A full-workspace New cost center editor with Back, creation fields, and Create cost center">
      <p><b>New cost center.</b> Use the full workspace to attach an existing Entra group, create
      one with separately consented permissions, or save an unusable setup-required center for
      later. Back protects unsaved changes.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-request-notifications.png" alt="The pending-approvals popover with requester names, requested resources, and exact review links, separate from the unread notification inbox">
      <p><b>Pending approvals.</b> Each pending request uses the registered label or captured
      sign-in name, separates resource and time, and opens that exact request for review. This queue is separate from
      the persistent notification inbox and its unread count.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-runtime-configuration.png" alt="Runtime configuration with read-only deployment details, Entra identity and app-registration references, Graph consent with role IDs, and separate complete-group-read diagnostic status">
      <p><b>Runtime configuration.</b> Read-only deployment details show the API managed identity,
      Entra app registrations, and Graph permission role IDs while keeping consent separate from
      complete-group-read verification; the demo's Graph states are simulated. Refresh status, open
      Portal and CLI consent remediation, or choose an Entra group in Identity for an explicit
      check.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-notification-readiness.png" alt="Notification readiness checks with evidence and remediation for storage, always-on hosting, email, public message links, and disabled workers">
      <p><b>Notification readiness.</b> Inspect prerequisite evidence and specific recovery
      guidance for persistence, always-on hosting, email, public message links, and workers.
      Refreshing checks sends no message, and saved configuration is not proof of delivery.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-approval-policy.png" alt="An approval policy with an on/off switch, a warning that the request form changed, and one sentence each for which requests it covers, which answers are OK, what people get, when it runs, and the preview">
      <p><b>Approval policy.</b> Read what a policy covers, which answers it accepts, what it gives
      and when it runs. Edit one part at a time, and turn the policy on when the preview looks right.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-bulk-approval.png" alt="Full-workspace bulk review separating requester labels from captured sign-in identities beside current environment, cost-center, limit, and independent approval controls">
      <p><b>Bulk approval review.</b> Compare requester labels and captured sign-in identity
      with current environment, cost-center and limit facts, including a draft shared calendar call quota and independent inclusion/advisory AI controls.
      Approvals save grant intent; gateway plans still require separate review and apply.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-approval-policy-answers.png" alt="A pop-up listing the request form's questions, each with a switch and the answers marked OK, above a note that the policy can't check typed answers">
      <p><b>Which answers are OK.</b> Switch on the form questions a policy checks and mark the
      answers it accepts. Typed answers can't be checked.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-approval-policy-preview.png" alt="A preview table of waiting requests with who asked, what for, whether the policy would approve it or a person decides, and why">
      <p><b>Policy preview.</b> See what a policy would do with each waiting request, and why,
      before turning it on. The preview approves nothing.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-notification-preferences.png" alt="Personal administrator notification preferences with per-category in-app, email and private Teams cadence controls, digest schedules, and usage thresholds">
      <p><b>Administrator preferences.</b> Choose channels and cadence per event category,
      digest schedules, quiet hours, and usage-alert thresholds. These choices belong only to
      the administrator persona and do not enable an unavailable integration.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-notification-inbox.png" alt="The administrator notification inbox with category and unread filters, selected notification details, read controls, and an exact related-record link">
      <p><b>Administrator inbox.</b> Filter persistent updates, inspect an exact notification,
      and open the related record. Marking an update read does not approve a request or resolve
      an operational issue.</p>
    </td>
  </tr>
</table>

<p>
  <img src="images/screenshots/console-model-change-review.png" width="720" alt="A model review separating the current authentication edit from a previously saved grant, with before and after values and the impact of applying">
</p>
<p><b>Model change review.</b> See the current edit separately from an earlier saved grant, with
before-and-after values and the impact of applying the whole batch. Unchanged settings stay out
of the main review.</p>

### Billing data and rate review

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-billing-data.png" alt="Pricing Billing data with fictional Azure, AWS, GCP and Anthropic source configurations and draft or published billing runs">
      <p><b>Billing data.</b> Connect billing sources or import a completed month's
      USD extraction, then track acquisitions and reviews. Monthly refresh is opt-in and
      prepares drafts only; the fictional connections shown are untested.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-billing-review.png" alt="A fictional billing draft review showing source month, eligible spend, quantities, existing and proposed rates, mapping decisions and publication controls">
      <p><b>Billing rate review.</b> Compare quantity-weighted effective rates and evidence,
      confirm deployment bindings, and review exclusions before publishing. The effective date
      controls when estimates change; backdating can also change historical reports and budgets.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-anthropic-billing.png" alt="The Anthropic billing page with its two ways compared, MOSAIC fetches them chosen, blurred IDs, the setup steps and a monthly schedule">
      <p><b>Anthropic billing figures.</b> Choose between uploading a file and letting MOSAIC fetch the month,
      with what each way lets MOSAIC do at Anthropic. The setup steps and the ID they need are on the page.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-anthropic-billing-edit.png" alt="A saved fictional Anthropic connection being edited, with its organization and workspace fixed and the monthly schedule off">
      <p><b>A saved Anthropic connection.</b> Rename it, change its sign-in rule or turn the monthly fetch on
      or off. Its organization and workspace stay as they were created.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/console-billing-comparison.png" alt="A fictional month of Anthropic's figures beside MOSAIC's, with one model for each thing the comparison can say and one model's figures open">
      <p><b>Anthropic's figures beside MOSAIC's.</b> See, for each Claude model, whether Anthropic's month agrees
      with what MOSAIC measured, and what a difference means. The figures are behind an expander, and nothing
      here changes a price, a report or a budget.</p>
    </td>
  </tr>
</table>

## End-user portal

The portal shares the console's palette, compact rail, frosted top bar, glass panels, and
full-width workspace. Choose Light, Dark, System, or your own Custom colors from the rail's
appearance menu; connection drawers and dialogs remain solid for readability.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-access.png" alt="A model grant with its cost center, environment, limits, and expanded connection details">
      <p><b>My access.</b> Models and servers appear once in a searchable list, with clouds, environments,
      cost centers, and gateway state. Choose an exact grant in the overlay drawer to see its
      limits, attribution, and connection instructions.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-mcp-connection.png" alt="Automatic cost-center MCP access with Entra sign-in and VS Code mcp.json connection details">
      <p><b>MCP connection.</b> Automatic cost-center access shows the server URL, Entra sign-in
      guidance, VS Code <code>mcp.json</code> snippet, and the header that picks the cost center.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-connection-cost-center.png" alt="A grant's cost-center header, a curl sample that sends it with an Entra token, and response headers that report remaining limits">
      <p><b>Choosing a cost center.</b> Each grant names the cost center it charges and the
      <code>x-mosaic-cost-center</code> header that picks it on a call, with a copy-ready curl for a
      Microsoft Entra token and the response headers that say what's left of each limit. The
      information button beside the heading explains the header.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-requests.png" alt="Mixed request kinds with caller-owned recorded v3 governance answers expanded while v4 is active">
      <p><b>My requests.</b> Resource-access, cost-center creation, and membership requests share a typed,
      filterable history with context, status, and caller-owned historical form answers.
      Later form publication does not rewrite submitted answers, and withdrawal requires confirmation.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-cost-center-header.png" alt="A popover beside the Cost center header heading that says the header is optional, which cost center a call without it charges, and why">
      <p><b>What the header does for you.</b> The header is optional. The popover names the cost center
      a call without it charges for this person, says why, and lists how the gateway chooses.</p>
    </td>
    <td width="50%" valign="top"></td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-usage.png" alt="A budget banner and the person's own budget, then measured requests, tokens, errors and throttling, estimated cost, and busiest resource, with a daily trend and the last 24 hours">
      <p><b>Usage &amp; cost.</b> The portal's landing page shows a person's requests, tokens,
      errors, throttling, and estimated cost, measured from gateway logs. Daily trends and the
      last 24 hours show when they used their resources, and anyone with a role sees their own budget.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-usage-resources.png" alt="Usage by granted resource with environment, how it was granted, requests, tokens, estimated cost, and quotas">
      <p><b>Usage by resource.</b> A table shows each grant's requests, tokens, estimated cost
      or <b>No price</b>, and quotas. Scroll it sideways for rate limits and usage tracking.
      Overview and breakdowns share the same period and cloud/resource/environment filters.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-budget-banner.png" alt="My access with a banner saying a cost center the person charges is near its monthly budget, and that its calls will be refused at 100%">
      <p><b>Budget banner.</b> When a cost center the person charges nears, passes, or is blocked
      at its monthly budget, My access and Usage &amp; cost say so, and what happens at 100%. It
      shows the cost center's total against its budget, never anyone's own share.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-pool-connection.png" alt="Claude Sonnet authentication, key controls, the other model covered by its key, and call samples">
      <p><b>Models that share a key.</b> A model's connection drawer names the other models its key
      covers under the same cost center. Authentication instructions and call samples show the
      public model endpoint, never the deployments behind it.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-request-access.png" alt="The catalog with a contextual access request panel for a selected model">
      <p><b>Request access.</b> Open a model's options without shifting the catalog, then choose
      the exact offering and eligible cost center for a request. Configured questions continue
      into a guided form; existing access, pending requests, and Automatic access stay distinct.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-usage-breakdowns.png" alt="Usage breakdowns with aggregate cost-center totals and pooled quotas">
      <p><b>Usage breakdowns.</b> Each cost center shows aggregate monthly totals and pooled
      quotas for resources the person holds, never another person's activity. The same report
      separates model calls an MCP server made on their behalf from their own usage totals.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-notifications.png" alt="A personal notification inbox with request and usage updates, category and unread filters, exact request links, and separate read state">
      <p><b>Personal inbox.</b> Follow request status and attributed usage updates, filter
      unread messages, and open the exact related request or access record. Inbox read state is
      separate from approval and gateway readiness.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-notification-preferences.png" alt="End-user preferences with independent in-app, email, and private Teams choices for each event category">
      <p><b>Personal notification preferences.</b> Choose in-app, email, or private Teams
      cadence separately for each category. External channels and recurring summaries require
      explicit opt-in and ready integrations.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/portal-notification-digests.png" alt="Daily, weekly, and monthly digest schedules with time-zone, delivery-time, quiet-hour, threshold, and repeat-cooldown controls">
      <p><b>Usage summaries and alert timing.</b> Schedule daily, weekly, and monthly summaries
      in your time zone, with quiet hours and configurable threshold reminders. These choices
      change notification timing, not grant quotas or budget enforcement.</p>
    </td>
  </tr>
</table>

### Governance request forms

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-request-form-authoring.png" alt="Form editor with open text, single choice, multiple choice and options to allow custom answers">
      <p><b>Author request questions.</b> Combine open text, single choice, and multiple choice,
      with optional write-ins for either choice type. Set applicability before publishing a version.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-request-form-questions.png" alt="Portal Questions step with a single-choice write-in and two predefined choices selected alongside a write-in">
      <p><b>Answer in the portal.</b> Choose Other instead of a predefined answer for single choice,
      or add it alongside other selections for multiple choice.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-request-form.png" alt="The portal's Review step with fictional answers to the active v4 request form and a separate charged cost center">
      <p><b>Review before requesting.</b> Review the resolved offering, original question help
      and answers without changing charging eligibility or granting access. The final request records the
      reviewed version; a typed charge reference remains informational.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-request-form-review.png" alt="A single approval's Evidence step showing immutable v3 answers after v4 publication">
      <p><b>Read recorded evidence.</b> Review the submitted questions, original help, selected choice
      labels, write-ins and acknowledgments rather than today's form. Grant settings and final confirmation remain
      separate, and approval saves intent rather than applying a gateway plan.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-request-form-bulk.png" alt="Two form-bearing requests in bulk Evidence with separate recorded snapshots and the next Grant settings step">
      <p><b>Keep bulk evidence independent.</b> Review each selected requester's recorded
      questions, help and answers before its independent grant decision. AI does not receive the
      structured answers, and automatic policies leave these requests for a person.</p>
    </td>
  </tr>
</table>

### Cost-center requests and Automatic access

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-approval-queue.png" alt="An approval queue scoped to the reviewer's assigned cost center">
      <p><b>Requests to decide.</b> A cost center's contact finds its membership and resource-access
      requests beside its figures, without entering the administrator console.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-approval-review.png" alt="A center-first request review with recorded answers, decision consequences and a reason field">
      <p><b>Review a request.</b> Read the original answers and record one shared decision. Approving
      resource access saves a grant; it does not apply the gateway plan.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-managed-center.png" alt="A contact's cost center with this month's spend, its shared budget and what is waiting">
      <p><b>A cost center you look after.</b> A contact sees this month's spend and
      forecast, the shared budget, and the requests waiting for them or for an administrator.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-managed-center-usage.png" alt="Spend by day, by caller and by resource for one cost center">
      <p><b>Who and what is spending.</b> Spend by day, then by person, application
      and agent, and by model or MCP server, for this cost center only.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-managed-center-budgets.png" alt="A shared budget, budgets by role with each person's use, and pooled quotas in dark theme">
      <p><b>Budgets and limits.</b> The shared budget, where each person stands against
      their role's budget, and how much of each pooled quota is used.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-change-request.png" alt="A form asking for a larger shared budget, with today's amount, spend and forecast">
      <p><b>Ask for a change.</b> A contact proposes a budget and says why. Nothing changes
      until an administrator approves.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-change-requests.png" alt="One change request waiting for an administrator and one approved and applied">
      <p><b>Follow a change request.</b> Each request shows what was asked, the decision, who made
      it, and whether it has been applied.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-change-request-review.png" alt="An administrator review comparing today's budget with the amount asked for">
      <p><b>Review a budget change.</b> An administrator compares the request with today's budget
      and spend, approves this amount or another, or denies it with a reason.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-my-cost-centers.png" alt="My cost centers with the caller's memberships, General charging option, and creation entry point">
      <p><b>My cost centers.</b> See your own cost-center memberships separately from resource
      access. General is a charging option, and new center proposals start in this area.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-find-cost-centers.png" alt="Find cost centers with administrator-published public purposes, membership states, and join-request actions">
      <p><b>Find cost centers.</b> Search centers an administrator explicitly published, without
      exposing private centers or directory rosters. Existing join requests show their progress.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-cost-center-join.png" alt="A join-request form explaining the real membership effect and requesting a justification">
      <p><b>Request to join.</b> Explain why you need membership before an assigned contact or administrator reviews it.
      Submission does not add you, create a key, or increase the center's budget.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-center-membership-review.png" alt="Administrator review of a cost-center join request with the actual Entra-group effect and explicit decision controls">
      <p><b>Review membership.</b> Review the person, target center, and real-group effect before
      approving or denying. The decision is separate from directory completion and usable access.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-cost-center-self-service.png" alt="Saved administrator settings controlling creation and membership requests, separately from directory permissions">
      <p><b>Self-service controls.</b> Administrators save independent creation-request and
      membership-request switches. Enabling a feature does not grant Microsoft Graph permissions.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-cost-center-membership-status.png" alt="An approved cost-center join with confirmed membership and separate token and resource-access guidance">
      <p><b>Membership progress.</b> Track a join decision and its directory outcome independently.
      Confirmed membership still requires token propagation and the appropriate applied resource grants.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-cost-center-request.png" alt="A cost-center proposal form with purpose, group suggestion and optional technical and billing contacts">
      <p><b>Request a cost center.</b> Explain the proposed team's purpose and optionally suggest
      an existing Entra group and contacts. Suggestions do not grant approval permissions or access.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/portal-cost-center-request-status.png" alt="An approved cost-center request that still needs group setup and administrator attention">
      <p><b>Track incomplete setup.</b> An approved proposal can still be waiting for its Entra
      group and membership. The result explicitly separates approval from usable resource access
      and gateway apply.</p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="images/screenshots/portal-automatic-access.png" alt="Automatic cost-center access identified separately from an approved individual grant">
      <p><b>Automatic access.</b> Members see access inherited through an applied grant for their
      cost center's exact offering, rather than a fabricated personal entitlement. Its token-only
      connection offers no inherited key.</p>
    </td>
  </tr>
</table>

## Public catalog refresh and review

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pricing-catalog.png" alt="Public catalog page with the prices in use, a new signed version ready to review, the switch for online checks, and how many deployments have a price">
      <p><b>Public catalog.</b> See which list prices are in use, whether MOSAIC has published newer
      ones, and how many deployments have a price. Online checks are off until an administrator
      turns them on.</p>
    </td>
    <td width="50%" valign="top">
      <img src="images/screenshots/console-pricing-catalog-review.png" alt="Second of three steps for updating prices, showing a version signed by MOSAIC with each changed price beside the price in use now">
      <p><b>Review new prices.</b> Compare each new price with the one in use before choosing the day
      it starts. A badge shows whether MOSAIC signed the prices, and nothing changes until the last
      step.</p>
    </td>
  </tr>
</table>
