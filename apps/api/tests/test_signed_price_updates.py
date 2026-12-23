"""Signed price packages: what the verifier refuses, and what an online check does with the rest.

Every key here is made while the tests run. No key file is read or written.
"""

from __future__ import annotations

import base64
import json
import re
import tomllib
from collections.abc import AsyncIterator
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import httpx
import mosaic_api
import pytest
from azure.cosmos.aio import CosmosClient
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
from mosaic_api.errors import ConflictError, TooSoonError, UpstreamError, ValidationError
from mosaic_api.integrations import price_updates
from mosaic_api.integrations.price_updates import LATEST_URL, PriceUpdateFeed, package_url
from mosaic_api.main import create_app
from mosaic_api.pricing_catalog import CatalogSignature
from mosaic_api.repositories import CosmosPricingRepository
from mosaic_api.services.pricing import PricingService
from mosaic_api.signed_prices import (
    PackageNeedsUpgrade,
    PriceRelease,
    SignedPackageError,
    can_use,
    key_id,
    open_signed_package,
    packaged_release,
    parse_trusted_keys,
    trusted_keys,
)
from test_model_access_repositories import Cosmos
from test_pricing_catalog import _approval, _package
from test_pricing_publication import TENANT, TODAY, _actor, _build_estate, _settings

ROOT = Path(__file__).resolve().parents[3]
DATA = Path(mosaic_api.__file__).parent / "data"
COMMIT = "a" * 40
FEED_COMMIT = "b" * 40

KEY = rsa.generate_private_key(public_exponent=65537, key_size=3072)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=3072)
KEYS = {key_id(KEY.public_key()): KEY.public_key()}


def _pem(key: Any) -> str:
    return key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()


def _manifest(payload: bytes, **changes: Any) -> dict[str, Any]:
    return {
        "formatVersion": 1,
        "channel": "production",
        "revision": 2,
        "minimumAppVersion": "0.4.0",
        "schemaVersion": 1,
        "sha256": sha256(payload).hexdigest(),
        "size": len(payload),
        "publishedAt": f"{TODAY.isoformat()}T08:00:00Z",
        "sourceCommit": COMMIT,
        "keyId": key_id(KEY.public_key()),
        "algorithm": "RS256",
    } | changes


def _seal(manifest: bytes, payload: bytes, key: rsa.RSAPrivateKey = KEY, **changes: Any) -> bytes:
    signature = key.sign(manifest, padding.PKCS1v15(), hashes.SHA256())
    fields = {"manifest": manifest, "payload": payload, "signature": signature}
    envelope = {name: base64.b64encode(value).decode() for name, value in fields.items()}
    return json.dumps(envelope | changes).encode()


def _signed(rate: float = 1.2, key: rsa.RSAPrivateKey = KEY, **changes: Any) -> bytes:
    payload = json.dumps(_package(rate)).encode()
    return _seal(json.dumps(_manifest(payload, **changes)).encode(), payload, key)


# --- the verifier


def test_a_signed_package_returns_its_exact_payload() -> None:
    signed = open_signed_package(_signed(), KEYS)
    assert signed.payload == json.dumps(_package(1.2)).encode()
    assert signed.manifest.revision == 2
    assert signed.manifest.source_commit == COMMIT


def test_a_changed_manifest_payload_or_signature_is_refused() -> None:
    payload = json.dumps(_package(1.2)).encode()
    manifest = json.dumps(_manifest(payload)).encode()
    envelope = json.loads(_seal(manifest, payload))
    raised = json.dumps(_manifest(payload, revision=9)).encode()
    changes = {
        "manifest": raised,
        "payload": json.dumps(_package(0.01)).encode(),
        "signature": OTHER_KEY.sign(manifest, padding.PKCS1v15(), hashes.SHA256()),
    }
    for name, value in changes.items():
        changed = envelope | {name: base64.b64encode(value).decode()}
        with pytest.raises(SignedPackageError):
            open_signed_package(json.dumps(changed).encode(), KEYS)


