"""Sign the public price package and publish it, so installations can check for new prices.

``.github/workflows/publish-prices.yml`` runs every command here except ``generate-key``, which a
maintainer runs once on their own computer. docs/development.md has the steps, and the signed price
updates ADR says what the signature protects against::

    python -m scripts.price_publish generate-key --private-key <a new file outside the repository>
    python -m scripts.price_publish prepare --feed <published files> --output <f> --summary <f>
    python -m scripts.price_publish check-environment --environment <json> --branches <json>
    python -m scripts.price_publish sign --commit <sha> --output <file>
    python -m scripts.price_publish verify <file> --feed <the published files>
"""

import argparse
import base64
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from mosaic_api import __version__
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.price_updates import FILE_NAME, package_url
from mosaic_api.pricing_catalog import CatalogPackage
from mosaic_api.signed_prices import (
    ALGORITHM,
    FORMAT_VERSION,
    MAX_SIGNED_BYTES,
    PACKAGE_VERSION,
    PackageNeedsUpgrade,
    PriceManifest,
    PriceRelease,
    SignedPackage,
    TrustedKeys,
    can_use,
    key_id,
    open_signed_package,
    trusted_keys,
)

from scripts.price_refresh import rate_changes
from scripts.price_seed import DATA_DIR, REPO_ROOT
from scripts.public_catalog import COMMAND, PACKAGE_PATH, RELEASE_PATH, package_hash

ENVIRONMENT = "price-publishing"
BRANCH = "main"
KEY_VARIABLE = "PRICE_SIGNING_KEY"
KEY_BITS = 4096
TRUSTED_KEYS_PATH = DATA_DIR / "price_signing_keys.json"
POINTER = "latest.json"


class PublishError(Exception):
    """Nothing was signed or published, and the message says why."""


def load_release() -> tuple[PriceRelease, bytes]:
    """The version to publish and its exact bytes, which must match each other."""

    release = PriceRelease.model_validate_json(RELEASE_PATH.read_text(encoding="utf-8"))
    content = PACKAGE_PATH.read_text(encoding="utf-8")
    if release.sha256 != package_hash(content):
        raise PublishError(f"The package changed without a new version number. Run: {COMMAND}")
    CatalogPackage.model_validate_json(content)
    if not can_use(release.minimum_app_version):
        raise PublishError(
            f"These prices need MOSAIC {release.minimum_app_version}, but this is {__version__}."
        )
    return release, content.encode("utf-8")


def published(feed: Path) -> dict[int, Path]:
    """Every version in the published files, by number."""

    return {
        int(path.name.split("-")[2]): path
        for path in feed.glob("*.json")
        if FILE_NAME.fullmatch(path.name)
    }


def needs_publishing(release: PriceRelease, feed: Path, keys: TrustedKeys) -> bool:
    """Whether this version is new. A number that goes down or is used twice is an error."""

    versions = published(feed)
    newest = max(versions, default=0)
    if release.revision > newest:
        return True
    if release.revision < newest:
        raise PublishError(
            f"Version {newest} is already published, so version {release.revision} can't be."
        )
    try:
        signed = open_signed_package(versions[newest].read_bytes(), keys)
    except PackageNeedsUpgrade:
        raise PublishError(
            f"Version {newest} is already published, but this commit can't verify it, usually "
            f"because its key was removed. Raise the revision in {RELEASE_PATH.name} to publish "
            "these prices again."
        ) from None
    if signed.manifest.sha256 != release.sha256:
        raise PublishError(f"Version {newest} is already published with different prices.")
    return False


def check_environment(environment: dict[str, Any], branches: dict[str, Any]) -> list[str]:
    """Refuse to sign unless a person has to approve, and only for ``main``.

    GitHub creates an environment without any protection when a job names one that doesn't exist, so
    this runs in a job that doesn't use the environment. Returns warnings.
    """

    if environment.get("name") != ENVIRONMENT:
        raise PublishError(f"The {ENVIRONMENT} environment doesn't exist.")
    reviewers = [
        reviewer
        for rule in environment.get("protection_rules") or []
        if rule.get("type") == "required_reviewers"
        for reviewer in rule.get("reviewers") or []
    ]
    if not reviewers:
        raise PublishError(f"The {ENVIRONMENT} environment has no required reviewer.")
    policy = environment.get("deployment_branch_policy") or {}
    allowed = [
        (item.get("name"), item.get("type", "branch"))
        for item in branches.get("branch_policies") or []
    ]
    if not policy.get("custom_branch_policies") or allowed != [(BRANCH, "branch")]:
        raise PublishError(f"The {ENVIRONMENT} environment must allow only the {BRANCH} branch.")
    if environment.get("can_admins_bypass"):
        return [f"Administrators can skip the approval of the {ENVIRONMENT} environment."]
    return []


