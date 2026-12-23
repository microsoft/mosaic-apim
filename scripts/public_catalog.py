"""Build the public price package MOSAIC publishes, ``catalog/public-catalog.json``.

The package is made only from the two files a person reviews, ``data/model_catalog.json`` and
``data/model_prices.json``, so it can't say anything they don't. **Pricing > Public catalog**
imports it. See docs/pricing.md::

    python -m scripts.public_catalog            # write the package
    python -m scripts.public_catalog --check    # fail if the committed package is out of date

``data/price_release.json`` gives each package a version number, which goes up when the package
changes. ``scripts.price_publish`` signs and publishes that version.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from mosaic_api.pricing import PriceSeed
from mosaic_api.pricing_catalog import (
    CatalogDefinition,
    CatalogPackage,
    load_catalog_definitions,
)
from mosaic_api.signed_prices import PriceRelease

from scripts.price_seed import DATA_DIR, REPO_ROOT, SEED_PATH, _dump

CATALOG_DIR = REPO_ROOT / "catalog"
PACKAGE_PATH = CATALOG_DIR / "public-catalog.json"
RELEASE_PATH = DATA_DIR / "price_release.json"
COMMAND = "python -m scripts.public_catalog"


def build_package(
    seed: dict[str, Any], definitions: Sequence[CatalogDefinition] | None = None
) -> dict[str, Any]:
    """The package for a seed: every reviewed definition, and today's Commercial prices.

    Three things in the seed stay out. A price that has ended has nothing to add to an
    installation, which keeps its own history. The import refuses a Government price that cites
    only the Retail Prices API. And activation refuses a change to PTU sizing.
    """

    prices = [
        price
        for price in seed["prices"]
        if price["cloud"] == "commercial" and "effectiveUntil" not in price
    ]
    cited = {source for price in prices for source in price["sourceIds"]}
    package = CatalogPackage(
        catalog=list(load_catalog_definitions() if definitions is None else definitions),
        price_list=PriceSeed.model_validate(
            {
                "schemaVersion": 1,
                "currency": "USD",
                "lastUpdated": seed["lastUpdated"],
                "sources": [source for source in seed["sources"] if source["id"] in cited],
                "prices": prices,
            }
        ),
    )
    content = package.model_dump(mode="json", by_alias=True, exclude_none=True)
    # The import reads JSON, so what's published has to pass as JSON.
    CatalogPackage.model_validate_json(json.dumps(content))
    return content


def packaged(seed_path: Path = SEED_PATH) -> str:
    return _dump(build_package(json.loads(seed_path.read_text(encoding="utf-8"))))


def write_package(content: str, path: Path = PACKAGE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def package_hash(content: str) -> str:
    """The hash of the bytes that are published, whatever line endings this checkout uses."""

    return sha256(content.encode("utf-8")).hexdigest()


def update_release(content: str, path: Path = RELEASE_PATH) -> PriceRelease:
    """Give a changed package the next version number. An unchanged one keeps its number."""

    release = PriceRelease.model_validate_json(path.read_text(encoding="utf-8"))
    if release.sha256 != package_hash(content):
        release = release.model_copy(
            update={"revision": release.revision + 1, "sha256": package_hash(content)}
        )
        path.write_text(
            _dump(release.model_dump(mode="json", by_alias=True)), encoding="utf-8", newline="\n"
        )
    return release


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="Compare; write nothing")
    args = parser.parse_args(argv)
    content = packaged()
    name = PACKAGE_PATH.relative_to(REPO_ROOT).as_posix()
    if args.check:
        current = PACKAGE_PATH.read_text(encoding="utf-8") if PACKAGE_PATH.exists() else ""
        if current != content:
            print(f"{name} is out of date. Run: {COMMAND}")
            return 1
        release = PriceRelease.model_validate_json(RELEASE_PATH.read_text(encoding="utf-8"))
        if release.sha256 != package_hash(content):
            print(f"{RELEASE_PATH.name} doesn't describe {name}. Run: {COMMAND}")
            return 1
        print(f"{name} matches the reviewed definitions and prices")
        return 0
    write_package(content)
    release = update_release(content)
    count = len(json.loads(content)["priceList"]["prices"])
    print(f"Wrote {count} prices to {name}, version {release.revision}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