@pytest.mark.parametrize("algorithm", ["none", "HS256", "PS256", "rs256", None, 1])
def test_the_manifest_cannot_choose_the_algorithm(algorithm: object) -> None:
    with pytest.raises(SignedPackageError, match="supported signature"):
        open_signed_package(_signed(algorithm=algorithm), KEYS)


def test_only_a_trusted_key_counts() -> None:
    # Signed correctly by a stranger who names their own key, or who borrows a trusted key's name.
    with pytest.raises(PackageNeedsUpgrade, match="doesn't know the key"):
        open_signed_package(
            _signed(key=OTHER_KEY, keyId=key_id(OTHER_KEY.public_key())), KEYS
        )
    with pytest.raises(SignedPackageError, match="doesn't match"):
        open_signed_package(_signed(key=OTHER_KEY), KEYS)
    with pytest.raises(PackageNeedsUpgrade):
        open_signed_package(_signed(), {})


def test_the_signature_is_checked_before_any_other_field_is_believed() -> None:
    """An unsigned claim must not decide what an administrator is told, such as to upgrade."""

    for changes in ({"formatVersion": 2}, {"minimumAppVersion": "99.0.0"}, {"revision": 0}):
        with pytest.raises(SignedPackageError, match="doesn't match"):
            open_signed_package(_signed(key=OTHER_KEY, **changes), KEYS)


@pytest.mark.parametrize(
    "changes",
    [
        {"channel": "staging"},
        {"revision": 0},
        {"revision": True},
        {"revision": "2"},
        {"minimumAppVersion": "0.4"},
        {"minimumAppVersion": "0.4.0\n"},
        {"sha256": "A" * 64},
        {"size": 0},
        {"publishedAt": "2026-12-14T08:00:00"},
        {"sourceCommit": "main"},
        {"note": "an unknown field"},
    ],
)
def test_a_signed_manifest_still_has_to_be_well_formed(changes: dict[str, Any]) -> None:
    with pytest.raises(SignedPackageError):
        open_signed_package(_signed(**changes), KEYS)


def test_a_signed_size_or_hash_that_is_wrong_is_refused() -> None:
    size = len(json.dumps(_package(1.2)).encode())
    for changes in ({"size": size - 1}, {"size": size + 1}, {"sha256": "0" * 64}):
        with pytest.raises(SignedPackageError):
            open_signed_package(_signed(**changes), KEYS)


def test_the_envelope_is_closed_and_bounded() -> None:
    whole = json.loads(_signed())
    duplicated = _signed().decode().replace('{"manifest"', '{"manifest": "e30=", "manifest"', 1)
    broken: list[bytes] = [
        b"",
        b"[]",
        b"\xff",
        b"[" * 100_000,
        duplicated.encode(),
        json.dumps(whole | {"extra": 1}).encode(),
        json.dumps({name: whole[name] for name in ("manifest", "payload")}).encode(),
        json.dumps(whole | {"signature": 7}).encode(),
        json.dumps(whole | {"signature": "not base64!"}).encode(),
        json.dumps(whole | {"signature": "A" * 4000}).encode(),
        json.dumps(whole | {"manifest": "A" * 8000}).encode(),
        json.dumps(whole | {"manifest": base64.b64encode(b"[1]").decode()}).encode(),
        b" " * (15 * 1024 * 1024 + 1),
    ]
    for data in broken:
        with pytest.raises(SignedPackageError):
            open_signed_package(data, KEYS)


