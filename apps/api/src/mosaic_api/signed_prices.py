"""Price packages MOSAIC's maintainers signed: is this one theirs, and can this version use it?

A signed package is one JSON object with three base64 fields: ``manifest``, ``payload`` and
``signature``. The payload is an ordinary ``mosaicPublicCatalog`` package. Nothing in the file is
believed before the signature over the manifest's exact bytes is verified with a public key that
ships in this application. docs/adr explains the format and what signing does not protect against.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from importlib import resources
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_public_key,
)
from pydantic import AwareDatetime, Field
from pydantic import ValidationError as PydanticValidationError

from mosaic_api import __version__
from mosaic_api.domain import MosaicModel
from mosaic_api.errors import ValidationError
from mosaic_api.pricing_catalog import MAX_CATALOG_BYTES, CatalogSignature

# The only algorithm. A manifest's own ``algorithm`` is compared with this and selects nothing.
ALGORITHM = "RS256"
MIN_KEY_BITS = 3072
FORMAT_VERSION = 1
PACKAGE_VERSION = 1
MAX_SIGNED_BYTES = MAX_CATALOG_BYTES
MAX_REVISION = 999_999_999

_FIELDS = frozenset({"manifest", "payload", "signature"})
_MAX_MANIFEST_BYTES = 4096
_MAX_SIGNATURE_BYTES = 1024
_VERSION = r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$"
_SHA256 = r"^[a-f0-9]{64}$"

TrustedKeys = Mapping[str, RSAPublicKey]


class SignedPackageError(ValidationError):
    """A file that claims to be signed, and isn't one MOSAIC can trust."""

    code = "price_package_refused"


class PriceManifest(MosaicModel):
    """What the signature covers. The field set is closed: an unknown field is refused."""

    format_version: Literal[1]
    channel: Literal["production"]
    revision: int = Field(ge=1, le=MAX_REVISION)
    minimum_app_version: str = Field(pattern=_VERSION)
    schema_version: Literal[1]
    sha256: str = Field(pattern=_SHA256)
    size: int = Field(ge=1, le=MAX_CATALOG_BYTES)
    published_at: AwareDatetime
    source_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    key_id: str = Field(min_length=1, max_length=80)
    algorithm: Literal["RS256"]


class PackageNeedsUpgrade(ValidationError):
    """The package is genuine, but only a newer MOSAIC can use it, or tell that it's genuine."""

    code = "price_package_needs_upgrade"

    def __init__(self, message: str, manifest: PriceManifest | None = None) -> None:
        self.manifest = manifest
        super().__init__(message)


@dataclass(frozen=True)
class SignedPackage:
    """A verified manifest and the exact payload it describes, which is still unparsed."""

    manifest: PriceManifest
    payload: bytes


class PriceRelease(MosaicModel):
    """The published package that this release's built-in prices match."""

    revision: int = Field(ge=1, le=MAX_REVISION)
    minimum_app_version: str = Field(pattern=_VERSION)
    sha256: str = Field(pattern=_SHA256)


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(_VERSION, version, re.ASCII):
        raise ValueError(f"{version!r} is not a version like 1.2.3")
    return tuple(int(part) for part in version.split("."))


def can_use(minimum_app_version: str, app_version: str = __version__) -> bool:
    return version_key(minimum_app_version) <= version_key(app_version)


def key_id(key: RSAPublicKey) -> str:
    """A key's name comes from the key, so an entry can't name one key and hold another."""

    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return f"mosaic-prices-{sha256(der).hexdigest()[:16]}"


def parse_trusted_keys(text: str) -> dict[str, RSAPublicKey]:
    """Read the list of trusted keys. One bad entry makes the list unusable, never shorter."""

    keys: dict[str, RSAPublicKey] = {}
    for entry in json.loads(text):
        if set(entry) != {"keyId", "publicKey"}:
            raise ValueError("A trusted key has exactly a keyId and a publicKey")
        try:
            key = load_pem_public_key(entry["publicKey"].encode("ascii"))
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise ValueError(f"{entry['keyId']} is not a readable public key") from exc
        if not isinstance(key, RSAPublicKey):
            raise ValueError(f"{entry['keyId']} is not an RSA key")
        if key.key_size < MIN_KEY_BITS or key.public_numbers().e != 65537:
            raise ValueError(
                f"{entry['keyId']} needs at least {MIN_KEY_BITS} bits and the exponent 65537"
            )
        if key_id(key) != entry["keyId"]:
            raise ValueError(f"{entry['keyId']} is the name of a different key")
        if entry["keyId"] in keys:
            raise ValueError(f"{entry['keyId']} is listed twice")
        keys[entry["keyId"]] = key
    return keys


