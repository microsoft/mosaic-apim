"""The published price package says only what the reviewed definitions and prices say."""

import json
import unittest

from mosaic_api.pricing_catalog import MAX_CATALOG_BYTES, CatalogPackage

import scripts.tests  # noqa: F401 - keeps these tests on this computer
from scripts.price_seed import SEED_PATH
from scripts.public_catalog import COMMAND, PACKAGE_PATH, build_package, packaged


class PublicCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))

    def test_the_committed_package_matches_the_reviewed_files(self) -> None:
        if PACKAGE_PATH.read_text(encoding="utf-8") != packaged():
            self.fail(
                "catalog/public-catalog.json is out of date, because model_catalog.json or "
                f"model_prices.json changed. From the repository root, run: {COMMAND}"
            )

    def test_the_committed_package_is_one_the_import_accepts(self) -> None:
        content = PACKAGE_PATH.read_bytes()
        self.assertLess(len(content), MAX_CATALOG_BYTES)
        package = CatalogPackage.model_validate_json(content)
        self.assertEqual({price.cloud for price in package.price_list.prices}, {"commercial"})
        # Activation refuses a package that changes PTU sizing.
        self.assertEqual(package.price_list.ptu_throughput, [])

    def test_a_price_that_ended_is_left_out_with_the_source_only_it_cited(self) -> None:
        price = next(item for item in self.seed["prices"] if item["cloud"] == "commercial")
        dated = {**self.seed["sources"][0], "id": "retail-old-20260101"}
        self.seed["sources"].append(dated)
        self.seed["prices"].append(
            {
                **price,
                "id": f"{price['id']}.until-2020-01-31",
                "effectiveFrom": "2020-01-01",
                "effectiveUntil": "2020-01-31",
                "sourceIds": [dated["id"]],
            }
        )

        self.assertEqual(build_package(self.seed), json.loads(packaged()))

    def test_a_price_without_a_reviewed_definition_is_refused(self) -> None:
        price = next(item for item in self.seed["prices"] if item["cloud"] == "commercial")
        self.seed["prices"].append({**price, "id": "commercial.guess", "model": "gpt-guess"})
        with self.assertRaisesRegex(ValueError, "needs one unambiguous"):
            build_package(self.seed)


if __name__ == "__main__":
    unittest.main()