def test_a_newer_format_or_a_higher_minimum_version_asks_for_an_upgrade() -> None:
    for changes in ({"formatVersion": 2, "extra": 1}, {"schemaVersion": 2}):
        with pytest.raises(PackageNeedsUpgrade, match="newer format"):
            open_signed_package(_signed(**changes), KEYS)
    with pytest.raises(PackageNeedsUpgrade, match=r"needs MOSAIC 0\.10\.0 or later") as caught:
        open_signed_package(_signed(minimumAppVersion="0.10.0"), KEYS, "0.9.0")
    assert caught.value.manifest is not None and caught.value.manifest.revision == 2
    # Versions are compared as numbers: as text, 0.10.0 would come before 0.9.0.
    assert can_use("0.9.0", "0.10.0") and not can_use("0.10.0", "0.9.0")


# --- the keys and versions this release ships


def test_a_trusted_key_has_to_be_a_strong_rsa_key_under_its_own_name() -> None:
    def entry(key: Any, name: str | None = None) -> dict[str, str]:
        return {"keyId": name or key_id(key), "publicKey": _pem(key)}

    good = KEY.public_key()
    weak = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    small_exponent = rsa.generate_private_key(public_exponent=3, key_size=3072).public_key()
    curve = ec.generate_private_key(ec.SECP256R1()).public_key()
    assert list(parse_trusted_keys(json.dumps([entry(good)]))) == [key_id(good)]
    for entries in (
        [entry(weak)],
        [entry(small_exponent)],
        [entry(curve, "curve")],
        [entry(good, "mosaic-prices-0000000000000000")],
        [entry(good), entry(good)],
        [entry(good) | {"note": "x"}],
        [{"keyId": "broken", "publicKey": "not a key"}],
    ):
        with pytest.raises(ValueError):
            parse_trusted_keys(json.dumps(entries))


def test_the_shipped_keys_are_only_ones_a_maintainer_added() -> None:
    """Add a key's ID here when its public key is added to price_signing_keys.json."""

    reviewed: set[str] = set()
    assert set(trusted_keys()) == reviewed
    assert not set(trusted_keys()) & set(KEYS)


def test_no_private_key_is_kept_with_the_prices_or_their_tests() -> None:
    marker = "PRIVATE" + " KEY-----"
    files = [
        *DATA.glob("*.json"),
        *(ROOT / "catalog").iterdir(),
        *(ROOT / "scripts").glob("price_*.py"),
        *(ROOT / "scripts" / "tests").glob("test_p*.py"),
        Path(__file__),
    ]
    assert not [file.name for file in files if marker in file.read_text(encoding="utf-8")]


def test_the_release_describes_the_published_package() -> None:
    release = PriceRelease.model_validate_json((DATA / "price_release.json").read_text("utf-8"))
    package = (ROOT / "catalog" / "public-catalog.json").read_text(encoding="utf-8")
    assert release.sha256 == sha256(package.encode()).hexdigest(), (
        "The published package changed without a new version. From the repository root, run: "
        "python -m scripts.public_catalog"
    )
    assert can_use(release.minimum_app_version)
    assert packaged_release() == release


def test_the_version_is_the_same_everywhere() -> None:
    project = tomllib.loads((ROOT / "apps" / "api" / "pyproject.toml").read_text("utf-8"))
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    assert project["project"]["version"] == mosaic_api.__version__
    assert [p["version"] for p in locked if p["name"] == "mosaic-api"] == [mosaic_api.__version__]
    assert create_app(_settings(["Admin"])).version == mosaic_api.__version__


# --- downloading


