# Contributing to MOSAIC

[MOSAIC](README.md) | [Documentation](docs/README.md)

MOSAIC welcomes contributions: bug reports, fixes, documentation and new capabilities. This guide
covers how changes move through the repository and what a pull request needs to merge.

- [How changes flow](#how-changes-flow)
- [Make a change](#make-a-change)
- [What a pull request needs](#what-a-pull-request-needs)
- [After your change merges](#after-your-change-merges)
- [Hotfixes](#hotfixes)
- [Report a bug or a security issue](#report-a-bug-or-a-security-issue)
- [Contributor License Agreement and Code of Conduct](#contributor-license-agreement-and-code-of-conduct)

## How changes flow

```text
feature branch → development → staging → main
```

| Branch | What it holds | How changes arrive |
| --- | --- | --- |
| `development` | Every accepted change. It's the default branch. | Contributors' pull requests, merged by squash |
| `staging` | A batch of changes being tested on a deployed estate | Promotion from `development` by a maintainer |
| `main` | Released code. Releases are tagged here. | Promotion from `staging` by a maintainer, or a hotfix |

**Start from `development`, and open your pull request into `development`.** A check fails pull
requests into `staging` or `main` that don't come from the stage before.

## Make a change

1. Fork the repository, clone your fork, and add this repository as `upstream`:

   ```shell
   git clone https://github.com/<your-account>/mosaic-apim.git
   cd mosaic-apim
   git remote add upstream https://github.com/microsoft/mosaic-apim.git
   ```

   Maintainers with write access can branch in this repository instead, and use `origin` wherever
   these steps say `upstream`.

2. Create a branch from the latest `development`. Name it for the kind of change:
   `feature/<topic>`, `fix/<topic>` or `docs/<topic>`.

   ```shell
   git fetch upstream
   git switch --create feature/<topic> upstream/development
   ```

3. Keep the branch current by pulling from `development`, and do it again before you open the pull
   request:

   ```shell
   git pull upstream development
   ```

4. Run the [quality checks](docs/development.md#quality-checks) for the parts you changed.
   [Development](docs/development.md) covers the prerequisites and running MOSAIC locally.

5. Update the documentation your change affects in the same pull request. If it changes a page
   pictured in the [screenshots](docs/screenshots.md), regenerate them as [AGENTS.md](AGENTS.md)
   describes.

6. Push the branch and open a pull request into **`development`**. The template asks what changed,
   how you tested it, and for a short checklist.

## What a pull request needs

A pull request into `development` merges once:

- **`CI result` passes.** It sums up every job in [CI](.github/workflows/ci.yml).
- **`license/cla` passes.** See [the CLA](#contributor-license-agreement-and-code-of-conduct).
- **It's up to date with `development`.** Use **Update branch** on the pull request, or pull from
  `development` and push again.
- **Every review conversation is resolved.** A maintainer reviews it before merging, and Copilot
  reviews each new pull request.

It merges by squash, so it lands on `development` as one commit, however many your branch has.

## After your change merges

Maintainers promote `development` to `staging` in batches. They deploy `staging` to a test estate
and run the [live verification](docs/verification.md), then promote `staging` to `main`. That
pull request [records the deployment and the results](docs/development.md#promote-a-batch), or
says why there were none. Each promotion is a pull request merged with a merge commit, so the
three branches share one history.
Releases are tagged from `main`: each push to it prepares a draft release, which a maintainer
edits and publishes.

To deploy MOSAIC, use `main` or a [release](https://github.com/microsoft/mosaic-apim/releases),
not `development`.

## Hotfixes

For an urgent fix to released code, a maintainer branches `hotfix/<topic>` from `main` and opens a
pull request into `main`. Once it merges, a second pull request brings the same fix into
`development`, so the next promotion keeps it.

## Report a bug or a security issue

Open an [issue](https://github.com/microsoft/mosaic-apim/issues) for a bug or a feature request.
For a bug, include what you ran, what you expected and what happened instead.

**Don't report security vulnerabilities in public issues.** Follow [SECURITY.md](SECURITY.md).

## Contributor License Agreement and Code of Conduct

Most contributions require you to agree to a Contributor License Agreement (CLA) declaring that you
have the right to, and actually do, grant us the rights to use your contribution. For details,
visit <https://cla.opensource.microsoft.com>.

When you open a pull request, a CLA bot works out whether you need to provide a CLA and marks the
pull request with the `license/cla` check and a comment. Follow its instructions. You only need to
do this once across all repositories that use Microsoft's CLA.

This project has adopted the
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/). For more
information, see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/), or
contact [opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions or
comments.
