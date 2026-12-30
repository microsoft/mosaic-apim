# Development and quality checks

[Documentation](README.md) | [MOSAIC](../README.md)

- [Prerequisites](#prerequisites)
- [Runtime versions](#runtime-versions)
- [Local development](#local-development)
- [Local runtime assets](#local-runtime-assets)
- [Cost-center development and old MVP data](#cost-center-development-and-old-mvp-data)
- [Quality checks](#quality-checks)
- [Branches and merging](#branches-and-merging)

## Prerequisites

For an offline local run, Python, uv, Node.js, and npm are sufficient; Azure identity and
subscription permissions below apply when connecting to Azure or [deploying](deployment.md).

- Azure subscription where the deployer can create resources and role assignments
- Microsoft Entra role capable of managing app registrations and service principals (Application
  Administrator or broader), assigning the initial app role, and granting the model client's
  tenant-wide consent. Agent identity and security-group lookup also need a privileged
  administrator to consent the API managed identity's Microsoft Graph application permissions:
  `User.ReadBasic.All`, `GroupMember.Read.All` and `AgentIdentity.Read.All`. Application and
  managed-identity search optionally uses `Application.Read.All`; person thumbnails optionally
  use separately consented `ProfilePhoto.Read.All`. Neither optional permission is required for
  onboarding people or agents. See [Optional Entra person photos](identity-photos.md).
  Notification routing to all actual administrators additionally requires `Application.Read.All`
  and complete direct app-role/group-member discovery; signed-in principal inventory is not a
  substitute. See [Notification routing](notification-routing.md).
- Cost-center group creation/member editing optionally needs additional **API-identity** consent:
  `Group.Create` for creation, `GroupMember.ReadWrite.All` for user membership writes, and
  separately consented `Application.ReadWrite.All` to add service principals. None is required
  for the directory-read baseline or APIM runtime checks. See
  [optional group-management setup](deployment.md#optional-cost-center-group-management).
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli)
- [Azure Developer CLI](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd)
- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node.js 24 and npm
- Docker for local container validation

These are the combined development tools, not prerequisites for every deployment path.
For the [before-deployment service/permission checklist](deployment.md#before-you-deploy) and
the separate tool requirements for azd versus standalone Terraform, see [Deployment](deployment.md).
The public reference does not require pre-created hosting/backing services or private networking.

The reference development target is region `eastus2` with environment name `mosaic-dev`. Supply
your own subscription when deploying.

## Runtime versions

The API runs on Python 3.12, and the federal demo and the MCP test servers on Python 3.13. The
console and portal build on Node.js 24. Maintainers move these lines on purpose:
[Dependabot](../.github/dependabot.yml) proposes new digests and patch releases of the Python and
Node images, but not a new minor or major version.

Review the lines twice a year against the end-of-life dates for
[Python](https://devguide.python.org/versions/) and
[Node.js](https://github.com/nodejs/release#release-schedule). Choose a Node.js line that is or
will become LTS. In December 2026, the scheduled dates were April 2028 for Node.js 24, October
2028 for Python 3.12, and October 2029 for Python 3.13.

To move a line, change these together in one pull request:

- **Dockerfiles:** the tag and digest on every `FROM` line that uses the image.
- **CI:** `python-version`, `node-version` and the `--python` arguments in
  [`ci.yml`](../.github/workflows/ci.yml), and `python-version` in
  [`price-catalog.yml`](../.github/workflows/price-catalog.yml).
- **Python tool settings:** `requires-python` in both `pyproject.toml` files, the ruff and mypy targets in
  the [root one](../pyproject.toml), and the ruff targets in `demo/federal/ruff.toml` and
  `e2e/mcp-servers/ruff.toml`.
- **Hashed requirements:** for the demo and the test servers, set `PYTHON_VERSION` in
  `e2e/mcp-servers/compile_requirements.py`, then run it and
  `demo/federal/compile_requirements.py`, which shares the setting. These images install only
  prebuilt wheels, so every pinned package needs one for the new Python version.
- **Documentation:** the [prerequisites](#prerequisites) here, and every other page that names the
  version.

Then build each image you changed. CI builds only the MCP test servers' M-tools image.

## Local development

From the repository root, install both applications' dependencies:

```powershell
uv sync --all-packages --group dev
npm ci --prefix apps\web
npm ci --prefix apps\portal
```

Run the API from the repository root with the opt-in local modes:

```powershell
$env:MOSAIC_ENVIRONMENT = "local"
$env:MOSAIC_AUTH_MODE = "local"
$env:MOSAIC_REPOSITORY_BACKEND = "memory"
$env:MOSAIC_TENANT_ID = "local-development"
uv run mosaic-api
```

Local authentication grants both the `Admin` and `User` app roles by default. Set
`MOSAIC_LOCAL_ROLES` to narrow it — `'["User"]'` simulates an end user who must not reach an
administrative route. The setting is rejected outside local and test environments.

Directory lookup is available automatically with Entra authentication; no environment-variable
switch is required or supported. The API reads Microsoft Graph through its Azure credential,
using its managed identity in Azure, and still needs tenant-administrator consent for the
permissions listed above. Local authentication has no live directory lookup, so administrators
use manual entry instead.

Group-claim enforcement has its own setting:

| Setting | Default | Purpose |
| --- | --- | --- |
| `MOSAIC_ENTRA_GROUP_CLAIMS` | `true` | Records whether bootstrap configures `groupMembershipClaims: SecurityGroup` on the runtime/API registrations. Without usable group claims, custom-center Automatic and individual token paths cannot prove membership; a direct token grant is not a bypass. |

Usage figures have their own settings. See [Usage analytics](usage-analytics.md).

| Setting | Default | Purpose |
| --- | --- | --- |
| `MOSAIC_USAGE_SOURCE` | `auto` | `rollups` reads usage rolled up from gateway logs. `simulated` makes the portal's figures up from the caller's real grants, and Azure refuses it. `auto` means `rollups` in Azure and `simulated` elsewhere. |
| `MOSAIC_USAGE_ROLLUP_ENABLED` | `true` | Runs the job that rolls gateway logs up into Cosmos. |
| `MOSAIC_USAGE_ROLLUP_INTERVAL_SECONDS` | `900` | How often the job runs, from 60 to 86,400 seconds. |
| `MOSAIC_USAGE_ROLLUP_RETENTION_DAYS` | `400` | How long daily figures are kept, from 62 to 3,650 days. Monthly figures are kept for good. |
| `MOSAIC_USAGE_ROLLUP_BACKFILL_MAX_DAYS` | `90` | How far back a gateway's first rollup, a catch-up after downtime, and a backfill without `days` read, from 1 to 730 days. |
| `MOSAIC_LOG_ANALYTICS_ENDPOINT` | `https://api.loganalytics.azure.com` | The host/default Log Analytics query endpoint. External resources use their connection's cloud profile; this setting does not redirect Government queries or select their credentials. |

Budgets and their email have these. See [Budgets and alerts](budgets-and-alerts.md#settings).

| Setting | Default | Purpose |
| --- | --- | --- |
| `MOSAIC_BUDGETS_ENABLED` | `true` | Runs the background check that judges budgets, emails at thresholds, and blocks cost centers. It runs only where usage comes from rollups. Off, budgets are kept but never judged. |
| `MOSAIC_MODEL_ONBOARDING_ENABLED` | `true` | Run the worker that [checks model catalogs and moves onboarding plans along](model-onboarding.md). It never reads a catalog or deploys until an administrator turns that on. |
| `MOSAIC_BEDROCK_KEY_WORKER_ENABLED` | `true` | Run the worker that [renews the Bedrock API keys](model-endpoints.md#renew-a-bedrock-key-automatically) an administrator turned that on for, and follows them to each gateway. It reads no other key. |
| `MOSAIC_AWS_FEDERATION_AUDIENCE` | Empty | The application ID URI MOSAIC asks Microsoft Entra for a token for when it signs in to an AWS role, to [renew a Bedrock key](model-endpoints.md#renew-a-bedrock-key-automatically) or read AWS's model list, such as `api://<application ID>`. The role's trust policy names it. Empty means that it doesn't sign in to one. |
| `MOSAIC_BILLING_REFRESH_ENABLED` | `true` | Poll in-flight billing acquisitions and run explicitly opted-in monthly draft schedules. Never publishes rates. |
| `MOSAIC_BILLING_REFRESH_INTERVAL_SECONDS` | `300` | Billing worker tick, 30–86,400 seconds. Durable schedules also need an always-on API host; see [billing operations](pricing.md#schedules-late-data-and-recovery). |
| `MOSAIC_BILLING_FEDERATION_AUDIENCE` | Empty | The application ID URI MOSAIC asks Microsoft Entra for a token for when it [reads AWS or Google bills without a stored key](pricing.md#connections-and-least-privilege), such as `api://<application ID>`. Empty means that it doesn't sign in that way. |
| `MOSAIC_BUDGET_INTERVAL_SECONDS` | `900` | How often every budget is checked, from 60 to 86,400 seconds. |
| `MOSAIC_BUDGET_FAST_INTERVAL_SECONDS` | `300` | How often a budget at 90% or more, with a threshold or a block to come, is checked, from 60 to 3,600 seconds. |

The Graph sender mailbox and separate budget-email switch are saved in
**Settings > Notifications > Email**, not deployment environment variables. The removed
`MOSAIC_DEPLOY_EMAIL` and `MOSAIC_EMAIL_SUGGESTED_*` settings no longer provision or configure email.

Approval and notification worker settings, channel prerequisites, and delivery semantics are
documented in [Approvals and notifications](approvals-and-notifications.md#hosting-settings).
In-app notifications default on; general email, Teams, and recurring summaries remain opt-in.
Saved configuration is not proof that a worker stays awake or a provider delivered a message.

Logging has one setting.

| Setting | Default | Purpose |
| --- | --- | --- |
| `MOSAIC_LOG_LEVEL` | `INFO` | The least severe level the API logs, to stdout and, when `MOSAIC_APPLICATIONINSIGHTS_CONNECTION_STRING` is set as `azd` sets it, to Application Insights. Libraries log at this level too, but the loggers for the Azure SDK's HTTP calls and the Azure Monitor exporter's uploads never go below `WARNING`. |

With `MOSAIC_APPLICATIONINSIGHTS_CONNECTION_STRING` set, the API also records each request it
serves in Application Insights, as a row in `AppRequests` named for its method and route, such as
`GET /api/v1/principals/{principal_id}`, with its status code and duration. Its URL keeps the
query's parameter names, but each value is recorded as `REDACTED`, so the text someone types into
the directory search isn't kept, and a query that can't be read that way is left out. If redaction
fails, the request is recorded without its URL and the API logs a `request_query_redaction_failed`
warning. The health probes `/healthz` and `/readyz` aren't recorded, because App Service's health
check and the deployment's smoke checks call them often enough to bury the rest. Nor is the root,
`/`, which App Service's Always On pings every five minutes: it answers `GET` and `HEAD` with an
empty `200` that needs no sign-in. A request to any other path is recorded, even one that gets
`404`. No header or body of a request or response is recorded, so no bearer token or API key
reaches Application Insights; don't set OpenTelemetry's
`OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_*` variables, which would record the headers they name.
HTTPX client auto-instrumentation remains disabled: outbound URLs do not pass through the API's
request-redaction hook.
Without the connection string, nothing is instrumented.

In a second terminal, from the repository root:

```powershell
Set-Location apps\web
npm run dev
```

For the portal, use a third terminal from the repository root:

```powershell
Set-Location apps\portal
npm run dev
```

The console serves on `http://localhost:5173` and the portal on `http://localhost:5174`.
The console's runtime browser configuration is described in the [web application reference](../apps/web/README.md).

`apps/web/public/config.js` selects local auth and `http://localhost:8000`. Do not deploy that file
as configuration: the web container regenerates it from App Service environment variables on
startup.

That local configuration explicitly sets `portalUrl` to `http://localhost:5174`. Local auth still
skips the console role gate; this value does not redirect anyone or change their roles. Entra-mode
development must also supply an explicit portal origin. HTTP loopback is accepted only when the
console itself runs on loopback; a deployed console requires HTTPS. Missing or invalid configuration
leaves Sign out available and shows guidance instead of a portal link.

## Local runtime assets

MOSAIC serves its runtime application assets from its own deployment, not third-party CDNs.
This includes JavaScript, CSS, fonts, images, workers, and WebAssembly. Keep an explicit,
versioned repository copy of any asset that would otherwise be downloaded at runtime.
Dependencies installed normally through npm or Python and included in the deployed bundles
do not need a second checked-in copy; do not commit `node_modules`.

The console and portal bundle their dependencies with Vite. Their Application Insights SDK
has CDN configuration synchronization disabled, so remote configuration cannot change the
checked-in runtime behavior. Telemetry uploads remain enabled when configured. API calls,
Entra sign-in redirects and provider-owned sign-in pages, external documentation links, and
content returned by APIs are not vendored or redirected by this rule.

The API serves Swagger UI at `/docs`, ReDoc at `/redoc`, and their assets at `/docs-assets/`.
The files live inside `apps/api/src/mosaic_api/static/`, so the API wheel and existing Docker
build include them without a runtime download. The console and portal vendor the Outfit and
JetBrains Mono variable fonts (Latin and Latin Extended) under `src/fonts`, each beside its SIL
Open Font License, from pinned Fontsource distributions. ReDoc's Montserrat and Roboto fonts (weights
300, 400, and 700, including their language subsets) are vendored from pinned Fontsource
distributions rather than loaded through Google Fonts. Swagger's remote validator is
disabled. ReDoc's bundled search worker stays local; its branding image is also vendored.

Both frontends and the API send an asset-source Content Security Policy. The frontend HTML
also declares it for Vite development/preview. Scripts, styles, fonts, images, and workers
cannot load from remote origins; media and web manifests are local as well. Local inline
theme initialization and Fluent UI styles,
data images/fonts, and locally generated blob images/workers remain supported. There is no
`connect-src` or `default-src` restriction: this policy does not block legitimate external API
or telemetry traffic. This is asset-source enforcement, not a complete XSS-hardening policy.
If adding WebAssembly, bundle its bytes locally and explicitly review CSP execution support;
do not enable unrestricted evaluation or add a CDN fallback.

### Updating vendored documentation assets

`static/vendor-manifest.json` records upstream versions, archive URLs and SHA-256 digests,
local file digests, and the sole ReDoc patch. License files, Swagger's NOTICE, and bundled
dependency/worker license notices are checked in beside the distributions.
`.gitattributes` preserves the static files' exact bytes across operating systems.

1. Download exact releases with `npm pack swagger-ui-dist@<version> redoc@<version>` into a
   temporary directory, using the normal configured package registry. Verify archive hashes
   and upstream license terms before importing; never download at application startup.
2. From Swagger's `package/`, copy `swagger-ui-bundle.js`, its `.LICENSE.txt`, `swagger-ui.css`,
   `LICENSE`, and `NOTICE` into a versioned static subdirectory. From ReDoc's `package/bundles/`,
   copy `redoc.standalone.js`, its `.LICENSE.txt`, and the embedded worker's `.LICENSE.txt`;
   copy `package/LICENSE` as well. Do not copy upstream example HTML or CDN initializers.
3. Keep the ReDoc branding SVG locally. Apply the manifest's single URL replacement to the
   imported standalone bundle, updating the versioned relative path if necessary. Preserve
   the branding and notices; document any additional necessary patches. Inspect new releases
   for secondary asset/configuration downloads rather than assuming "standalone" means offline.
4. Update the manifest's versions, provenance, archive/file hashes, and patch description,
   along    with the local URLs in `mosaic_api/api_docs.py`. For font updates, import pinned
   `@fontsource/montserrat` and `@fontsource/roboto` packages: keep their `LICENSE`, `300.css`,
   `400.css`, `700.css`, and every `files/` font referenced by those stylesheets. Update the
   local imports in `docs-fonts.css` and record their hashes/provenance too. Remove superseded distributions.
   The relative branding URL must continue to resolve beneath an API reverse-proxy root path.
5. Run the focused API tests and nginx checks, build the wheel and confirm all static files
   are included, then run the production-browser check below. Do not accept a missing local
   asset or a remote fallback as success.

```powershell
uv run pytest apps\api\tests\test_api_docs.py
uv run python -m unittest scripts.tests.test_spa_nginx
npm run build --prefix apps\web
npm run build --prefix apps\portal
uv run --with "playwright>=1.58,<2" python -m playwright install chromium
uv run --with "playwright>=1.58,<2" python -m pytest apps\web\tests\test_local_runtime_assets_browser.py
```

The browser check uses only the fictional demo estate and production-built frontends. It
denies unexpected external requests, exercises both API documentation UIs and ReDoc search,
enables telemetry with intercepted fictional uploads, checks external API connectivity,
and proves that injected remote scripts, styles, fonts, and images are blocked.

## Cost-center development and old MVP data

Custom centers use real Entra membership in connected deployments, through a separately consented
group-management adapter rather than the read-only lookup adapter. Local/demo/test runs must use
fictional directory and group-management doubles for creation, direct-member operations, and
complete eligibility verification. Local manual principal entry is not permission to pretend that
a local roster edit succeeded in Entra.

The direct member-list adapter uses Graph beta to include service principals omitted by v1.0.
That preview listing dependency is not supported for production use and is distinct from APIM's
stable JWT group-claim authorization. Keep beta-list paging and failure cases in fictional tests;
neither they nor policy tests prove live interoperability. See the
[listing limitation](cost-centers.md#members-and-who-may-charge-a-cost-center).

Fixtures should make the center's verified group, exact-resource modes, membership capabilities,
directory-operation state, and per-resource apply state explicit. Include setup-required centers,
read-only verified attachments, successful writes, denied/throttled operations, replication delay,
unknown create outcomes, inherited membership, and key-revocation-pending cases. Keep Automatic
inheritance distinct from personal entitlements; adding a fictional member must not create
per-person automatic grants or change the Automatic-only policy hash.

Keep General's stable built-in exemption in fixtures. Do not use a custom center's name, code,
tenant default, or personal default to bypass membership. Pool-model fixtures must retain both
model identity and pool scope; MCP and model grants remain independent. Government offerings
stay out of the new workflow.

Earlier MVP records based on internal managed groups are not migrated automatically. Explicitly
reconfigure/recreate custom centers and seed a verified fictional binding when resetting a local
estate. Never reinterpret a local group ID as an Entra object ID, silently copy old members to
Entra, broaden individual grants, delete existing data, or redirect charges to General. This is
an MVP reconfiguration boundary, not a production migration/upgrade wizard.

Run focused domain, directory, request, policy, and UI tests with doubles before broader checks.
Do not grant live consent or mutate a tenant merely to make local tests pass. Mocked Graph results,
policy snapshots, and fictional screenshots do not prove live Entra/APIM interoperability or
production scale. Record separately authorized live evidence, and say when it was unavailable.
See [cost centers](cost-centers.md), [verification](verification.md), and
[ADR 0030](adr/0030-entra-backed-cost-centers.md).

## Quality checks

Run from the repository root after installing the application dependencies:

```powershell
uv run ruff check apps/api e2e/mcp-servers
uv run ruff check scripts/deploy_terraform.py scripts/tests/test_deploy_terraform.py
uv run ruff check scripts/price_seed.py scripts/price_refresh.py scripts/public_catalog.py `
  scripts/price_publish.py scripts/tests/test_price_seed.py scripts/tests/test_price_refresh.py `
  scripts/tests/test_public_catalog.py scripts/tests/test_price_publish.py
uv run mypy apps/api/src
uv run pytest apps/api/tests

Set-Location apps\web
npm run typecheck
npm run lint
npm run test
npm run build

Set-Location ..\portal
npm run typecheck
npm run lint
npm run test
npm run build

Set-Location ..\..\e2e
npm ci
npm run test:unit
npm run typecheck
npm run lint
npx playwright install chromium
npm run test:offline
Set-Location ..

az bicep build --file infra\main.bicep
terraform -chdir=infra\terraform fmt -check -recursive
terraform -chdir=infra\terraform init -backend=false -input=false
terraform -chdir=infra\terraform validate
terraform -chdir=infra\terraform test "-var-file=example.tfvars"
az bicep build --file e2e\mcp-servers\deploy\main.bicep
uv run python -m unittest discover -s scripts/tests -t .
uv run ruff check scripts/federal_demo `
  scripts/tests/test_federal_demo.py scripts/tests/test_federal_model_verifier.py `
  scripts/tests/test_federal_access_lifecycle.py scripts/tests/test_federal_job_cleanup.py
az bicep build --file infra\federal-demo\main.bicep
az bicep build --file infra\federal-demo\runtime-only.bicep
az bicep build --file infra\federal-demo\inference-only.bicep
python -m unittest discover -s infra\federal-demo\tests -v
```

The API tests and `scripts/tests` can't reach another computer, sign in to Azure or start `az`. A test that tries
fails and says what it tried. Give the client a fake transport, as `build_arm_client` in `conftest.py` does, and use
`apim_double.FakeCredential` for a sign-in. `apps/api/tests/network_guard.py` has the rules. A name in a fake can be a
real address: MOSAIC adds Azure's suffix to it. Start a new file in `scripts/tests` with `import scripts.tests`, which
puts these rules in place however the file is run.

[CI](../.github/workflows/ci.yml) runs these checks on every pull request into `development`,
`staging` or `main`, and every push to them. Editing a pull request, which includes changing its
base branch, runs CI again, so a retargeted pull request is tested against its new base. CI
additionally runs the MCP fixture servers/deployment kit's isolated pinned-dependency tests
and an M-protected Docker smoke check; their commands live in the
[MCP fixture guide](../e2e/mcp-servers/README.md). The E2E browser checks use mocked traffic and
temporary contexts, not live fixtures or persona profiles; CI installs Chromium's Linux system
dependencies as well.

Terraform's tests use mocked providers and fictional inputs; no Azure account or resource creation
is involved. Standalone deployment helpers share the existing scripts test job. See the
[Terraform guide](../infra/terraform/README.md) for operator prerequisites and live deployment steps.

The [federal demo runtime](../demo/federal/README.md#run-and-validate) has its own pinned environment
and isolated test/lint commands. Its CI job does not make live directory, gateway, or model calls.

### Focused keyboard and feedback checks

`apps\web\tests\test_dialog_accessibility_browser.py` exercises the real apps against the
fictional screenshot estate. It reserves API/console/portal ports 18049/15149/15249, uses
isolated Chromium contexts, and refuses external browser requests. Run it from the repository
root with the matching API development environment and Playwright installed:

```powershell
$env:PYTHONPATH = "$($PWD.Path)\apps\api\src;$($PWD.Path)\apps\api\tests"
$env:NODE_OPTIONS = ($env:NODE_OPTIONS + ' --no-experimental-webstorage').Trim()
uv run --frozen --with "playwright>=1.58,<2" python -m pytest apps\web\tests\test_dialog_accessibility_browser.py
```

The tests verify keyboard focus and delivery to Fluent's native/fallback announcement mechanism,
not speech from NVDA or Narrator. Report any unperformed screen-reader spot check explicitly.
Keep failed/debug captures out of Git; documentation images still come only from the official
[fictional redacted capture](screenshots.md).

<a id="merging-into-main"></a>

## Branches and merging

Changes move through three long-lived branches. [CONTRIBUTING.md](../CONTRIBUTING.md) walks a
contributor through it.

```text
feature branch → development → staging → main
```

- **`development`** is the default branch. Every change starts from it and returns to it through a
  pull request, merged by squash so it lands as one commit.
- **`staging`** takes promotions from `development`. A maintainer deploys it to a test estate and
  runs the [live verification](verification.md) before [promoting it further](#promote-a-batch).
- **`main`** takes promotions from `staging`, and hotfixes. It holds released code, and releases
  are tagged from it.

A promotion is a pull request from `development` into `staging`, or from `staging` into `main`,
merged with a merge commit. Squashing or rebasing would give the promoted commits new SHAs, and the
branches would drift apart until promotions conflicted. With merge commits,
`git log --first-parent main` lists one entry per promotion. A hotfix branches from `main` as
`hotfix/<topic>` and merges into `main`; a second pull request then brings the fix into
`development`.

Each push to `main` prepares a draft release, through the
[Draft release](../.github/workflows/draft-release.yml) workflow. When no draft exists, it creates
one for the next version: a minor version after a promotion, and a patch version after a hotfix.
Its notes are generated from the pull requests merged since the latest release and grouped by
[`release.yml`](../.github/release.yml). When a draft already exists, the workflow leaves its notes
alone and moves its target to the new commit. A maintainer edits the notes and publishes the
draft, which creates the tag.

Three rulesets protect the branches. Nobody can force-push to them or delete them, and changes
reach them only through pull requests.

- **Protect development** applies to everyone, administrators included. A pull request must pass
  `CI result` and the Microsoft CLA check (`license/cla`), be up to date with `development`, and
  have every review conversation resolved. It merges by squash, so the history stays linear.
  Copilot reviews each new pull request.
- **Protect staging and main** applies to everyone, administrators included. A pull request must
  pass `CI result`, `license/cla` and `Branch flow`, and have every review conversation resolved.
  It merges with a merge commit. It doesn't have to be up to date: the merge commit a promotion
  adds never reaches `development`, so that rule would block every later promotion. CI tests the
  pull request's merge result instead.
- **Require review** asks for one approval on all three branches, from someone with write access,
  and a new push dismisses earlier approvals. It's in evaluate mode: GitHub records whether each
  merge would have met it, but doesn't block one that has no approval. If it's made active,
  repository administrators can still bypass it, and only it, when merging a pull request, so a
  sole maintainer can merge their own work. Either way, [code owners](../.github/CODEOWNERS) are
  asked to review each pull request.

[`Branch flow`](../.github/workflows/branch-flow.yml) fails a pull request into `staging` unless it
comes from this repository's `development`, and one into `main` unless it comes from `staging` or
a `hotfix/*` branch. It also fails a promotion from `staging` into `main` whose description doesn't
[record the staging deployment and live checks](#promote-a-batch). It accepts "not deployed" or
"not run" with the reason, and can't tell whether a record is true.

Editing a pull request, which includes changing its base branch, runs `Branch flow` again. Like CI,
it runs the pull request's own copy of its workflow, so a maintainer's review is what catches a pull
request that edits it. GitHub blocks `pull_request_target`, which would run the default branch's
copy instead, by default in public repositories.

The [Price catalog refresh](../.github/workflows/price-catalog.yml) workflow runs on `development`
every Monday, and on demand. When Azure's public prices or meters changed, it pushes
`automation/price-catalog-refresh` and opens or updates one pull request into `development`. When
they match `development` again, it closes that pull request and deletes the branch.
GitHub Actions can open it only if **Allow GitHub Actions to create and approve pull requests** is
on in the repository's Actions settings. If it's off, the run ends with a link that opens it
instead. GitHub doesn't start CI for a branch a workflow pushes, so close and reopen the pull
request if CI hasn't run on its latest commit. See
[Review the weekly price refresh](walkthroughs/review-price-refresh.md).

CodeQL scans the default branch on every push and weekly, and also scans pull requests into it
opened from branches in this repository. It doesn't scan `staging`, `main`, or pull requests into
them. A promotion carries commits already scanned on `development`, but a hotfix isn't scanned
until its second pull request brings it into `development`. CodeQL doesn't gate merging, because it
doesn't scan pull requests from forks.

### Promote a batch

Both promotions are a maintainer's job. Merge each one with **Create a merge commit**.

1. Open a pull request from `development` into `staging`, and merge it once its checks pass.
2. Deploy `staging` to a test estate, as [Upgrades](upgrades.md) describes, and note the commit.
3. Run the [live checks for the batch](verification.md#verifying-a-promotion).
4. Open a pull request from `staging` into `main` with the
   [promotion template](../.github/PULL_REQUEST_TEMPLATE/promotion.md). GitHub fills in the default
   template unless you name this one, in either of these ways:

   - Open
     <https://github.com/microsoft/mosaic-apim/compare/main...staging?expand=1&template=promotion.md>.
   - Run the GitHub CLI, which opens your editor on the template:

     ```shell
     gh pr create --repo microsoft/mosaic-apim --base main --head staging --title "Staging to main: <batch>" --template promotion.md --editor
     ```

5. Complete **Staging verification**, preferably before you open the pull request, because each
   later edit runs CI again. Record the commit deployed, when, and each check's result. If you
   didn't deploy `staging`, or didn't run a check, say so and give the reason. If `staging` moves
   while the pull request is open, update the record.
6. Merge it, then edit and publish the draft release.

The repository is public, so give the estate a nickname and leave out identifiers, host names,
people and credentials. `Branch flow` fails until both lines have an answer. A hotfix goes straight
into `main` and doesn't need the record.

### Set the version

`__version__` in `apps/api/src/mosaic_api/__init__.py` is MOSAIC's version. The API reports it, and a
signed price package names the oldest version that can use it. Before a promotion to `main`, make it
match the draft release's tag, without the `v`. Change `apps/api/pyproject.toml` and the `mosaic-api`
entry in `uv.lock` with it. A test fails if they differ.

## Publish signed prices

[Publish prices](../.github/workflows/publish-prices.yml) signs `catalog/public-catalog.json` and
pushes it to the `price-catalog` branch. It runs when a new `price_release.json` reaches `main`. The
first job shows the version and each price that changed. The second waits for an approval in the
`price-publishing` environment, then signs, checks its own work and publishes. Until MOSAIC trusts a
key, the workflow publishes nothing.

### Set up the signing key once

A repository administrator does this, from the repository root in PowerShell, with the workspace's
virtual environment and the GitHub CLI signed in.

1. Make the key. Choose a folder that isn't synced or backed up. The command prints only the public
   half.

   ```powershell
   python -m scripts.price_publish generate-key --private-key "$HOME\mosaic-price-signing-key.pem"
   ```

2. Create the environment, with you as the reviewer and `main` as the only branch.

   ```powershell
   $reviewer = gh api user --jq .id
   @{ reviewers = @(@{ type = 'User'; id = [int]$reviewer }); deployment_branch_policy = @{ protected_branches = $false; custom_branch_policies = $true } } | ConvertTo-Json -Depth 4 | gh api -X PUT repos/microsoft/mosaic-apim/environments/price-publishing --input -
   gh api -X POST repos/microsoft/mosaic-apim/environments/price-publishing/deployment-branch-policies -f name=main -f type=branch
   ```

   Then, in **Settings > Environments > price-publishing**, clear **Allow administrators to bypass
   configured protection rules**.

3. Store the private key in that environment, and check that it's listed.

   ```powershell
   Get-Content -Raw "$HOME\mosaic-price-signing-key.pem" | gh secret set PRICE_SIGNING_KEY --env price-publishing --repo microsoft/mosaic-apim
   gh secret list --env price-publishing --repo microsoft/mosaic-apim
   ```

4. Delete the file. GitHub can't show the key again, so keep a copy only if you have an offline place
   for it. If the key is lost, make a new one.

   ```powershell
   Remove-Item "$HOME\mosaic-price-signing-key.pem"
   ```

5. In a pull request, add the printed entry to
   `apps/api/src/mosaic_api/data/price_signing_keys.json`, and its ID to
   `test_the_shipped_keys_are_only_ones_a_maintainer_added`.

**Check that it worked:** after the key reaches `main`, the workflow's first job says that version 1
is ready to sign. Approve the second job. The `price-catalog` branch then has `latest.json` and one
package.

### Replace the key

Ship the new public key in a release while the old one still signs. Installations that haven't
upgraded can't use packages signed with a key they don't have. Once enough have upgraded, change the
secret. Remove the old key in a later release.

A version signed with a removed key can't be compared or published again. If the prices haven't
changed since, raise `revision` in `price_release.json` by one, so they're signed with the new key.
The approval page says that the comparison is missing.

**If the key leaks,** delete the secret first, so nothing more is signed with it. Then ship a release
that removes the key, adds a new one, and raises `revision` in `price_release.json`. Older
installations still trust the leaked key, so tell administrators to turn off online checks, and not
to import signed files, until they upgrade.
