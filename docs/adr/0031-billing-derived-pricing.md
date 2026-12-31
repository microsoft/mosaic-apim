# ADR 0031: Reviewed billing-derived model pricing

**Status:** Accepted

**Extends:** [ADR 0020](0020-price-list.md); preserves its dated price book and shared pricer.

**Extended by:** [ADR 0055](0055-anthropic-billing-data.md), which adds Anthropic's own usage and cost
figures, and warns when a template file is imported for another pricing cloud than it names.

## Context

Public prices and manually entered rates can differ materially from negotiated cloud consumption
costs. Administrators need reproducible effective rates from detailed billing evidence without
turning gateway telemetry into an invoice or letting an export silently change budgets.

The original ADR's list-price-only description remains a historical record. This decision adds
another sourced price origin; it does not replace provider billing or change runtime model access.

## Decision

- Accept supported uploads and read-only connections for Azure amortized Cost Details/exports,
  AWS CUR/CUR 2.0 in S3, and GCP detailed BigQuery billing exports. Both acquisition paths use one
  bounded normalization/derivation pipeline. Customers provision exports, IAM/trust and datasets.
- Accept USD source currency only. Derive quantity-weighted contract-discounted consumption rates,
  including attributable amortized commitments but excluding tax and one-off credits. Missing
  prepaid allocation, unknown units, ambiguous dimensions and zero denominators are review issues,
  never invented free or blended input/output rates.
- Keep account/resource, model/version, region, tier, routing and usage category distinctions.
  Publish only supported token, PTU-hour, or substantiated deployment-month rates. Do not extend
  telemetry for caches, modality, provider capacity units or other unmeasured dimensions.
- Default the observation to the previous complete calendar month and activation to the UTC
  approval date. Store source month independently of effective date and invoice month. Explicit
  backdating is an acknowledged correction that can revise reports and budget status.
- Require administrator evidence/mapping review and **Publish rates**. Ambiguous/cross-account
  bindings and replacement of a manual override require explicit decisions. A partial candidate
  must not displace a usable complete rate.
- Persist immutable prepared price versions and reveal them through one audited, concurrency-
  protected publication marker. Readers cannot observe a partly prepared publication. Repeated
  approval is idempotent; stale previews must be reloaded.
- Preserve tenant-scoped normalized evidence in bounded chunks, source fingerprints/manifests,
  exclusions, mappings and derivation version. Do not archive raw invoices or upload bodies.
  Reference evidence with internal `mosaic://` identifiers. Portal users see cost basis, not
  account-level evidence.
- Use the isolated API-only management vault for stored billing credentials, never a gateway
  runtime key. Federation is preferred. Provider adapters implement bounded HTTP/token exchange;
  they do not supply a general AWS/GCP SDK credential-discovery mechanism.
- Enable monthly schedules only per explicit connection opt-in. The background worker polls and
  prepares drafts under leases; it never publishes. Durable storage and an always-on API host are
  operational prerequisites. Changed/late data produces another draft, not rewritten approvals.
- Keep every cost consumer on the shared pricer: Analytics, forecasts, chargeback, portal and
  budgets. Carry public/manual/billing-derived/mixed provenance. Existing budget checks, not
  billing connectors, reconcile blocking after rates change.

## Consequences and boundaries

Estimates better reflect observed contracted rates but are not invoice reconciliation. Source
month, incomplete coverage, cache overestimation, reserved idle cost and unpriced usage remain
important qualifications. A completed calendar month is not proof that all adjustments arrived.

Read-only queries/object reads can cost money. Permission checks, limits, expired credentials and
failed/empty acquisitions must remain visible and cannot remove approved prices. Live provider
validation needs authorized real billing datasets; mocked tests and fictional screenshots prove
only their local paths.

There is no FX, automatic publication, IAM/export provisioning, new AWS/GCP public seed, runtime
deployment capability, or administrator percentage/fixed-dollar markup feature. This work relates
to issue #165's actual-cost direction but does **not** close its additional markup requirements.

## Amendment, 29 December 2026: signing in to AWS and Google without a stored key

**What was wrong.** Federation is the preferred way to sign in, and two things about it didn't hold:

- For Google, one value was used for two names. MOSAIC asked Entra for a token for Google's name for its
  identity provider, which is no application in any tenant. So signing in without a stored key couldn't work.
- For AWS, a connection without an audience used Entra's own token-exchange audience.
  [ADR 0043](0043-token-exchange-for-other-clouds.md) refuses that one for a gateway, because a token for it
  could be used to sign in to Entra.

**Decision.**

- **One audience, named by the deployment.** `MOSAIC_BILLING_FEDERATION_AUDIENCE` holds the application ID
  URI of an app registration that exists only for this. It has to have the form an endpoint's Entra
  audience has, and it follows ADR 0043's rule. It's checked when it's used, so a wrong value stops
  billing sign-ins and nothing else. Empty, the default, means that MOSAIC doesn't sign in this way.
- **A setting, and not a field on the connection.** An earlier version of MOSAIC refuses a stored connection
  with a field it doesn't know, and then can't list any. It's also the same for every connection, because
  they all use the API's identity.
- **An AWS connection can still have an audience of its own.** It wins over the setting and is held to the
  same rule, because any other address could belong to one of Azure's own services, and a token for one of
  those mustn't leave Azure. It's checked when it's used and when someone saves a new one. A connection
  stored with another value still loads, so the list of connections keeps working.
- **AWS gets only version 1 tokens.** It doesn't compare the audience of the other kind.
  [ADR 0050](0050-bedrock-key-renewal.md#amendment-29-december-2026-the-audience-has-to-be-named) has the sources.
  Google compares it for both kinds.
- **The addresses are in the code.** A token or a signed request goes to `sts.googleapis.com`,
  `iamcredentials.googleapis.com` or `oauth2.googleapis.com`, each with one exact path, or to AWS STS in the
  connection's region. MOSAIC doesn't use an address from a stored file. A file that names any other is
  refused, because it was made for something else. No sign-in follows a redirect.
- **No fallback.** A connection without a stored credential never uses one because the setting is missing.
  Connections that have one work as before.

**Rejected:** keeping the old AWS default for connections that relied on it. They stop until someone names
another audience, which is a small change in AWS. The [upgrade guide](../upgrades.md) says how.

**Setup files, and still no provisioning by MOSAIC.** `infra/billing-access/` has a CloudFormation template for AWS
and a script for Google. An administrator of that cloud runs them, so they need nothing but that cloud's own
console or shell. Each grants reading one folder or one table, to MOSAIC's identity only. MOSAIC itself creates
nothing there and holds no permission to. The API's tests run both readers against what the files grant, from the
sign-in to a month's rows, so a reader that comes to need more fails a test.

**The Google script shares nothing.** The pool, its one provider and the service account are for one table and one
identity. It grants nothing if a name is taken by anything it didn't make for them, because an account keeps what it was
given before, and Google knows an identity by the pool and not by the provider. It looks at who can use them, and at
what they may do in the project, the dataset and the table. The pool and the account carry a note of the table, since
Google can't list everything an account can read.

**Not known yet.** All of this is tested against stand-ins. No real AWS or Google account has accepted
the sign-in, or run these files. [Verification](../verification.md#billing-connections) says what the first run has
to show.

See [Pricing](../pricing.md) for supported schemas, credential forms, exact deployment settings,
least-privilege guidance, source/query limits and recovery.
