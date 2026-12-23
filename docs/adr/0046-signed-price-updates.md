# ADR 0046: Signed price updates, published apart from the application

**Status:** Proposed

**Extends:** [ADR 0020](0020-price-list.md), whose package format, preview, dated activation and
recovery are unchanged.

## Context

MOSAIC's repository refreshes Azure's public prices every week and builds an importable package from
them. An installation gets those prices only when it upgrades, or when an administrator finds the
file on GitHub, downloads it and imports it. Issue #228 asks for a check inside **Pricing > Public
catalog** that finds a newer package.

Such a check makes the control plane read a file from the internet and offer it as pricing data.
Prices drive cost reports, chargeback and budget blocking. So the application has to know that the
file is the one MOSAIC's maintainers approved, that it's newer than the last one, and that this
version can read it.

SimpleChat already has a design for this:
[signed model catalog updates](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/SIGNED_MODEL_CATALOG_UPDATES.md).
MOSAIC's maintainer chose to follow it.

## Decision

### What is published

**A signed envelope around the existing package.** It's one JSON object with exactly three fields,
each base64: `manifest`, `payload` and `signature`. The payload is a `mosaicPublicCatalog` package,
unchanged. The manifest has a closed set of fields:

| Field | Meaning |
| --- | --- |
| `formatVersion`, `channel` | `1` and `production`. A later channel needs no new format. |
| `revision` | A whole number that only goes up |
| `minimumAppVersion` | The oldest MOSAIC version that can use the package |
| `schemaVersion` | The payload's package version |
| `sha256`, `size` | The payload's exact bytes |
| `publishedAt`, `sourceCommit` | When it was published, and from which reviewed commit |
| `keyId`, `algorithm` | Which trusted key signed it, and `RS256` |

**A data-only branch, `price-catalog`, holds the packages and one pointer.** `latest.json` names a
commit and a file, nothing else. Packages are never replaced. The branch is separate, so publishing
doesn't change `main` or start a release.

**Publishing happens from `main`, after an approval.** A workflow first prepares the package and
shows the reviewer its revision, commit, hash and changes. A second job runs in a protected GitHub
environment, signs, checks its own output with the application's verifier, and pushes. It never
publishes a revision twice or a lower one. Before the second job can start, the first checks that the
environment requires a reviewer and allows only `main`, because GitHub creates an environment with no
protection when a job names one that doesn't exist.

**The revision follows the content.** `data/price_release.json` records the revision, the minimum
version and the hash of the package they describe. `python -m scripts.public_catalog` and the weekly
refresh raise the revision when the package changes, and a test fails when they disagree. So nobody
can change prices under an old revision. The file ships inside the application, which is how an
installation knows which revision its built-in prices match.

### What the application trusts

**Public keys ship inside the application.** An installation never fetches a key, and never trusts
one because it was seen first. Rotating a key means shipping the new one in a release before
publishing with it. A key's ID is made from the key, so an entry can't name one key and hold another.
A release with no key can't use signed packages, and says so.

**The algorithm is fixed in code:** RSA PKCS #1 v1.5 with SHA-256, and keys of at least 3,072 bits.
The manifest's `algorithm` is compared with that. It never selects anything.

**Nothing is believed before the signature is.** The order is:

1. Refuse a file over the size limit.
2. Read the envelope, and only `keyId` and `algorithm` from the manifest.
3. Verify the signature over the manifest's exact bytes.
4. Check the rest of the manifest: format, channel, revision and minimum version.
5. Check that the payload's size and SHA-256 match the manifest.
6. Only then parse the payload, through the same validation as any import.

An envelope that fails any step is refused. It's never treated as an unsigned package instead: a file
with even one of the three fields has to pass. A package that only a newer MOSAIC can read says so.

**The address is built from fixed parts.** The pointer supplies 40 hexadecimal characters and a file
name that fits one pattern. It can't name a host, a repository or a path. Requests follow no
redirects, check certificates, time out, and stop at a size limit. They send no installation,
tenant or usage data.

**An older package can't be replayed.** An online package is refused when its revision is lower than
the newest signed one this installation has staged or activated, or than the one built into the
application. The same revision with different prices is refused too. The revision built into the
application counts as already in use only while an installation still uses its built-in prices. Once
an administrator has activated others, an upgrade doesn't replace them, so that revision is offered.