def _feed(handler: Any) -> PriceUpdateFeed:
    return PriceUpdateFeed(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _ok(data: bytes) -> httpx.Response:
    async def stream() -> AsyncIterator[bytes]:
        yield data

    return httpx.Response(200, content=stream())


def _pointer(commit: str = FEED_COMMIT, name: str = "mosaic-prices-2-20261214.json") -> bytes:
    return json.dumps({"commit": commit, "filename": name}).encode()


async def test_the_download_uses_only_the_fixed_address() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _ok(_pointer() if len(requests) == 1 else b"package")

    assert await _feed(handler).download() == b"package"
    base = "https://raw.githubusercontent.com/microsoft/mosaic-apim"
    assert [str(request.url) for request in requests] == [
        f"{base}/price-catalog/latest.json",
        f"{base}/{FEED_COMMIT}/mosaic-prices-2-20261214.json",
    ]
    assert {request.headers["user-agent"] for request in requests} == {"MOSAIC"}
    assert not any("authorization" in request.headers for request in requests)


@pytest.mark.parametrize(
    "pointer",
    [
        b"",
        b"[]",
        b"[" * 1000,
        _pointer(commit="main"),
        _pointer(commit="B" * 40),
        _pointer(commit=f"{FEED_COMMIT}\n"),
        _pointer(name="../../../other/repo/main/x.json"),
        _pointer(name="mosaic-prices-2-20261214.json?x=1"),
        _pointer(name="mosaic-prices-02-20261214.json"),
        _pointer(name="https://example.invalid/mosaic-prices-2-20261214.json"),
        json.dumps({"commit": FEED_COMMIT}).encode(),
        json.dumps({"commit": FEED_COMMIT, "filename": 1}).encode(),
        json.dumps(json.loads(_pointer()) | {"url": "https://example.invalid"}).encode(),
    ],
)
def test_a_pointer_can_only_name_a_commit_and_a_price_file(pointer: bytes) -> None:
    with pytest.raises(UpstreamError):
        package_url(pointer)


async def test_a_redirect_an_error_or_too_much_data_stops_the_download() -> None:
    def redirect(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "raw.githubusercontent.com"
        return httpx.Response(302, headers={"Location": "https://example.invalid/"})

    def huge(request: httpx.Request) -> httpx.Response:
        return _ok(b" " * 2048)

    def missing_package(request: httpx.Request) -> httpx.Response:
        latest = str(request.url) == LATEST_URL
        return _ok(_pointer()) if latest else httpx.Response(404)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    for handler in (redirect, huge, missing_package, offline):
        with pytest.raises(UpstreamError):
            await _feed(handler).download()


async def test_a_large_package_is_refused_while_it_arrives(monkeypatch: Any) -> None:
    monkeypatch.setattr(price_updates, "MAX_SIGNED_BYTES", 100)

    def handler(request: httpx.Request) -> httpx.Response:
        latest = str(request.url) == LATEST_URL
        return _ok(_pointer() if latest else b" " * 101)

    with pytest.raises(UpstreamError, match="larger"):
        await _feed(handler).download()


async def test_nothing_published_yet_is_not_an_error() -> None:
    assert await _feed(lambda request: httpx.Response(404)).download() is None


# --- the service


@pytest.fixture(autouse=True)
def _built_in_version_1(monkeypatch: Any) -> None:
    """The real number goes up with each price refresh, and these tests publish version 2."""

    release = PriceRelease(revision=1, minimum_app_version="0.4.0", sha256="0" * 64)
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.packaged_release", lambda: release)


class _Published:
    """Stands in for the download, and counts how often it was asked."""

    def __init__(self, data: bytes | Exception | None = None) -> None:
        self.data = data
        self.calls = 0

    async def download(self) -> bytes | None:
        self.calls += 1
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


async def _estate(data: bytes | Exception | None = None) -> tuple[Any, Any, _Published]:
    service, repository, _, _ = await _build_estate()
    feed = _Published(data)
    service.catalog._keys = KEYS
    service.catalog._updates = cast(PriceUpdateFeed, feed)
    return service, repository, feed


def _later(service: PricingService, **delta: int) -> None:
    now = service._clock() + timedelta(**delta)
    service._clock = lambda: now


async def _activate(service: PricingService, draft_id: str) -> None:
    await service.catalog.activate(_actor(), draft_id, await _approval(service, draft_id))


def _actions(repository: Any) -> list[str]:
    return [event.action for event in repository.audit_events.values()]


async def test_online_checks_are_off_until_an_administrator_turns_them_on() -> None:
    service, repository, feed = await _estate(_signed())
    assert not (await service.catalog.status(_actor())).updates.online_enabled
    with pytest.raises(ConflictError, match="off"):
        await service.catalog.check_online(_actor())
    assert feed.calls == 0

    assert (await service.catalog.set_online_checks(_actor(), True)).online_enabled
    # Turning it on, or opening the page, downloads nothing.
    await service.catalog.status(_actor())
    assert feed.calls == 0
    event = next(
        event
        for event in repository.audit_events.values()
        if event.action == "pricing.catalogOnlineChecksChanged"
    )
    assert event.actor_object_id == _actor().object_id
    assert event.details["onlineEnabled"] is True

    await service.catalog.set_online_checks(_actor(), False)
    with pytest.raises(ConflictError):
        await service.catalog.check_online(_actor())


async def test_a_release_without_a_key_cannot_check_but_can_import() -> None:
    service, _, feed = await _estate(_signed())
    service.catalog._keys = {}
    assert not (await service.catalog.status(_actor())).updates.supported
    with pytest.raises(ConflictError):
        await service.catalog.set_online_checks(_actor(), True)
    with pytest.raises(ConflictError):
        await service.catalog.check_online(_actor())
    assert feed.calls == 0
    draft = await service.catalog.import_bytes(_actor(), json.dumps(_package()).encode(), None)
    assert draft.status == "readyForReview"


async def test_a_check_stages_a_signed_package_and_changes_no_price() -> None:
    service, repository, _ = await _estate(_signed(9.5))
    await service.catalog.set_online_checks(_actor(), True)
    before = (await service.pricer(TENANT)).rate("endpoint-east/chat", TODAY)
    updates = await service.catalog.check_online(_actor())
    assert updates.state == "available" and updates.draft_id
    assert updates.release is not None and updates.release.revision == 2
    assert (await service.pricer(TENANT)).rate("endpoint-east/chat", TODAY) == before
    assert await repository.get_catalog_head(TENANT) is None

    draft = await service.catalog.draft_view(_actor(), updates.draft_id)
    assert draft.signature is not None and draft.signature.source_commit == COMMIT
    assert {source.method for source in draft.sources} == {"published"}
    assert {"pricing.catalogUpdateCheckStarted", "pricing.catalogUpdateChecked"} <= set(
        _actions(repository)
    )

    await _activate(service, updates.draft_id)
    status = await service.catalog.status(_actor())
    assert status.updates.state == "upToDate"
    assert status.active_signature is not None and status.active_signature.revision == 2
    # Built-in definitions keep their own sources beside the published ones.
    assert "published" in {source.method for source in status.sources}
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "upToDate"


async def test_checks_run_at_most_once_a_minute() -> None:
    service, _, feed = await _estate(None)
    await service.catalog.set_online_checks(_actor(), True)
    assert (await service.catalog.check_online(_actor())).state == "upToDate"
    with pytest.raises(TooSoonError):
        await service.catalog.check_online(_actor())
    # Turning checks off and on again doesn't reset the limit.
    await service.catalog.set_online_checks(_actor(), False)
    await service.catalog.set_online_checks(_actor(), True)
    with pytest.raises(TooSoonError):
        await service.catalog.check_online(_actor())
    assert feed.calls == 1
    _later(service, seconds=61)
    await service.catalog.check_online(_actor())
    assert feed.calls == 2


async def test_two_checks_at_once_download_once() -> None:
    service, repository, feed = await _estate(None)
    await service.catalog.set_online_checks(_actor(), True)
    stale = await repository.get_catalog_update_check(TENANT)
    await service.catalog.check_online(_actor())
    repository.get_catalog_update_check = _returning(stale)
    with pytest.raises(ConflictError):
        await service.catalog.check_online(_actor())
    assert feed.calls == 1


def _returning(value: Any) -> Any:
    async def read(tenant_id: str) -> Any:
        return value

    return read


async def test_an_old_signed_package_cannot_roll_prices_back() -> None:
    service, _, feed = await _estate(_signed(revision=3))
    await service.catalog.set_online_checks(_actor(), True)
    staged = await service.catalog.check_online(_actor())
    feed.data = _signed(0.5, revision=2)
    _later(service, minutes=2)
    refused = await service.catalog.check_online(_actor())
    # Version 3 is still there to review, and the refusal is shown with it.
    assert refused.draft_id == staged.draft_id
    assert refused.message is not None and "older version" in refused.message
    await _activate(service, staged.draft_id)
    _later(service, minutes=2)
    after = await service.catalog.check_online(_actor())
    assert after.state == "failed" and after.draft_id is None


async def test_the_built_in_prices_count_as_a_version_already_in_use(monkeypatch: Any) -> None:
    built_in = sha256(json.dumps(_package(1.2)).encode()).hexdigest()
    release = PriceRelease(revision=5, minimum_app_version="0.4.0", sha256=built_in)
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.packaged_release", lambda: release)
    service, _, feed = await _estate(_signed(revision=4))
    await service.catalog.set_online_checks(_actor(), True)
    assert (await service.catalog.check_online(_actor())).state == "failed"
    feed.data = _signed(revision=5)
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "upToDate"
    # An upgrade doesn't replace prices an administrator chose, so version 5 is offered then.
    draft = await service.catalog.import_bytes(_actor(), json.dumps(_package(7)).encode(), None)
    await _activate(service, draft.id)
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "available"


async def test_the_built_in_version_cannot_hold_other_prices(monkeypatch: Any) -> None:
    release = PriceRelease(revision=5, minimum_app_version="0.4.0", sha256="0" * 64)
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.packaged_release", lambda: release)
    service, _, _ = await _estate(_signed(revision=5))
    await service.catalog.set_online_checks(_actor(), True)
    fresh = await service.catalog.check_online(_actor())
    assert fresh.state == "failed" and "as built into" in (fresh.message or "")
    draft = await service.catalog.import_bytes(_actor(), json.dumps(_package(7)).encode(), None)
    await _activate(service, draft.id)
    _later(service, minutes=2)
    later = await service.catalog.check_online(_actor())
    assert later.state == "failed" and later.draft_id is None


async def test_one_version_cannot_hold_two_sets_of_prices() -> None:
    service, _, feed = await _estate(_signed(1.2))
    await service.catalog.set_online_checks(_actor(), True)
    staged = await service.catalog.check_online(_actor())
    feed.data = _signed(0.5)
    _later(service, minutes=2)
    after = await service.catalog.check_online(_actor())
    assert after.draft_id == staged.draft_id
    assert after.message is not None and "changed after" in after.message


async def test_a_staged_version_can_be_reviewed_again_after_other_prices_are_used() -> None:
    service, _, _ = await _estate(_signed(1.2))
    await service.catalog.set_online_checks(_actor(), True)
    first = await service.catalog.check_online(_actor())
    draft = await service.catalog.import_bytes(_actor(), json.dumps(_package(7)).encode(), None)
    await _activate(service, draft.id)
    waiting = (await service.catalog.status(_actor())).updates
    assert waiting.state == "notChecked"
    assert waiting.message is not None and "Check again" in waiting.message
    _later(service, minutes=2)
    second = await service.catalog.check_online(_actor())
    assert second.state == "available" and second.draft_id != first.draft_id
    await _activate(service, cast(str, second.draft_id))


async def test_prices_for_a_newer_mosaic_are_named_but_not_staged(monkeypatch: Any) -> None:
    service, repository, _ = await _estate(_signed(minimumAppVersion="99.0.0"))
    await service.catalog.set_online_checks(_actor(), True)
    updates = await service.catalog.check_online(_actor())
    assert updates.state == "needsUpgrade" and updates.draft_id is None
    assert updates.release is not None and updates.release.minimum_app_version == "99.0.0"
    assert await repository.list_catalog_drafts(TENANT) == []
    # After the upgrade, the page stops asking for one.
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.can_use", lambda version: True)
    upgraded = (await service.catalog.status(_actor())).updates
    assert upgraded.state == "notChecked" and "can now use version 2" in (upgraded.message or "")
    # Unless the upgrade brought those very prices with it.
    release = PriceRelease(revision=2, minimum_app_version="0.4.0", sha256="0" * 64)
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.packaged_release", lambda: release)
    assert (await service.catalog.status(_actor())).updates.message is None


async def test_after_an_upgrade_a_known_newer_version_is_not_called_the_latest(
    monkeypatch: Any,
) -> None:
    service, _, feed = await _estate(_signed())
    await service.catalog.set_online_checks(_actor(), True)
    staged = await service.catalog.check_online(_actor())
    feed.data = _signed(0.5, revision=3, minimumAppVersion="99.0.0")
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "needsUpgrade"
    monkeypatch.setattr("mosaic_api.services.pricing_catalog.can_use", lambda version: True)
    # Version 2 can still be reviewed, and then used. Neither makes it the newest.
    ready = (await service.catalog.status(_actor())).updates
    assert (ready.state, ready.draft_id) == ("available", staged.draft_id)
    assert "version 3" in (ready.message or "")
    await _activate(service, cast(str, staged.draft_id))
    used = (await service.catalog.status(_actor())).updates
    assert used.state == "notChecked"
    assert "version 3" in (used.message or "") and "Check again" in (used.message or "")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"formatVersion": 2}, "newer format"),
        ({"keyId": key_id(OTHER_KEY.public_key()), "key": OTHER_KEY}, "know the key"),
    ],
)
async def test_a_staged_version_does_not_hide_that_newer_prices_need_an_upgrade(
    changes: dict[str, Any], reason: str
) -> None:
    service, _, feed = await _estate(_signed())
    await service.catalog.set_online_checks(_actor(), True)
    staged = await service.catalog.check_online(_actor())
    feed.data = _signed(revision=3, **changes)
    _later(service, minutes=2)
    after = await service.catalog.check_online(_actor())
    assert (after.state, after.draft_id) == ("available", staged.draft_id)
    assert reason in (after.message or "")


