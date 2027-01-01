# Documentation screenshots

The [full gallery](gallery.md) shows the administrator console and the end-user portal; the
README's [Screenshots](../README.md#screenshots) section keeps a small selection. The images are
generated, not taken by hand. `scripts/screenshots` runs
the real MOSAIC API and both apps against a fictional Contoso estate, drives them in Chromium with
Playwright, and blurs anything that looks like an endpoint, identifier, address, or secret before
it saves the PNGs to `docs/images/screenshots/`.

The demo signs in locally and uses fake Graph adapters to illustrate Entra-backed directory
workflows without a real sign-in or directory request. Directory records, permission claims,
and complete-group-read results are simulated, not evidence of live Graph connectivity.
This is a screenshot-only fixture arrangement: normal local-authentication deployments disable
Graph lookup and complete group checks.

The endpoint-evidence shot adds a fictional development account whose ARM read returns `403`.
Its saved check is deliberately dated under an earlier readiness-rule revision, while its URL
and provider remain unconfirmed. This fixture-only historical record demonstrates provenance
and stale evidence, not a real account, production build history, or model availability.

The model-discovery shot compares two complete reads of the fictional Azure OpenAI account.
Between them the fixture adds two versions, deprecates one and withdraws one, then saves a draft for
one new version with three cost centers. It does not deploy, apply, grant, or call a model.
The Government shot reads the fictional Azure Government account the same way, with one version
arriving. Its catalog is invented, and doesn't say which models Azure Government offers.

The model-list shots use the fictional Claude endpoint and a stand-in for Anthropic's list, with invented
models and dates. The demo has no client that could reach Anthropic. They turn reading on and read the
list twice, so one model is new and one gains a retirement date. **Check key** is still never chosen. Only a
plainly invented model gets a date or a new label, so nobody takes one for a fact about a real model.

The AWS model-list shots do the same for the fictional Bedrock endpoint, with the demo's own stand-in for AWS.

The shot of Anthropic's figures beside MOSAIC's uses an invented month, imported through the normal upload. One model
stands for each thing the comparison can say, so the figures aren't typical of any model. Nothing is read from Anthropic.

The new-models shots use the real onboarding service over the same fictional accounts. It finds the
models, applies two policies and prepares two plans. One finished plan is recorded, not run: deploying
and publishing another model would change the figures on every other page. The reads are dated to a
weekday morning, and the AI summary is fixed text, not a model's answer.

The User-only console handoff shots render the real access gate and theme in the isolated
`scripts/screenshots/console-access` fixture. Only that tooling aliases MSAL to the fictional demo
user and intercepts the role check; neither product build gains a preview route or authentication
bypass. These shots demonstrate the handoff layout, not live Entra sign-in or portal authorization.
The fixture starts only when its shots are selected, on `--console-access-port` (default 15175),
and uses source components even with `--preview`. A handoff-only capture does not need the normal
console/portal dev servers or require their ports to be free, but still starts the fictional demo
API and checks its port and the isolated fixture port.

The fictional estate uses one shared fake Graph directory for lookup, group creation, verification,
and direct membership operations. Custom cost centers get dedicated verified Entra groups through
the normal services, not MOSAIC-local shadow rosters. The fixture explicitly simulates group-create
and member-write consent; no real permissions are granted. Customer Insights has Automatic
GPT-4o mini chat and Docs Search MCP access, while its other active offerings are Request-only. Historical
embeddings are disabled, unverified read-only intent: the fixture does not claim a current
token-policy save, managed apply, or enforced grant succeeded for that schema. Its managed
group grants remain resource-scaled rather than member-scaled. A pending creation request and an
approved, setup-required center illustrate that approval, membership, and gateway apply are
separate outcomes.

The fixture explicitly enables both self-service switches and publishes Customer Insights,
Customer Support, Finance, and Claims Operations with safe public purposes. A pending
Customer Support join and an approved Finance join show manual review and confirmed
directory membership separately; Claims Operations remains available for the join form.
The demonstration does not change the production defaults: creation requests are on and
membership requests are off until an administrator enables them.

Governance-form examples use only two exact existing Production model offerings. All other
estate requests are seeded first through normal admission; the two designated pending examples
are then submitted with explicit validated v3 answers, including multiple selections and, on one of
them, a fictional write-in, before publishing v4. An approval policy that checks v3 answers is saved
in between and stays off, so its preview and recheck warning come from the real evaluator. No missing answers
are filled in, no guard is bypassed, and catalog/grant/request counts are not inflated for the
screenshots. New request-form captures only navigate or edit local drafts; they never publish,
submit a request, approve a grant, enable a worker, or apply a plan.

The approval queue and review captures sign in through the demo fixture as a distinct fictional
User-role technical contact for Customer Support. The regular requester remains unassigned.
The review reuses the recorded GPT-4o mini example under that center; capture does not decide the
request or write membership, grants, or gateways.

The other contact captures add a second fictional cost center for that reviewer on demand, through a
route only the demo API has. It makes them both contacts of Customer Insights, gives the center two
roles, and sends two change requests through the normal services: one approved and applied, one left
waiting. Those shots run after every other view of that center, because they change its roles and the
pending count. Drafting a change in the form sends nothing.

The captures of rules for new models also add what they show on demand, through another such route. It turns on
holding new models, saves rules for three cost centers and publishes two more fictional models. The real worker then
holds them, one is approved, and one rule is changed. Those shots come near the end, because this changes the models and the
notices that other pages show.

Billing screenshots use only generated fictional Azure Cost Details rows, normalized through
the production pricing service. One deployment-bound list is approved on the capture's UTC date
at the same rate as the public seed, so provenance changes without changing its numerical rate;
a second draft proposes discounted input/output rates and excludes tax. Azure/AWS/GCP source
configurations have no credentials, remain **Untested**, and make no provider calls. The billing
worker and all source schedules stay disabled. This demonstrates review and evidence, not live
provider connectivity, automatic activation, or a markup feature. The same goes for the Anthropic
connection in that list. The page for a new one is filled in and never submitted.

The Anthropic API and OpenAI API registration shots are filled in and never submitted. One shot of each
shows signing in without a key, with fictional IDs. The endpoint shot saves one
fictional endpoint through the normal loopback demo API and never chooses **Check key**. The demo has
no client that could send a key to Anthropic, so the key stays **Not checked yet**.

Vertex and custom-chat registration shots fill fictional drafts in the real console and never
submit them. The fixed native route, three distinct Google authentication choices, public-HTTPS
boundary and unresolved execution warnings are design/configuration evidence, not proof of Google
or APIM interoperability. Their mobile capture uses the same Guided release shell as Bedrock.
Vertex review shots additionally save fictional endpoint/publication intent through the normal
loopback demo API, generate an offline plan and require Apply to be disabled. They never apply it,
fetch a credential or grant access.