### What an administrator controls

- **Online checks are off until an administrator turns them on.** The switch is on the page, next to
  the exact address it reads. The change is audited.
- **A check runs only when an administrator asks,** at most once a minute. There is no schedule.
- **A check only stages a package.** It becomes an ordinary draft: someone still reviews it, picks a
  date and activates it. Manual and billing-derived rates stay protected.
- **Files still work, for installations that can't reach GitHub.** A signed file is verified the same
  way. An unsigned one is accepted, because issue #228 requires it and administrators import packages
  they wrote. The preview and the review say **Not signed by MOSAIC**, and the audit event records
  who imported it and that it had no signature.
- **An older signed file can be imported by hand,** with a note that a newer one was seen. Refusing
  it would achieve nothing: the same prices could be imported without the signature.

## Threat model

| Signing protects against | Because |
| --- | --- |
| A changed `price-catalog` branch, for example through a leaked repository token | Without the key, a changed package fails verification |
| A download altered on the way, by a proxy or a mirror | The same |
| A file passed around by hand and edited | It's refused, not downgraded to an unsigned import |
| An old package served again to undo a price change | Its revision is too low |
| A pointer that sends the control plane somewhere else | The address is built from fixed parts |

| Signing doesn't protect against | What limits it instead |
| --- | --- |
| A compromised maintainer account, an approval given by mistake, or a bad commit on `main` | Pull request review, the environment's required reviewer, and each administrator's own review before activation |
| Someone who can change the protected environment's secrets or its rules | GitHub access control. Treat a suspected leak as a compromised key |
| Wrong prices that were reviewed and published | The preview shows every change, and recovery restores the earlier prices |
| Updates being withheld | Nothing detects it. The console shows when the package was published and when it last checked |
| A MOSAIC administrator importing an unsigned package | It's labeled and audited |
| Someone who can write to the installation's database | The same access could change any price already |

**If the key leaks,** a release removes it from the trusted list. Installations that haven't upgraded
still trust it, so the release notes must say to turn online checks off until they do. There is no
revocation list to download, because that would need the same trust as the packages.

## Consequences

- MOSAIC needs a real version number. `__version__` has said `0.1.0` since the start, so a minimum
  version would have meant nothing. It now has one source, `mosaic_api.__version__`.
- The signature's details are stored on the draft, not on the activation or the price book. Stored
  records refuse unknown fields, so a new field there would stop an older copy of the API from
  pricing anything during an upgrade or after a downgrade. The draft has the field only when MOSAIC
  signed it. An older API can't list drafts once a signed one is stored, so its **Public catalog** page
  fails until every copy is upgraded. Prices keep working, and so do unsigned imports.
- The signature is checked once, when a package is staged. After that, MOSAIC relies on the content
  hashes it already uses for every catalog.
- The private key is a secret of the protected environment, because policy blocks public access to
  the maintainer's Key Vault. It existed on a workstation once, and anyone who can edit that
  environment's secrets can replace it. A Key Vault key can take its place without changing the
  package or the application.
- There is one key and one approval, not SimpleChat's development and production channels with three
  approvals. CI already checks the prices, and every administrator reviews them again. The cost is
  that the first real publication is also the first test of the live setup.
- Prices reach installations only after a promotion to `main`, so they can trail the weekly refresh.
- Phase 3's new package version gets its own pointer beside `latest.json`, so an older installation
  keeps reading the version it understands.

## Alternatives considered

- **An unsigned file on `main`, with a SHA-256 beside it.** The hash comes from the same place as the
  file, so anyone who can change one can change both.
- **GitHub release assets.** They tie price updates to application releases, and an asset can be
  replaced after it's published.
- **GitHub artifact attestations or Sigstore.** They need no stored key, but verifying one needs a new
  dependency and either a call to another service or a trust root that must be kept current. An
  installation without internet access couldn't verify a file as simply.
- **Refusing unsigned packages, as SimpleChat does.** Administrators here write packages for models
  and clouds that MOSAIC doesn't cover.
- **Checking on a schedule.** It would make the control plane call the internet unattended. It can be
  added later as its own choice.