async def test_a_failed_check_keeps_the_prices_and_says_why() -> None:
    service, repository, feed = await _estate(UpstreamError("Couldn't reach it."))
    await service.catalog.set_online_checks(_actor(), True)
    updates = await service.catalog.check_online(_actor())
    assert (updates.state, updates.message) == ("failed", "Couldn't reach it.")
    feed.data = _signed(key=OTHER_KEY)
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "failed"
    # An online package has to be signed. An ordinary one isn't accepted instead.
    feed.data = json.dumps(_package()).encode()
    _later(service, minutes=2)
    assert (await service.catalog.check_online(_actor())).state == "failed"
    assert await repository.list_catalog_drafts(TENANT) == []


async def test_an_imported_file_says_whether_mosaic_signed_it() -> None:
    service, repository, _ = await _estate()
    unsigned = await service.catalog.import_bytes(_actor(), json.dumps(_package()).encode(), None)
    signed = await service.catalog.import_bytes(_actor(), _signed(), None)
    # The same prices, so only the signature tells the two apart.
    assert unsigned.id != signed.id
    assert unsigned.signature is None and signed.signature is not None
    assert {source.method for source in signed.sources} == {"published"}
    imports = {
        event.resource_id: event
        for event in repository.audit_events.values()
        if "signedByMosaic" in event.details
    }
    assert imports[unsigned.id].details["signedByMosaic"] is False
    assert imports[signed.id].details["signedByMosaic"] is True
    assert imports[signed.id].details["priceRevision"] == 2
    assert {event.actor_object_id for event in imports.values()} == {_actor().object_id}