Public-catalog captures also use the production pricing service, with generated fictional JSON
and explicit **Administrator supplied** evidence. One catalog activation preserves the existing
active amounts; a separate future Commercial/Government draft is reviewed but never activated
by capture actions. Neither seeding nor capture fetches Retail prices or billing data, and no
deployment, publication, permission, or schedule changes are part of those shots.

## When to update them

Regenerate the affected shots, and reread their gallery and any README descriptions, in the same change as any of
these:

- A pictured page changes its layout, wording, navigation, or the data it shows. The
  [inventory](#shot-inventory) lists the pictured pages.
- A new capability deserves a place in the gallery or README.
- A pictured page is renamed, moved, or removed.

Each gallery/README description is one or two sentences: what the view is, and what it lets someone see or
do. Describe what the image shows today, not what a later release will add.

## Regenerate the screenshots

You need the same tools as for [local development](development.md#local-development), plus the
portal's packages:

```powershell
uv sync --all-packages --group dev
npm ci --prefix apps\web
npm ci --prefix apps\portal
```

Then, from the repository root:

```powershell
uv run --with "playwright>=1.58,<2" python -m scripts.screenshots.capture
```

The script starts the demo API and both apps, installs Playwright's Chromium if it is missing,
captures every shot, and stops the servers again. A full run takes several minutes; seeding,
browser readiness, and the optional navigation checks affect its duration.
Playwright is needed only here, so `uv run --with` supplies it for the run rather than adding it
to `uv.lock`. Pillow is an API dependency used for thumbnail validation and screenshot redaction.

If `uv` is available only as a Python module, use `python -m uv run ...` with the same arguments.

An existing Python environment with the API dependencies and Playwright installed also works;
this does not require the workspace's `.venv`:

```powershell
$env:PYTHONPATH = "apps\api\src;apps\api\tests"
python -m scripts.screenshots.capture
```

| Option | Effect |
| --- | --- |
| `--list` | Print each shot's name, app, theme, and route, then exit |
| `--only NAME` | Capture only that shot. Repeat it to capture several |
| `--output DIR` | Write the PNGs somewhere else, for example to compare before and after |
| `--logs-dir DIR` | Use a new dedicated project-local directory for server logs and unredacted failure captures, outside the PNG output directory. The default is an ignored `scripts\screenshots\__pycache__\capture-*` cache; a successful run removes it |
| `--headed` | Show the browser while it captures |
| `--preview` | Serve production assets after building both apps with `npm run build --prefix apps\web` and `npm run build --prefix apps\portal`; avoids cold dev-server dependency bundling |
| `--check-navigation` | Also verify all four administrator rail combinations in both themes, full width recovery, single-line controls and document reflow, every Pool section and Pricing at exactly 1440px document width with local table scrolling and `scrollIntoView`, mobile focus/inert behavior, workspace drafts and section-change discard decisions, forced colors, usage-first portal landing, portal primary/section rail width recovery, expanded/compact appearance controls, unchanged portal list geometry, and drawer/credential teardown against the fictional estate. For each captured portal theme, check resource, request, and cost-center pages at desktop/mobile widths, the frosted top bar, solid rail, glass panels, solid drawers and Fluent surfaces, panel radius and spacing, and that reduced transparency, forced colors, and unsupported blur leave solid surfaces. The checks expand the primary rail first, because it starts compact |
| `--reuse-servers` | Use a demo API and apps that are already running instead of starting them |
| `--api-port`, `--console-port`, `--portal-port` | Change the ports, which default to 18000, 15173, and 15174 |
| `--console-access-port` | Change the isolated User-only handoff fixture's port (default 15175). It starts when handoff shots are selected, including with `--reuse-servers`; choose an unused port |

With `--check-navigation`, handoff shots also verify the configured same-tab link, absence of
administrator content, keyboard order, 320px reflow and action fit, and missing/invalid-address
recovery with Sign out. These checks use the isolated fictional fixture, not a live Entra session.

When a selected shot includes `request-form`, navigation checks also exercise the real guided
author/requester steps in both themes at 1440, 390, and 320 pixels. They verify actual heading
focus, Back/discard draft retention, exact charging-context return, forced colors, absence of
answers from URLs/browser storage, and no publication/submission/approval mutations.

The focused port-validation regression checks do not start browsers or servers:

```powershell
uv run --with "playwright>=1.58,<2" python -m pytest apps\web\tests\test_console_handoff_capture.py
```

If `uv` isn't on your `PATH`, run it as `python -m uv`. On a network that can't reach PyPI's file
host, point uv at a mirror for the run and leave the lock file alone:

```powershell
$env:UV_INDEX_URL = "https://<your-mirror>/simple/"
uv run --frozen --with "playwright>=1.58,<2" python -m scripts.screenshots.capture
```

If Playwright can't download Chromium, set `PLAYWRIGHT_DOWNLOAD_HOST` to a mirror as well.

### Iterate on one shot

Starting the servers takes most of a run. To iterate on one shot, leave them running in three
terminals:

```powershell
uv run python -m scripts.screenshots.demo_api --port 18000 --console-port 15173 --portal-port 15174
```

```powershell
Set-Location apps\web
npm run dev -- --port 15173 --strictPort --host 127.0.0.1
```

```powershell
Set-Location apps\portal
npm run dev -- --port 15174 --strictPort --host 127.0.0.1
```

Then capture against them, as often as you like:

```powershell
uv run --with "playwright>=1.58,<2" python -m scripts.screenshots.capture --reuse-servers --only console-models --headed
```

The demo API keeps its state in memory. If a shot's actions submit anything, restart the API to
get the original estate back. Before committing, refresh every affected shot without
`--reuse-servers`; changes to shared navigation require the full gallery.

Browser contexts isolate each shot's UI state, not the shared demo API. Keep mutation shots at
the end of `SHOTS`. The Vertex, OpenAI-compatible and Bedrock reviews save fictional endpoints and
publications through the loopback demo API, and review without applying or granting access. The
self-hosted shots run after them so their fictional parent and publication drafts do not appear in the
provider views. Their later stages apply grants, record invented proof runs and count invented calls
through MOSAIC's own services, on the fictional runtime only. The two retire shots come last of these: they
take everyone's access to that runtime away, then report it as gone. The self-hosted model review registers a
fictional vLLM server for that runtime, and saves a draft. `console-model-change-review` stays last: it saves unapplied GPT-4o access intent that would
otherwise make connection shots show pending changes. No connection or estate-overview shots
follow this terminal mutation block.
Registration form shots never submit. The redactor covers visible sensitive input placeholders as
well as values, including Bedrock host names.

### Focused cost-center layout regressions

After the capture command has installed Chromium, exercise nested offering selection, bounded
list scrolling, filtering, keyboard focus, and return navigation at desktop and narrow widths:

```powershell
uv run --with "playwright>=1.58,<2" python -m pytest apps\web\tests\test_cost_center_offerings_browser.py
```

These checks start and stop their own fictional API and console. They write redacted verification
captures into an ignored test cache, not the gallery; they do not prove live Entra connectivity.

### Focused requester identity regressions

Verify request-time identity and full-workspace review with 200-character display values at
1440px and 320px, in both themes and forced colors. These fictional checks exercise keyboard
navigation and reflow without submitting an approval or calling a model:

```powershell
uv run --with "playwright>=1.58,<2" python -m pytest apps\web\tests\test_requester_identity_browser.py
```

Verification captures stay in the same ignored test cache, not the documentation gallery.

### Browse the demo estate

To find a view worth capturing, run the demo API on its default ports and start each app with
`npm run dev`:

```powershell
uv run python -m scripts.screenshots.demo_api
```

The console at `http://localhost:5173` signs you in as the demo administrator, Adele Vance. The
portal at `http://localhost:5174` signs you in as the demo end user, Megan Bowen.

## How it works

- `demo_fakes.py` is the fictional Azure side. It extends the API's test doubles in
  `apps/api/tests` into a Contoso estate: a production gateway MOSAIC can read, a development copy
  of it whose APIs still point at the production accounts, a partner gateway that answers `403` so
  it shows **Access needed**, Azure OpenAI and Foundry accounts, two more Foundry accounts in other
  regions that host Claude, a Key Vault that MOSAIC keeps a partner's Foundry key in and the
  gateways can read it from, and MCP servers. MOSAIC reaches them through `httpx` mock transports,
  so nothing leaves the machine. A fake Log Analytics workspace answers MOSAIC's usage queries from
  the gateways' generated logs, a day at a time.
- The same estate includes a fictional Government management connection in a separate fake
  credentials vault, a Government gateway and Azure OpenAI backend, and Government GPT-4o mini
  and MCP offerings under the exempt General cost center, outside the new Entra-backed workflow.
  Both cloud labels and environment
  classification come from real resource contracts; all Government authority/ARM traffic remains
  on mock transports. This illustrates the UI, not live Government service availability.
- `demo_api.py` runs the production FastAPI app with in-memory repositories and swaps its
  Azure-facing services for the fakes. It then seeds the estate through MOSAIC's own services, in
  the order an operator would: add a custom Partner environment, create cost centers with their
  owners, members, per-person limits, and pooled quotas, onboard people and workloads with their
  default cost centers, register, classify, and sync gateways, register a partner's Foundry
  resource by URL with a fictional API key, which MOSAIC stores in the Key Vault double, and
  declare its deployments, then import, publish, grant under cost centers, and request, approve,
  and deny access. It builds two model pools on the production gateway: **Anthropic Claude**, a
  published breaker pool that serves Claude Opus 4.5 from three regions and Claude Sonnet 4.5 from
  two, and **Claude evaluation**, a hidden linear draft. Both use the Sonnet deployments, so each
  warns that it shares their capacity with the other. Claude Haiku 4.5 is deployed in two of those
  regions but served by no pool, so the **Pools** page suggests one for it. Anthropic Claude is
  then governed: Megan Bowen holds both its models under Customer Insights, the Market Research
  Agent holds Opus, and the Agent Builders group holds Sonnet. Customer Insights sets a per-person
  Sonnet limit and a pooled quota that counts every region. Jordan Rowan's request for Opus under
  General is pending, with captured sign-in metadata but no MOSAIC principal registration.
  The resource queue also includes a changed sign-in name and a legacy request without a snapshot;
  captured names are display metadata, not fresh directory verification.
  Commercial grants' subscription keys exist only where someone asked for one: the support copilot's,
  the one Megan Bowen's notebook uses, and the one she calls both Claude models with. Eligible
  Government model and MCP grants receive their initial keys automatically after reviewed apply.
  One MCP
  server keeps only a legacy label, so Settings has something to classify, and the development
  gateway's routes to production produce environment findings. Grants and decided requests are then
  dated back as far as 120 days. Last, it enables API diagnostics on the production gateway and
  generates a quarter of gateway traffic from the estate's people and workloads, including
  throttled and refused calls and calls to adopted APIs. Each call to the Claude pool lands on one
  of its deployments, drawn by weight, and Johanna Lorenz's calls to it are refused because she
  holds no grant. Pool calls also leave the attempt traces the pool's policy writes. North Central
  US runs short of Opus capacity, so some Opus calls are throttled there and retried in another
  region, which the pool's **Health** card shows. The published Docs Search MCP server calls GPT-4o
  mini as its own managed identity, so many of its tool calls make model calls that pass on the
  gateway's reference, and a few pass on one MOSAIC can't use. MOSAIC's rollup job reads it all
  back, so the Dashboard, Analytics, and the portal's **Usage & cost** page show measured figures.
  They are priced from the price list MOSAIC ships, plus what the seed sets through the pricing
  service: the partner's declared GPT-4.1 mini deployment's type, a negotiated GPT-4o rate from
  next month, which the **Pricing** page shows as scheduled, a fictional Government-only contract
  rate, and what Contoso pays for Claude Opus 4.5, Claude Sonnet 4.5, and Claude Haiku 4.5, which
  prices each pool call at the deployment that
  served it. The partner's Claude, Mistral Large, Cohere, and realtime deployments and the adopted
  APIs stay unpriced, so the **Unpriced deployments** tab has something to show. Every page
  therefore renders what the product would show for that estate. Budget email is turned on against
  a Graph email double that accepts every message and delivers none, and the seed sets
  budgets from this month's spend so far: Customer Insights near its limit, Customer Support past
  its own and blocked at the gateways, Finance on track, and an organization budget that only
  warns. General has three roles, sized from its people's use so
  that one person has used theirs up and only they are blocked. Sizing them from the month's spend keeps those levels whatever the date, so in a capture's
  first UTC day the amounts are only a few hours' worth. The demo runs no rollup or budget loop
  afterwards, so every shot in a run shows the same figures. Approval evaluation and notification
  workers are also disabled; the seed explicitly runs notification processing against local provider
  and directory doubles, which accept fictional messages but deliver none. A disabled development
  office-hours policy exercises environment scope, local-time windows, waiting periods, and bounded
  limits without approving requests. The administrator and portal user have independent example
  preferences, including daily, weekly, and monthly email summaries and immediate private Teams.
  Shared and private Teams use the production services over local token, vault and HTTP doubles.
  A locally signed Connector lifecycle binds each fictional person's personal installation;
  explicit synthetic tests persist accepted results without reaching Microsoft. One shared
  Workflow deliberately has denied vault access, so the gallery shows actionable diagnostics.
  The AI adapter is a deterministic local double, never a paid model call, and readiness honestly
  reports local memory, disabled workers, and missing deployment prerequisites.
  The traffic and timestamps follow the clock, though, so they shift a little from one run to the
  next. Requests from the portal's origin
  are answered as Megan Bowen with the `User` role, and all others as Adele Vance with `Admin` and
  `User`. Local authentication is refused outside local and test environments, so the demo can't be
  pointed at a deployed MOSAIC.
- `capture.py` opens each shot in a fresh Chromium context 1440 pixels wide, with the shot's theme
  set both as the operating-system preference and as MOSAIC's stored preference. A shot of custom
  colors types them into the editor, because a person's palette lives only in the browser. It waits for
  every spinner to clear and for the shot's ready text, runs the shot's actions, captures the
  viewport, and blurs every sensitive region before it saves the PNG. Administrator shots fail
  rather than save clipped content if the document overflows horizontally. Dates are rendered in UTC,
  and they show the day of the capture.
- Grant-selection actions use the dropdown's full cloud label (for example, **Azure Government**,
  not the **AzGov** badge), exact cost center, direct attribution, and either **Ready** or
  **Applied to APIM** status. This keeps mixed-cloud grants from selecting the wrong offering.

## Redaction

Before each capture, the script checks every visible text node, form value, and selected option
against these rules. Anything that matches is pixelated and then blurred, so no letter shape
survives to be read back. The pixel cells are twice as wide as they are high, so that neighboring
letters share one, even in monospaced text. Taller text gets coarser cells and a wider blur, because a large heading
keeps its word shapes at the cell size that hides body text.

Text that has scrolled beneath an opaque bar is left alone, since the bar already hides it. The
frosted top bar counts as such a bar: its own backdrop blur is stronger than the redaction's, and
blurring that area again would only smear the bar.

- `SENSITIVE_LITERALS` in `demo_api.py`: the demo tenant, client, and object IDs.
- `RESOURCE_NAMES` in `capture.py`: the demo's gateway, resource group, account, vault, MCP, and
  Entra and MOSAIC group names, including generated cost-center membership labels and their
  hyphenated aliases wherever they appear in an API path.
- The shared MCP metadata API, readable MOSAIC-owned APIM resource names and account-derived
  API paths, product names, and fictional person/workload/gateway names and directory aliases are
  redacted too.
- Exact offering names in `.resource-offering` text are blurred, independently of literal matches.
- Deployment account names and identifiers marked by `data-deployment-account` and
  `data-deployment-identifier` are blurred as complete regions, including reviewed model sources.
- `REDACTION_PATTERNS` in `capture.py`: GUIDs, email addresses, URLs and URIs, Azure resource IDs,
  Azure, Graph, Workflows, Bot Connector and Contoso hostnames, IPv4 addresses, MOSAIC record IDs and the
  APIM names derived from them, and the demo's placeholder keys.
- Billing redaction also includes `mosaic://`/`s3://` evidence/storage URIs, AWS role ARNs,
  12-digit account numbers, GCP billing-account shapes, truncated fingerprints, and the fictional
  billing project/dataset/table/bucket/role names in `SENSITIVE_LITERALS`. Anthropic's rule, workspace
  and service account IDs have a pattern of their own. Its organization IDs are GUIDs.

Fictional people, workload identities, directory results, and gateway/account display names are
also blurred. Public model names, API paths, deployment names, limits, and dates stay readable
where they do not contain an endpoint, account name, or identifier.

People avatars, including profile images and initials, are blurred as whole regions. Demo photos
are synthetic fixtures; the capture never loads a real directory image.

Runtime configuration also blurs the administrator context, tenant ID, and API base URL values
by their field labels, even when the demo shows generic placeholders rather than GUIDs.

Redaction reads the page's text. It can't see text drawn in an image or a canvas. If a shot shows
something identifying that isn't text, or the rules miss something, add a literal or a pattern
rather than editing the image by hand. Then capture the shot again and check it.

## Add, change, or remove a shot

1. Find the view in the demo estate. If the estate lacks the data the view needs, seed it in
   `seed_estate` in `demo_api.py` through MOSAIC's services. Data that comes from Azure belongs in
   `demo_fakes.py`.
2. Add a `Shot` to `SHOTS` in `capture.py`.
   - `name` is the PNG's file name, such as `console-models`. A light and dark pair of one view
     ends in `-light` and `-dark`.
   - `app` is `"console"` or `"portal"`.
   - `path` is the route to open, including any query string.
   - `theme` is `"light"` or `"dark"`.
   - `ready` is visible text that appears only once the page's data has loaded. A heading that
     shows while the page is still loading doesn't work.
   - `actions` are the steps that reach the pictured state. Build them from `click_link`,
     `click_tab`, `click_button`, `select_option`, `fill_text`, `wait_for_text`, and
     `scroll_to_text`.
   - `height` and `width` are the viewport dimensions in pixels, defaulting to 900 and 1440.
3. Capture it with `--only`, open the PNG, and check that everything identifying is blurred.
4. Embed it in [the gallery](gallery.md) with a one- or two-sentence description, and add it to the
   [inventory](#shot-inventory). Update the README too if the shot belongs in its selection.

To remove a shot, delete its `Shot`, its PNG, its gallery entry, any README entry, and its inventory row. After a run,
the script warns about any PNG in the output folder that no `Shot` produces.

The README and gallery's **Light and dark** tables show selected views in both themes, side by side. The full galleries
are two-column tables with light shots on the left and dark ones on the right, so each gallery
shows both themes. Keep new shots in that pattern.

## Troubleshooting

- **A port is in use.** Another run or dev server is still up. Stop it, or choose other ports.
- **The API exits early.** Seeding failed, usually because an API service changed, or one of the
  test doubles in `apps/api/tests` that `demo_fakes.py` builds on did. The API's log, in the
  project-local cache the script prints, has the traceback. Fix the demo in the same change.
- **A shot fails.** The script carries on with the other shots and exits with an error at the end.
  For each failure it prints the browser's errors and failed requests, and the path of a
  full-page `<name>.failed.png`. Most failures are ready text or an action target that no longer
  appears on the page, so update the shot to match.
- **Debug captures aren't redacted.** They stay in the ignored project-local cache and must never
  be copied into the documentation or committed. The cache and its server logs are deleted after
  a successful run and kept after a failed one.

## Shot inventory

Every shot below appears in [the gallery](gallery.md). The README selects the console overview
and portal catalog in both themes, grant call-quota authoring, and guided public-price review;
keep those shared images and descriptions in step.

Both apps' shots show the compact primary rail, the frosted top bar, and glass panels over the
accent-washed backdrop, in the built-in palettes unless a row says otherwise. Connection drawers
and dialogs are solid. The Usage & cost overview uses a taller viewport
to include both the daily trend and the complete last-24-hours chart.

| Shot | App | Route and state | Theme | Gallery entry |
| --- | --- | --- | --- | --- |
| `console-dashboard-light`, `console-dashboard-dark` | Console | `/dashboard` | Both | Light and dark: console overview |
| `console-portal-handoff-light`, `console-portal-handoff-dark` | Console | `/` in the isolated fictional User-only access fixture; separate administrator explanation, configured portal link, and Sign out | Both | Portal handoff for end users |
| `portal-catalog-light`, `portal-catalog-dark` | Portal | `/catalog`, full-width model-grouped rows with filters, the compact rail, and the frosted top bar | Both | Light and dark: portal catalog |
| `console-appearance` | Console | `/settings?tab=appearance`, a fictional coral palette typed into **Your custom colors** and saved in the browser only, so the page shows Custom applied; organization colors untouched | Dark base, custom palette | Custom colors, console |
| `portal-custom-colors` | Portal | `/catalog`, account menu **Custom colors** dialog with a draft teal palette, preview, and contrast results; never saved | Light | Custom colors, portal |
| `console-gateways` | Console | `/gateways`, compact list with selected gateway overview | Light | Gateways |
| `console-self-hosted-gateways` | Console | `/gateways?tab=self-hosted`, fictional runtime whose invented calls MOSAIC counts, with one published model open to callers and its checks confirmed, and one approved model server | Light | Self-hosted gateways |
| `console-self-hosted-usage-setup` | Console | `/gateways?tab=self-hosted`, **Set up usage reporting** on the same runtime, with a fictional Application Insights resource that passes every check; never saved | Light | Self-hosted gateways |
| `console-self-hosted-retire` | Console | `/gateways?tab=self-hosted`, **Retire this gateway** on the same runtime once everyone's access is off, with the report that it no longer exists filled in; not submitted | Light | Retire a gateway |
| `console-self-hosted-retire-wait` | Console | The same page once the fictional report is made, waiting out its 24 hours | Light | Retire a gateway |
| `console-self-hosted-publication-review` | Console | `/models?tab=published`, first review of a self-hosted publication: attached closed, with nothing proven | Light | Self-hosted publication review |
| `console-self-hosted-publication-review-narrow` | Console | Same publication review at 430 px, with the stages, parent, API, and local runtime stacked | Light | Self-hosted publication review |
| `console-self-hosted-mcp-review` | Console | `/mcps?tab=published`, first review of a self-hosted MCP server, with OAuth discovery among its checks | Light | Self-hosted MCP review |
| `console-self-hosted-qualifying` | Console | `/models?tab=published`, review with ingress and topology confirmed, allowing only the administrator's own grant | Light | Proving a runtime |
| `console-self-hosted-verified` | Console | `/models?tab=published`, review with every check confirmed, opening the model to a colleague | Dark | Opening a proven runtime |
| `console-register-self-hosted` | Console | `/models?register=1`, **Self-hosted** tab for a fictional vLLM server, with its gateway chosen and its exact address approved; never submitted | Light | Register a self-hosted model |
| `console-self-hosted-model-review` | Console | `/models?tab=published`, review of a model on that server: the approved address, how the gateway signs in, and the checks not proven yet | Light | Self-hosted model review |
| `console-government-gateway` | Console | `/gateways`, fictional Government gateway selected with AzGov and Production context | Light | Government gateway |
| `console-gateway-overview` | Console | Contoso AI Gateway, **Overview** section | Dark | Gateway overview |
| `console-gateway-apis` | Console | Contoso AI Gateway, **APIs and endpoints** section | Light | APIs and endpoints |
| `console-models` | Console | `/models`, compact list with selected publication detail, saved catalog summary, and explicit summary edit action | Dark | Models |
| `console-catalog-summary-review` | Console | `/models`, GPT-4o mini **Edit catalog summary > Review summary**, before/after copy and exact-offering preview; never saved | Light | Review catalog copy |
| `console-register-key-endpoint` | Console | `/models?register=1`, **Azure AI with an API key** tab with a pasted, masked key, filled in and never submitted | Light | Register with an API key |
| `console-register-bedrock` | Console | `/models?register=1`, **AWS Bedrock** declaration-only registration with Guided release stages, never submitted | Light | Register Bedrock |
| `console-register-bedrock-government` | Console | The same tab for **Azure Government gateways**, with a connection, a GovCloud host and an Azure Government Key Vault secret, filled in and never submitted | Light | Register Bedrock for Azure Government |
| `console-register-anthropic` | Console | `/models?register=1`, **Anthropic API** tab with a pasted, masked key and two model IDs, filled in and never submitted | Light | Register the Anthropic API |
| `console-register-anthropic-government` | Console | The same tab for **Azure Government gateways**, with a connection and an Azure Government Key Vault secret, filled in and never submitted | Light | Register the Anthropic API for Azure Government |
| `console-register-anthropic-keyless` | Console | The same tab with **Without a key** chosen, fictional sign-in settings and one gateway ticked, filled in and never submitted | Light | Sign in to Anthropic without a key |
| `console-anthropic-endpoint` | Console | `/models?tab=endpoints`, fictional Claude research endpoint saved through the loopback demo API, with **Check key** never chosen and US processing required | Dark | Anthropic API endpoint |
| `console-model-list-turn-on` | Console | The fictional Claude endpoint → **Model discovery**, asked to turn on reading Anthropic's model list and not yet confirmed | Light | Read a provider's model list |
| `console-model-list` | Console | The same page after two reads of an invented list, with listed and declared models, a new one and a retirement date | Light | Listed and declared models |
| `console-register-openai` | Console | `/models?register=1`, **OpenAI API** tab with the Europe region, a pasted, masked key and two model IDs, filled in and never submitted | Light | Register the OpenAI API |
| `console-register-openai-mobile` | Console | The same OpenAI registration at 390px | Dark | Register the OpenAI API on a phone |
| `console-register-openai-keyless` | Console | The same tab with **Without a key** chosen, fictional sign-in settings and one gateway ticked with its service account, filled in and never submitted | Light | Sign in to OpenAI without a key |
| `console-bedrock-model-list-turn-on` | Console | The fictional Bedrock endpoint → **Model discovery**, asked to turn on reading AWS's model list with the role that renews its key, and not yet confirmed | Light | Read AWS's model list |
| `console-bedrock-model-list` | Console | The same page after two reads of an invented list, with one model open to show its inference profiles | Light | Models AWS lists |
| `console-bedrock-key` | Console | `/models?tab=endpoints`, fictional Bedrock endpoint saved through the loopback demo API, its **API key** section with renewal on and the five proofs open; the demo's own stand-in answers for AWS | Light | Bedrock API key |
| `console-register-vertex` | Console | `/models?register=1`, **Google Vertex AI**, the data-leaves-Azure warning and fictional sign-in fields; never submitted | Light | Register Google Vertex AI |
| `console-register-vertex-mobile` | Console | The same Vertex registration at 390px | Dark | Register on a phone |
| `console-register-custom-chat` | Console | `/models?register=1`, **OpenAI compatible**, the data-leaves-Azure warning, an address with a base path, an exact model ID and a Key Vault reference; never submitted | Light | Register an OpenAI-compatible endpoint |
| `console-vertex-review` | Console | `/models`, saved fictional Vertex publication, its review with the gateway checks, and Apply turned off | Light | See what Apply is waiting for |
| `console-compatible-release` | Console | `/models`, saved fictional OpenAI-compatible publication and its executable review; never applied | Light | Review an OpenAI-compatible model |
| `console-vertex-review-mobile` | Console | The same Vertex review at 390px | Dark | Review on a phone |
| `console-bedrock-release` | Console | `/models`, saved fictional Bedrock publication opened in the real reviewed Guided release workspace; no apply or grant | Light | Review Bedrock publication |
| `console-bedrock-release-mobile` | Console | The same reviewed fictional publication at 390px, with stacked workspace and release stages | Dark | Review Bedrock on mobile |
| `console-key-endpoint` | Console | `/models?tab=endpoints`, Fabrikam partner Foundry selected, scrolled to its **Access** card with **Replace API key** | Dark | Endpoint reached with an API key |
| `console-endpoint-evidence` | Console | `/models?tab=endpoints`, fictional Contoso AI Lab selected, with unconfirmed URL/provider facts and a dated check saved under an older readiness-rule revision | Light | Endpoint facts and saved access evidence |
| `console-model-discovery` | Console | Model endpoints → **Model discovery**, every version with its change, catalog, deployment, publication, access and draft | Light | Discover model changes |
| `console-model-discovery-government` | Console | Model endpoints → the Azure Government account → **Model discovery**, one new version open with its source, region and cloud | Light | Discover changes in Azure Government |
| `console-model-discovery-draft` | Console | The same page filtered to **New or changed**, one version open with a saved draft for three cost centers | Dark | Draft a rollout |
| `console-model-classes` | Console | `/models?tab=classes`, every fictional model with those that have no class first, two with a suggestion, and the list of classes; nothing is saved | Light | Model classes |
| `console-new-models` | Console | `/models?tab=newModels`, the plan for fictional gpt-4.1 waiting for approval, with its checks, AI summary and history | Light | New models |
| `console-new-model-stopped` | Console | The same section with Phi-4-mini-instruct selected: an automatic policy stopped because the price list has no price | Dark | Automation that stops when unsure |
| `console-onboarding-policies` | Console | `/models?tab=newModels&view=policies`, the automatic **Foundry open models** policy selected | Dark | Onboarding policies |
| `console-onboarding-policy-limits` | Console | That policy's editor with the **Safety limits** pop-up open, never saved | Light | Safety limits |
| `console-deployment-readiness` | Console | `/models?tab=endpoints`, fictional Contoso Azure OpenAI selected with simulated missing deployment write and an empty subscription quota response; no roles changed | Dark | Deployment readiness |
| `console-deploy-model` | Console | `/models?tab=endpoints`, **Deploy model** on the fictional Azure OpenAI account; deployment readiness, management opt-in, version/SKU/quota configuration, no Azure create | Light | Deploy an Azure model |
| `console-deploy-model-review` | Console | The same workflow's **Review deployment** step with exact target, native capacity, quota, billing/residency warnings, and unsubmitted **Deploy to Azure** action | Dark | Review before Azure creation |
| `console-pools` | Console | `/pools`, compact list with Anthropic Claude selected, **Overview** detail and separate Suggestions navigation | Light | Model pools |
| `console-pool-detail` | Console | Anthropic Claude detail, **Models and deployments** with public per-model summaries and private deployments, both navigation rails compact | Dark | A model pool |
| `console-pool-access` | Console | Anthropic Claude detail, **Access and connection** section with both navigation rails compact | Light | Who can call a pool |
| `console-pool-health` | Console | Anthropic Claude detail, **Health** section for the last 24 hours with both navigation rails compact | Dark | Pool health |
| `console-pool-editor` | Console | `/pools?tab=suggestions`, **Create pool** on the Claude Haiku 4.5 suggestion, **3. Models** step, never saved | Light | Create a pool |
| `console-pool-fallback` | Console | `/pools?tab=suggestions`, **Create pool** on the Claude Haiku 4.5 suggestion as a **Fallback chain**, **3. Models** step with Claude Sonnet 4.5 added as tier 2, never saved | Dark | Fallback chain |
| `console-endpoint-pools` | Console | `/models?tab=endpoints`, Contoso AI Foundry selected, scrolled to **Used by pools** dependencies | Dark | Pools on an endpoint |
| `console-mcps` | Console | `/mcps`, selected published server with its model-calling identity | Light | MCP servers |
| `console-apis` | Console | `/apis`, Orders API selected with its owner and existing keys, operations and technical details collapsed | Light | APIs |
| `console-api-detail` | Console | `/apis`, Service status selected, an API that asks for no key, with its operations and technical details opened | Dark | An API without a key |
| `console-api-adopt` | Console | `/apis?mode=import`, Shipping rates ticked beside APIs that are on record or managed under Models, never imported | Light | Import ordinary APIs |
| `console-identity` | Console | `/identity?tab=agents`, selected agent detail beside the list | Dark | Identity |
| `console-people-search` | Console | `/identity?tab=users`, **Add person**, selected result, never added | Light | Find a person |
| `console-identity-detail` | Console | `/identity?tab=agents`, selected agent overview workspace | Dark | Identity details |
| `console-directory-picker` | Console | `/identity?tab=agents`, **Add agent** workspace with query `agent`, selected result, never added | Light | Directory picker |
| `console-security-group-members` | Console | `/identity?tab=security-groups`, **AI Model Users** selected, scrolled to read-only **Security group members** | Dark | Security group members |
| `console-directory-verification` | Console | `/identity?tab=security-groups`, **AI Model Users** selected, explicit complete-read check against the fictional directory, scrolled to its scoped diagnostic status | Light | Complete group-read verification |
| `console-entitlements` | Console | `/entitlements`, selected grant with detailed state and limits | Light | Entitlements |
| `console-grant-call-quota` | Console | `/entitlements`, full-workspace **Edit grant** with a draft Weekly call quota beside the separate call rate and saved-versus-proposed decision summary; never saved | Dark | Grant call-quota authoring |
| `console-gateway-limit-refusal` | Console | `/entitlements`, retained new-grant draft with separate grant-limit and shared-publication-safeguard refusals for historical unverified embeddings; never saved | Light | Gateway policy capability refusal |
| `console-access-requests` | Console | `/entitlements?tab=requests`, pending queue with a request's reason and recorded v3 answers in **Selected access request** detail; **Technical details** closed | Light | Access requests |
| `console-access-request-approval` | Console | `/entitlements?tab=requests`, unknown requester in full-workspace **Approve access request**, with initial label, sign-in snapshot, separate rate/quota controls and decision summary; never submitted | Light | Unknown requester approval |
| `console-model-access-settings` | Console | `/entitlements?tab=settings`, GPT-4o selected | Dark | Model access settings |
| `console-overlapping-grants` | Console | `/entitlements?tab=effective`, **Overlapping grants** | Dark | Overlapping grants |
| `console-cost-centers` | Console | `/cost-centers`, selected detail beside the compact list | Light | Cost centers |
| `console-cost-center-attribution` | Console | `/cost-centers?tab=attribution`, saved fictional order, priorities and exceptions, with **Who pays?** checked for Megan Bowen on GPT-4o; nothing saved | Light | Who pays without the header |
| `console-analytics-tags` | Console | `/analytics?tab=tags&splitBy=department`, fictional cost by department, with calls from before the tag was applied | Light | Usage by tag |
| `console-tags` | Console | `/cost-centers?tab=tags`, saved fictional tags from the token and set by hand, one not applied yet, with the new-tag form filled in for a **Region** tag; never saved | Light | Tags |
| `console-new-cost-center` | Console | `/cost-centers?mode=new`, **Create with MOSAIC** preview and optional directory permissions, never saved | Dark | New cost center |
| `console-cost-center-detail` | Console | Customer Insights detail, **Members** section with actual paginated Entra members and durable directory operations | Dark | Cost center members |
| `console-cost-center-access` | Console | Customer Insights detail, **Resource access**, exact Automatic GPT-4o mini chat offering selected | Light | Cost-center resource access |
| `console-cost-center-setup` | Console | Knowledge Engineering, **Finish group setup** editor, approved but still Setup required, never saved | Dark | Finish group setup |
| `console-cost-center-request-review` | Console | `/entitlements?tab=requests`, pending Responsible AI evaluation request in full-workspace review, never approved | Light | Review a cost-center request |
| `console-cost-center-membership-review` | Console | `/entitlements?tab=requests`, pending Customer Support join in full-workspace review, never approved | Light | Review membership |
| `console-cost-center-self-service` | Console | `/settings?tab=costCenters`, saved creation-request and membership-request switches, both explicitly enabled for the fictional demo | Dark | Self-service controls |
| `console-mcp-publish` | Console | `/mcps`, full-workspace **Review changes** for the published Docs MCP server, intended changes and impact with collapsed execution, never applied | Light | MCP publish review |
| `console-change-request-review` | Console | `/entitlements?tab=requests&requestKind=costCenterChange&mode=review`, a contact's proposed budget beside today's; never decided | Light | Review a budget change |
| `console-model-change-review` | Console | `/entitlements?tab=settings`, GPT-4o key setting saved but never applied, current edit separated from an earlier pending grant | Light | Model change review |
| `console-unpublish-review` | Console | `/models`, GPT-4o selected, detail **More actions > Unpublish**, recorded removals, impact and callers losing access, never confirmed | Light | Unpublish review |
| `console-budgets` | Console | Customer Support detail, **Budget** section | Dark | Budgets |
| `console-role-budgets` | Console | General detail, **Budget** section, **Budgets by role** | Light | Budgets by role |
| `console-analytics` | Console | `/analytics`, **Overview** section | Dark | Analytics |
| `console-analytics-filters` | Console | `/analytics`, grouped draft **Filters** open, never applied | Light | Analytics filters |
| `console-request-notifications` | Console | `/dashboard`, pending-approvals popover open, separate from unread inbox bell | Light | Pending approvals |
| `console-bulk-approval` | Console | `/entitlements?tab=requests`, two explicit pending requests with requester provenance and a draft shared Weekly call quota in **Review bulk approvals**; shared override never applied and approvals never submitted | Dark | Bulk approval review |
| `console-request-form-authoring` | Console | `/entitlements?tab=requestForm`, Questions step of the full-workspace editor based on active v4, never published | Light | Request-form authoring |
| `console-request-form-review` | Console | `/entitlements?tab=requests`, recorded v3 questions, original help and answers in Evidence despite active v4, never approved | Light | Recorded answer review |
| `console-request-form-bulk` | Console | `/entitlements?tab=requests`, two explicit form-bearing requests in bulk Evidence with requester identities and separate recorded questions, help and answers, never approved | Dark | Guided bulk evidence |
| `console-approval-policy` | Console | `/entitlements?tab=approvalPolicies`, **Synthetic data in production** policy, off, reading form v3 after v4 was published; never saved or turned on by the capture | Light | Approval policy |
| `console-approval-policy-answers` | Console | The same policy, **Which answers are OK** pop-up, never saved | Light | Which answers are OK |
| `console-approval-policy-preview` | Console | The same policy, **Preview** pop-up against the five pending resource requests; approves nothing | Light | Policy preview |
| `console-notification-inbox` | Console | `/notifications`, category/unread filters and selected exact notification | Dark | Administrator inbox |
| `console-notification-preferences` | Console | `/profile`, **Edit preferences** workspace with independent administrator channel/cadence and digest controls, never saved | Light | Administrator preferences |
| `console-notification-readiness` | Console | `/settings?tab=notifications&notificationView=health`, evidence and remediation for storage, hosting, email, public links, and disabled workers | Dark | Notification readiness |
| `console-analytics-cost` | Console | `/analytics?tab=cost` | Light | Cost |
| `console-pricing` | Console | `/pricing`, **Prices** section filtered to `2024-11-20` | Dark | Pricing |
| `console-pricing-catalog` | Console | `/pricing?tab=catalog`, with online checks on and a fictional new version ready to review. The demo signs it with a key it makes at start-up, and reaches no network | Light | Public catalog |
| `console-pricing-catalog-review` | Console | **Review** on the same page: the **What changes** step of that fictional version, never activated by capture | Dark | Review new prices |
| `console-billing-data` | Console | `/pricing?tab=billing`, untested fictional Azure/AWS/GCP/Anthropic source configurations and published/draft upload history; no provider calls | Light | Billing data |
| `console-anthropic-billing` | Console | `/pricing?tab=billing`, **New billing connection** with **Anthropic (Claude API)** and **MOSAIC fetches them** chosen, fictional IDs and the setup steps open; never created | Light | Anthropic billing figures |
| `console-anthropic-billing-edit` | Console | **Edit** on the fictional Anthropic connection in the same list, never saved | Dark | A saved Anthropic connection |
| `console-billing-review` | Console | `/pricing?tab=billing`, latest fictional Azure draft opened in **Review billing run**, quantities/rates, exclusions, bindings and effective date; never published by capture actions | Dark | Billing rate review |
| `console-billing-comparison` | Console | `/pricing?tab=billing`, a fictional month of Anthropic's figures opened in **Review billing run**, scrolled to the comparison with **Figures** open for one model. Added on demand, near the end, because it adds an endpoint, prices and usage; never published by capture actions | Light | Anthropic's figures beside MOSAIC's |
| `console-analytics-consumers` | Console | `/analytics?tab=consumers` | Light | Consumers |
| `console-analytics-mcp-model-use` | Console | `/analytics?tab=consumers`, scrolled to **Model use through MCP servers** | Dark | Model use through MCP servers |
| `console-analytics-limits` | Console | `/analytics?tab=limits` | Dark | Grant limits |
| `console-gateway-telemetry` | Console | Contoso AI Gateway, **Overview** section, scrolled to **Telemetry** | Light | Gateway telemetry |
| `console-analytics-reliability` | Console | `/analytics?tab=reliability` | Dark | Reliability |
| `console-new-models-waiting` | Console | `/entitlements?tab=newModels`, two fictional new models waiting for three cost centers, with **Details** open for one whose rule changed. Added on demand, near the end | Light | New models waiting for approval |
| `console-cost-center-new-models` | Console | Customer Support → **New models**, its waiting models, two rules and the preview; added the same way, and nothing is edited | Light | A cost center's rules for new models |
| `console-new-model-settings` | Console | `/settings?tab=newModels`, with holding new models on; added the same way | Light | What rules may do |
| `console-environments` | Console | `/settings` | Light | Environments |
| `console-azure-connections` | Console | `/settings?tab=connections`, commercial host identity and fictional Government service principal | Dark | Azure connections |
| `console-environment-findings` | Console | `/settings?tab=findings` | Dark | Environment findings |
| `console-runtime-configuration` | Console | `/settings?tab=runtime`, read-only deployment details, Entra identity and app-registration references, directory availability, granted/missing Graph consent with role IDs, and separate complete-group-read status; local demo authentication with a fictional directory double | Light | Runtime configuration |
| `console-email-settings` | Console | `/settings?tab=notifications&notificationView=email`, saved Graph mailbox, read-only access checks and last explicit test | Light | Email setup |
| `console-teams-shared` | Console | `/settings?tab=notifications&notificationView=teams`, selected fictional Workflow with denied vault access, correction guidance and saved test | Light | Shared Teams access |
| `console-teams-private` | Console | `/settings?tab=notifications&notificationView=personalTeams`, saved bot registration, caller-scoped runtime access check, installation, opt-in and test | Dark | Private Teams access |
| `portal-request-access` | Portal | `/catalog`, GPT-4o mini's exact Commercial offering with its administrator-authored summary selected in the access drawer, never submitted | Light | Request access |
| `portal-request-form` | Portal | `/catalog`, exact Commercial GPT-4o mini under General in Offering/Questions/Review, fictional v4 question help and draft answers reviewed but never submitted | Light | Guided request form |
| `portal-request-form-questions` | Portal | `/catalog`, Questions for Commercial GPT-4o mini, with single-choice Other and multiple selections plus a fictional write-in, never submitted | Light | Flexible request questions |
| `portal-access` | Portal | `/access`, grouped model rows and an exact grant's **Connection details** open in a drawer | Light | My access |
| `portal-connection-cost-center` | Portal | `/access`, the GPT-4o grant under General with **Connection details** open, scrolled to **Cost center header** | Light | Choosing a cost center |
| `portal-cost-center-header` | Portal | The same GPT-4o grant under General with the popover beside **Cost center header** open and its order expanded | Dark | What the header does for you |
| `portal-pool-connection` | Portal | `/access`, Claude Sonnet 4.5 selected, **Connection details** drawer scrolled to **Authentication** and the shared-key note | Dark | Models that share a key |
| `portal-mcp-connection` | Portal | `/access`, Automatic Customer Insights MCP access with token-only **Connection details** open | Dark | MCP connection |
| `portal-government-connection` | Portal | `/access`, exact AzGov GPT-4o mini direct grant under General, **Connection details** open | Light | Government key access |
| `portal-government-mcp-connection` | Portal | `/access`, exact AzGov MCP direct grant under General, custom-header **Connection details** open | Dark | Government MCP connection |
| `portal-requests` | Portal | `/requests?status=pending`, mixed request kinds with caller-owned recorded v3 governance answers expanded while v4 is active | Dark | My requests |
| `portal-my-cost-centers` | Portal | `/cost-centers`, own memberships and General charging option with creation entry point | Light | My cost centers |
| `portal-find-cost-centers` | Portal | `/cost-centers?view=discover`, administrator-published centers with public purposes and caller membership states | Dark | Find cost centers |
| `portal-cost-center-join` | Portal | Published Claims Operations join form with justification filled in, never submitted | Light | Request to join |
| `portal-cost-center-membership-status` | Portal | `/requests?kind=costCenterMembership&status=completed`, approved Finance join with confirmed directory membership and distinct token/access guidance | Dark | Membership progress |
| `portal-cost-center-request` | Portal | `/cost-centers/new`, proposal with optional group and contact suggestions, never submitted | Light | Request a cost center |
| `portal-approval-queue` | Portal | `/managed-cost-centers?tab=approvals`, fictional technical POC's Customer Support membership and resource queue | Light | Delegated approval queue |
| `portal-approval-review` | Portal | `/managed-cost-centers?tab=approvals` opens the resource request's direct review route, with recorded answers and decision consequences; never submitted | Light | Review delegated access |
| `portal-managed-center` | Portal | `/managed-cost-centers/{center}`, fictional contact's Customer Insights with this month, the shared budget and what's waiting | Light | A contact's cost center |
| `portal-managed-center-usage` | Portal | `/managed-cost-centers/{center}?tab=usage`, spend by day, caller and resource | Light | Who and what is spending |
| `portal-managed-center-budgets` | Portal | `/managed-cost-centers/{center}?tab=budgets`, shared budget, each person by role, and pooled quotas | Dark | A center's budgets |
| `portal-change-request` | Portal | `/managed-cost-centers/{center}/change`, a drafted amount, never sent | Light | Ask for a change |
| `portal-change-requests` | Portal | `/managed-cost-centers/{center}?tab=changes`, one request waiting and one applied | Light | Follow a change request |
| `portal-cost-center-request-status` | Portal | `/requests?kind=costCenter&status=completed`, approved Knowledge Engineering with setup still required | Dark | Track incomplete setup |
| `portal-automatic-access` | Portal | `/access`, exact Customer Insights MCP offering's inherited-access drawer | Light | Automatic access |
| `portal-usage` | Portal | `/usage`, the default portal landing page with icon-based, collapsible section navigation | Light | Usage & cost |
| `portal-usage-resources` | Portal | `/usage?tab=resources`, **By resource** with exact offering context | Dark | Usage by resource |
| `portal-usage-breakdowns` | Portal | `/usage?tab=breakdowns`, **Cost centers** and pooled quotas | Light | Usage breakdowns |
| `portal-budget-banner` | Portal | `/access`, with the budget banner for Customer Insights | Light | Budget banner |
| `portal-notifications` | Portal | `/notifications`, personal request/usage updates, category/unread filters and exact links | Light | Personal inbox |
| `portal-notification-preferences` | Portal | `/notification-preferences`, per-category channels/cadence; example saved preferences, never submitted during capture | Dark | Personal notification preferences |
| `portal-notification-digests` | Portal | `/notification-preferences`, scrolled to daily/weekly/monthly schedules, quiet hours and threshold reminder controls | Light | Usage summaries and alert timing |