@cache
def trusted_keys() -> TrustedKeys:
    return parse_trusted_keys(_data("price_signing_keys.json"))


@cache
def packaged_release() -> PriceRelease:
    return PriceRelease.model_validate_json(_data("price_release.json"))


def _data(name: str) -> str:
    return resources.files("mosaic_api").joinpath(f"data/{name}").read_text("utf-8")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("A field appears twice")
    return result


def _json_object(data: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(data, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def is_signed(data: bytes) -> bool:
    """Whether a file claims to be signed. One that does is verified or refused, never excused."""

    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return False
    return isinstance(value, dict) and not _FIELDS.isdisjoint(value)


def _decode(value: object, limit: int, name: str) -> bytes:
    # Four characters hold three bytes, so the size is known before anything is decoded.
    if not isinstance(value, str) or len(value) > (limit + 2) // 3 * 4:
        raise SignedPackageError(f"The signed price package has no usable {name}.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignedPackageError(f"The signed price package has no usable {name}.") from exc


def open_signed_package(
    data: bytes, keys: TrustedKeys | None = None, app_version: str = __version__
) -> SignedPackage:
    """Verify a signed package, and return its manifest and payload only if every check passes."""

    keys = trusted_keys() if keys is None else keys
    if len(data) > MAX_SIGNED_BYTES:
        raise SignedPackageError("The signed price package is larger than 15 MiB.")
    envelope = _json_object(data)
    if envelope is None or envelope.keys() != _FIELDS:
        raise SignedPackageError(
            "The signed price package needs exactly a manifest, a payload and a signature."
        )
    manifest_bytes = _decode(envelope["manifest"], _MAX_MANIFEST_BYTES, "manifest")
    signature = _decode(envelope["signature"], _MAX_SIGNATURE_BYTES, "signature")

    # Unverified: these two fields only find the key. Nothing else is read until it has signed them.
    claims = _json_object(manifest_bytes) or {}
    claimed_key, claimed_algorithm = claims.get("keyId"), claims.get("algorithm")
    if claimed_algorithm != ALGORITHM or not isinstance(claimed_key, str):
        raise SignedPackageError("The signed price package doesn't name a supported signature.")
    key = keys.get(claimed_key)
    if key is None:
        raise PackageNeedsUpgrade(
            "This version of MOSAIC doesn't know the key that signed these prices. If the file "
            "came from MOSAIC, upgrade to use it."
        )
    try:
        key.verify(signature, manifest_bytes, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise SignedPackageError(
            "The signature doesn't match, so the file was changed or MOSAIC didn't publish it."
        ) from exc

    if (claims.get("formatVersion"), claims.get("schemaVersion")) != (
        FORMAT_VERSION,
        PACKAGE_VERSION,
    ):
        raise PackageNeedsUpgrade(
            "These prices use a newer format. Upgrade MOSAIC to use them. Your current prices "
            "keep working."
        )
    try:
        manifest = PriceManifest.model_validate_json(manifest_bytes, strict=True)
    except PydanticValidationError as exc:
        raise SignedPackageError("The signed price package's manifest isn't valid.") from exc
    if not can_use(manifest.minimum_app_version, app_version):
        raise PackageNeedsUpgrade(
            f"Version {manifest.revision} of the prices needs MOSAIC "
            f"{manifest.minimum_app_version} or later. This is {app_version}. Your current prices "
            "keep working.",
            manifest,
        )
    payload = _decode(envelope["payload"], manifest.size, "payload")
    if len(payload) != manifest.size or sha256(payload).hexdigest() != manifest.sha256:
        raise SignedPackageError("The prices don't match what MOSAIC signed.")
    return SignedPackage(manifest, payload)


def signature_of(manifest: PriceManifest) -> CatalogSignature:
    return CatalogSignature.model_validate(
        manifest.model_dump(include=set(CatalogSignature.model_fields))
    )
