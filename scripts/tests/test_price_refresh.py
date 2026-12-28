"""The weekly refresh reports what moved, and never adds a model or writes a doubtful read."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mosaic_api.pricing_catalog import load_catalog_definitions
from mosaic_api.retail_catalog import PROVISIONED_METERS, PROVISIONED_PRODUCTS

import scripts.tests  # noqa: F401 - keeps these tests on this computer
from scripts import price_refresh
from scripts.price_refresh import refresh, unread_meters
from scripts.price_seed import DATA_DIR, RetailReadError
from scripts.public_catalog import RELEASE_PATH

FIRST = date(2026, 12, 21)
SECOND = date(2026, 12, 28)
GPT_4O = ("Azure OpenAI", "gpt 4o 1120 Inp glbl Tokens")


def _listing() -> dict[str, list[dict[str, Any]]]:
    """Every meter the definitions read, in one region of each cloud, at a made-up price."""

    listed: dict[str, dict[str, dict[str, Any]]] = {}

    def add(product: str, meter: str | None, cloud: str, unit: str) -> None:
        if meter:
            region = "usgovvirginia" if cloud == "government" else "eastus2"
            listed.setdefault(product, {})[f"{meter}/{region}"] = {
                "meterName": meter,
                "productName": product,
                "armRegionName": region,
                "retailPrice": 2.0,
                "unitOfMeasure": unit,
                "effectiveStartDate": "2026-01-01T00:00:00Z",
                "tierMinimumUnits": 0.0,
            }

    for definition in load_catalog_definitions():
        meters = definition.meters
        if meters:
            for name in (meters.input, meters.cached_input, meters.output):
                add(meters.product, name, definition.cloud, "1M")
    for product in PROVISIONED_PRODUCTS.values():
        for meter in PROVISIONED_METERS.values():
            add(product, meter, "commercial", "1/Hour")
    return {product: list(rows.values()) for product, rows in listed.items()}


def _run(
    day: date,
    listed: dict[str, list[dict[str, Any]]],
    before: price_refresh.Refresh | None = None,
    **options: Any,
) -> price_refresh.Refresh:
    return refresh(
        day,
        listed,
        current=copy.deepcopy(before.seed) if before else {},
        package_before=before.package if before else {},
        unread_before=before.unread if before else {},
        **options,
    )


class PriceRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self.listed = _listing()
        self.first = _run(FIRST, self.listed)

    def row(self, product: str, meter: str) -> dict[str, Any]:
        return next(row for row in self.listed[product] if row["meterName"] == meter)

    def test_a_week_with_nothing_new_changes_nothing_not_even_read_dates(self) -> None:
        again = _run(SECOND, self.listed, self.first)

        self.assertFalse(again.changed)
        self.assertEqual(again.seed, self.first.seed)
        self.assertEqual(again.seed["lastUpdated"], FIRST.isoformat())

    def test_a_moved_rate_is_described_kept_as_history_and_published(self) -> None:
        self.row(*GPT_4O).update(retailPrice=3.0, effectiveStartDate="2026-12-25T00:00:00Z")

        after = _run(SECOND, self.listed, self.first)

        self.assertTrue(after.prices_changed)
        self.assertFalse(after.meters_changed)
        [row] = [line for line in after.description.splitlines() if "gpt-4o 2024-11-20" in line]
        self.assertIn("2 in, 2 cached, 2 out | 3 in, 2 cached, 2 out | +50.0%", row)
        ended = [price for price in after.seed["prices"] if "effectiveUntil" in price]
        self.assertEqual([price["effectiveUntil"] for price in ended], ["2026-12-24"])
        published = {price["id"]: price for price in after.package["priceList"]["prices"]}
        self.assertNotIn(ended[0]["id"], published)
        self.assertEqual(
            published["commercial.openai.gpt-4o.2024-11-20.globalstandard"]["inputPerMillion"], 3
        )
        # The next quiet week settles: the history just kept isn't a change again.
        self.assertFalse(_run(date(2027, 1, 4), self.listed, after).changed)

    def test_a_new_meter_is_listed_but_no_model_is_added(self) -> None:
        self.listed["Azure OpenAI GPT6"] = [
            {**self.row(*GPT_4O), "productName": "Azure OpenAI GPT6", "meterName": "6-new Inp"}
        ]

        after = _run(SECOND, self.listed, self.first)

        self.assertTrue(after.meters_changed)
        self.assertFalse(after.prices_changed)
        self.assertEqual(after.package, self.first.package)
        self.assertIn("- `Azure OpenAI GPT6`: `6-new Inp`", after.description)
        self.assertIn("| `Azure OpenAI GPT6` | 1 | 0 | 1 |", after.description)

    def test_a_meter_the_definitions_read_is_never_reported_as_unread(self) -> None:
        self.assertEqual(unread_meters(self.listed)["products"], {})

    def test_text_from_the_api_cannot_format_the_description(self) -> None:
        self.listed["Odd"] = [
            {**self.row(*GPT_4O), "meterName": "a`b | @someone\n# [x](https://example.invalid)"}
        ]
        after = _run(SECOND, self.listed, self.first)
        self.assertIn("`a'b / @someone # [x](https://example.invalid)`", after.description)

    def test_a_long_list_of_meters_is_cut_short_of_githubs_limit(self) -> None:
        self.listed["Many"] = [
            {**self.row(*GPT_4O), "meterName": f"{'m' * 80} {number}"} for number in range(3_000)
        ]
        after = _run(SECOND, self.listed, self.first)
        self.assertLess(len(after.description), 60_000)
        self.assertIn(
            "And 2850 more: see `azure-unread-meters.json` in the diff.", after.description
        )

    def test_a_price_no_longer_listed_is_kept_and_pointed_out_once(self) -> None:
        product, _ = GPT_4O
        self.listed[product] = [
            row for row in self.listed[product] if not row["meterName"].startswith("gpt 4o 1120")
        ]
        after = _run(SECOND, self.listed, self.first)
        self.assertIn("The API no longer lists", after.description)
        again = _run(date(2027, 1, 4), self.listed, after)
        self.assertFalse(again.changed)
        self.assertNotIn("The API no longer lists", again.description)

    def test_losing_many_prices_at_once_stops_the_run_unless_allowed(self) -> None:
        for product in ("Azure OpenAI", "Azure OpenAI GPT5", "Azure OpenAI Reasoning"):
            self.listed[product] = [
                {**row, "meterName": f"renamed {row['meterName']}"} for row in self.listed[product]
            ]
        with self.assertRaisesRegex(RetailReadError, "no longer lists"):
            _run(SECOND, self.listed, self.first)
        self.assertTrue(_run(SECOND, self.listed, self.first, allow_large_change=True).changed)

    def test_the_command_writes_the_files_and_tells_the_workflow(self) -> None:
        catalog = DATA_DIR / "model_catalog.json"
        definitions = catalog.read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = {
                "SEED_PATH": root / "model_prices.json",
                "PACKAGE_PATH": root / "public-catalog.json",
                "UNREAD_PATH": root / "azure-unread-meters.json",
                "RELEASE_PATH": root / "price_release.json",
            }
            released = json.loads(RELEASE_PATH.read_text(encoding="utf-8"))
            paths["RELEASE_PATH"].write_text(json.dumps(released), encoding="utf-8")
            arguments = [
                "--date",
                FIRST.isoformat(),
                "--description",
                str(root / "body.md"),
                "--output",
                str(root / "output"),
            ]
            with (
                patch.multiple(price_refresh, **paths),
                patch.object(price_refresh, "fetch_service", return_value=self.listed),
                patch.object(
                    price_refresh,
                    "write_seed",
                    lambda seed: paths["SEED_PATH"].write_text(json.dumps(seed), encoding="utf-8"),
                ),
                patch.object(
                    price_refresh,
                    "write_package",
                    lambda content, path=paths["PACKAGE_PATH"]: path.write_text(
                        content, encoding="utf-8"
                    ),
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(price_refresh.main(arguments), 0)
                self.assertEqual(price_refresh.main(arguments), 0)
            self.assertEqual(
                (root / "output").read_text(encoding="utf-8"), "changed=true\nchanged=false\n"
            )
            self.assertTrue(all(path.exists() for path in paths.values()))
            # The second run changed nothing, so the version number went up once.
            self.assertEqual(
                json.loads(paths["RELEASE_PATH"].read_text(encoding="utf-8"))["revision"],
                released["revision"] + 1,
            )
            self.assertIn("## Checklist", (root / "body.md").read_text(encoding="utf-8"))
        self.assertEqual(catalog.read_bytes(), definitions)

    def test_a_failed_read_writes_nothing(self) -> None:
        with (
            patch.object(price_refresh, "fetch_service", side_effect=RetailReadError("HTTP 429")),
            patch.object(price_refresh, "write_seed") as seed,
            patch.object(price_refresh, "write_package") as package,
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(price_refresh.main([]), 1)
        seed.assert_not_called()
        package.assert_not_called()
        self.assertIn("Nothing was written. HTTP 429", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