async def test_a_file_that_claims_a_signature_is_never_read_without_it() -> None:
    service, repository, _ = await _estate()
    # A complete, valid package with a leftover signature field, and a signed one that was changed.
    claimed = json.dumps(_package() | {"signature": "x"}).encode()
    for data in (claimed, _signed(key=OTHER_KEY)):
        with pytest.raises(ValidationError) as caught:
            await service.catalog.import_bytes(_actor(), data, None)
        draft = await repository.get_catalog_draft(TENANT, caught.value.details["draftId"])
        assert draft.status == "invalid" and draft.signature is None


async def test_an_older_signed_file_can_be_imported_by_hand_with_a_note() -> None:
    service, _, _ = await _estate(_signed(revision=3))
    await service.catalog.set_online_checks(_actor(), True)
    await service.catalog.check_online(_actor())
    older = await service.catalog.import_bytes(_actor(), _signed(2, revision=2), None)
    assert older.status == "readyForReview" and older.newer_revision == 3


# --- storage and routes


async def test_only_a_signed_draft_is_stored_with_a_field_an_older_api_refuses() -> None:
    service, repository, _ = await _estate()
    unsigned = await service.catalog.import_bytes(_actor(), json.dumps(_package()).encode(), None)
    signed = await service.catalog.import_bytes(_actor(), _signed(), None)
    stored = {
        view.id: CosmosPricingRepository._document(
            await repository.get_catalog_draft(TENANT, view.id)
        )
        for view in (unsigned, signed)
    }
    assert "signature" not in stored[unsigned.id]
    assert stored[signed.id]["signature"]["revision"] == 2
    # The page's own answer always has the field, so it can say that a file wasn't signed.
    assert unsigned.model_dump(by_alias=True)["signature"] is None