def private_key(pem: str) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except (TypeError, ValueError):
        # The original error can quote the input, so it isn't chained or shown.
        raise PublishError(f"{KEY_VARIABLE} isn't a readable, unencrypted private key.") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise PublishError(f"{KEY_VARIABLE} isn't an RSA key.")
    return key


def sign(
    release: PriceRelease,
    payload: bytes,
    *,
    key: rsa.RSAPrivateKey,
    keys: TrustedKeys,
    commit: str,
    now: datetime,
) -> bytes:
    """The signed package. MOSAIC's own verifier has to accept it before it is returned."""

    name = key_id(key.public_key())
    if name not in keys:
        raise PublishError(
            f"MOSAIC doesn't trust {name}, the key in {KEY_VARIABLE}. Add its public key to "
            f"{TRUSTED_KEYS_PATH.name} first."
        )
    manifest = PriceManifest(
        format_version=FORMAT_VERSION,
        channel="production",
        revision=release.revision,
        minimum_app_version=release.minimum_app_version,
        schema_version=PACKAGE_VERSION,
        sha256=release.sha256,
        size=len(payload),
        published_at=now.replace(microsecond=0),
        source_commit=commit,
        key_id=name,
        algorithm=ALGORITHM,
    ).model_dump_json(by_alias=True)
    signature = key.sign(manifest.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    fields = {"manifest": manifest.encode("utf-8"), "payload": payload, "signature": signature}
    package = {field: base64.b64encode(value).decode("ascii") for field, value in fields.items()}
    data = (json.dumps(package, indent=2) + "\n").encode("ascii")
    verify(data, release, keys)
    return data


def verify(data: bytes, release: PriceRelease, keys: TrustedKeys) -> SignedPackage:
    """Check a signed package the way an installation does, and that it holds this version."""

    signed = open_signed_package(data, keys)
    if (signed.manifest.revision, signed.manifest.sha256) != (release.revision, release.sha256):
        raise PublishError("The signed package isn't the version in this commit.")
    CatalogPackage.model_validate_json(signed.payload)
    return signed


def file_name(manifest: PriceManifest) -> str:
    return f"mosaic-prices-{manifest.revision}-{manifest.published_at.astimezone(UTC):%Y%m%d}.json"


def pointer(commit: str, name: str) -> str:
    content = json.dumps({"commit": commit, "filename": name}, indent=2) + "\n"
    package_url(content.encode("utf-8"))
    return content


def generate_key(path: Path) -> dict[str, str]:
    """Write a new private key to ``path``, and return the public half as a trusted-key entry."""

    path = path.expanduser().resolve()
    if path.is_relative_to(REPO_ROOT.resolve()):
        raise PublishError("Choose a file outside the repository, so the key can't be committed.")
    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    try:
        # 0o600 keeps other people out on macOS and Linux. Windows uses the folder's permissions.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise PublishError(f"{path} already exists. Nothing was written.") from None
    with os.fdopen(descriptor, "wb") as file:
        file.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {"keyId": key_id(key.public_key()), "publicKey": public.decode("ascii")}


def summary(release: PriceRelease, payload: bytes, feed: Path, keys: TrustedKeys) -> str:
    """What a maintainer approves: the version, its hash, and each price that changed."""

    versions = published(feed)
    before: dict[str, Any] | None = None
    if versions:
        try:
            latest = open_signed_package(versions[max(versions)].read_bytes(), keys)
            before = json.loads(latest.payload)["priceList"]
        except PackageNeedsUpgrade:
            # Usually its key was removed, perhaps because it leaked. Its prices aren't read. One
            # that was changed is a different error, and still stops everything.
            pass
    after = json.loads(payload)["priceList"]
    lines = [
        f"## Prices, version {release.revision}",
        "",
        f"{len(after['prices'])} prices, for MOSAIC {release.minimum_app_version} or later. "
        f"SHA-256 `{release.sha256}`.",
        "",
    ]
    if versions and before is None:
        lines.append(
            f"**These prices can't be compared with version {max(versions)}.** This commit can't "
            "verify that version, usually because its key was removed. Check the history of "
            "`catalog/public-catalog.json` before you approve."
        )
    elif before is not None:
        lines += [
            f"Changes since version {max(versions)}:",
            "",
            "| Model | Type | Regions | Before | After | Move |",
            "| --- | --- | --- | --- | --- | --- |",
            *(rate_changes(before, after) or ["| No rate changed | | | | | |"]),
        ]
    else:
        lines.append("This is the first version to be published.")
    return "\n".join(lines) + "\n"


def _read(path: Path) -> bytes:
    if path.stat().st_size > MAX_SIGNED_BYTES:
        raise PublishError(f"{path.name} is too large.")
    return path.read_bytes()


def _prepare(args: argparse.Namespace) -> None:
    release, payload = load_release()
    keys = trusted_keys()
    publish = bool(keys) and needs_publishing(release, args.feed, keys)
    if not keys:
        print("MOSAIC trusts no signing key yet, so there is nothing to publish.")
    elif publish:
        print(f"Version {release.revision} is ready to sign. Approve the next job to publish it.")
        with args.summary.open("a", encoding="utf-8", newline="\n") as file:
            file.write(summary(release, payload, args.feed, keys))
    else:
        print(f"Version {release.revision} is already published.")
    with args.output.open("a", encoding="utf-8", newline="\n") as output:
        output.write(f"publish={'true' if publish else 'false'}\n")


def _check_environment(args: argparse.Namespace) -> None:
    for warning in check_environment(
        json.loads(_read(args.environment)), json.loads(_read(args.branches))
    ):
        print(f"::warning::{warning}")
    print(f"The {ENVIRONMENT} environment needs an approval and allows only {BRANCH}.")


def _sign(args: argparse.Namespace) -> None:
    release, payload = load_release()
    data = sign(
        release,
        payload,
        key=private_key(os.environ.get(KEY_VARIABLE, "")),
        keys=trusted_keys(),
        commit=args.commit,
        now=datetime.now(UTC),
    )
    args.output.write_bytes(data)
    print(f"Signed version {release.revision}")


def _verify(args: argparse.Namespace) -> None:
    release, _ = load_release()
    signed = verify(_read(args.package), release, trusted_keys())
    if not needs_publishing(release, args.feed, trusted_keys()):
        raise PublishError(f"Version {release.revision} was published while this run waited.")
    print(file_name(signed.manifest))


def _pointer(args: argparse.Namespace) -> None:
    args.output.write_text(pointer(args.commit, args.name), encoding="utf-8", newline="\n")


def _generate_key(args: argparse.Namespace) -> None:
    entry = generate_key(args.private_key)
    print(json.dumps([entry], indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(required=True)

    command = commands.add_parser("prepare", help="Is there a version to publish?")
    command.add_argument("--feed", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--summary", type=Path, required=True)
    command.set_defaults(run=_prepare)

    command = commands.add_parser("check-environment", help="Does publishing need an approval?")
    command.add_argument("--environment", type=Path, required=True)
    command.add_argument("--branches", type=Path, required=True)
    command.set_defaults(run=_check_environment)

    command = commands.add_parser("sign", help=f"Sign the package with {KEY_VARIABLE}")
    command.add_argument("--commit", required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=_sign)

    command = commands.add_parser("verify", help="Check a signed package and print its file name")
    command.add_argument("package", type=Path)
    command.add_argument("--feed", type=Path, required=True)
    command.set_defaults(run=_verify)

    command = commands.add_parser("pointer", help="Write the file that names the newest package")
    command.add_argument("--commit", required=True)
    command.add_argument("--name", required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=_pointer)

    command = commands.add_parser("generate-key", help="Make a new signing key")
    command.add_argument("--private-key", type=Path, required=True)
    command.set_defaults(run=_generate_key)

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (PublishError, ValidationError) as exc:
        print(f"Nothing was published. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