async def test_cosmos_keeps_the_switch_and_refuses_a_stale_change() -> None:
    repository = CosmosPricingRepository(
        cast(CosmosClient, Cosmos()), "db", "desired", "audit", owns_client=False
    )
    repository.list_catalog_drafts = _returning([])
    service, _, _ = await _estate(_signed())
    service.catalog._repository = repository
    assert (await service.catalog.set_online_checks(_actor(), True)).online_enabled
    saved = await repository.get_catalog_update_check(TENANT)
    assert saved is not None and saved.online_enabled and saved.etag
    await service.catalog.set_online_checks(_actor(), False)
    event = service.catalog._audit(_actor(), "test", saved.id)
    with pytest.raises(ConflictError):
        await repository.save_catalog_update_check(saved, event)


def test_only_administrators_can_change_or_run_the_online_check() -> None:
    path = "/api/v1/pricing/catalog/updates"
    with TestClient(create_app(_settings(["User"]))) as caller:
        assert caller.put(path, json={"onlineEnabled": True}).status_code == 403
        assert caller.post(f"{path}/checks").status_code == 403
    with TestClient(create_app(_settings(["Admin"]))) as client:
        updates = client.get("/api/v1/pricing/catalog").json()["updates"]
        assert updates["address"] == LATEST_URL
        assert updates["appVersion"] == mosaic_api.__version__
        assert (updates["onlineEnabled"], updates["supported"]) == (False, bool(trusted_keys()))
        if not trusted_keys():
            assert client.put(path, json={"onlineEnabled": True}).status_code == 409
        assert client.put(path, json={"onlineEnabled": False}).json()["onlineEnabled"] is False
        assert client.post(f"{path}/checks").status_code == 409
        assert client.put(path, json={"address": "https://example.invalid"}).status_code == 422


def test_the_signature_view_never_holds_the_key_or_the_signature() -> None:
    assert set(CatalogSignature.model_fields) == {
        "revision",
        "published_at",
        "minimum_app_version",
        "source_commit",
        "key_id",
        "sha256",
    }
    assert re.fullmatch(r"mosaic-prices-[a-f0-9]{16}", next(iter(KEYS)))
